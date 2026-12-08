import { describe, expect, it } from "vitest";
import type { BlueprintStation, StationStep, StepHandler, StepStatement } from "../state/stationWorkspace";
import {
  draftIssues,
  draftToStep,
  freeStepNumber,
  parseScalar,
  planStepMove,
  rowsToStatements,
  splitArgs,
  stepEdit,
  stepToDraft,
  type StepDraft,
} from "./stepEditor";

/** 网关回读出来的步骤：每一项都带，没写的就是 null / 空列表 / 默认值。 */
function apiStep(fields: Partial<StationStep> = {}): StationStep {
  return {
    step: 31,
    name: "作业启动中",
    do: [],
    then: [],
    wait: "Robot.Running",
    stable: null,
    stable_ms: 0,
    after: null,
    next: 32,
    when: [{ if: "Host.Cancel OR CancelQueued", do: [], alarm: null, goto: 950, call: null, return: null }],
    call: null,
    return: false,
    timeout_ms: 60000,
    on_timeout: {
      alarm: { component: "机器人程序", problem: "动作超时", station: "", extra: null, reaction: null },
      goto: null,
    },
    tool_on: true,
    no_guard: false,
    ...fields,
  } as StationStep;
}

const draftOf = (step: StationStep, patch: Partial<StepDraft> = {}): StepDraft => ({
  ...stepToDraft(step),
  ...patch,
});

const chain = (numbers: number[], extra: Partial<BlueprintStation> = {}): BlueprintStation =>
  ({
    station: "ST60",
    name: "调度",
    file: "stations/ST60.yaml",
    number: 0,
    initial_step: numbers[0],
    fault_step: 999,
    ports: {},
    sequences: {},
    steps: numbers.map((step, index) => ({
      step,
      name: `步 ${step}`,
      do: [],
      then: [],
      stable_ms: 0,
      return: false,
      tool_on: false,
      next: numbers[index + 1],
    })) as StationStep[],
    ...extra,
  }) as BlueprintStation;

describe("step editor · values", () => {
  it("reads form text the way YAML reads plain scalars", () => {
    expect(parseScalar("true")).toBe(true);
    expect(parseScalar("FALSE")).toBe("FALSE");
    expect(parseScalar("12")).toBe(12);
    expect(parseScalar("-3.5")).toBe(-3.5);
    expect(parseScalar("T#2s")).toBe("T#2s");
    expect(parseScalar('"abc"')).toBe('"abc"');
    expect(parseScalar("  ")).toBeNull();
    expect(splitArgs('JobNo, 0')).toEqual(["JobNo", "0"]);
    expect(splitArgs('"a, b", [1, 2], 3')).toEqual(['"a, b"', "[1, 2]", "3"]);
    expect(splitArgs("")).toEqual([]);
  });

  it("keeps a value's original type when its text was not touched", () => {
    const step = apiStep({ do: [{ set: "Counter", value: "123" }] });
    expect(stepEdit(step, draftOf(step), "ST60")).toBeNull();
    const [row] = stepToDraft(step).do;
    expect(row.value).toBe("123");
    expect(rowsToStatements([{ ...row, value: " 123 " }])[0]).toEqual({ set: "Counter", value: "123" });
    expect(rowsToStatements([{ ...row, value: "124" }])[0]).toEqual({ set: "Counter", value: 124 });
  });
});

describe("step editor · changes", () => {
  it("sends nothing when the form was not changed", () => {
    const step = apiStep();
    expect(stepEdit(step, stepToDraft(step), "ST60")).toBeNull();
  });

  it("sends only the edited fields and describes them in the prompt", () => {
    const step = apiStep();
    const edit = stepEdit(
      step,
      draftOf(step, { wait: "Robot.Done", stable: "300", next: "40", name: "等待作业开始" }),
      "ST60",
    );
    expect(edit?.changes).toEqual({ name: "等待作业开始", wait: "Robot.Done", stable_ms: 300, next: 40 });
    expect(edit?.prompt).toBe(
      "ST60 步骤 31（作业启动中）：名称 作业启动中 → 等待作业开始；等待条件 Robot.Running → Robot.Done；" +
        "连续确认时间 0 → 300；下一步 32 → 40",
    );
  });

  it("clears a field with null instead of writing a default into the source", () => {
    const step = apiStep();
    const cleared = stepEdit(step, draftOf(step, { timeoutOn: false, toolOn: false, waitMode: "none" }), "ST60");
    expect(cleared?.changes).toEqual({ wait: null, timeout_ms: null, on_timeout: null, tool_on: null });
    // 清空后的表单再和清空后的步骤比，没有新的改动
    const after = apiStep({ wait: null, timeout_ms: null, on_timeout: null, tool_on: false });
    expect(stepEdit(after, stepToDraft(after), "ST60")).toBeNull();
  });

  it("switches between a fixed confirmation time and a time expression", () => {
    const step = apiStep({ wait: "IO.BattSt_SwapDone", stable_ms: 500 });
    expect(stepEdit(step, draftOf(step, { stable: "T#800ms" }), "ST60")?.changes).toEqual({
      stable: "T#800ms",
      stable_ms: null,
    });
    const expression = apiStep({ wait: "IO.BattSt_SwapDone", stable_ms: 0, stable: "Param.StableTime" });
    expect(stepToDraft(expression).stable).toBe("Param.StableTime");
    expect(stepEdit(expression, draftOf(expression, { stable: "0" }), "ST60")?.changes).toEqual({ stable: null });
  });

  it("round-trips actions and handlers exactly, and submits compact rows when one is edited", () => {
    const step = apiStep({
      do: [
        { set: "HandTool", value: 0, call: null, index: null, args: [], if: null, do: [] },
        { set: null, value: null, call: null, index: null, args: [], if: "ToolId.Valid", do: [
          { set: "HandTool", value: "ToolId.ToolNo", call: null, index: null, args: [], if: null, do: [] },
        ] },
        { set: null, value: null, call: "Robot.RunJob", index: null, args: ["JobNo", 0], if: null, do: [] },
        { set: null, value: null, call: "Dock.Open", index: "DockNo", args: [], if: null, do: [] },
      ] as StepStatement[],
      when: [
        { if: "ToolNo < 1", do: [], alarm: { component: "任务", problem: "数据非法", station: "", extra: "ToolNo", reaction: null }, goto: null, call: null, return: null },
        { if: "Batt.LowBattery", do: [], alarm: null, goto: null, call: "SWAP_NOW", return: 12 },
      ] as StepHandler[],
    });
    expect(stepEdit(step, stepToDraft(step), "ST60")).toBeNull();

    const draft = stepToDraft(step);
    draft.when[0].alarmExtra = "JobNo";
    const edit = stepEdit(step, draft, "ST60");
    expect(Object.keys(edit!.changes)).toEqual(["when"]);
    expect(edit?.changes.when).toEqual([
      { if: "ToolNo < 1", alarm: { component: "任务", problem: "数据非法", extra: "JobNo" } },
      { if: "Batt.LowBattery", call: "SWAP_NOW", return: 12 },
    ]);

    const editedActions = stepToDraft(step);
    editedActions.do[3].index = "ToolNo";
    expect(stepEdit(step, editedActions, "ST60")?.changes.do).toEqual([
      { set: "HandTool", value: 0 },
      { if: "ToolId.Valid", do: [{ set: "HandTool", value: "ToolId.ToolNo" }] },
      { call: "Robot.RunJob", args: ["JobNo", 0] },
      { call: "Dock.Open", index: "ToolNo" },
    ]);
  });

  it("rejects half-filled rows with a message naming the row", () => {
    const errors: string[] = [];
    expect(rowsToStatements([
      { id: "a", kind: "set", target: "Flag", value: "", originalValue: null, args: "", originalArgs: null, index: "", originalIndex: null, cond: "", body: [] },
      { id: "b", kind: "call", target: "", value: "", originalValue: null, args: "1", originalArgs: null, index: "", originalIndex: null, cond: "", body: [] },
    ], errors)).toEqual([]);
    expect(errors).toEqual(["第 1 条动作：Flag 还没有填值", "第 2 条动作：调用动作要写「设备.动作」"]);
    // 完全空白的行（刚点「添加」还没填）不算错，直接忽略
    expect(rowsToStatements([{ id: "c", kind: "set", target: "", value: "", originalValue: null, args: "", originalArgs: null, index: "", originalIndex: null, cond: "", body: [] }])).toEqual([]);
  });

  it("names the combinations the station rules reject before a draft is made", () => {
    const step = apiStep();
    expect(draftIssues(stepToDraft(step))).toEqual([]);
    expect(draftIssues(draftOf(step, { call: "PICK" }))).toEqual([
      "调用子流程的步骤不能再设等待条件或延时",
      "调用子流程的步骤不能再设超时",
      "调用子流程的步骤不能再带周期检查",
    ]);
    expect(draftIssues(draftOf(step, { isReturn: true }))).toEqual(["返回步骤回到调用处，不再接下一步"]);
    expect(draftIssues(draftOf(step, { waitMode: "time", stable: "300" }))[0]).toContain("连续确认时间");
    expect(draftIssues(draftOf(step, { waitMode: "none" }))[0]).toContain("超时只对");
    expect(draftIssues(draftOf(step, { name: " " }))[0]).toBe("步骤名称不能为空");
    expect(() => draftToStep(draftOf(step, { next: "abc" }))).toThrow("下一步要写步号（整数）");
    expect(() => draftToStep(draftOf(step, { timeoutMs: "1.5" }))).toThrow("超时时间要写非负整数（毫秒）");
  });
});

describe("step editor · moving, inserting", () => {
  it("swaps a step with its neighbour by rewriting the order exits", () => {
    const station = chain([50, 51, 52, 53]);
    expect(planStepMove(station, 51, "down")).toEqual({
      swappedWith: 52,
      edits: [{ step: 50, next: 52 }, { step: 51, next: 53 }, { step: 52, next: 51 }],
    });
    expect(planStepMove(station, 52, "up")).toEqual({
      swappedWith: 51,
      edits: [{ step: 50, next: 52 }, { step: 52, next: 51 }, { step: 51, next: 53 }],
    });
    const ends = chain([50, 51]);
    expect(planStepMove(ends, 51, "down")).toEqual({ reason: "这一步后面没有顺序出口，已经是这一段的最后一步" });
    expect(planStepMove(ends, 51, "up")).toEqual({ reason: "再往前是入口步骤 50，不能挪到它前面" });
    expect(planStepMove(ends, 50, "up")).toEqual({ reason: "入口步骤（初始、故障、子流程入口）的位置是固定的，不能挪动" });
  });

  it("refuses to move a step that something else jumps into, or that sits at a merge", () => {
    const station = chain([0, 10, 11, 12], {
      steps: [
        { step: 0, name: "空闲", do: [], then: [], stable_ms: 0, return: false, tool_on: false, next: null,
          when: [{ if: "Host.Start", do: [], alarm: null, goto: 10, call: null, return: null }] },
        { step: 10, name: "读取任务", do: [], then: [], stable_ms: 0, return: false, tool_on: false, next: 11 },
        { step: 11, name: "校验", do: [], then: [], stable_ms: 0, return: false, tool_on: false, next: 12 },
        { step: 12, name: "判断", do: [], then: [], stable_ms: 0, return: false, tool_on: false, next: null },
      ] as StationStep[],
    });
    const up = planStepMove(station, 11, "up");
    expect("reason" in up && up.reason).toContain("步骤 0 的 goto");
    expect("reason" in up && up.reason).toContain("请改用「下一步」");

    const merged = chain([1, 2, 6, 7]);
    merged.steps[0] = { ...merged.steps[0], next: 6 };
    merged.steps[1] = { ...merged.steps[1], next: 6 };
    const atMerge = planStepMove(merged, 6, "up");
    expect("reason" in atMerge && atMerge.reason).toContain("汇合点");

    const returned = chain([200, 201]);
    returned.steps[1] = { ...returned.steps[1], return: true, next: null };
    expect(planStepMove(returned, 201, "up")).toEqual({ reason: "序列的返回步骤只能排在末尾，不能挪动" });
  });

  it("picks a free step number that keeps numeric order, clear of other subflows' ranges", () => {
    expect(freeStepNumber(chain([31, 32]), 31)).toBe(33);
    expect(freeStepNumber(chain([50, 51, 52, 53, 54, 60]), 50)).toBe(55);
    expect(freeStepNumber(chain([50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 60]), 50)).toBe(61);

    // 43 起是子流程 SWAP 的步号段：主流程里插入的新步骤不能落进去
    const ranges = chain([41, 42, 43, 44], { sequences: { SWAP: 43 } });
    expect(freeStepNumber(ranges, 41)).toBe(73);
    // 子流程内部插入则留在这一段里
    const inside = chain([200, 201, 202], { sequences: { PICK: 200 } });
    expect(freeStepNumber(inside, 201)).toBe(203);
    expect(freeStepNumber(chain([998]), 998)).toBeNull();
  });
});
