import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { BlueprintProject, BlueprintStation, StationStep } from "../state/stationWorkspace";
import { BlueprintStepEditor } from "./BlueprintStepEditor";

const step = (number: number, next: number | null, fields: Partial<StationStep> = {}): StationStep =>
  ({
    step: number,
    name: `步 ${number}`,
    do: [],
    then: [],
    stable_ms: 0,
    return: false,
    tool_on: false,
    next,
    ...fields,
  }) as StationStep;

const station = (steps: StationStep[], extra: Partial<BlueprintStation> = {}): BlueprintStation =>
  ({
    station: "ST60",
    name: "工具单元调度",
    file: "stations/ST60.yaml",
    number: 0,
    initial_step: steps[0]?.step,
    fault_step: 999,
    ports: {},
    sequences: { PICK: 200 },
    steps,
    ...extra,
  }) as BlueprintStation;

const project = (stationValue: BlueprintStation): BlueprintProject =>
  ({
    name: "KUKA",
    title: "KUKA 工具单元",
    profile: {},
    signal_count: 0,
    signals: {},
    stations: [stationValue],
  }) as BlueprintProject;

function render(stationValue: BlueprintStation, current: StationStep, draftPending = false): string {
  return renderToStaticMarkup(
    <BlueprintStepEditor
      project={project(stationValue)}
      station={stationValue}
      step={current}
      busy={false}
      draftPending={draftPending}
      onSubmit={vi.fn()}
      onInsertAfter={vi.fn()}
      onDelete={vi.fn()}
      onMove={vi.fn()}
      onClose={vi.fn()}
    />,
  );
}

describe("step editor panel", () => {
  it("says when the sequence is shared by the instances of a station type, or that this is the process node", () => {
    const steps = [step(10, 11), step(11, 0)];
    const group = [
      { station: "ST01", number: 1, name: "工具位 1" },
      { station: "ST02", number: 2, name: "工具位 2" },
    ];
    const shared = render(
      station(steps, { station: "ST02", name: "工具位 2", station_type: "T01", station_type_name: "工具位", instances: group }),
      steps[0],
    );
    expect(shared).toContain("这份步序属于工位类型「工具位」，由 工具位 1（ST01）、工具位 2（ST02） 共用");
    const coordinator = render(station(steps, { station: "ST00", name: "单元调度", role: "process" }), steps[0]);
    expect(coordinator).toContain("这是调度节点：只写对物理工位的请求");
    // 普通工站、只有一个实例的类型：不多说
    expect(render(station(steps), steps[0])).not.toContain("共用");
    expect(
      render(station(steps, { station_type: "T01", station_type_name: "工具位", instances: [group[0]] }), steps[0]),
    ).not.toContain("共用");
  });

  it("shows the step's wait, timeout, handlers and exits as they are", () => {
    const st = station([
      step(31, 32, {
        name: "作业启动中",
        wait: "Robot.Running",
        timeout_ms: 60000,
        on_timeout: { alarm: { component: "机器人程序", problem: "动作超时", station: "", extra: null, reaction: null }, goto: null },
        when: [{ if: "Host.Cancel OR CancelQueued", do: [], alarm: null, goto: 950, call: null, return: null }],
        tool_on: true,
      }),
      step(32, null, { when: [{ if: "Batt.LowPulse", do: [], alarm: null, goto: 40, call: null, return: null }] }),
      step(950, null),
    ]);
    const html = render(st, st.steps[0]);
    expect(html).toContain('aria-label="步骤名称"');
    expect(html).toContain("步 31");
    expect(html).toContain("Robot.Running");
    expect(html).toContain("60000");
    expect(html).toContain("机器人程序");
    expect(html).toContain("Host.Cancel OR CancelQueued");
    expect(html).toMatch(/<option value="950" selected="">步 950 · 步 950<\/option>/);
    expect(html).toContain("生成改动草案");
    // 没有改动时不能生成草案
    expect(html).toMatch(/disabled="" title="还没有改动"[^>]*>生成改动草案</);
    expect(html).not.toContain("还没应用的草案");
  });

  it("still lists a jump target that is missing from the station instead of showing it as no jump", () => {
    const st = station([
      step(31, 32, { when: [{ if: "Host.Cancel", do: [], alarm: null, goto: 950, call: null, return: null }] }),
      step(32, null),
    ]);
    const html = render(st, st.steps[0]);
    expect(html).toMatch(/<option value="950" selected="">步 950 · （工程里没有这一步）<\/option>/);
  });

  it("explains why a step cannot move instead of failing later", () => {
    const st = station(
      [step(49, 50), step(50, 51), step(51, 52), step(52, 53), step(53, null)],
      { initial_step: 0 },
    );
    const html = render(st, st.steps[2]);
    expect(html).toMatch(/title="和步骤 52 交换位置"[^>]*>↓ 下移</);
    expect(html).toMatch(/title="和步骤 50 交换位置"[^>]*>↑ 上移</);
    expect(html).toContain("新步骤号为 54");
    const tail = render(st, st.steps[4]);
    expect(tail).toMatch(/disabled="" title="这一步后面没有顺序出口，已经是这一段的最后一步"[^>]*>↓ 下移</);
    expect(tail).toMatch(/disabled="" title="这一步没有顺序出口，不能在它后面插入"[^>]*>在后面插入一步</);
  });

  it("disables inserting after a step with no order exit and warns while a draft is pending", () => {
    const st = station([step(50, 51), step(51, null)]);
    const html = render(st, st.steps[1], true);
    expect(html).toMatch(/disabled="" title="这一步没有顺序出口，不能在它后面插入"[^>]*>在后面插入一步</);
    expect(html).toContain("还没应用的草案");
    expect(html).toContain("删除这一步");
  });
});
