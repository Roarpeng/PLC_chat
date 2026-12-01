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
  deriveObjectStates,
  detectConflictCollisions,
  expandCollapsedForProposal,
  expandCollapsedForStations,
  focusDiagnosticView,
  localParseGatewayDetail,
  type ExtendedBlueprintProposal,
  type ExtendedBlueprintRecord,
  type ExtendedBlueprintView,
} from "./BlueprintWorkspace";
import { GatewayError } from "../lib/plcGateway";
import type { BlueprintProject, BlueprintStation, Version } from "../state/stationWorkspace";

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
      <BlueprintWorkspace onBack={vi.fn()} initialPrompt="上料站发出就绪后，加工站接收任务并回执" />,
    );
    expect(html).toContain("新建项目");
    expect(html).toContain("导入项目");
    expect(html).toContain("最近项目");
    expect(html).toContain("首段工艺描述");
    expect(html).toContain("上料站发出就绪后，加工站接收任务并回执");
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
