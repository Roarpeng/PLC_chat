import { describe, it, expect } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { createElement } from "react";
import { DeviceAnalysis } from "./DeviceAnalysis";
import type { BlueprintProject, BlueprintStation, ConditionTree } from "../state/stationWorkspace";
import {
  groups,
  read,
  references,
  wiring,
  connections,
  causeChain,
  firstDivergence,
  changes,
  blockedContact,
  type Frame,
} from "./deviceModel";

const ref = (name: string, member: string): ConditionTree => ["ref", name, null, member];
const and: ConditionTree = [
  "bin",
  "AND",
  ["un", "NOT", ref("Left", "Active")],
  ["un", "NOT", ref("Right", "Active")],
];
const bay = {
  station: "Rack",
  name: "夹具",
  initial_step: 7,
  stop_step: 99,
  ports: { Ask: { direction: "in", label: "放行请求" }, Respond: { direction: "out", label: "放行回执" } },
  condition_trees: {
    "Port.Ask": ref("Port", "Ask"),
    "NOT Left.Active AND NOT Right.Active": and,
    "NOT Port.Ask": ["un", "NOT", ref("Port", "Ask")],
  },
  steps: [
    {
      step: 7,
      name: "待命",
      when: [
        { if: "Port.Ask", goto: 33 },
        { if: "Host.Start", goto: 6 },
      ],
    },
    { step: 6, name: "旁路", next: 7 },
    { step: 50, name: "复位", do: [{ set: "Port.Respond", value: true }], wait: "NOT Port.Ask", next: 7 },
    { step: 33, name: "核对", wait: "NOT Left.Active AND NOT Right.Active", next: 50 },
    { step: 99, name: "故障", next: 7 },
  ],
  devices: {
    Right: { driver: "sensor", label: "右路", device_id: "R-2", location: "上方", io: { input: "RawR" } },
  },
} as unknown as BlueprintStation;
const ctrl = {
  station: "Line",
  role: "process",
  name: "控制",
  initial_step: 0,
  ports: { Cmd: { direction: "out" }, Reply: { direction: "in" } },
  condition_trees: { "Port.Reply": ref("Port", "Reply") },
  steps: [
    { step: 0, name: "待命", when: [{ if: "Host.Start", goto: 4 }] },
    { step: 4, name: "发出请求", do: [{ set: "Port.Cmd", value: true }], wait: "Port.Reply", next: 8 },
    { step: 8, name: "其他动作", next: 0 },
  ],
} as unknown as BlueprintStation;
const project = {
  stations: [ctrl, bay],
  signals: { RawR: { address: "%I8.7", source_row: 21 } },
  links: {
    StartLink: { source: "Line.Cmd", target: "Rack.Ask", role: "request" },
    AckLink: { source: "Rack.Respond", target: "Line.Reply", role: "ack" },
  },
  handshakes: { job: { request: "StartLink", ack: "AckLink" } },
  references: {
    "Line.Port.Cmd": { uses: [{ station: "Line", step: 4 }] },
    "Line.Port.Reply": { uses: [{ station: "Line", step: 4 }] },
    "Rack.Port.Ask": {
      uses: [
        { station: "Rack", step: 7 },
        { station: "Rack", step: 50 },
      ],
    },
    "Rack.Port.Respond": { uses: [{ station: "Rack", step: 50 }] },
  },
} as unknown as BlueprintProject;
function frame(scan = 1, right = true): Frame {
  return {
    scan,
    dt_ms: 50,
    links: {},
    stations: {
      Line: {
        step: 4,
        ports: { Cmd: true },
        condition: { expression: "Port.Reply", observed: false, step: 4 },
        observations: { "Port.Reply": false },
      },
      Rack: {
        step: 33,
        ports: { Respond: false },
        observations: { "Left.Active": false, "Right.Active": right, "Port.Ask": true },
        condition: { expression: bay.steps[3].wait, observed: false, step: 33 },
      },
    },
  } as unknown as Frame;
}
describe("device analysis", () => {
  it("walks non-consecutive steps and stops at the dispatcher and cycles", () => {
    const model = groups(bay);
    expect(model.find((g) => g.title === "放行")?.steps.map((s) => s.step)).toEqual([33, 50]);
    expect(model.at(-1)?.special).toBe(true);
    expect(model.flatMap((g) => g.steps).length).toBe(5);
    const loop = {
      ...bay,
      steps: [
        { ...bay.steps[1], next: 33 },
        { ...bay.steps[3], next: 6 },
      ],
    };
    expect(groups(loop).flatMap((g) => g.steps)).toHaveLength(2);
  });
  it("requires evidence for negated contacts and resolves actual physical pins", () => {
    expect(read(and, { "Left.Active": false })).toBeNull();
    expect(read(and, { "Left.Active": false, "Right.Active": false })).toBe(true);
    expect(blockedContact(and, frame().stations.Rack.observations!)).toBe("Right.Active");
    expect(wiring(project, bay, "Right.Active")[0]).toMatchObject({
      id: "R-2",
      location: "上方",
      signal: { address: "%I8.7", source_row: 21 },
    });
  });
  it("evaluates nested gates, dynamic indices and missing selectors conservatively", () => {
    const index: ConditionTree = ["ref", "Meter", ref("Host", "Choice"), "Value"];
    const tree: ConditionTree = ["bin", "OR", ["bin", ">=", index, ["lit", "13"]], ref("Host", "Override")];
    expect(references(index, { "Host.Choice": 2 })).toEqual(["Meter[2].Value", "Host.Choice"]);
    expect(read(tree, { "Host.Choice": 2, "Meter[2].Value": 13, "Host.Override": false })).toBe(true);
    expect(read(tree, { "Host.Override": false })).toBeNull();
  });
  it("follows the exact request and reply pair without mistaking a sibling for an active provider", () => {
    const f = frame();
    expect(connections(project, ctrl, ctrl.steps[1], f).map((x) => x.step)).toEqual([33, 33]);
    expect(causeChain(project, "Line", f).map((x) => x.station)).toEqual(["Line", "Rack"]);
    f.stations.Line.step = 8;
    expect(connections(project, bay, bay.steps[3], f).every((x) => !x.active && x.step === 4)).toBe(true);
  });
  it("separates late writes within a scan from a circular wait", () => {
    const f = frame();
    f.stations.Rack.step = 50;
    f.stations.Rack.condition = {
      expression: "NOT Port.Ask",
      step: 50,
      expected: true,
      observed: false,
      missing: [],
    };
    expect(causeChain(project, "Line", f).at(-1)?.cycle).toBe(true);
    f.stations.Rack.ports.Respond = true;
    expect(causeChain(project, "Line", f)).toMatchObject([{ changed: true, cycle: false }]);
    expect(connections(project, ctrl, ctrl.steps[1], f)[0].reason).toContain("扫描结束 1");
  });
  it("compares aligned samples and exposes missing and non-aligned evidence", () => {
    const a = [frame(), frame(2)],
      b = [frame(), frame(2, false)];
    expect(firstDivergence(a, b, "Rack")).toMatchObject({
      index: 1,
      name: "Right.Active",
      left: true,
      right: false,
    });
    delete b[1].stations.Rack.observations;
    expect(firstDivergence(a, b, "Rack")).toMatchObject({ incomplete: true });
    b[0].dt_ms = 20;
    expect(firstDivergence(a, b, "Rack").unaligned).toBe(true);
    expect(changes([0, 0, 1, 1, 2], (n) => n)).toEqual([0, 2, 4]);
  });
  it.each(["process", "logic", "timing"] as const)(
    "renders %s with matching and mismatched evidence",
    (analysisMode) => {
      const snapshot = { project_id: "p", spec_hash: "rev", trace: [frame()], final: {} };
      const props = {
        pid: "p",
        hash: "rev",
        project,
        station: bay,
        view: { analysisMode, selected_step: 33 },
        index: 0,
        candidate: false,
        live: false,
        liveFrames: [],
        replay: { before: snapshot, after: snapshot },
        onView: () => {},
        onIndex: () => {},
        selectReplay: () => {},
        onJump: () => {},
      };
      const html = renderToStaticMarkup(createElement(DeviceAnalysis, props));
      expect(html).toContain("等待链");
      expect(html).toContain("未满足");
      expect(html).not.toContain("undefined");
      const clean = renderToStaticMarkup(createElement(DeviceAnalysis, { ...props, hash: "changed" }));
      expect(clean).not.toContain("等待链");
    },
  );
  it("converges station views to Logic and Timing and renders design timing without replay", () => {
    const html = renderToStaticMarkup(
      createElement(DeviceAnalysis, {
        pid: "p",
        hash: "rev",
        project,
        station: bay,
        view: { analysisMode: "timing", selected_step: 33 },
        index: 0,
        candidate: false,
        live: false,
        liveFrames: [],
        replay: null,
        onView: () => {},
        onIndex: () => {},
        selectReplay: () => {},
        onJump: () => {},
      }),
    );
    expect(html).toContain("设计态预期时序");
    expect(html).toContain("步序进度");
    expect(html).not.toContain(">工艺<");
    expect(html).toContain(">逻辑<");
    expect(html).toContain(">时序<");
    expect(html).not.toContain("undefined");
  });
});
