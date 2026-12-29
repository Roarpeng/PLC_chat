import type { ReactElement } from "react";
import type { NodeProps } from "@xyflow/react";
import { ReactFlowProvider } from "@xyflow/react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import {
  BlueprintDeliveryPanel,
  resolveJobHistoryStatus,
  summarizeIoBinding,
  type ExtendedNativeJob,
} from "./BlueprintDeliveryPanel";
import {
  BlueprintImportModal,
  mapYamlFileEntries,
  validateYamlBundle,
} from "./BlueprintImportModal";
import {
  BlueprintReplayPanel,
  REPLAY_PRESETS,
  findFirstReplayDivergence,
  formatObservedValue,
  type ReplayComparePayload,
} from "./BlueprintReplayPanel";
import {
  BlueprintWorkspace,
  CollapsedDraftBanner,
  deleteClick,
  deriveObjectStates,
  detectConflictCollisions,
  enterableStation,
  expandCollapsedForProposal,
  expandCollapsedForStations,
  focusDiagnosticView,
  generationBindingSummary,
  isSafetyCriticalProposal,
  localParseGatewayDetail,
  resolveQuickAddState,
  type ExtendedBlueprintProposal,
  type ExtendedBlueprintRecord,
  type ExtendedBlueprintView,
} from "./BlueprintWorkspace";
import { GatewayError } from "../lib/plcGateway";
import {
  InterfaceNode,
  StationNode,
  compactStepNumbers,
  interfaceLogicSteps,
  interfaceLogicSummary,
  readableViewport,
  stationBoxesInside,
  stationEnterHint,
  stationRoleLabel,
} from "./BlueprintCanvas";
import { CRAFT_PRESETS, structureSummary } from "./BlueprintStepIntake";
import type {
  BlueprintGenerateResult,
  BlueprintProject,
  BlueprintStation,
  IoBindingView,
  ReferenceEntry,
  StationPort,
  StationStep,
  Version,
} from "../state/stationWorkspace";

function makeStation(
  station: string,
  name: string,
  region: string,
  ports: BlueprintStation["ports"] = {},
): BlueprintStation {
  return {
    station,
    number: Number(station.replace(/\D/g, "")) || 1,
    name,
    file: `stations/${station}.yaml`,
    region,
    ports,
    sequences: { 换电子流程: 60 },
    steps: [
      {
        step: 53,
        name: "等待换电完成",
        do: [],
        then: [],
        wait: "IO.BattSt_SwapDone",
        stable_ms: 300,
        next: 54,
        return: false,
        tool_on: true,
        when: [],
      },
      {
        step: 61,
        name: "等待换电完成",
        do: [],
        then: [],
        wait: "IO.BattSt_SwapDone",
        stable_ms: 300,
        next: undefined,
        return: true,
        tool_on: false,
        when: [],
      },
    ],
  };
}

function makeSampleProject(): BlueprintProject {
  return {
    name: "Cell_A",
    title: "双区协作单元",
    profile: { tia_version: "V19" },
    signal_count: 1,
    signals: {
      BattSt_SwapDone: { dir: "in", type: "Bool", label: "换电完成", station: 99 },
    },
    locations: { "99": "换电位" },
    links: {
      Ready: {
        source: "ST01.Ready",
        target: "ST02.ReadyIn",
        relation: "工件交接",
        role: "request",
      },
      Ack: {
        source: "ST02.Ack",
        target: "ST01.AckIn",
        relation: "工件交接",
        role: "ack",
      },
    },
    stations: [
      makeStation("ST01", "上料站", "上料区", {
        Ready: { direction: "out", type: "Bool", label: "就绪请求" },
        AckIn: { direction: "in", type: "Bool", label: "接收回执" },
      }),
      makeStation("ST02", "加工站", "加工区", {
        ReadyIn: { direction: "in", type: "Bool", label: "就绪请求" },
        Ack: { direction: "out", type: "Bool", label: "接收回执" },
      }),
      makeStation("ST60", "KUKA 工具站", "搬运区", {}),
    ],
  };
}

describe("BlueprintWorkspace home convergence & unified import (P-01 / AC-01)", () => {
  it("renders converged home actions: 新建项目 (with craft prompt) and 导入项目", () => {
    const html = renderToStaticMarkup(
      <BlueprintWorkspace initialPrompt="上料站发出就绪后，加工站接收任务并回执" />,
    );
    expect(html).toContain("新建项目");
    expect(html).toContain("导入项目");
    expect(html).toContain("最近项目");
    expect(html).toContain("首段工艺描述");
    expect(html).toContain("上料站发出就绪后，加工站接收任务并回执");
  });

  it("has a single entry: no way back to the retired legacy tools", () => {
    // 产品只保留「自然语言对话 → 生成工业控制器代码」这一条线；旧版工作台与旧版通道的入口不再存在。
    const html = renderToStaticMarkup(<BlueprintWorkspace />);
    expect(html).toContain("openControl · 工控蓝图");
    expect(html).not.toContain("旧版工具");
    expect(html).not.toContain("← 返回");
  });

  it("asks for a second click before deleting a project", () => {
    // 删除没有撤销：第一次点只记住是哪个项目，再点一次才真删；点了别的项目则改为确认那一个
    expect(deleteClick(null, "prj-a")).toEqual({ armed: "prj-a", remove: null });
    expect(deleteClick("prj-a", "prj-a")).toEqual({ armed: null, remove: "prj-a" });
    expect(deleteClick("prj-a", "prj-b")).toEqual({ armed: "prj-b", remove: null });
    const html = renderToStaticMarkup(<BlueprintWorkspace />);
    expect(html).not.toContain("再点一次确认删除");
  });

  it("renders all three import modes in BlueprintImportModal and validates YAML bundle", () => {
    const html = renderToStaticMarkup(
      <BlueprintImportModal
        open={true}
        importable={[{ id: "prj-tia-1", project_name: "已有 TIA 线体" }]}
        onClose={vi.fn()}
        onImportKuka={vi.fn(async () => {})}
        onImportYaml={vi.fn(async () => {})}
        onAttachExisting={vi.fn(async () => {})}
        onImportTiaXml={vi.fn(async () => {})}
      />,
    );
    expect(html).toContain("1. 导入 KUKA 工具单元示例");
    expect(html).toContain("2. 上传工站 YAML");
    expect(html).toContain("3. 关联 / 导入 TIA 或 XML 工程");

    const mapped = mapYamlFileEntries([
      { name: "cell.yaml", text: "schema: cell/1" },
      { name: "af-driver-registry.yaml", text: "drivers: {}" },
      { name: "ST60.yaml", text: "station: ST60" },
    ]);
    expect(Object.keys(mapped).sort()).toEqual([
      "af-driver-registry.yaml",
      "cell.yaml",
      "stations/ST60.yaml",
    ]);
    expect(validateYamlBundle(mapped).ready).toBe(true);
    expect(validateYamlBundle({ "cell.yaml": "" }).ready).toBe(false);
  });

  it("distinguishes restored executable objects vs unrestored pending-confirmation TIA objects", () => {
    const record: ExtendedBlueprintRecord = {
      project_id: "prj-tia",
      name: "TIA 混合工程",
      source: "tia",
      imported_objects: ["ST60", "FB_Unrestored"],
      object_states: [
        { id: "ST60", name: "ST60", kind: "station", restored: true, editable: true },
        { id: "FB_Unrestored", name: "FB_Unrestored", kind: "tia_block", restored: false, editable: false, reason: "待确认执行语义" },
      ],
      pending_relations: ["FB_Unrestored 尚未还原为 AF 执行规格"],
      files: {},
      spec_hash: "",
      source_sha256: "",
      project: { ...makeSampleProject(), stations: [makeStation("ST60", "KUKA", "搬运区")] },
      view: { level: "project" },
    };
    const { restored, pending } = deriveObjectStates(record);
    expect(restored.map((o) => o.name)).toEqual(["ST60"]);
    expect(pending.map((o) => o.name)).toEqual(["FB_Unrestored"]);
  });
});

describe("Multi-conversation, conflict & rebase UX, and clarify call_path (P-02 / P-03 / N-02)", () => {
  it("detects overlapping file collisions between saved version diff and conversation draft diff", () => {
    const currentDiff = "--- a/stations/ST60.yaml\n+++ b/stations/ST60.yaml\n@@ -1 +1 @@\n-stable_ms: 300\n+stable_ms: 400";
    const proposalDiff = "--- a/stations/ST60.yaml\n+++ b/stations/ST60.yaml\n@@ -1 +1 @@\n-stable_ms: 300\n+stable_ms: 500";
    const warnings = detectConflictCollisions(currentDiff, proposalDiff, ["步骤 53 参数冲突"]);
    expect(warnings).toContain("步骤 53 参数冲突");
    expect(warnings.some((w) => w.includes("stations/ST60.yaml"))).toBe(true);
  });

  it("selectively expands ONLY affected collapsed regions/subflows for AI proposals and relation table locate", () => {
    const project = makeSampleProject();
    const view: ExtendedBlueprintView = {
      level: "project",
      collapsed: ["上料区", "加工区", "搬运区", "ST60:换电子流程"],
      positions: { "station:ST01": { x: 100, y: 120 } },
    };

    // 关系表点击 ST01 -> ST02 只展开上料区与加工区，搬运区保持折叠
    const expandedForRelation = expandCollapsedForStations(
      view.collapsed,
      project.stations,
      new Set(["ST01", "ST02"]),
    );
    expect(expandedForRelation).toEqual(["搬运区", "ST60:换电子流程"]);

    // 提案仅修改 ST60 步骤 61（位于 换电子流程）时，仅展开搬运区与 ST60:换电子流程
    const proposal = {
      proposal_id: "prop-1",
      project_id: "prj-1",
      conversation_id: "cv-1",
      base_hash: "h0",
      candidate_hash: "h1",
      operation: { kind: "step", station: "ST60", step: 61 },
      files: { "stations/ST60.yaml": "changed" },
      diff: "",
      state: "draft",
      preview: {} as ExtendedBlueprintProposal["preview"],
    } as ExtendedBlueprintProposal;
    const expandedForProposal = expandCollapsedForProposal(view, project, proposal, {
      "stations/ST60.yaml": "original",
    });
    expect(expandedForProposal).toEqual(["上料区", "加工区"]);

    // 诊断定位保持无关区域折叠并聚焦错误节点
    const diagView = focusDiagnosticView(view, project, {
      station: "ST02",
      step: 20,
      port: "ReadyIn",
    });
    expect(diagView.level).toBe("station");
    expect(diagView.station).toBe("ST02");
    expect(diagView.selected_step).toBe(20);
    expect(diagView.collapsed).toEqual(["上料区", "搬运区", "ST60:换电子流程"]);
    expect(diagView.positions).toEqual({ "station:ST01": { x: 100, y: 120 } });
  });

  it("parses structured GatewayError diagnostics with station/step/port/link_id", () => {
    const err = new GatewayError("悬空引用 Port.Missing", {
      status: 422,
      body: {
        detail: {
          diagnostics: [
            {
              message: "未定义端口 Port.Missing",
              station: "ST02",
              step: 20,
              port: "Missing",
              severity: "error",
            },
          ],
        },
      },
    });
    const diags = localParseGatewayDetail(err);
    expect(diags).toHaveLength(1);
    expect(diags[0]).toMatchObject({
      station: "ST02",
      step: 20,
      port: "Missing",
      message: "未定义端口 Port.Missing",
    });
  });
});

describe("Replay compare trace & blocking diagnostics (G-04 / AC-03 / AC-04 / AC-06)", () => {
  it("detects first behavioral divergence across stations, links, and main outputs", () => {
    const before = [
      { stations: { ST60: { step: 53 } }, links: {}, main: { o_iStep: 53, o_bFault: false } },
      { stations: { ST60: { step: 54 } }, links: {}, main: { o_iStep: 54, o_bFault: false } },
    ];
    const after = [
      { stations: { ST60: { step: 53 } }, links: {}, main: { o_iStep: 53, o_bFault: false } },
      { stations: { ST60: { step: 53 } }, links: {}, main: { o_iStep: 53, o_bFault: false } },
    ];
    expect(findFirstReplayDivergence(before, after)).toBe(1);
    expect(findFirstReplayDivergence(before, before)).toBe(-1);
    expect(formatObservedValue(null)).toBe("未知");
    expect(formatObservedValue(false)).toBe("false");
  });

  it("renders ReplayPanel with scenario presets, main/links status, 未知 observed value, and clickable providers", () => {
    const projectRecord: ExtendedBlueprintRecord = {
      project_id: "prj-kuka",
      name: "KUKA Cell",
      source: "kuka",
      imported_objects: ["ST60"],
      pending_relations: [],
      files: {},
      spec_hash: "aaaa11112222",
      source_sha256: "bbbb33334444",
      project: makeSampleProject(),
      view: { level: "project" },
    };

    const replays: ReplayComparePayload = {
      scenario_name: "KUKA 作业中换电(400ms抖动+600ms完成)",
      scenario_sha256: "scen99998888",
      first_diff_scan: 0,
      before: {
        spec_hash: "aaaa11112222",
        project_id: "prj-kuka",
        final: {},
        trace: [
          {
            scan: 0,
            main: { o_iStep: 54, o_bFault: false },
            links: { Ready: true },
            stations: {
              ST60: {
                step: 54,
                name: "从断点续作",
                state: "running",
                alarm: "",
                tool_on: true,
                actions: [],
                ports: { SwapDone: true },
              },
            },
          },
        ],
      },
      after: {
        spec_hash: "cccc55556666",
        project_id: "prj-kuka",
        final: {},
        trace: [
          {
            scan: 0,
            main: { o_iStep: 53, o_bFault: true },
            links: { Ready: false },
            stations: {
              ST60: {
                step: 53,
                name: "等待换电完成",
                state: "blocked",
                alarm: "",
                tool_on: true,
                actions: [],
                ports: { SwapDone: null },
                condition: {
                  step: 53,
                  expression: "IO.BattSt_SwapDone",
                  expected: true,
                  observed: null,
                  missing: ["IO.BattSt_SwapDone"],
                  providers: [
                    {
                      reference: "IO.BattSt_SwapDone",
                      source: "换电位",
                      endpoint: "ST60.SwapDone",
                    },
                  ],
                },
              },
            },
          },
        ],
      },
    };

    const html = renderToStaticMarkup(
      <BlueprintReplayPanel
        project={projectRecord}
        conversation={null}
        proposal={null}
        busy={false}
        replays={replays}
        scanIndex={0}
        canReturnOrigin={true}
        onScanIndexChange={vi.fn()}
        onReplaysChange={vi.fn()}
        onLocateStep={vi.fn()}
        onLocateProvider={vi.fn()}
        onReturnOrigin={vi.fn()}
        onError={vi.fn()}
      />,
    );

    expect(REPLAY_PRESETS.map((p) => p.name)).toContain("双站两次握手交接");
    expect(REPLAY_PRESETS.map((p) => p.name)).toContain("加工站缺许可阻塞");
    expect(html).toContain("KUKA 作业中换电(400ms抖动+600ms完成)");
    expect(html).toContain("跳至首个行为差异（扫描 #1）");
    expect(html).toContain("o_bFault=true");
    expect(html).toContain("o_iStep=53");
    expect(html).toContain("未知");
    expect(html).toContain("追踪来源：ST60.SwapDone ← 换电位");
    expect(html).toContain("回到原处");
  });
});

describe("Delivery historical archive status & receipts (D-04 / AC-08)", () => {
  it("marks current vs historical jobs and renders compile / reopen receipts and IO binding", () => {
    const projectRecord: ExtendedBlueprintRecord = {
      project_id: "prj-kuka",
      name: "KUKA Cell",
      source: "kuka",
      imported_objects: ["ST60"],
      pending_relations: ["换电位完成反馈的现场 IO 待绑定"],
      files: {},
      spec_hash: "currentHash1234",
      source_sha256: "srcHash5678",
      project: makeSampleProject(),
      view: { level: "project" },
    };

    const versions: Version[] = [
      { spec_hash: "currentHash1234", parent: "oldHash0000", label: "500ms 续作", created_at: "2026-11-30" },
      { spec_hash: "oldHash0000", parent: "", label: "初始 KUKA", created_at: "2026-11-29" },
    ];

    const jobs: ExtendedNativeJob[] = [
      {
        job_id: "job-current",
        spec_hash: "currentHash1234",
        state: "done",
        created_at: "2026-11-30T10:00:00Z",
        receipt: {
          ok: true,
          spec_hash: "currentHash1234",
          source_sha256: "srcHash5678",
          archive_sha256: "archCurrent999",
          io_binding: "unbound",
          compile: {
            state: "Success",
            errorCount: 0,
            warningCount: 1,
            messages: [{ state: "Warning", path: "U1Em1_ST60_Sequence", line: "12", description: "测试警告" }],
          },
          compile_after_reopen: {
            state: "Success",
            errorCount: 0,
            warningCount: 0,
            messages: [],
          },
        },
      },
      {
        job_id: "job-old",
        spec_hash: "oldHash0000",
        state: "done",
        is_historical: true,
        created_at: "2026-11-29T10:00:00Z",
        receipt: {
          ok: true,
          spec_hash: "oldHash0000",
          source_sha256: "srcOld1111",
          archive_sha256: "archOld222",
        },
      },
    ];

    expect(resolveJobHistoryStatus(jobs[0], "currentHash1234")).toBe(false);
    expect(resolveJobHistoryStatus(jobs[1], "currentHash1234")).toBe(true);
    expect(summarizeIoBinding(projectRecord, jobs)).toContain("换电位完成反馈的现场 IO 待绑定");

    const html = renderToStaticMarkup(
      <BlueprintDeliveryPanel
        project={projectRecord}
        proposal={null}
        versions={versions}
        jobs={jobs}
        busy={false}
        onBuild={vi.fn(async () => {})}
        onDownload={vi.fn(async () => {})}
      />,
    );

    expect(html).toContain("currentHash1 · 当前");
    expect(html).toContain("oldHash0000 · 历史");
    expect(html).toContain("归档完成");
    expect(html).toContain("archCurrent999");
    expect(html).toContain("archOld222");
    expect(html).toContain("原生编译 (compile)");
    expect(html).toContain("重开编译 (compile_after_reopen)");
    expect(html).toContain("测试警告");
    expect(html).toContain("下载校验归档");
    expect(html).toContain("历史快照 · oldHash0000 · 初始 KUKA");
  });
});

describe("Entering a station from the project overview", () => {
  it("offers the toolbar entry only for an executable station selected on the overview", () => {
    // 工站节点上的「进入步序」会跟着画布缩放变小，不能是唯一入口：选中可执行工站后工具栏给出「进入工站」。
    const project = makeSampleProject();
    expect(enterableStation({ level: "project", selected_station: "ST60" }, project)).toBe("ST60");
    // 没选、选中的不是工站（外部接口 / 上位机）、或已经在工站里面：都不给。
    expect(enterableStation({ level: "project" }, project)).toBeUndefined();
    expect(enterableStation({ level: "project", selected_station: "99" }, project)).toBeUndefined();
    expect(
      enterableStation({ level: "station", station: "ST60", selected_station: "ST60" }, project),
    ).toBeUndefined();
  });

  it("treats a viewport as usable only when every station node is fully inside the canvas", () => {
    // 保存的视口按当时的画布大小记下来；工站节点被顶出画布时标题和「进入步序」点不到，必须整体适配。
    const frame = { left: 46, right: 1228, top: 273, bottom: 717 };
    const inside = { left: 203, right: 265, top: 300, bottom: 415 };
    const clippedAtTop = { left: 203, right: 265, top: 230, bottom: 323 };
    expect(stationBoxesInside(frame, [inside])).toBe(true);
    expect(stationBoxesInside(frame, [clippedAtTop])).toBe(false);
    expect(stationBoxesInside(frame, [inside, clippedAtTop])).toBe(false);
    // 留 1px 给边框取整。
    expect(stationBoxesInside(frame, [{ left: 46, right: 1229, top: 272, bottom: 717 }])).toBe(true);
    expect(stationBoxesInside(frame, [{ left: 46, right: 1230, top: 272, bottom: 717 }])).toBe(false);
  });

  it("opens a long step sequence at a readable zoom anchored at its first step instead of shrinking it to fit", () => {
    // ST60 有 41 个步节点：整体适配会缩到 20%，节点小得看不清也点不中。
    const frame = { width: 1182, height: 444 };
    const bounds = { x: 80, y: 70, width: 1300, height: 2900 };
    // 整体放得下：沿用整体适配，不另外定位。
    expect(readableViewport({ frame, bounds: { x: 80, y: 70, width: 600, height: 300 }, zoom: 1 })).toBeNull();
    // 纵向放不下：保持 0.8 的缩放，从图的顶部（入口步）开始；横向放得下就居中。
    expect(readableViewport({ frame, bounds, zoom: 0.8 })).toEqual({
      x: (1182 - 1300 * 0.8) / 2 - 80 * 0.8,
      y: 24 - 70 * 0.8,
      zoom: 0.8,
    });
    // 横向也放不下：同样从左边缘开始。
    expect(readableViewport({ frame, bounds: { ...bounds, width: 1600 }, zoom: 0.8 })).toEqual({
      x: 24 - 80 * 0.8,
      y: 24 - 70 * 0.8,
      zoom: 0.8,
    });
    // 指定了要聚焦的步：居中到这一步。
    expect(
      readableViewport({
        frame,
        bounds,
        zoom: 0.8,
        focus: { x: 80 + 3 * 320, y: 70 + 9 * 260, width: 270, height: 220 },
      }),
    ).toEqual({
      x: 1182 / 2 - (80 + 3 * 320 + 135) * 0.8,
      y: 444 / 2 - (70 + 9 * 260 + 110) * 0.8,
      zoom: 0.8,
    });
  });
});

describe("IO auto-binding notices", () => {
  const generated = (fields: Partial<BlueprintGenerateResult>): BlueprintGenerateResult => ({
    spec_hash: "h1",
    manifest: {},
    scl: {},
    project: {} as BlueprintProject,
    repair_rounds: 0,
    repair_log: [],
    auto_bound_io: [],
    ...fields,
  });
  const view = (bound: number, pending: number) =>
    ({ summary: { total: bound + pending, bound, pending, suggested_high: 0, conflicts: 0 } }) as IoBindingView;

  it("says nothing about binding when nothing was bound", () => {
    expect(generationBindingSummary(generated({}))).toBe("");
    expect(generationBindingSummary(generated({ auto_binding: null }))).toBe("");
  });

  it("reports how many were bound, how many of those by AI, and how many are left for the engineer", () => {
    // 网关把两轮自动绑定（生成时按符号名、之后的 AI 语义）都并进 auto_bound_io
    const bound = [
      { signal: "EE_Trigger", address: "%Q0.0", method: "rule", reason: "符号名完全匹配" },
      { signal: "Dock1_ProtExt", address: "%Q0.1", method: "ai", reason: "AI 语义推荐匹配" },
    ];
    expect(
      generationBindingSummary(
        generated({
          auto_bound_io: bound,
          auto_binding: {
            applied: [{ signal: "Dock1_ProtExt", address: "%Q0.1", method: "ai", tag_name: "Zyl1_Schutz_Aus" }],
            skipped: "",
            spec_hash: "h2",
            binding_view: view(2, 3),
          },
          binding_view: view(2, 3),
        }),
      ),
    ).toBe("自动绑定 2 个 IO 点位（其中 AI 语义 1 个），还有 3 个待人工绑定");
    expect(
      generationBindingSummary(
        generated({ auto_bound_io: [{ signal: "EE_Trigger" }, { signal: "EE_Locked" }], binding_view: view(2, 0) }),
      ),
    ).toBe("自动绑定 2 个 IO 点位");
  });
});

describe("调度节点与工位类型的实例在总图上的身份", () => {
  const group = [
    { station: "ST01", number: 1, name: "工具位 1" },
    { station: "ST02", number: 2, name: "工具位 2" },
    { station: "ST03", number: 3, name: "工具位 3" },
  ];

  it("labels the process node, the instances of a type and plain stations", () => {
    expect(stationRoleLabel({ station: "ST00", role: "process" })).toBe("调度节点");
    expect(stationRoleLabel({ station: "ST02", station_type: "T01", instances: group })).toBe("实例 2/3 · 类型 T01");
    // 只有一个实例的类型不强调“实例”
    expect(stationRoleLabel({ station: "ST04", station_type: "T02", instances: [group[0]] })).toBe("执行工站");
    expect(stationRoleLabel({ station: "ST60" })).toBe("执行工站");
  });

  it("says the sequence is shared with the other instances, and what the process node may do", () => {
    expect(stationEnterHint({ station: "ST00", role: "process" })).toContain("只发请求、等回执，不直接操作设备");
    expect(stationEnterHint({ station: "ST02", station_type: "T01", instances: group })).toContain(
      "和同类型的 工具位 1（ST01）、工具位 3（ST03） 共用",
    );
    expect(stationEnterHint({ station: "ST60" })).toBe("点击进入工站步序");
  });

  it("folds a long port list so the process node stays compact, and keeps every port for the wires", () => {
    const ports: Record<string, StationPort> = {};
    for (let index = 1; index <= 9; index += 1) {
      ports[`ST0${index}_A_Req`] = { direction: "out", type: "Bool", label: "" };
      ports[`ST0${index}_A_Done`] = { direction: "in", type: "Bool", label: "" };
    }
    const coordinator = { ...makeStation("ST00", "单元调度", "默认", ports), role: "process" } as BlueprintStation;
    // React Flow 渲染节点时给的其余字段（是否拖动中、层级等）这里用不到
    const NodeView = StationNode as unknown as (props: { id: string; data: unknown }) => ReactElement;
    const html = renderToStaticMarkup(
      <ReactFlowProvider>
        <NodeView
          id="station:ST00"
          data={
            {
              station: coordinator,
              selected: false,
              isNeighbor: false,
              isDimmed: false,
              diffBadges: [],
              diagnostics: [],
              compatibleHandles: undefined,
              connectingActive: false,
              onSelect: () => undefined,
              onEnter: () => undefined,
              onLocate: () => undefined,
            } as never
          }
        />
      </ReactFlowProvider>,
    );
    expect(html).toContain("ST00 · 调度节点");
    // 每组 9 个端口，各留 6 行，其余 6 行折叠；18 个端口点一个不少（另有左右两个外部端口点），连线照常画
    expect(html).toContain("还有 6 个端口，展开看");
    expect(html.match(/bp-node__port--folded/g)?.length).toBe(6);
    expect(html.match(/data-handleid=/g)?.length).toBe(20);
  });

  it("offers the structure as a preset and summarises it in the analysis preview", () => {
    expect(CRAFT_PRESETS.some((preset) => preset.prompt.includes("调度节点"))).toBe(true);
    expect(structureSummary({ structure: "line" })).toBe("");
    expect(
      structureSummary({
        structure: "process",
        process: { name: "单元调度" },
        stations: [{ instances: group }, { instances: [group[0]] }] as never,
        calls: [{ station: "ST01", service: "Cyl_Extend" }, { station: "ST02", service: "Cyl_Extend" }],
      }),
    ).toBe("结构：调度节点「单元调度」只发请求、等回执；2 类物理工位各有自己的步序，共 4 个实例；调度节点依次发出 2 次请求。");
  });
});

describe("Physical workstations have no step sequence of their own", () => {
  // 和 KUKA 工具单元同形：工具休息工位 1–3 只是物理位置，设备 Dock[1..3] 接在它们的信号上，逻辑全在 ST60 的步骤里。
  const step = (no: number, name: string): StationStep => ({
    step: no,
    name,
    do: [],
    then: [],
    wait: null,
    stable: null,
    stable_ms: 0,
    after: null,
    next: null,
    when: [],
    call: null,
    return: false,
    timeout_ms: null,
    on_timeout: null,
    tool_on: false,
    no_guard: false,
  });
  const uses = (field: string, ...steps: number[]) =>
    steps.map((no) => ({ station: "ST60", step: no, field }));
  const entry = (provider: string, items: { station: string; step: number | null; field: string }[]): ReferenceEntry => ({
    provider,
    uses: items,
  });

  function dockProject(): BlueprintProject {
    const project = makeSampleProject();
    const st60 = project.stations[2];
    st60.steps = [
      step(53, "等待快换盘锁紧"),
      step(61, "等待换电完成"),
      step(200, "打开工具位保护"),
      step(205, "等待工具放稳"),
      step(206, "收回工具位保护"),
      step(220, "放工具前打开保护"),
      step(222, "确认工具已取走"),
      step(225, "收回保护"),
    ];
    (st60 as unknown as { devices: Record<string, unknown> }).devices = {
      Dock: {
        driver: "dock",
        label: "工具休息工位",
        count: 3,
        io: [
          { i_bToolPosA: "Dock1_ToolPosA", o_qProtRet: "Dock1_ProtRet" },
          { i_bToolPosA: "Dock2_ToolPosA" },
          { i_bToolPosA: "Dock3_ToolPosA" },
        ],
      },
      Clamp: { driver: "actuator_2pos", label: "快换盘", io: { o_qA: "EE_Clamp" } },
    };
    const signal = (dir: string, station: number) => ({ dir, type: "Bool", label: "", station });
    project.signals = {
      Dock1_ToolPosA: signal("I", 1),
      Dock1_ProtRet: signal("Q", 1),
      Dock2_ToolPosA: signal("I", 2),
      Dock3_ToolPosA: signal("I", 3),
      EE_Trigger: signal("I", 8),
      EE_Locked: signal("I", 8),
      EE_Clamp: signal("Q", 8),
      JobReady: signal("Q", 9),
    };
    project.locations = {
      "1": "工具休息工位 1",
      "2": "工具休息工位 2",
      "3": "工具休息工位 3",
      "8": "机器臂末端",
      "9": "上位机接口",
    };
    project.references = {
      "ST60.Device.Dock.Open": entry("ST60.Dock", uses("do", 200, 220)),
      "ST60.Device.Dock.Opened": entry("ST60.Dock", uses("wait", 200, 220)),
      "ST60.Device.Dock.ToolPresent": entry("ST60.Dock", uses("wait", 205, 222)),
      "ST60.Device.Dock.Close": entry("ST60.Dock", uses("do", 206, 225)),
      // 常驻监视不属于任何一步，不能算成“控制它的步骤”
      "ST60.Device.Dock.Mismatch": entry("ST60.Dock", [1, 2, 3].map((no) => ({ station: "ST60", step: null, field: "guards" }))),
      "IO.EE_Trigger": entry("机器臂末端", [{ station: "ST60", step: null, field: "tool.signal" }]),
      "IO.EE_Locked": entry("机器臂末端", uses("wait", 53)),
      "ST60.Device.Clamp.Unlock": entry("ST60.Clamp", uses("do", 61)),
    };
    return project;
  }

  it("lists the executable station's steps that drive a workstation's signals and the devices wired to them", () => {
    const logic = interfaceLogicSteps(dockProject(), 1);
    expect(logic.map((item) => `${item.station}:${item.step}`)).toEqual([
      "ST60:200",
      "ST60:205",
      "ST60:206",
      "ST60:220",
      "ST60:222",
      "ST60:225",
    ]);
    expect(logic[0].name).toBe("打开工具位保护");
    // 同一组 Dock 的另外两个工位，以及只被信号直接驱动 / 接了别的设备的位置
    expect(interfaceLogicSteps(dockProject(), 3).map((item) => item.step)).toEqual([200, 205, 206, 220, 222, 225]);
    expect(interfaceLogicSteps(dockProject(), 8).map((item) => `${item.station}:${item.step}`)).toEqual([
      "ST60:53",
      "ST60:61",
    ]);
    // 没有任何步骤用到的位置：没有可进入的逻辑
    expect(interfaceLogicSteps(dockProject(), 9)).toEqual([]);
    // 不存在的位置
    expect(interfaceLogicSteps(dockProject(), 42)).toEqual([]);
  });

  it("compacts consecutive step numbers into ranges", () => {
    expect(compactStepNumbers([200, 201, 202, 205, 206])).toBe("200–202、205、206");
    expect(compactStepNumbers([225, 200, 200, 205])).toBe("200、205、225");
    expect(compactStepNumbers([7])).toBe("7");
    expect(compactStepNumbers([])).toBe("");
  });

  it("says which station's steps control the workstation, or that none do", () => {
    expect(interfaceLogicSummary(interfaceLogicSteps(dockProject(), 1))).toBe(
      "由 ST60 的步骤 200、205、206、220、222、225 控制",
    );
    expect(
      interfaceLogicSummary([
        { station: "ST01", step: 10, name: "" },
        { station: "ST60", step: 12, name: "" },
      ]),
    ).toBe("由 ST01、ST60 的步骤 10、12 控制");
    expect(interfaceLogicSummary([])).toBe("还没有工位的步骤用到它的信号");
  });

  type RenderedNode = {
    title: string;
    onClick: (event: { stopPropagation: () => void }) => void;
    onDoubleClick: (event: { stopPropagation: () => void }) => void;
    children: unknown;
  };
  const renderNode = (data: unknown) => InterfaceNode({ data } as unknown as NodeProps).props as RenderedNode;
  // 节点底部的两行说明（<small>）
  const hints = (node: RenderedNode) =>
    (node.children as { type: unknown; props: { children: unknown } }[])
      .filter((child) => child && child.type === "small")
      .map((child) => child.props.children);
  const event = { stopPropagation: () => undefined };

  it("opens the first controlling step on double click instead of only selecting the interface", () => {
    const located: string[] = [];
    const opened: [string, number, number | undefined][] = [];
    const node = renderNode({
      number: "1",
      title: "工具休息工位 1",
      signals: [],
      logic: interfaceLogicSteps(dockProject(), 1),
      highlighted: false,
      isDimmed: false,
      onLocate: (reference: string) => located.push(reference),
      onOpenStep: (station: string, step: number, location?: number) => opened.push([station, step, location]),
    });
    // 节点上直接写明由谁控制
    expect(hints(node)).toEqual([
      "由 ST60 的步骤 200、205、206、220、222、225 控制",
      "没有自己的步序 · 双击进入控制它的步骤",
    ]);
    // 单击仍然只是聚焦这个物理工位
    node.onClick(event);
    expect(located).toEqual(["Interface.1"]);
    expect(opened).toEqual([]);
    // 双击：进到控制它的第一步，并带上工位号，提示里才能说是哪个工位
    node.onDoubleClick(event);
    expect(opened).toEqual([["ST60", 200, 1]]);
  });

  it("falls back to focusing the interface when no step drives it", () => {
    const located: string[] = [];
    const node = renderNode({
      number: "9",
      title: "上位机接口",
      signals: [],
      logic: [],
      highlighted: false,
      isDimmed: false,
      onLocate: (reference: string) => located.push(reference),
      onOpenStep: () => undefined,
    });
    expect(hints(node)).toEqual([
      "还没有工位的步骤用到它的信号",
      "没有自己的步序 · 点信号去绑定物理地址",
    ]);
    node.onDoubleClick(event);
    expect(located).toEqual(["Interface:9"]);
  });

  it("keeps quick-add targeting physical stations and catches duplicate device IDs", () => {
    const stations = [
      { station: "ST00", name: "单元调度", role: "process" },
      { station: "ST01", name: "A区上料", role: "station" },
    ] as unknown as BlueprintStation[];

    const top = resolveQuickAddState(stations, { level: "cell" }, "", "st01-yv01", { "ST01-YV01": { station: "ST01" } });
    expect(top.resolvedTarget).toBe("ST01");
    expect(top.inProcessStation).toBe(false);
    expect(top.duplicateId).toBe(true);

    const inProc = resolveQuickAddState(stations, { level: "station", station: "ST00" }, "", "ST01-YV02", { "ST01-YV01": { station: "ST01" } });
    expect(inProc.inProcessStation).toBe(true);
    expect(inProc.duplicateId).toBe(false);
  });

  it("exposes BlueprintWorkspace without requiring live gateway on static render", () => {
    const markup = renderToStaticMarkup(<BlueprintWorkspace />);
    expect(markup).toContain("openControl · 工控蓝图");
    expect(markup).toContain("新建");
  });

  it("detects SAFETY_CRITICAL proposals on collapsed draft banner and routes to dock instead of direct apply (H-G1)", () => {
    const safetyProposal = {
      proposal_id: "prop-safe-1",
      project_id: "prj-1",
      conversation_id: "cv-1",
      base_hash: "aaaa11112222",
      candidate_hash: "bbbb33334444",
      operation: { kind: "delete_step", station: "ST01", step: 10 },
      files: {},
      diff: "- step 10",
      state: "draft",
      graph_diff: {
        risk_level: "SAFETY_CRITICAL",
        requires_second_confirmation: true,
      },
      preview: {} as ExtendedBlueprintProposal["preview"],
    } as ExtendedBlueprintProposal;

    expect(isSafetyCriticalProposal(safetyProposal)).toBe(true);

    const safetyHtml = renderToStaticMarkup(
      <CollapsedDraftBanner
        proposal={safetyProposal}
        activeConfirmPlan={null}
        activeClarify={null}
        activeCandidates={[]}
        busy={false}
        conflict={null}
        rebasedFrom={null}
        rebaseReviewed={false}
        explain={(t) => t}
        onOpenDock={vi.fn()}
        onApplyProposal={vi.fn()}
        onDiscardProposal={vi.fn()}
      />,
    );
    expect(safetyHtml).toContain("SAFETY_CRITICAL");
    expect(safetyHtml).toContain("展开进行安全二次确认");
    expect(safetyHtml).not.toContain("确认应用");

    const normalProposal = {
      ...safetyProposal,
      graph_diff: { risk_level: "PROCESS_LOGIC", requires_second_confirmation: false },
    } as ExtendedBlueprintProposal;
    expect(isSafetyCriticalProposal(normalProposal)).toBe(false);
    const normalHtml = renderToStaticMarkup(
      <CollapsedDraftBanner
        proposal={normalProposal}
        activeConfirmPlan={null}
        activeClarify={null}
        activeCandidates={[]}
        busy={false}
        conflict={null}
        rebasedFrom={null}
        rebaseReviewed={false}
        explain={(t) => t}
        onOpenDock={vi.fn()}
        onApplyProposal={vi.fn()}
        onDiscardProposal={vi.fn()}
      />,
    );
    expect(normalHtml).not.toContain("SAFETY_CRITICAL");
    expect(normalHtml).toContain("确认应用");
  });
});
