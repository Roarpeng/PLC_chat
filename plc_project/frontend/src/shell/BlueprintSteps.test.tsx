import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { BlueprintStepBinding, saveBindingDrafts } from "./BlueprintStepBinding";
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

    // 只采用物理 IO：中间变量（%M…）只报数，解析提醒要显示出来但不挡流程。
    const docs: ProjectDocument[] = [
      {
        doc_id: "doc-1",
        filename: "io_list.xlsx",
        doc_kind: "io_excel",
        size_bytes: 1200,
        sha256: "abc123",
        uploaded_at: "2026-12-02T00:00:00Z",
        stats: { io_count: 12, non_io_count: 5, db_count: 0, host_comm_count: 0 },
        warnings: ["io_list.xlsx: 以下变量地址像物理 IO 但写法不合法，已按非 IO 变量处理（未采用）：[Sheet1] 第 9 行 SigX 地址 '%I10'"],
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
    expect(html).toContain("生成蓝图");
    expect(html).toContain("上料工位（ST01）");
    expect(html).toContain("Unit1 / EM0");
    expect(html).toContain("安全停机 (stop_step=900)");
    expect(html).toContain("io_list.xlsx");
    expect(html).toContain("IO 变量 12 个");
    expect(html).toContain("非 IO 变量 5 个 · 未采用");
    expect(html).toContain("非 IO 变量 · 未采用");
    expect(html).toContain("像物理 IO 但写法不合法");
  });

  it("renders LLM-required banner, 5-domain completeness, blocking gaps and gates generate CTA in interview mode", () => {
    const htmlUnconfigured = renderToStaticMarkup(
      <BlueprintStepIntake
        prompt=""
        onPromptChange={vi.fn()}
        answers={{}}
        onSelectAnswer={vi.fn()}
        analysis={null}
        documents={[]}
        facts={null}
        busy={false}
        hasBlueprint={false}
        llmStatus={{
          configured: false,
          model: "",
          base_url: "",
          reason: "请配置 DEEPSEEK_API_KEY",
        }}
        intakeSession={{
          session_id: "s1",
          project_id: "p1",
          turn_count: 1,
          messages: [
            { role: "user", content: "做两个工具位" },
            { role: "assistant", content: "请确认安全停机方式" },
          ],
          spec: {},
          domain_status: {
            architecture: "complete",
            stations: "complete",
            devices: "complete",
            safety: "incomplete",
            interfaces: "assumed",
          },
          blocking_gaps: [
            {
              id: "gap_safety",
              domain: "safety",
              question: "安全门打开后如何停机？",
              reason: "决定 stop_step 生成",
              options: [{ id: "stop", label: "受控停机", value: "stop_step=900" }],
            },
          ],
          assumptions: [{ id: "asm1", domain: "devices", field: "timeout_ms", label: "气缸超时默认 5000ms", value: 5000 }],
          ready_to_generate: false,
          completeness_pct: 75,
        }}
        onIntakeTurn={vi.fn(async () => {})}
        onRefreshLlm={vi.fn(async () => {})}
        onAnalyze={vi.fn(async () => {})}
        onGenerate={vi.fn(async () => {})}
        onUploadDocument={vi.fn(async () => {})}
        onDeleteDocument={vi.fn(async () => {})}
        onGoStep={vi.fn()}
      />,
    );

    expect(htmlUnconfigured).toContain("连接模型后即可分析工艺");
    expect(htmlUnconfigured).toContain("重新检测");
    expect(htmlUnconfigured).toContain("已梳理 75%");
    expect(htmlUnconfigured).toContain("安全门打开后如何停机？");
    expect(htmlUnconfigured).toContain("气缸超时默认 5000ms");
    expect(htmlUnconfigured).toMatch(/<button[^>]*disabled=""[^>]*>[^<]*生成蓝图/);
  });

  it("hides embedded chat transcript and craft textarea when chatDocked is enabled", () => {
    const htmlDocked = renderToStaticMarkup(
      <BlueprintStepIntake
        chatDocked={true}
        prompt=""
        onPromptChange={vi.fn()}
        answers={{}}
        onSelectAnswer={vi.fn()}
        analysis={null}
        documents={[]}
        facts={null}
        busy={false}
        hasBlueprint={false}
        onAnalyze={vi.fn(async () => {})}
        onGenerate={vi.fn(async () => {})}
        onUploadDocument={vi.fn(async () => {})}
        onDeleteDocument={vi.fn(async () => {})}
        onGoStep={vi.fn()}
      />,
    );
    expect(htmlDocked).toContain("工艺结构预览与生成");
    expect(htmlDocked).toContain("请在右侧「初始化工艺访谈」描述设备与动作流程");
    expect(htmlDocked).not.toContain("bp-intake-chat");
    expect(htmlDocked).not.toContain("<textarea");
  });

  it("renders BlueprintStepBinding with auto-bound labels and unbound-first address options", () => {
    const entry = (id: string, name: string, logical_address: string, dir: "I" | "Q", comment: string) => ({
      id,
      name,
      data_type: "Bool",
      logical_address,
      dir,
      byte: 0,
      bit: 0,
      width: "X",
      comment,
      source_file: "io_list.xlsx",
      source_row: 4,
    });
    const bindingView: IoBindingView = {
      summary: { total: 3, bound: 2, pending: 1, suggested_high: 0, conflicts: 0 },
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
          auto_binding: { address: "%I0.0", method: "rule", score: 0.98, reason: "符号名完全匹配" },
        },
        {
          signal: "ST01_CylLock",
          dir: "Q",
          type: "Bool",
          station: "上料工位",
          component: "气缸执行器",
          label: "上料气缸锁紧",
          address: "%Q0.1",
          tag_name: "Zyl1_Schutz",
          source_file: "io_list.xlsx",
          source_row: 6,
          status: "bound",
          auto_binding: { address: "%Q0.1", method: "ai", score: 0.75, reason: "AI 语义推荐匹配" },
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
            confidence: "medium",
            reason: "关键词匹配",
            source: "rule",
            source_file: "io_list.xlsx",
            source_row: 4,
          },
        },
      ],
      available_entries: [
        entry("e-1", "FeedCyl_AtA", "%I0.0", "I", "伸出到位"),
        entry("e-2", "FeedCyl_CmdA", "%Q0.0", "Q", "伸出电磁阀"),
        entry("e-3", "Zyl1_Schutz", "%Q0.1", "Q", "保护气缸"),
        entry("e-4", "FeedCyl_CmdB", "%Q0.2", "Q", "缩回电磁阀"),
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
        onAutoBind={vi.fn(async () => {})}
        onApplyBindings={vi.fn(async () => {})}
        onApplyHostComm={vi.fn(async () => {})}
        onGoStep={vi.fn()}
      />,
    );
    const addressSelect = (signal: string) => {
      const start = html.indexOf(`aria-label="为 ${signal} 选择物理地址"`);
      expect(start).toBeGreaterThan(-1);
      return html.slice(start, html.indexOf("</select>", start));
    };

    // 解析后已经自动绑过，页面上不再要求人去点「采纳推荐」
    expect(html).toContain("自动绑定剩余信号");
    expect(html).not.toContain("一键采纳推荐匹配");
    expect(html).toContain("已绑定 · 规则匹配");
    expect(html).toContain("已绑定 · AI 语义");
    expect(html).toContain("自动绑定依据：符号名完全匹配 · 98%");
    expect(html).toContain("自动绑定依据：AI 语义推荐匹配 · 75%");
    expect(html).toContain("待确认推荐:");
    expect(html).toContain("其中 AI 语义绑定");

    // 手工选地址：没绑过的点位在前，已经绑给别的信号的排在最后并注明绑给了谁
    const pending = addressSelect("ST01_FeedCyl_CmdA");
    const freeGroup = pending.indexOf("未绑定（优先）");
    const takenGroup = pending.indexOf("已绑定给其它信号");
    expect(freeGroup).toBeGreaterThan(-1);
    expect(takenGroup).toBeGreaterThan(freeGroup);
    expect(pending.indexOf("%Q0.0 · FeedCyl_CmdA")).toBeGreaterThan(freeGroup);
    expect(pending.indexOf("%Q0.0 · FeedCyl_CmdA")).toBeLessThan(takenGroup);
    expect(pending).toContain("%Q0.2 · FeedCyl_CmdB");
    expect(pending).toContain("%Q0.1 · Zyl1_Schutz（已绑定给 ST01_CylLock）");
    expect(pending).not.toContain("FeedCyl_AtA");

    // 本信号自己绑的地址不算被别人占用，仍排在前面；没有同方向的已占用点位就不出第二组
    const own = addressSelect("ST01_FeedCyl_AtA");
    expect(own.indexOf("%I0.0 · FeedCyl_AtA")).toBeGreaterThan(own.indexOf("未绑定（优先）"));
    expect(own).not.toContain("已绑定给其它信号");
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

    const renderDelivery = (record: BlueprintRecord) => renderToStaticMarkup(
      <BlueprintStepDelivery
        project={record}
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

    const empty = renderDelivery({ ...project, spec_hash: "", af_manifest: undefined });
    expect(empty).toContain("还没有可验证的蓝图");
    expect(empty).not.toContain("0 违规");
    const missing = renderDelivery({ ...project, af_manifest: undefined });
    expect(missing).toContain("暂无检查结果");
    expect(missing).not.toContain("0 违规");
    const html = renderDelivery(project);
    expect(html).toContain("AF V3.0 ([uu][ee][t])");
    expect(html).toContain("0 违规 · 通过");
    expect(html.match(/4\/4 已绑定/g)).toHaveLength(2);
    expect(html).not.toContain("逻辑 IO 待绑定");
    expect(html).toContain("生成博途 V19 工程 (.zap19)");
    expect(html).toContain("导出 CODESYS V3.5 (L1)");
    expect(html).toContain("硬件与平台绑定");
    expect(html).toContain("硬件 Fit Gate");
    expect(html).toContain("资源与恢复");
    expect(html).toContain("设备能力");
  });

  it("preserves unsaved IO binding drafts when onApplyBindings returns false (H-G4)", async () => {
    const clearDrafts = vi.fn();
    const pending = [{ signal: "ST01_Sig", address: "%I0.0", tag_name: "SigA" }];

    const failed = await saveBindingDrafts(pending, false, vi.fn(async () => false), clearDrafts);
    expect(failed).toBe(false);
    expect(clearDrafts).not.toHaveBeenCalled();

    const succeeded = await saveBindingDrafts(pending, false, vi.fn(async () => true), clearDrafts);
    expect(succeeded).toBe(true);
    expect(clearDrafts).toHaveBeenCalledTimes(1);
  });
});
