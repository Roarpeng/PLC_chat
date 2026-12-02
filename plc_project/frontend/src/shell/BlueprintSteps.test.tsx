import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { BlueprintStepBinding } from "./BlueprintStepBinding";
import { BlueprintStepDelivery } from "./BlueprintStepDelivery";
import { BlueprintStepIntake } from "./BlueprintStepIntake";
import type {
  BlueprintAnalysis,
  BlueprintRecord,
  IoBindingView,
  ProjectDocument,
} from "../state/stationWorkspace";

describe("4-Step Workbench Components (Step 1 Intake, Step 3 Binding, Step 4 Delivery)", () => {
  it("renders BlueprintStepIntake with craft presets, analysis preview, clickable clarifications, and uploaded docs", () => {
    const analysis: BlueprintAnalysis = {
      status: "analyzed",
      source: "deterministic",
      project_summary: "已识别 1 个工位、4 个标准 CM 设备",
      af_version: "3.0",
      stations: [
        {
          id: "ST01",
          number: 1,
          name: "上料工位",
          unit: "Unit1",
          em_index: 0,
          stop_step: 900,
          devices: [
            { id: "FeedCyl", driver: "actuator_2pos", label: "上料气缸", io_pins: {} },
            { id: "VisionCam", driver: "process_device", label: "视觉拍照", io_pins: {} },
          ],
        },
      ],
      handshakes: [],
      safety: { reaction: "stop", stop_step: 900 },
      host_params: {},
      host_status: {},
      matched_io_preview: [
        {
          signal: "ST01_FeedCyl_AtA",
          dir: "I",
          label: "上料气缸伸出到位",
          address: "%I0.0",
          tag_name: "FeedCyl_AtA",
          source_file: "io_list.xlsx",
          score: 0.92,
        },
      ],
      clarifications: [
        {
          id: "safety_reaction",
          question: "安全门断开停机方式？",
          default: "stop",
          options: [
            { id: "stop", label: "安全停机 (stop_step=900)", description: "挂接 DataFromSafety" },
            { id: "abort", label: "故障中止", description: "进入 fault_step=999" },
          ],
        },
      ],
      plan: {},
    };

    const docs: ProjectDocument[] = [
      {
        id: "doc-1",
        filename: "io_list.xlsx",
        doc_kind: "io_excel",
        size: 1200,
        sha256: "abc123",
        uploaded_at: "2026-12-02T00:00:00Z",
        stats: { io_count: 12, db_count: 0, host_count: 0 },
      },
    ];

    const html = renderToStaticMarkup(
      <BlueprintStepIntake
        prompt="ST01 上料气缸配合视觉拍照"
        onPromptChange={vi.fn()}
        answers={{ safety_reaction: "stop" }}
        onSelectAnswer={vi.fn()}
        analysis={analysis}
        documents={docs}
        facts={{
          io_entries: [
            {
              id: "io-1",
              name: "FeedCyl_AtA",
              data_type: "Bool",
              logical_address: "%I0.0",
              dir: "I",
              byte: 0,
              bit: 0,
              width: "X",
              comment: "上料气缸伸出到位",
              source_file: "io_list.xlsx",
              source_row: 2,
            },
          ],
          db_blocks: [],
          host_comm: [],
          collisions: [],
        }}
        busy={false}
        hasBlueprint={true}
        onAnalyze={vi.fn(async () => {})}
        onGenerate={vi.fn(async () => {})}
        onUploadDocument={vi.fn(async () => {})}
        onDeleteDocument={vi.fn(async () => {})}
        onGoStep={vi.fn()}
      />,
    );

    expect(html).toContain("1. 分析工艺需求");
    expect(html).toContain("2. 一键生成 AF V3.0 蓝图");
    expect(html).toContain("ST01 · 上料工位");
    expect(html).toContain("Unit1 / EM0");
    expect(html).toContain("安全停机 (stop_step=900)");
    expect(html).toContain("io_list.xlsx");
    expect(html).toContain("IO 12 条");
  });

  it("renders BlueprintStepBinding with bound, suggested, and manual fallback controls", () => {
    const bindingView: IoBindingView = {
      summary: { total: 2, bound: 1, pending: 1, suggested_high: 1, conflicts: 0 },
      rows: [
        {
          signal: "ST01_FeedCyl_AtA",
          dir: "I",
          type: "Bool",
          station: "上料工位",
          component: "气缸执行器",
          label: "上料气缸伸出到位",
          address: "%I0.0",
          tag_name: "FeedCyl_AtA",
          source_file: "io_list.xlsx",
          source_row: 2,
          status: "bound",
        },
        {
          signal: "ST01_FeedCyl_CmdA",
          dir: "Q",
          type: "Bool",
          station: "上料工位",
          component: "气缸执行器",
          label: "上料气缸伸出电磁阀",
          address: "",
          tag_name: "",
          source_file: "",
          status: "suggested",
          suggestion: {
            entry_id: "e-2",
            address: "%Q0.0",
            tag_name: "FeedCyl_CmdA",
            score: 0.91,
            confidence: "high",
            reason: "关键词匹配",
            source_file: "io_list.xlsx",
            source_row: 4,
          },
        },
      ],
      available_entries: [
        {
          id: "e-2",
          name: "FeedCyl_CmdA",
          data_type: "Bool",
          logical_address: "%Q0.0",
          dir: "Q",
          byte: 0,
          bit: 0,
          width: "X",
          comment: "伸出电磁阀",
          source_file: "io_list.xlsx",
          source_row: 4,
        },
      ],
      host_comm: [
        {
          direction: "param",
          field_name: "RecipeBatch",
          data_type: "Int",
          offset: "0",
          comment: "配方批次",
        },
      ],
      db_blocks: [],
      collisions: [],
    };

    const html = renderToStaticMarkup(
      <BlueprintStepBinding
        bindingView={bindingView}
        busy={false}
        onRefresh={vi.fn(async () => {})}
        onApplyBindings={vi.fn(async () => {})}
        onApplyHostComm={vi.fn(async () => {})}
        onGoStep={vi.fn()}
      />,
    );

    expect(html).toContain("一键采纳推荐匹配 (1)");
    expect(html).toContain("ST01_FeedCyl_AtA");
    expect(html).toContain("ST01_FeedCyl_CmdA");
    expect(html).toContain("%Q0.0");
    expect(html).toContain("允许手工录入非资料地址");
  });

  it("renders BlueprintStepDelivery with AF V3.0 compliance summary and native TIA build controls", () => {
    const project: BlueprintRecord = {
      project_id: "prj-v3",
      name: "AF_V3_Cell",
      source: "blank",
      imported_objects: [],
      pending_relations: [],
      files: {},
      spec_hash: "deadbeef12345678",
      source_sha256: "cafebabe12345678",
      scl: { "generated/scl/10_Global_DB_Host.scl": "DATA_BLOCK DB_Host" },
      af_manifest: { ob_rule: "[uu][ee][t]", violations: [] },
      project: {
        name: "AF_V3_Cell",
        title: "AF V3.0 单元",
        profile: { tia_version: "V19" },
        signal_count: 4,
        signals: {},
        stations: [
          {
            station: "ST01",
            number: 1,
            name: "上料工位",
            file: "stations/ST01.yaml",
            ports: {},
            sequences: {},
            steps: [],
          },
        ],
      },
      view: { level: "project" },
    };

    const html = renderToStaticMarkup(
      <BlueprintStepDelivery
        project={project}
        proposal={null}
        conversation={null}
        versions={[]}
        jobs={[]}
        bindingView={{
          summary: { total: 4, bound: 4, pending: 0, suggested_high: 0, conflicts: 0 },
          rows: [],
          available_entries: [],
          host_comm: [],
          db_blocks: [],
          collisions: [],
        }}
        replays={null}
        scanIndex={0}
        busy={false}
        onScanIndexChange={vi.fn()}
        onReplaysChange={vi.fn()}
        onBuild={vi.fn(async () => {})}
        onDownload={vi.fn(async () => {})}
        onLocateStep={vi.fn()}
        onLocateProvider={vi.fn()}
        onGoStep={vi.fn()}
        onError={vi.fn()}
      />,
    );

    expect(html).toContain("AF V3.0 ([uu][ee][t])");
    expect(html).toContain("0 违规 · 通过");
    expect(html).toContain("4/4 已绑定");
    expect(html).toContain("生成博途 V19 工程 (.zap19)");
  });
});
