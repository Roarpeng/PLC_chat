import { describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import type { BlueprintProject, BlueprintStation } from "../state/stationWorkspace";
import { groups, type Frame } from "./deviceModel";
import {
  buildCellProcessModel,
  buildCellTimingModel,
  buildStationDesignTiming,
  parseDurationMs,
} from "./cellTimelineModel";
import { CellProcessView } from "./CellProcessView";
import { CellTimingView } from "./CellTimingView";

const makeSampleCell = (): BlueprintProject => {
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
    },
    steps: [
      {
        step: 0,
        name: "待命",
        do: [],
        then: [],
        stable_ms: 0,
        next: 10,
        return: false,
        tool_on: false,
        when: [],
      },
      {
        step: 10,
        name: "调度取工具",
        do: [{ set: "Port.PickReq", value: true }],
        wait: "Port.PickAck",
        after: "200ms",
        timeout_ms: 3000,
        then: [{ set: "Port.PickReq", value: false }],
        stable_ms: 50,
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
    sequences: {},
    ports: {
      ReqIn: { direction: "in", type: "bool", label: "请求输入" },
      AckOut: { direction: "out", type: "bool", label: "完成回执" },
      S2H_Ready: { direction: "out", type: "bool", label: "S2H_Ready" },
    },
    flow_nodes: [
      {
        id: "fn-st01-pick",
        template: "std.pick_pair",
        version: 1,
        label: "休息工位取料握手",
        role: "station",
        peer_station: "ST03",
        peer_node_id: "fn-st03-pick",
        step_range: [100, 170],
        locked_steps: [100, 120, 130, 160, 170],
        profile: {},
        params: { stable_ms: 120, ack_timeout_ms: 3000 },
        hooks: {},
      },
    ],
    steps: [
      {
        step: 0,
        name: "等待请求",
        do: [{ set: "Port.S2H_Ready", value: true }],
        wait: "Port.ReqIn",
        then: [],
        stable_ms: 0,
        next: 100,
        return: false,
        tool_on: false,
        when: [],
      },
      {
        step: 100,
        name: "解锁治具并允许取料",
        do: [{ call: "ClampValve", args: ["unlock"] }],
        after: "150ms",
        timeout_ms: 3000,
        then: [],
        stable_ms: 120,
        next: 130,
        return: false,
        tool_on: false,
        when: [],
      },
      {
        step: 130,
        name: "干涉区占用监视与完成回执",
        wait: "Port.H2S_Zone_Clear",
        do: [{ set: "Port.AckOut", value: true }],
        timeout_ms: 2500,
        then: [],
        stable_ms: 0,
        next: 0,
        return: false,
        tool_on: false,
        when: [],
      },
    ],
  };

  const st03: BlueprintStation = {
    station: "ST03",
    name: "机器人单元",
    file: "stations/ST03.yaml",
    role: "station",
    number: 3,
    initial_step: 0,
    sequences: {},
    ports: {
      H2S_Req_Pick: { direction: "out", type: "bool", label: "H2S_Req_Pick" },
      H2S_Zone_Clear: { direction: "out", type: "bool", label: "H2S_Zone_Clear" },
    },
    flow_nodes: [
      {
        id: "fn-st03-pick",
        template: "std.pick_pair",
        version: 1,
        label: "机器人取工具握手",
        role: "hand",
        peer_station: "ST01",
        peer_node_id: "fn-st01-pick",
        step_range: [100, 170],
        locked_steps: [100, 120, 130, 160, 170],
        profile: {},
        params: { stable_ms: 120, ack_timeout_ms: 3000 },
        hooks: {},
      },
    ],
    steps: [
      {
        step: 100,
        name: "发起请求并预接近",
        do: [{ set: "Port.H2S_Req_Pick", value: true }],
        after: "180ms",
        timeout_ms: 5000,
        then: [],
        stable_ms: 0,
        next: 130,
        return: false,
        tool_on: false,
        when: [],
      },
      {
        step: 130,
        name: "占用干涉区切入抓取",
        do: [{ set: "Port.H2S_Zone_Clear", value: false }],
        after: "300ms",
        timeout_ms: 3000,
        then: [{ set: "Port.H2S_Zone_Clear", value: true }],
        stable_ms: 120,
        next: 0,
        return: false,
        tool_on: false,
        when: [],
      },
    ],
  };

  return {
    name: "sample-cell",
    title: "示例单元",
    profile: {},
    signal_count: 0,
    signals: {},
    stations: [st00, st01, st03],
    links: {
      L1: { source: "ST00.PickReq", target: "ST01.ReqIn", relation: "调度取工具", role: "request" },
      L2: { source: "ST01.AckOut", target: "ST00.PickAck", relation: "取工具回执", role: "ack" },
      L3: { source: "ST03.H2S_Zone_Clear", target: "ST01.ReqIn", relation: "干涉区", role: "interlock" },
    },
  };
};

describe("cellTimelineModel", () => {
  it("parses duration strings into milliseconds cleanly", () => {
    expect(parseDurationMs("200ms")).toBe(200);
    expect(parseDurationMs("1.5s")).toBe(1500);
    expect(parseDurationMs("5.0 s")).toBe(5000);
    expect(parseDurationMs(350)).toBe(350);
    expect(parseDurationMs("")).toBeNull();
    expect(parseDurationMs("abc")).toBeNull();
  });

  it("derives orchestrator + paired flow_node process swimlanes", () => {
    const project = makeSampleCell();
    const model = buildCellProcessModel(project);
    expect(model.lanes.map((l) => l.station)).toEqual(["ST00", "ST01", "ST03"]);
    expect(model.totalFlowNodes).toBe(2);
    expect(model.stages.length).toBeGreaterThanOrEqual(2);
    expect(model.stages.some((s) => s.blocks.some((b) => b.station === "ST03"))).toBe(true);
    expect(model.stages.some((s) => s.blocks.some((b) => b.flowBadge === "STD-PICK v1"))).toBe(true);
  });

  it("builds design-time and replay cell timing models with arrows and interference bands", () => {
    const project = makeSampleCell();
    const design = buildCellTimingModel(project);
    expect(design.mode).toBe("design");
    expect(design.bars.length).toBeGreaterThan(2);
    expect(design.arrows.length).toBeGreaterThanOrEqual(1);
    expect(design.zoneBands.length).toBeGreaterThanOrEqual(1);
    expect(design.summary.estimatedCycleMs).toBeGreaterThan(0);

    const frames = [
      {
        scan: 0,
        dt_ms: 40,
        links: { L1: false },
        stations: { ST00: { step: 0, ports: {} }, ST01: { step: 0, ports: {} }, ST03: { step: 100, ports: { H2S_Zone_Clear: true } } },
      },
      {
        scan: 1,
        dt_ms: 40,
        links: { L1: true },
        stations: { ST00: { step: 10, ports: { PickReq: true } }, ST01: { step: 130, ports: {} }, ST03: { step: 130, ports: { H2S_Zone_Clear: false } } },
      },
    ] as unknown as Frame[];

    const replay = buildCellTimingModel(project, frames);
    expect(replay.mode).toBe("replay");
    expect(replay.arrows.some((a) => a.linkId === "L1")).toBe(true);
    expect(replay.zoneBands.length).toBeGreaterThanOrEqual(1);
  });

  it("synthesizes station design-time digital waveform tracks", () => {
    const project = makeSampleCell();
    const st03 = project.stations[2];
    const group = groups(st03)[0];
    const timing = buildStationDesignTiming(project, st03, group);
    expect(timing.steps.length).toBe(2);
    expect(timing.totalMs).toBeGreaterThan(0);
    expect(timing.tracks.some((t) => t.key === "Port.H2S_Req_Pick")).toBe(true);
    expect(timing.tracks.some((t) => t.key === "Port.H2S_Zone_Clear")).toBe(true);
  });

  it("renders CellProcessView and CellTimingView cleanly without undefined values", () => {
    const project = makeSampleCell();
    const processHtml = renderToStaticMarkup(
      createElement(CellProcessView, {
        project,
        onEnterStation: () => {},
        onOpenTiming: () => {},
      }),
    );
    expect(processHtml).toContain("工位泳道");
    expect(processHtml).toContain("STD-PICK v1");
    expect(processHtml).not.toContain("undefined");

    const timingHtml = renderToStaticMarkup(
      createElement(CellTimingView, {
        project,
        frames: [],
        index: 0,
        onIndex: () => {},
        onEnterStation: () => {},
      }),
    );
    expect(timingHtml).toContain("设计态推演");
    expect(timingHtml).toContain("干涉区占用窗口");
    expect(timingHtml).not.toContain("undefined");
  });
});
