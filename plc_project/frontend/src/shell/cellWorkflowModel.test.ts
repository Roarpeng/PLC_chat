import { describe, expect, it } from "vitest";
import type { BlueprintProject, BlueprintStation } from "../state/stationWorkspace";
import {
  buildCellWorkflowModel,
  buildJobSwapEdits,
  computeStationFlowLayout,
  pickNextStepNumber,
} from "./cellWorkflowModel";

const makeWorkflowSample = (): BlueprintProject => {
  const st00: BlueprintStation = {
    station: "ST00",
    name: "单元调度",
    file: "stations/ST00.yaml",
    role: "process",
    number: 0,
    initial_step: 0,
    sequences: {},
    ports: {
      PickReq: { direction: "out", type: "bool", label: "取工具请求" },
      PickAck: { direction: "in", type: "bool", label: "取工具回执" },
      WorkReq: { direction: "out", type: "bool", label: "作业请求" },
      WorkAck: { direction: "in", type: "bool", label: "作业回执" },
    },
    steps: [
      {
        step: 0,
        name: "等待任务",
        do: [],
        then: [],
        stable_ms: 0,
        return: false,
        tool_on: false,
        when: [
          { if: "Host.TaskNo = 1", goto: 30 },
          { if: "Host.TaskNo = 2", goto: 60 },
        ],
      },
      {
        step: 30,
        name: "请求工具休息工位1 取工具",
        do: [{ set: "Port.PickReq", value: true }],
        wait: "Port.PickAck",
        then: [{ set: "Port.PickReq", value: false }],
        stable_ms: 0,
        next: 32,
        return: false,
        tool_on: false,
        when: [],
      },
      {
        step: 32,
        name: "等待工具休息工位1 回执撤销",
        do: [],
        wait: "NOT Port.PickAck",
        then: [],
        stable_ms: 0,
        next: 40,
        return: false,
        tool_on: false,
        when: [],
      },
      {
        step: 40,
        name: "请求作业设备单元 执行作业",
        do: [{ set: "Port.WorkReq", value: true }],
        wait: "Port.WorkAck",
        then: [{ set: "Port.WorkReq", value: false }],
        stable_ms: 0,
        next: 42,
        return: false,
        tool_on: false,
        when: [],
      },
      {
        step: 42,
        name: "等待作业设备单元 回执撤销",
        do: [],
        wait: "NOT Port.WorkAck",
        then: [],
        stable_ms: 0,
        next: 0,
        return: false,
        tool_on: false,
        when: [],
      },
      {
        step: 60,
        name: "请求作业设备单元 二次作业",
        do: [{ set: "Port.WorkReq", value: true }],
        wait: "Port.WorkAck",
        then: [{ set: "Port.WorkReq", value: false }],
        stable_ms: 0,
        next: 0,
        return: false,
        tool_on: false,
        when: [],
      },
    ],
  };

  const st01: BlueprintStation = {
    station: "ST01",
    name: "工具休息工位1",
    file: "stations/ST01.yaml",
    role: "station",
    number: 1,
    initial_step: 0,
    fault_step: 999,
    sequences: {},
    ports: {
      Req: { direction: "in", type: "bool", label: "请求" },
      Ack: { direction: "out", type: "bool", label: "回执" },
    },
    flow_nodes: [
      {
        id: "fn-place",
        template: "std.place_pair",
        version: 1,
        label: "请求放回",
        role: "station",
        step_range: [100, 170],
        locked_steps: [100, 120, 130, 160, 170],
        profile: {},
        params: {},
        hooks: {},
      },
    ],
    steps: [
      {
        step: 0,
        name: "等待请求",
        do: [],
        then: [],
        stable_ms: 0,
        return: false,
        tool_on: false,
        when: [
          { if: "Port.Req", goto: 10 },
          { if: "Port.Req2", goto: 100 },
        ],
      },
      {
        step: 10,
        name: "解锁治具",
        do: [],
        then: [],
        stable_ms: 0,
        next: 12,
        return: false,
        tool_on: false,
        when: [],
      },
      {
        step: 12,
        name: "回执完成",
        do: [{ set: "Port.Ack", value: true }],
        then: [],
        stable_ms: 0,
        next: 0,
        return: false,
        tool_on: false,
        when: [],
      },
      {
        step: 100,
        name: "空位自检",
        do: [],
        then: [],
        stable_ms: 0,
        next: 0,
        return: false,
        tool_on: false,
        when: [],
      },
      {
        step: 999,
        name: "故障等待复位",
        do: [],
        then: [],
        stable_ms: 0,
        next: 0,
        return: false,
        tool_on: false,
        when: [],
      },
    ],
  };

  const st04: BlueprintStation = {
    station: "ST04",
    name: "作业设备单元",
    file: "stations/ST04.yaml",
    role: "station",
    number: 4,
    initial_step: 0,
    sequences: {},
    ports: {
      Req: { direction: "in", type: "bool", label: "作业请求" },
      Ack: { direction: "out", type: "bool", label: "作业完成" },
    },
    steps: [
      {
        step: 0,
        name: "等待请求",
        do: [],
        then: [],
        stable_ms: 0,
        return: false,
        tool_on: false,
        when: [{ if: "Port.Req", goto: 20 }],
      },
      {
        step: 20,
        name: "执行作业",
        do: [],
        then: [{ set: "Port.Ack", value: true }],
        stable_ms: 0,
        next: 0,
        return: false,
        tool_on: false,
        when: [],
      },
    ],
  };

  return {
    name: "wf-cell",
    title: "作业流转测试",
    profile: {},
    signal_count: 0,
    signals: {},
    stations: [st00, st01, st04],
    links: {
      L1: { source: "ST00.PickReq", target: "ST01.Req", relation: "取工具", role: "request" },
      L2: { source: "ST01.Ack", target: "ST00.PickAck", relation: "取工具回执", role: "ack" },
      L3: { source: "ST00.WorkReq", target: "ST04.Req", relation: "作业", role: "request" },
      L4: { source: "ST04.Ack", target: "ST00.WorkAck", relation: "作业回执", role: "ack" },
    },
  };
};

describe("cellWorkflowModel", () => {
  it("folds orchestrator ack-reset steps and splits routes cleanly", () => {
    const project = makeWorkflowSample();
    const model = buildCellWorkflowModel(project);
    expect(model.routes).toHaveLength(2);
    const route1 = model.routes[0];
    expect(route1.jobs).toHaveLength(2);
    expect(route1.jobs[0].orchestratorStepIds).toEqual([30, 32]);
    expect(route1.jobs[0].targetStation).toBe("ST01");
    expect(route1.jobs[0].title).toBe("取工具");
    expect(route1.jobs[1].orchestratorStepIds).toEqual([40, 42]);
    expect(route1.jobs[1].targetStation).toBe("ST04");
  });

  it("computes atomic set_step_exits edits to swap folded jobs", () => {
    const project = makeWorkflowSample();
    const model = buildCellWorkflowModel(project);
    const orch = project.stations[0];
    // Wait: step 0 reaches step 30 via `when`, not `next` — add linear step 5 -> 30 to test swap
    const linearOrch: BlueprintStation = {
      ...orch,
      steps: [
        {
          step: 5,
          name: "预备",
          do: [],
          then: [],
          stable_ms: 0,
          next: 30,
          return: false,
          tool_on: false,
          when: [],
        },
        ...orch.steps,
      ],
    };
    const edits = buildJobSwapEdits(linearOrch, model.routes[0].jobs, 0, 1);
    expect(edits).toEqual([
      { step: 5, next: 40 },
      { step: 42, next: 30 },
      { step: 32, next: 0 },
    ]);
  });

  it("picks collision-free next step numbers", () => {
    const project = makeWorkflowSample();
    const st01 = project.stations[1];
    expect(pickNextStepNumber(st01, 10)).toBe(11);
    expect(pickNextStepNumber(st01, 12)).toBe(13);
  });

  it("lays out station SFC flowcharts top-down with separated fault lane", () => {
    const project = makeWorkflowSample();
    const st01 = project.stations[1];
    const hiddenToFlowGroup = new Map<number, string>([[100, "flowGroup:ST01:fn-place"]]);
    const visibleIds = new Set(["step:0", "step:10", "step:12", "flowGroup:ST01:fn-place", "step:999"]);
    const pos = computeStationFlowLayout(st01, visibleIds, hiddenToFlowGroup, new Map());
    const entryPos = pos.get("step:0")!;
    const b1Pos = pos.get("step:10")!;
    const b1NextPos = pos.get("step:12")!;
    const fgPos = pos.get("flowGroup:ST01:fn-place")!;
    const faultPos = pos.get("step:999")!;

    expect(entryPos.y).toBeLessThan(b1Pos.y);
    expect(b1Pos.x).toBe(b1NextPos.x);
    expect(b1NextPos.y).toBeGreaterThan(b1Pos.y);
    expect(fgPos.x).toBeGreaterThan(b1Pos.x);
    expect(faultPos.x).toBeGreaterThan(fgPos.x);
  });
});
