import { afterEach, describe, expect, it, vi } from "vitest";
import * as api from "./runtimeDebug";
import {
  checkLiveDrift,
  describeAlarm,
  downloadToPlc,
  filterWatchRows,
  formatRuntimeValue,
  instanceAddressed,
  providerOf,
  providersOf,
  runtimePayload,
  scanStationBlocked,
  sclExcerpt,
  stepSourceLines,
  summarizePlcSim,
  toLiveScan,
  watchRows,
  type MonitorMap,
  type PlcSimStatus,
  type RuntimeSnapshot,
} from "./runtimeDebug";
import { downloadFailureText, isDriftBlocker, nonDriftBlockers } from "./useRuntimeDebug";
import type { BlueprintProject } from "./stationWorkspace";

const project = {
  name: "",
  title: "",
  profile: {},
  signal_count: 0,
  signals: {},
  stations: [
    {
      station: "S1",
      name: "上料",
      file: "s1.yaml",
      number: 1,
      sequences: {},
      initial_step: 0,
      fault_step: 900,
      ports: {},
      guards: [],
      steps: [
        { step: 0, name: "空闲", do: [], then: [], stable_ms: 0, return: false, tool_on: false, next: 10 },
        { step: 10, name: "等待上料", do: [], then: [], wait: "Dock.Opened AND Part.AtDock", stable_ms: 200, return: false, tool_on: true, next: 20 },
        { step: 900, name: "故障", do: [], then: [], stable_ms: 0, return: false, tool_on: false },
      ],
    },
  ],
  links: { L1: { id: "L1", source: "S2.Ready", target: "S1.Ready", relation: "handshake", role: "request" } },
} as unknown as BlueprintProject;

function variable(db: string, path: string, kind: string, label = path, station = "S1") {
  return { node: `${db}.${path}`, db, path, type: "Bool", label, kind, station };
}

const PART = '"IoImage".In.Part';
const READY = '"Relations".S2_Ready';
const OPENED = '"S1_ControlNodes".Dock.status.Opened';
const START = '"DB_Host".Cmd.Start';
const DOCK2 = '"S1_ControlNodes".Dock[2].commands.Open';

const map: MonitorMap = {
  schema: "af.monitor-map/1",
  opcUa: { defaultNamespace: 3, nodeId: "ns={namespace};s={node}" },
  enums: {},
  stations: [],
  signals: {},
  host: { commands: {}, task: {}, params: {}, status: {} },
  variables: {
    [PART]: { ...variable("IoImage", "In.Part", "signal", "有料"), node: PART },
    [READY]: { ...variable("Relations", "S2_Ready", "port", "就绪"), node: READY },
    [OPENED]: { ...variable("S1_ControlNodes", "Dock.status.Opened", "status", "Dock.Opened"), node: OPENED },
    [START]: { ...variable("DB_Host", "Cmd.Start", "host", "启动", ""), node: START },
    [DOCK2]: { ...variable("S1_ControlNodes", "Dock[2].commands.Open", "command", "Dock[2].Open"), node: DOCK2 },
  },
};

function station(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: "S1",
    name: "上料",
    unit: "Unit1",
    step: { number: 10, name: "等待上料", state: 1 },
    job: 1,
    stepElapsedMs: 3000,
    waitStableMs: 0,
    mode: { code: 1, name: "Production" },
    unitState: { code: 6, name: "Execute" },
    previousState: { code: 4, name: "Idle" },
    fault: false,
    blockCode: 0,
    alarmActive: false,
    firstAlarm: {},
    blocked: true,
    blockedBy: [
      { variable: PART, label: "有料", type: "Bool", value: false, known: true },
      { variable: READY, label: "就绪", type: "Bool", value: undefined, known: false },
      { variable: OPENED, label: "Dock.Opened", type: "Bool", value: true, known: true },
      { variable: START, label: "启动", type: "Bool", value: false, known: true },
      { variable: DOCK2, label: "Dock[2].Open", type: "Bool", value: false, known: true },
    ],
    steps: [
      { number: 0, name: "空闲", current: false, waitSatisfied: false, hasNext: true, handlers: [] },
      { number: 10, name: "等待上料", current: true, waitSatisfied: false, hasNext: true, handlers: [] },
    ],
    guards: [],
    commands: {},
    ...overrides,
  };
}

function snapshot(stations: Record<string, unknown>[], values: Record<string, unknown> = {}): RuntimeSnapshot {
  return {
    ok: true,
    connected: true,
    session: { connected: true, endpoint: "opc.tcp://172.26.48.200:4840", mode: "subscription", variables: 5 },
    project: { id: "p", endpoint: "opc.tcp://172.26.48.200:4840" },
    enums: {},
    stations: stations as unknown as RuntimeSnapshot["stations"],
    values,
    at: "2026-12-05T19:30:01.123",
  };
}

describe("live snapshot → blueprint scan state", () => {
  it("resolves driver contacts and commands through the build map without inventing a missing port",()=>{
    const table:MonitorMap = {...map,stations:[{
      id:"S1",name:"上料",unit:"Line",steps:[],ports:{Ready:READY},
      devices:{Dock:{instances:[
        {index:1,status:{Opened:OPENED},commands:{}},
        {index:2,status:{},commands:{Open:DOCK2}}
      ]}}
    }],signals:{Part:{dir:"I",type:"Bool",label:"有料",tag:"P",variable:PART}}};
    const scan=toLiveScan(snapshot([station()],{[PART]:false,[OPENED]:true,[DOCK2]:false}),project,table,9)!;
    expect(scan.stations.S1.observations).toMatchObject({"IO.Part":false,"Dock[1].Opened":true,"Dock[2].commands.Open":false});
    expect(scan.stations.S1.observations["Port.Ready"]).toBeUndefined();
  });
  it("marks the running step, the gateway's blocked verdict and the false/unknown variables", () => {
    const scan = toLiveScan(snapshot([station()]), project, map, 7);
    expect(scan).not.toBeNull();
    const live = scan!.stations.S1;
    expect(live.step).toBe(10);
    expect(live.name).toBe("等待上料");
    expect(live.state).toBe("running");
    expect(live.blocked).toBe(true);
    expect(live.tool_on).toBe(true);
    expect(live.condition.observed).toBe(false);
    expect(live.condition.expected).toBe(true);
    // 步骤表达式取自蓝图本身，画布上显示的和第 ② 步看到的是同一句话。
    expect(live.condition.expression).toBe("Dock.Opened AND Part.AtDock");
    expect(live.condition.missing).toEqual([READY]);
    expect(scan!.scan).toBe(7);
  });

  it("turns blocked variables into locate-able providers (signal / port / device / host)", () => {
    const scan = toLiveScan(snapshot([station()]), project, map);
    const providers = scan!.stations.S1.condition.providers || [];
    expect(providers.map((p) => p.reference)).toEqual(["IO.Part", "Port.Ready", "Dock.Opened", "Host.Start", "Dock[2].Open"]);
    // 输入端口沿连线追到提供者工站。
    expect(providers[1]).toEqual({ reference: "Port.Ready", source: "S2", endpoint: "S2.Ready" });
    expect(providers[0]).toEqual({ reference: "IO.Part", source: "有料", endpoint: "IO.Part" });
    expect(providers[3]).toEqual({ reference: "Host.Start", source: "上位机接口", endpoint: "Host.Start" });
  });

  it("uses the gateway's blocked flag: an idle station with a false wait is not blocked", () => {
    const idle = station({
      step: { number: 0, name: "空闲", state: 0 },
      blocked: false,
      blockedBy: [],
      steps: [
        { number: 0, name: "空闲", current: true, waitSatisfied: false, hasNext: true, handlers: [] },
        { number: 10, name: "等待上料", current: false, waitSatisfied: false, hasNext: true, handlers: [] },
      ],
    });
    const live = toLiveScan(snapshot([idle]), project, map)!.stations.S1;
    expect(live.state).toBe("idle");
    expect(live.blocked).toBe(false);
    expect(live.condition.observed).toBe(false);
    expect(live.condition.providers).toEqual([]);
  });

  it("flags a fault station with its first alarm", () => {
    const fault = station({
      step: { number: 900, name: "故障", state: 2 },
      fault: true,
      alarmActive: true,
      blockCode: 258,
      firstAlarm: { active: true, station: 1, component: 3, problem: 1, extra: 0 },
      blocked: false,
      blockedBy: [],
    });
    const live = toLiveScan(snapshot([fault]), project, map)!.stations.S1;
    expect(live.state).toBe("fault");
    expect(live.step).toBe(900);
    expect(live.alarm).toBe("报警 执行元件 3 / 问题 1");
  });

  it("returns null without a connected snapshot and tolerates a missing map", () => {
    expect(toLiveScan({ ok: false, connected: false, reason: "not_connected" }, project, map)).toBeNull();
    const live = toLiveScan(snapshot([station()]), project, null)!.stations.S1;
    // 没有映射表时给不出提供者（也就没有追查按钮），但阻塞结论和未知变量仍然保留。
    expect(live.blocked).toBe(true);
    expect(live.condition.providers).toEqual([]);
    expect(live.condition.missing).toEqual([READY]);
    expect(providerOf({ variable: "x" }, undefined, project, "S1")).toBeNull();
    expect(providerOf({ variable: null }, map, project, "S1")).toBeNull();
  });

  it("falls back to a neutral expression when the blueprint no longer has the step", () => {
    const moved = station({ step: { number: 55, name: "新增步", state: 1 }, blocked: false, blockedBy: [] });
    const live = toLiveScan(snapshot([moved]), project, map)!.stations.S1;
    expect(live.step).toBe(55);
    expect(live.condition.expression).toBe("等待条件");
  });
});

describe("diagnosis: blueprint step → generated block code", () => {
  // 步序块的文件名带工站号：NN_<工站>_Sequence.scl——同一号码的步骤在别的工站里不算。
  const SEQ = "scl/10_S1_Sequence.scl";
  const withSource: MonitorMap = {
    ...map,
    stations: [{ id: "S1", name: "上料", unit: "Unit1", steps: [], alarmTable: [
      { component: "Dock", componentNo: 3, problem: "未到位", problemNo: 1, extra: 0 },
    ] }],
    sourceMap: {
      schema: "af-source-map/1",
      entries: [
        { scl_file: SEQ, scl_line: 120, native_line: 120, yaml_file: "stations/s1.yaml", yaml_line: 40, step: 10, field: "do" },
        { scl_file: SEQ, scl_line: 122, native_line: 122, yaml_file: "stations/s1.yaml", yaml_line: 41, step: 10, field: "do" },
        { scl_file: SEQ, scl_line: 130, native_line: 130, yaml_file: "stations/s1.yaml", yaml_line: 42, step: 10, field: "wait" },
        { scl_file: SEQ, scl_line: 140, native_line: 140, yaml_file: "stations/s1.yaml", yaml_line: 45, step: 10, field: "then" },
        { scl_file: "scl/10_S2_Sequence.scl", scl_line: 9, native_line: 9, yaml_file: "stations/s2.yaml", yaml_line: 9, step: 10, field: "wait" },
      ],
    },
  };

  it("lists the first generated line of each field for the station's step only", () => {
    const lines = stepSourceLines(withSource, "S1", 10);
    expect(lines.map((item) => [item.field, item.file, item.line])).toEqual([
      ["do", SEQ, 120],
      ["wait", SEQ, 130],
      ["then", SEQ, 140],
    ]);
    expect(lines[1].label).toBe("等待条件");
    expect(stepSourceLines(withSource, "S1", null)).toEqual([]);
    expect(stepSourceLines(map, "S1", 10)).toEqual([]);
  });

  it("cuts an excerpt around the target line with line numbers", () => {
    const scl = { [SEQ]: Array.from({ length: 200 }, (_, index) => `line ${index + 1}`).join("\n") };
    const excerpt = sclExcerpt(scl, SEQ, 130, 2)!;
    expect(excerpt.from).toBe(128);
    expect(excerpt.to).toBe(132);
    expect(excerpt.lines.map((line) => line.number)).toEqual([128, 129, 130, 131, 132]);
    expect(excerpt.lines.filter((line) => line.hit).map((line) => line.text)).toEqual(["line 130"]);
    // 开头与结尾不越界。
    expect(sclExcerpt(scl, SEQ, 1, 8)!.from).toBe(1);
    expect(sclExcerpt(scl, SEQ, 200, 8)!.to).toBe(200);
    expect(sclExcerpt(scl, SEQ, 201)).toBeNull();
    expect(sclExcerpt(scl, "missing.scl", 1)).toBeNull();
    expect(sclExcerpt(undefined, SEQ, 1)).toBeNull();
  });

  it("translates a first-out alarm into component / problem names", () => {
    expect(describeAlarm({ active: true, component: 3, problem: 1, extra: 0 }, withSource, "S1")).toBe("元件 Dock / 未到位 (1)");
    expect(describeAlarm({ component: 7, problem: 2, extra: 4 }, withSource, "S1")).toBe("元件 7 / 问题 2，附加码 4");
    expect(describeAlarm({}, withSource, "S1")).toBe("");
    expect(describeAlarm({ component: 3, problem: 1 }, null, "S1")).toBe("元件 3 / 问题 1");
  });
});

describe("variable watch table", () => {
  it("joins the monitor map with snapshot values and marks unread variables", () => {
    const rows = watchRows(map, snapshot([station()], { [PART]: false, [START]: true }));
    expect(rows.map((row) => row.node)).toEqual([...Object.keys(map.variables)].sort());
    expect(rows.find((row) => row.node === PART)).toMatchObject({ value: false, known: true, kind: "signal", label: "有料" });
    expect(rows.find((row) => row.node === READY)).toMatchObject({ value: undefined, known: false });
    expect(watchRows(null, snapshot([]))).toEqual([]);
    expect(watchRows(map, null).every((row) => row.known === false)).toBe(true);
  });

  it("filters by kind and by case-insensitive text", () => {
    const rows = watchRows(map, snapshot([station()]));
    expect(filterWatchRows(rows, "", "command").map((row) => row.node)).toEqual([DOCK2]);
    expect(filterWatchRows(rows, "DOCK").map((row) => row.node).sort()).toEqual([DOCK2, OPENED].sort());
    expect(filterWatchRows(rows, "不存在")).toEqual([]);
    expect(filterWatchRows(rows, "")).toHaveLength(rows.length);
  });

  it("formats PLC values for display", () => {
    expect(formatRuntimeValue(undefined)).toBe("—");
    expect(formatRuntimeValue(true)).toBe("TRUE");
    expect(formatRuntimeValue(12)).toBe("12");
    expect(formatRuntimeValue(1.23456)).toBe("1.235");
    expect(formatRuntimeValue("")).toBe("∅");
  });
});

describe("simulator and download summaries", () => {
  const status = (overrides: Partial<PlcSimStatus>): PlcSimStatus => ({ ok: true, version: "8.0.0", ...overrides });

  it("summarizes the simulator state", () => {
    expect(summarizePlcSim(null).tone).toBe("off");
    expect(summarizePlcSim(status({})).text).toContain("未启动");
    expect(summarizePlcSim(status({ ok: false, error: { message: "API 缺失" } }))).toMatchObject({ tone: "warn", text: "API 缺失" });
    const running = summarizePlcSim(
      status({ heldInstance: { name: "af_plcsim", state: "Run", ips: ["0.0.0.0", "172.26.48.200"], mappedAdapter: "vEthernet (Default Switch)" } }),
    );
    expect(running.tone).toBe("ok");
    expect(running.text).toContain("af_plcsim");
    expect(running.text).toContain("172.26.48.200");
    expect(running.text).not.toContain("0.0.0.0");
    expect(instanceAddressed({ name: "af_plcsim", state: "Run", ips: ["172.26.48.200"] })).toBe(true);
  });

  it("treats a powered-off instance as off: still registered, not addressable, restartable", () => {
    const off = summarizePlcSim(status({ heldInstance: { name: "af_plcsim", state: "Off", ips: ["0.0.0.0"] } }));
    expect(off.tone).toBe("off");
    expect(off.label).toBe("仿真实例已关机");
    expect(off.text).toContain("可重新启动");
    expect(instanceAddressed({ name: "af_plcsim", state: "Off", ips: ["172.26.48.200"] })).toBe(false);
    expect(instanceAddressed({ name: "af_plcsim", state: "Stop", ips: ["0.0.0.0"] })).toBe(false);
    expect(instanceAddressed(null)).toBe(false);
  });

  it("names the failing stage and surfaces the environment hint", () => {
    const text = downloadFailureText({
      ok: false,
      stage: "plcsim",
      plcsim: { ok: false, action: "start", code: "-50", message: "VirtualSwitchMisconfigured", environmentNotes: ["需要管理员修复绑定"] },
    });
    expect(text).toContain("启动仿真器");
    expect(text).toContain("VirtualSwitchMisconfigured");
    expect(text).toContain("需要管理员修复绑定");
    expect(downloadFailureText({ ok: false, stage: "compile", message: "SCL 有错误" })).toContain("编译）：SCL 有错误");
  });

  it("shows the bridge's connection diagnosis after TIA's Connect to module failed", () => {
    // 桥接直接连实例的结论要跟在 TIA 的笼统报错后面，面板上才分得出是地址问题还是仿真器问题。
    const diagnosed = downloadFailureText({
      ok: false,
      download: { ok: false, error: { message: "Connect to module failed" } },
      connection: { ok: false, stage: "s7_reset", message: "实例 169.254.0.200 在 S7 通信协商时复位了连接" },
    });
    expect(diagnosed).toContain("下载失败（下载）：Connect to module failed");
    expect(diagnosed).toContain("S7 通信协商时复位了连接");

    expect(downloadFailureText({ ok: false, download: { ok: false, error: { message: "Connect to module failed" } } })).not.toContain("连接诊断");
    // 下载前准备失败的几个阶段（桥接原样返回）也要说出段名和原因。
    const support = downloadFailureText({
      ok: false,
      stage: "simulationSupport",
      simulationSupport: { ok: false, enabled: false, error: "属性不可用" },
    });
    expect(support).toContain("下载失败（开启仿真支持）：属性不可用");
    expect(downloadFailureText({ ok: false, stage: "hardwareCompile", hardwareCompile: { ok: false, error: { message: "IO 地址越界" } } })).toContain(
      "编译硬件）：IO 地址越界",
    );
  });

  it("is read-only and only downloads with an explicit confirm", () => {
    // 模块对外没有任何写变量 / 强制变量的接口。
    const writers = Object.keys(api).filter((name) => /write|force|poke/i.test(name));
    expect(writers).toEqual([]);
    expect(providersOf([], map, project, "S1")).toEqual([]);
  });

  it("prefers the gateway's blocked verdict for live data and keeps the replay rule otherwise", () => {
    const base = { step: 10, name: "", state: "running", alarm: "", tool_on: false, actions: [], ports: {} };
    const condition = (observed: boolean | null) => ({ expression: "", step: 10, expected: true, observed, missing: [] });
    expect(scanStationBlocked(undefined)).toBe(false);
    expect(scanStationBlocked({ ...base, condition: condition(false) })).toBe(true);
    expect(scanStationBlocked({ ...base, condition: condition(null) })).toBe(true);
    expect(scanStationBlocked({ ...base, condition: condition(true) })).toBe(false);
    expect(scanStationBlocked({ ...base, blocked: false, condition: condition(false) })).toBe(false);
    expect(scanStationBlocked({ ...base, blocked: true, condition: condition(null) })).toBe(true);
  });

  it("handles numeric download errors and prefers resolvedAlarm & deviceId watch filtering", () => {
    expect(downloadFailureText({ ok: false, download: { ok: false, errors: 3, warnings: 1 } })).toBe("下载失败（下载）：3 个错误");

    const faultStation = station({
      step: { number: 10, name: "等待上料", state: 2 },
      fault: true,
      alarmActive: true,
      resolvedAlarm: {
        active: true,
        deviceId: "ST01-YV01",
        physicalLocation: "A区左侧气缸",
        summary: "[ST01-YV01 @ A区左侧气缸] 工具位 1 · 步 10 · 保护气缸 / 动作超时",
      },
      blocked: false,
      blockedBy: [],
    });
    const live = toLiveScan(snapshot([faultStation]), project, map)!.stations.S1;
    expect(live.alarm).toBe("[ST01-YV01 @ A区左侧气缸] 工具位 1 · 步 10 · 保护气缸 / 动作超时");

    const enrichedMap: MonitorMap = {
      ...map,
      variables: {
        ...map.variables,
        [READY]: { ...map.variables[READY], deviceId: "ST01-BG01", location: "A区入口夹具" },
      },
    };
    const rows = watchRows(enrichedMap, snapshot([station()], { [PART]: false, [READY]: true }));
    expect(filterWatchRows(rows, "st01-bg01").map((row) => row.node)).toEqual([READY]);
    expect(filterWatchRows(rows, "入口夹具").map((row) => row.node)).toEqual([READY]);
  });
});

describe("runtimePayload HTTP 200 vs non-2xx propagation & drift API (H-G7 / C-1)", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("unwraps HTTP 200 { ok: false } business failures but rethrows non-2xx GatewayErrors", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ ok: false, error: { ok: false, stage: "compile", message: "编译失败" } }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ detail: "服务不可用", error: { message: "should not unwrap" } }), {
          status: 503,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ ok: false, error: { message: "bad request payload" } }), {
          status: 422,
          headers: { "Content-Type": "application/json" },
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    const bizFail = await runtimePayload<{ ok: boolean; stage: string; message: string }>("/api/v1/plc/af-runtime/test");
    expect(bizFail).toEqual({ ok: false, stage: "compile", message: "编译失败" });

    await expect(runtimePayload("/api/v1/plc/af-runtime/test")).rejects.toMatchObject({
      name: "GatewayError",
      status: 503,
    });
    await expect(runtimePayload("/api/v1/plc/af-runtime/test")).rejects.toMatchObject({
      name: "GatewayError",
      status: 422,
    });
  });

  it("calls drift-check and sends acknowledge_drift & drift_endpoint on downloadToPlc", async () => {
    const driftResp = {
      status: "drifted",
      reachable: true,
      drifted: true,
      requires_force_confirm: true,
      identity_match: false,
      expected_identity: "exp-1",
      live_identity: "live-2",
      changed_blocks: ["FB_ST01.scl"],
      extra_live_blocks: [],
      missing_live_blocks: [],
      summary: "检测到漂移",
    };
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ ok: true, data: driftResp }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ ok: true, data: { ok: true } }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    const drift = await checkLiveDrift("prj/1", { job_id: "j1", endpoint: "opc.tcp://10.0.0.5:4840" });
    expect(drift.status).toBe("drifted");
    expect(String(fetchMock.mock.calls[0][0])).toContain("/projects/prj%2F1/drift-check");

    await downloadToPlc("prj/1", {
      job_id: "j1",
      confirm: true,
      target: "device",
      target_address: "10.0.0.5",
      acknowledge_drift: true,
      drift_endpoint: "opc.tcp://10.0.0.5:4840",
    });
    const sentBody = JSON.parse(String(fetchMock.mock.calls[1][1].body));
    expect(sentBody).toMatchObject({
      confirm: true,
      target: "device",
      acknowledge_drift: true,
      drift_endpoint: "opc.tcp://10.0.0.5:4840",
    });
    expect(downloadFailureText({ ok: false, stage: "drift_check", message: "检测到漂移" })).toContain("现场程序漂移核对");
    expect(isDriftBlocker("真机程序存在现场漂移（DIAG_DB.sBuildIdentity 或块哈希与基线不一致），请确认覆盖（acknowledge_drift=true）")).toBe(true);
    expect(isDriftBlocker("无法连接真机核对程序漂移，请确认强行覆盖（acknowledge_drift=true）或恢复 OPC UA 连通后重试")).toBe(true);
    expect(
      nonDriftBlockers({
        project_id: "p",
        job_id: "j",
        spec_hash: "h",
        source: "s",
        archive: "a",
        digest: "d",
        unbound: [],
        blockers: [
          "真机程序存在现场漂移（acknowledge_drift=true）",
          "现场信号未绑定",
        ],
        notices: [],
      }),
    ).toEqual(["现场信号未绑定"]);
  });
});
