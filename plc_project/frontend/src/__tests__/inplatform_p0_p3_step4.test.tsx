import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { BlueprintProject, BlueprintRecord, BlueprintStation } from "../state/stationWorkspace";
import {
  BlueprintReplayPanel,
  buildReplayPresets,
  collectProjectSignalKeys,
  type ReplayComparePayload,
} from "../shell/BlueprintReplayPanel";
import { BlueprintStepDelivery } from "../shell/BlueprintStepDelivery";
import { DeviceAnalysis } from "../shell/DeviceAnalysis";
import { causeChain, wiring, type Frame } from "../shell/deviceModel";
import { collectAnalogThresholdChecks } from "../shell/DeviceCapabilities";
import { CapacityReview } from "../shell/BlueprintAssistant";
import { CoordinationIntake } from "../shell/Coordination";
import { collectProjectManagedMethods, ProjectMethodsManager, type MethodReview } from "../shell/BlueprintMethods";
import { BlueprintTargetProbe, computeFallbackProbeTargets, formatProbeTargetLabel, TargetProbeView } from "../shell/BlueprintTargetProbe";
import { EvidenceVerdict } from "../shell/BlueprintEvidence";
import { BlueprintTrial } from "../shell/BlueprintTrial";
import { CaptureQuality } from "../shell/CaptureQuality";
import { ResourceDirectCoordination, ResourceMemberEditor, ResourceReview } from "../shell/ResourceReview";

function makeNonKukaProject(): BlueprintRecord {
  const st00: BlueprintStation = {
    station: "ST00",
    name: "调度主站",
    file: "stations/ST00.yaml",
    number: 0,
    role: "process",
    initial_step: 0,
    fault_step: 999,
    sequences: {},
    ports: {
      ReqWork: { direction: "out", type: "Bool", label: "请求加工" },
      AckWork: { direction: "in", type: "Bool", label: "加工完成回执" },
    },
    steps: [
      {
        step: 0,
        name: "待命",
        do: [],
        then: [],
        wait: "Host.Start",
        stable_ms: 0,
        next: 10,
        return: false,
        tool_on: false,
        when: [],
      },
      {
        step: 10,
        name: "触发加工",
        do: [{ set: "Port.ReqWork", value: true }],
        then: [],
        wait: "Port.AckWork",
        stable_ms: 0,
        timeout_ms: 3000,
        next: 0,
        return: false,
        tool_on: false,
        when: [],
      },
    ],
  };

  const st01: BlueprintStation = {
    station: "ST01",
    name: "压装工站",
    file: "stations/ST01.yaml",
    number: 1,
    role: "station",
    initial_step: 0,
    fault_step: 999,
    sequences: {},
    ports: {
      InReq: { direction: "in", type: "Bool", label: "外部请求" },
      OutDone: { direction: "out", type: "Bool", label: "压装完成" },
    },
    devices: {
      PartSen: {
        driver: "digital_sensor",
        label: "工件到位传感器",
        device_id: "ST01-BG01",
        location: "夹具位",
        io: { i_bRaw: "ST01_PartIn" },
      },
      PressCyl: {
        driver: "actuator_2pos",
        label: "压装气缸",
        device_id: "ST01-YV01",
        location: "压头",
        io: { i_bAtA: "ST01_CylHome", i_bAtB: "ST01_CylWork", q_bA: "Q_Home", q_bB: "Q_Work" },
      },
      EStop: {
        driver: "digital_sensor",
        label: "急停信号",
        device_id: "ES01",
        location: "控制柜",
        io: { i_bRaw: "Safety_EStop" },
      },
      Batt: {
        driver: "analog_in",
        label: "压力传感",
        device_id: "AI01",
        location: "压头",
        io: { i_rValue: "AI_Force" },
      },
    },
    guards: [{ if: "NOT EStop.Active", goto: 999 }],
    condition_trees: {
      "NOT EStop.Active": ["un", "NOT", ["ref", "EStop", null, "Active"]],
      "Port.InReq AND PartSen.Active": [
        "bin",
        "AND",
        ["ref", "Port", null, "InReq"],
        ["ref", "PartSen", null, "Active"],
      ],
      "PressCyl.AtB AND NOT PressCyl.AtA": [
        "bin",
        "AND",
        ["ref", "PressCyl", null, "AtB"],
        ["un", "NOT", ["ref", "PressCyl", null, "AtA"]],
      ],
    },
    steps: [
      {
        step: 0,
        name: "等待请求与工件到位",
        do: [],
        then: [],
        wait: "Port.InReq AND PartSen.Active",
        stable_ms: 0,
        timeout_ms: 2400,
        next: 10,
        return: false,
        tool_on: false,
        when: [],
      },
      {
        step: 10,
        name: "压装到位",
        do: [{ call: "PressCyl.ToB", args: [] }],
        then: [{ set: "Port.OutDone", value: true }],
        wait: "PressCyl.AtB AND NOT PressCyl.AtA",
        stable_ms: 100,
        timeout_ms: 1500,
        next: 0,
        return: false,
        tool_on: false,
        when: [{ if: "Batt.Value > 500", goto: 999 }],
      },
    ],
  };

  const projectData: BlueprintProject = {
    name: "press_cell",
    title: "压装单元",
    profile: {},
    signal_count: 4,
    signals: {
      ST01_PartIn: { dir: "I", type: "Bool", label: "工件到位", address: "%I0.0", tag_name: "I_PartIn" },
      ST01_CylHome: { dir: "I", type: "Bool", label: "原位", address: "%I0.1", tag_name: "I_Home" },
      ST01_CylWork: { dir: "I", type: "Bool", label: "到位", address: "%I0.2", tag_name: "I_Work" },
      AI_Force: { dir: "I", type: "Real", label: "压装力", address: "", tag_name: "" },
    },
    stations: [st00, st01],
    links: {
      L_req: { source: "ST00.ReqWork", target: "ST01.InReq", relation: "请求压装", role: "request" },
      L_ack: { source: "ST01.OutDone", target: "ST00.AckWork", relation: "压装回执", role: "ack" },
    },
    handshakes: {
      HS1: {
        relation: "压装交接",
        request: "L_req",
        ack: "L_ack",
        request_hold: "keep",
        request_reset: "after_ack",
        ack_reset: "after_req_low",
        next_accept: "after_idle",
      },
    },
    host: {
      cmds: { RecipeId: { type: "Int", comment: "配方号" } } as unknown as Record<string, never>,
      status: { Ready: { type: "Bool", value: "true", label: "就绪" } },
    } as BlueprintProject["host"],
  };

  return {
    project_id: "proj-press-1",
    name: "压装单元",
    source: "nl",
    imported_objects: [],
    pending_relations: [],
    files: { "cell.yaml": "name: press_cell" },
    spec_hash: "a".repeat(64),
    source_sha256: "b".repeat(64),
    project: projectData,
    view: { level: "project" },
    llm_status: { configured: false, model: "", base_url: "", reason: "未配置模型" },
  };
}

describe("inplatform_p0_p3_step4", () => {
  it("generates dynamic non-KUKA replay presets without KUKA presets and shows KUKA presets only for source=kuka", () => {
    const nonKuka = makeNonKukaProject();
    const presets = buildReplayPresets(nonKuka);
    expect(presets.some((p) => p.id.startsWith("kuka-"))).toBe(false);
    expect(presets.map((p) => p.id)).toContain("project-full-cycle");
    expect(presets.map((p) => p.id)).toContain("project-timeout-fault");

    const fullScans = presets.find((p) => p.id === "project-full-cycle")!.scans();
    expect(fullScans.length).toBeGreaterThanOrEqual(18);
    expect((fullScans[0].host as Record<string, unknown>).Start).toBe(true);
    expect((fullScans[0].status as Record<string, unknown>)["PartSen.Active"]).toBe(true);
    // Guard NOT EStop.Active must remain false during normal cycle => EStop.Active=true
    expect((fullScans[0].status as Record<string, unknown>)["EStop.Active"]).toBe(true);

    const faultScans = presets.find((p) => p.id === "project-timeout-fault")!.scans();
    expect((faultScans[0].status as Record<string, unknown>)["PartSen.Active"]).toBe(false);

    const kukaRecord = { ...nonKuka, source: "kuka" };
    const kukaPresets = buildReplayPresets(kukaRecord);
    expect(kukaPresets.some((p) => p.id === "kuka-normal")).toBe(true);
    expect(kukaPresets.some((p) => p.id === "kuka-swap-jitter")).toBe(true);

    const keys = collectProjectSignalKeys(nonKuka.project);
    expect(keys.hostKeys).toContain("Start");
    expect(keys.hostKeys).toContain("RecipeId");
    expect(keys.statusKeys).toContain("PartSen.Active");
  });

  it("renders handshake_violations, PackML units, host.status, signal builder, and optional onOpenWaveform in BlueprintReplayPanel", () => {
    const record = makeNonKukaProject();
    const replays: ReplayComparePayload = {
      scenario_name: "压装周期回放",
      first_diff_scan: -1,
      before: {
        project_id: record.project_id,
        spec_hash: record.spec_hash,
        final: {},
        handshake_violations: [
          { scan: 2, handshake: "HS1", station: "ST00", code: "ack_without_request", message: "第 2 扫描 ST00 无请求回执" },
        ],
        units: { U1: { mode: 1, state: 6 } },
        trace: [
          {
            scan: 1,
            dt_ms: 100,
            units: { U1: { mode: 1, state: 6 } },
            host: { cmd: { Start: true }, status: { Ready: true } },
            stations: {
              ST01: { step: 0, name: "等待请求与工件到位", state: "running", alarm: "", tool_on: false, actions: [], ports: { OutDone: false } },
            },
            links: { L_req: true },
          },
        ],
      },
      after: {
        project_id: record.project_id,
        spec_hash: record.spec_hash,
        final: {},
        handshake_violations: [
          { scan: 2, handshake: "HS1", station: "ST00", code: "ack_without_request", message: "第 2 扫描 ST00 无请求回执" },
        ],
        units: { U1: { mode: 1, state: 6 } },
        trace: [
          {
            scan: 1,
            dt_ms: 100,
            units: { U1: { mode: 1, state: 6 } },
            host: { cmd: { Start: true }, status: { Ready: true } },
            stations: {
              ST01: { step: 0, name: "等待请求与工件到位", state: "running", alarm: "", tool_on: false, actions: [], ports: { OutDone: false } },
            },
            links: { L_req: true },
          },
        ],
      },
    };

    const html = renderToStaticMarkup(
      <BlueprintReplayPanel
        project={record}
        conversation={null}
        proposal={null}
        busy={false}
        replays={replays}
        scanIndex={0}
        canReturnOrigin={false}
        onScanIndexChange={() => {}}
        onReplaysChange={() => {}}
        onLocateStep={() => {}}
        onLocateProvider={() => {}}
        onReturnOrigin={() => {}}
        onError={() => {}}
        onOpenWaveform={() => {}}
      />,
    );
    expect(html).toContain("打开单站波形与对比 ↗");
    expect(html).toContain("交互式扫描信号构造器");
    expect(html).toContain("第 2 扫描 ST00 无请求回执");
    expect(html).toContain("Production / Execute");
    expect(html).toContain("Ready=true");
  });

  it("resolves compound Port.* ConditionTree in causeChain and labels @DB_* pins as 报文块契约", () => {
    const record = makeNonKukaProject();
    // Add @DB_Robot telegram pin to ST01
    record.project.stations[1].devices!.Robot = {
      driver: "robot_job",
      label: "搬运机器人",
      device_id: "R01",
      location: "工位1",
      io: { q_stTele: "@DB_Robot_Cmd", i_stTele: "@DB_Robot_Sts" },
    };
    const st01 = record.project.stations[1];
    const frame: Frame = {
      scan: 5,
      dt_ms: 100,
      links: {},
      stations: {
        ST00: {
          step: 10,
          name: "触发加工",
          state: "running",
          tool_on: false,
          alarm: "",
          actions: [],
          ports: { ReqWork: false },
          observations: {},
          condition: {
            expression: "Port.AckWork",
            step: 10,
            expected: true,
            observed: false,
            missing: [],
          },
        },
        ST01: {
          step: 0,
          name: "等待请求与工件到位",
          state: "running",
          tool_on: false,
          alarm: "",
          actions: [],
          ports: { OutDone: false },
          observations: { "Port.InReq": false, "PartSen.Active": true },
          condition: {
            expression: "Port.InReq AND PartSen.Active",
            step: 0,
            expected: true,
            observed: false,
            missing: [],
          },
        },
      },
    };

    const chain = causeChain(record.project, "ST01", frame);
    expect(chain.map((n) => n.station)).toEqual(["ST01", "ST00"]);

    const robotPins = wiring(record.project, st01, "Robot.Done");
    expect(robotPins.some((p) => p.contract === "报文块契约" && p.key === "@DB_Robot_Cmd")).toBe(true);

    const daHtml = renderToStaticMarkup(
      <DeviceAnalysis
        project={record.project}
        pid={record.project_id}
        hash={record.spec_hash}
        station={st01}
        view={{ analysisMode: "logic", selected_step: 10 }}
        candidate={false}
        replay={null}
        index={0}
        liveFrames={[]}
        live={false}
        selectReplay={() => {}}
        onIndex={() => {}}
        onView={() => {}}
        onJump={() => {}}
      />,
    );
    expect(daHtml).toBeTruthy();
    // Verify DeviceAnalysis renders 报文块契约 when a step references Robot.Done
    const stWithRobotWait: BlueprintStation = {
      ...st01,
      condition_trees: {
        ...st01.condition_trees,
        "Robot.Done": ["ref", "Robot", null, "Done"],
      },
      steps: [
        ...st01.steps,
        {
          step: 20,
          name: "等待机器人",
          do: [],
          then: [],
          wait: "Robot.Done",
          stable_ms: 0,
          next: 0,
          return: false,
          tool_on: false,
          when: [],
        },
      ],
    };
    const daRobotHtml = renderToStaticMarkup(
      <DeviceAnalysis
        project={{ ...record.project, stations: [record.project.stations[0], stWithRobotWait] }}
        pid={record.project_id}
        hash={record.spec_hash}
        station={stWithRobotWait}
        view={{ analysisMode: "logic", selected_step: 20 }}
        candidate={false}
        replay={null}
        index={0}
        liveFrames={[]}
        live={false}
        selectReplay={() => {}}
        onIndex={() => {}}
        onView={() => {}}
        onJump={() => {}}
      />,
    );
    expect(daRobotHtml).toContain("报文块契约");
    expect(daRobotHtml).not.toContain("<b>待绑</b>");
  });

  it("renders ResourceReview coordination form before replay, CoordinationIntake offline mode, CapacityReview action, and analog threshold checks", () => {
    const record = makeNonKukaProject();
    record.project.coordination = {
      source: "压装区防干涉",
      timeout_ms: 5000,
      controls: [
        {
          index: 1,
          name: "压装区",
          members: [
            {
              station: "ST01",
              number: 1,
              name: "压装工站",
              request: 0,
              hold: 10,
              contacts: [{ key: "PressCyl.AtA", expected: true, label: "气缸原位", location: "压头", inputs: [] }],
            },
            {
              station: "ST02",
              number: 2,
              name: "上料工站",
              request: 0,
              hold: 10,
              contacts: [{ key: "FeedCyl.AtA", expected: true, label: "上料原位", location: "上料", inputs: [] }],
            },
          ],
        },
      ],
    };

    const rrHtml = renderToStaticMarkup(
      <ResourceReview
        project={record}
        locate={() => {}}
        setReplay={() => {}}
        setIndex={() => {}}
        onCoordinate={() => {}}
      />,
    );
    expect(rrHtml).toContain("载入本版工程规则");

    const coordHtml = renderToStaticMarkup(
      <CoordinationIntake project={record} submit={() => {}} />,
    );
    expect(coordHtml).toContain("离线规则模式");
    expect(coordHtml).toContain("离线解析互锁规则");

    const assistHtml = renderToStaticMarkup(
      <CapacityReview
        data={{
          kind: "clarify",
          message: "核对",
          understood_summary: "增加第4个工具位",
          questions: ["是否同时增加工具？"],
          review: {
            rule: "tool-capacity/1",
            base_hash: record.spec_hash,
            station: "ST60",
            step: 30,
            findings: [{ title: "任务选位", detail: "第 30 步拒绝 ToolNo > 3" }],
            scope: "",
          },
        }}
        busy={false}
        onScope={() => {}}
        onLocate={() => {}}
        onClose={() => {}}
        onSubmitProposal={() => {}}
      />,
    );
    expect(assistHtml).toContain("提交扩容建议到对话");
    expect(assistHtml).toContain("定位第 30 步");

    const analogChecks = collectAnalogThresholdChecks(record.project, []);
    expect(analogChecks.length).toBe(1);
    expect(analogChecks[0].rules[0]).toContain("Batt.Value > 500");
  });

  it("extracts unlocked_new/project methods for pin/archive, computes fallback probe targets, and renders BlueprintTargetProbe & Trial/CaptureQuality", () => {
    const record = makeNonKukaProject();
    const review: MethodReview = {
      locked: true,
      available: [
        { id: "dual_feedback", version: 1, scope: "shared", sha256: "111122223333" },
        { id: "custom_case_1", version: 1, scope: "project", sha256: "aaaabbbbcccc" },
      ],
      unlocked_new: [
        {
          ref: { id: "custom_case_1", version: 1, scope: "project", sha256: "aaaabbbbcccc" },
          definition: { title: "压装双反馈反例" },
        },
      ],
      methods: [
        {
          ref: { id: "dual_feedback", version: 1, scope: "shared", sha256: "111122223333" },
          definition: { title: "双路反馈", diagnosis: "", question: "", scope: "shared", check: "dual_feedback/1" },
        },
      ],
    };

    const managed = collectProjectManagedMethods(review);
    expect(managed.unlocked).toHaveLength(1);
    expect(managed.unlocked[0].id).toBe("custom_case_1");
    expect(managed.expectedPins.map((p) => p.id)).toContain("custom_case_1");

    const fallbackTargets = computeFallbackProbeTargets(record);
    // ST01 step 10 has PressCyl.AtB AND NOT PressCyl.AtA (non-Port), plus HS1 handshake
    expect(fallbackTargets.some((t) => t.kind === "predicate" && t.station === "ST01" && t.step === 10)).toBe(true);
    expect(fallbackTargets.some((t) => t.kind === "handshake")).toBe(true);
    expect(
      formatProbeTargetLabel({ kind: "predicate", station: "ST01", station_name: "压装工站", step: 10, step_name: "压装到位" }),
    ).toBe("压装工站 · 压装到位 · 第 10 步");
    expect(
      formatProbeTargetLabel({ kind: "handshake", handshake: "HS1", station_pair: ["ST00", "ST01"] }),
    ).toBe("HS1 · ST00 ↔ ST01");

    const probeHtml = renderToStaticMarkup(<BlueprintTargetProbe project={record} />);
    expect(probeHtml).toContain("检测 IronPLC 工具链");

    const trialHtml = renderToStaticMarkup(
      <BlueprintTrial
        project={record}
        items={[
          {
            id: "t1",
            observer: "张工",
            exercise: "断电恢复核查",
            status: "需重测",
            finding: "漏检复位条件",
            duration_seconds: 120,
            help_count: 0,
            clarification_count: 1,
            critical_omission: true,
          },
        ]}
        reload={() => {}}
      />,
    );
    expect(trialHtml).toContain("critical_omission");
    expect(trialHtml).toContain("关键遗漏 · 需重测");

    const capHtml = renderToStaticMarkup(
      <CaptureQuality
        summary={[
          {
            station: "ST01",
            name: "压装工站",
            step: 10,
            driver: "analog_in",
            channels: ["AI_Force"],
            unbound: ["AI_Force"],
            faults: ["Batt.Error"],
            thresholds: { max: 500 },
          },
        ]}
      />,
    );
    expect(capHtml).toContain("采集与模拟量采样核对");
    expect(capHtml).toContain("AI_Force");
    expect(capHtml).toContain("max=500");

    const deliveryHtml = renderToStaticMarkup(
      <BlueprintStepDelivery
        project={record}
        proposal={null}
        conversation={null}
        versions={[]}
        jobs={[]}
        bindingView={null}
        replays={null}
        scanIndex={0}
        busy={false}
        activeSubTab="replay"
        onScanIndexChange={() => {}}
        onReplaysChange={() => {}}
        onBuild={vi.fn(async () => {})}
        onDownload={vi.fn(async () => {})}
        onLocateStep={() => {}}
        onLocateProvider={() => {}}
        onGoStep={() => {}}
        onError={() => {}}
      />,
    );
    expect(deliveryHtml).toContain("打开单站波形与对比 ↗");

    const directCoordHtml = renderToStaticMarkup(
      <ResourceDirectCoordination
        scenario={{
          resources: [
            {
              name: "压装区",
              members: [
                { station: "ST01", request: [0], hold: [10], release: { "PressCyl.AtA": true } },
                { station: "ST02", request: [0], hold: [10], release: { "FeedCyl.AtA": true } },
              ],
            },
          ],
          delay_resource: "",
          delay_station: "",
          delay_until: 0,
        }}
        coordinationReady={true}
        hasRecord={false}
        scan={1}
        onCoordinate={() => {}}
      />,
    );
    expect(directCoordHtml).toContain("可直接编排并送审，无需先跑回放");
    expect(directCoordHtml).toContain("送审资源互锁草案");

    const memberHtml = renderToStaticMarkup(
      <ResourceMemberEditor
        catalog={{
          ST01: {
            label: "压装工站",
            steps: [
              { number: 0, label: "申请" },
              { number: 10, label: "压装" },
            ],
            contacts: {
              "PressCyl.AtA": { label: "气缸原位", driver: "actuator_2pos", device: "YV01", location: "压头", inputs: [] },
            },
            clients: ["ST00"],
          },
        }}
        item={{ station: "ST01", request: [0], hold: [10], release: {} }}
        index={0}
        update={() => {}}
      />,
    );
    expect(memberHtml).toContain("申请步骤（单步）");
    expect(memberHtml).toContain("调用方 / 分配关系 (clients)：ST00");

    const methodsMgrHtml = renderToStaticMarkup(
      <ProjectMethodsManager
        report={review}
        archivingId=""
        onPin={() => {}}
        onArchive={() => {}}
      />,
    );
    expect(methodsMgrHtml).toContain("锁定到当前工程版本");
    expect(methodsMgrHtml).toContain("归档移除");
    expect(methodsMgrHtml).toContain("压装双反馈反例");

    const probeBlockedHtml = renderToStaticMarkup(
      <TargetProbeView
        project={record}
        statusLoading={false}
        ironAvailable={false}
        ironVersion=""
        ironReason="未找到 ironplcc.exe"
        usingFallback={false}
        probes={[{ label: "ST01 · 第 10 步", wait: "PressCyl.AtB AND NOT PressCyl.AtA", station: "ST01", step: 10, kind: "predicate" }]}
        index={0}
        pending={false}
        input=""
        capture=""
        error=""
        onSelectIndex={() => {}}
        onInputChange={() => {}}
        onCaptureChange={() => {}}
        onRun={() => {}}
      />,
    );
    expect(probeBlockedHtml).toContain("ironplcc.exe 不可用");
    expect(probeBlockedHtml).toContain("未找到 ironplcc.exe");
    expect(probeBlockedHtml).toContain("disabled");

    const verdictHtml = renderToStaticMarkup(
      <EvidenceVerdict
        result={{
          owner: "host",
          reason: "核对续作",
          accepted: [1],
          blocked: [],
          pending: false,
          events: [],
          station_capability_warning: "ST01 缺少暂停/恢复步序支持",
        }}
      />,
    );
    expect(verdictHtml).toContain("工站能力提醒：ST01 缺少暂停/恢复步序支持");
  });
});
