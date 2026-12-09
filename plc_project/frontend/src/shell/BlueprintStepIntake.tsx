import { useState } from "react";
import type {
  BlueprintAnalysis,
  DocKind,
  DocumentListPayload,
  IntakeSession,
  LlmStatus,
  ProjectDocument,
} from "../state/stationWorkspace";

const DOMAIN_LABEL: Record<string, string> = {
  architecture: "架构与调度",
  stations: "物理工位",
  devices: "共享驱动与 ID",
  safety: "安全与异常",
  interfaces: "外部接口",
};

export const CRAFT_PRESETS: { id: string; title: string; prompt: string }[] = [
  {
    id: "process_workstations",
    title: "调度节点 + 物理工位（同型工位多实例）",
    prompt:
      "调度节点负责协调所有工位。工具休息工位1、工具休息工位2、工具休息工位3 各有保护气缸（双电控）和工具在位传感器；换电位有换电完成反馈传感器。",
  },
  {
    id: "single_4dev",
    title: "单站多设备（气缸+视觉+传送带+光电）",
    prompt: "ST01 主工位包括上料气缸、视觉拍照、传送带和光电传感器，检测到物料到位后夹紧并拍照检测，传送带出料。",
  },
  {
    id: "multi_em_stop",
    title: "双站多EM安全停机（上料站+加工站）",
    prompt: "上料站配有上料气缸和光电传感器；加工站配有拧紧机和伺服定位轴，安全门断开触发受控停止。",
  },
  {
    id: "three_station_line",
    title: "三工位流水线交接",
    prompt: "上料站发出就绪请求后，加工站拧紧并回执，下料站输送带接料出站。",
  },
];

const DOC_KIND_LABEL: Record<string, string> = {
  auto: "自动识别",
  io_excel: "Excel IO 分配表",
  tia_pdf: "博途导出 PDF",
  host_comm: "上位机通信表",
  db_scl: "DB 源文件 (.scl/.db)",
};

const DRIVER_LABEL: Record<string, string> = {
  actuator_2pos: "双电控气缸",
  valve_1sol: "单电控电磁阀",
  motor_dol: "输送电机",
  digital_sensor: "数字传感器",
  analog_in: "模拟量输入",
  servo_axis: "伺服定位轴",
  process_device: "工艺检测设备",
  robot_job: "工业机器人",
};

/** 分析预览顶上的结构说明：调度节点只发请求、等回执，几类物理工位各有步序，共几个实例。 */
export function structureSummary(
  analysis: Pick<BlueprintAnalysis, "structure"> & Partial<Pick<BlueprintAnalysis, "process" | "stations" | "calls">>,
): string {
  if (analysis.structure !== "process") return "";
  const types = analysis.stations || [];
  const instances = types.reduce((sum, st) => sum + (st.instances?.length ?? 0), 0);
  return (
    `结构：调度节点${analysis.process?.name ? `「${analysis.process.name}」` : ""}只发请求、等回执；` +
    `${types.length} 类物理工位各有自己的步序，共 ${instances} 个实例；` +
    `调度节点依次发出 ${(analysis.calls || []).length} 次请求。`
  );
}

export interface BlueprintStepIntakeProps {
  prompt: string;
  onPromptChange: (value: string) => void;
  answers: Record<string, string>;
  onSelectAnswer: (clarificationId: string, optionId: string) => void;
  analysis: BlueprintAnalysis | null;
  documents: ProjectDocument[];
  facts: DocumentListPayload["facts"] | null;
  busy: boolean;
  hasBlueprint: boolean;
  llmStatus?: LlmStatus | null;
  intakeSession?: IntakeSession | null;
  onIntakeTurn?: (message: string, selectedOptions?: Record<string, string>) => Promise<void>;
  onResetIntake?: () => Promise<void>;
  onRefreshLlm?: () => Promise<void>;
  onAnalyze: () => Promise<void>;
  onGenerate: () => Promise<void>;
  onUploadDocument: (file: File, docKind: DocKind) => Promise<void>;
  onDeleteDocument: (docId: string) => Promise<void>;
  onGoStep: (step: "blueprint" | "binding") => void;
}

export function BlueprintStepIntake({
  prompt,
  onPromptChange,
  answers,
  onSelectAnswer,
  analysis,
  documents,
  facts,
  busy,
  hasBlueprint,
  llmStatus,
  intakeSession,
  onIntakeTurn,
  onResetIntake,
  onRefreshLlm,
  onAnalyze,
  onGenerate,
  onUploadDocument,
  onDeleteDocument,
  onGoStep,
}: BlueprintStepIntakeProps) {
  const [docKind, setDocKind] = useState<DocKind>("auto");
  const [dragOver, setDragOver] = useState(false);

  const llmUnconfigured = Boolean(llmStatus && !llmStatus.configured);
  const interviewMode = Boolean(onIntakeTurn || intakeSession);
  const blockingGaps = intakeSession?.blocking_gaps ?? [];
  const assumptions = intakeSession?.assumptions ?? [];
  const canGenerate = interviewMode
    ? !llmUnconfigured && Boolean(intakeSession?.ready_to_generate) && blockingGaps.length === 0
    : !llmUnconfigured && Boolean(prompt.trim());

  const ioCount = facts?.io_entries?.length ?? 0;
  const hostCount = facts?.host_comm?.length ?? 0;
  const dbCount = facts?.db_blocks?.length ?? 0;
  // IO 表里没有被采用的变量（%M 中间变量等）：单独报数，不进物理 IO 点位。
  const nonIoCount = documents.reduce((sum, doc) => sum + (doc.stats.non_io_count ?? 0), 0);
  const collisions = facts?.collisions ?? [];

  const handleFileList = async (files: FileList | null) => {
    if (!files || !files.length) return;
    for (const file of Array.from(files)) {
      await onUploadDocument(file, docKind);
    }
  };

  return (
    <section className="bp-intake-grid" aria-label="步骤 1：需求与资料">
      {/* Left Card: NL Craft Description + Stage 1 Preview + Clarifications */}
      <div className="bp-card">
        <div className="bp-card__header">
          <div>
            <span className="bp-eyebrow">STEP 1 · 工艺需求与结构预演</span>
            <h2>用自然语言描述产线工艺，AI 自动转译为 AF V3.0 逻辑约束</h2>
          </div>
          {hasBlueprint && (
            <button type="button" onClick={() => onGoStep("blueprint")}>
              查看当前蓝图 →
            </button>
          )}
        </div>

        <div className="bp-presets" aria-label="常用工艺模板">
          <span className="bp-presets__label">快速示例：</span>
          {CRAFT_PRESETS.map((preset) => (
            <button
              key={preset.id}
              type="button"
              className="bp-chip-btn"
              disabled={busy}
              onClick={() => onPromptChange(preset.prompt)}
            >
              {preset.title}
            </button>
          ))}
        </div>

        {llmUnconfigured && (
          <div className="bp-llm-guide" role="alert" style={{ margin: "0 0 10px" }}>
            <div className="bp-llm-guide__head">
              <strong>需要配置 LLM 才能进行工艺引导与蓝图理解</strong>
              {onRefreshLlm && (
                <button type="button" className="bp-chip-btn" disabled={busy} onClick={() => void onRefreshLlm()}>
                  重新检测 LLM
                </button>
              )}
            </div>
            <p className="bp-muted" style={{ margin: 0 }}>
              {llmStatus?.reason || "请设置环境变量 DEEPSEEK_API_KEY 或 PLC_LLM_BASE_URL / PLC_LLM_API_KEY / PLC_LLM_MODEL。"}
            </p>
          </div>
        )}

        {intakeSession && (
          <div className="bp-domain-strip" aria-label="工艺完备度">
            <span className="bp-pill bp-pill--accent">
              完备度 {intakeSession.completeness_pct}%
            </span>
            {Object.entries(intakeSession.domain_status || {}).map(([dom, st]) => (
              <span
                key={dom}
                className={`bp-domain-pill ${st === "complete" ? "is-complete" : st === "assumed" ? "is-assumed" : ""}`}
              >
                {DOMAIN_LABEL[dom] || dom}
              </span>
            ))}
          </div>
        )}

        {(intakeSession?.messages || []).length > 0 && (
          <div className="bp-intake-chat" aria-label="多轮工艺引导对话">
            {(intakeSession?.messages || []).map((msg, idx) => (
              <div
                key={idx}
                className={`bp-intake-msg ${msg.role === "user" ? "is-user" : "is-assistant"}`}
              >
                <strong>{msg.role === "user" ? "工程师" : "AI 工艺顾问"}：</strong>
                <span>{msg.content}</span>
              </div>
            ))}
          </div>
        )}

        {blockingGaps.length > 0 && (
          <div className="bp-clarify-list" aria-label="待细化的关键工艺逻辑">
            {blockingGaps.map((gap) => (
              <div key={gap.id} className="bp-gap-card">
                <p>[{DOMAIN_LABEL[gap.domain] || gap.domain}] {gap.question}</p>
                {gap.reason && <div className="bp-muted" style={{ marginBottom: 6 }}>{gap.reason}</div>}
                {gap.options.length > 0 && (
                  <div className="bp-clarify-options">
                    {gap.options.map((opt) => (
                      <button
                        key={opt.id}
                        type="button"
                        className="bp-opt-btn"
                        disabled={busy || llmUnconfigured}
                        onClick={() => void onIntakeTurn?.("", { [gap.id]: opt.value })}
                      >
                        <strong>{opt.label}</strong>
                        <span>{opt.value}</span>
                      </button>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}

        {assumptions.length > 0 && (
          <div className="bp-mini-card" style={{ marginTop: 8 }}>
            <div className="bp-mini-card__head">
              <strong>已记录的非阻塞显式假设（生成后仍可补充修改）</strong>
            </div>
            <div className="bp-chip-row">
              {assumptions.map((asm) => (
                <span key={asm.id} className="bp-badge">
                  {asm.label}
                </span>
              ))}
            </div>
          </div>
        )}

        <label className="bp-field" style={{ marginTop: 8 }}>
          <span>{intakeSession?.turn_count ? "继续补充工艺细节或回答上述问题" : "工艺流程与执行元件描述"}</span>
          <textarea
            rows={4}
            value={prompt}
            disabled={busy}
            placeholder="例如：调度节点负责协调所有工位；工具位1、工具位2、工具位3 各有保护气缸和工具在位传感器。也可以先只写主要工序，由 LLM 引导补全..."
            onChange={(e) => onPromptChange(e.target.value)}
          />
        </label>

        <div className="bp-card__actions">
          {onIntakeTurn ? (
            <>
              <button
                type="button"
                disabled={busy || llmUnconfigured || !prompt.trim()}
                onClick={() => void onIntakeTurn(prompt)}
              >
                {busy
                  ? "引导理解中..."
                  : intakeSession?.turn_count
                    ? "发送补充并继续细化"
                    : "1. 开始 LLM 引导细化"}
              </button>
              {onResetIntake && (intakeSession?.turn_count ?? 0) > 0 && (
                <button type="button" disabled={busy} onClick={() => void onResetIntake()}>
                  重置访谈
                </button>
              )}
            </>
          ) : (
            <button
              type="button"
              disabled={busy || !prompt.trim()}
              onClick={() => void onAnalyze()}
            >
              {busy ? "分析中..." : "1. 分析工艺需求"}
            </button>
          )}
          <button
            type="button"
            className="bp-primary"
            disabled={busy || !canGenerate}
            title={
              llmUnconfigured
                ? "请先配置 LLM"
                : blockingGaps.length > 0
                  ? "请先完成上述关键工艺逻辑确认"
                  : !intakeSession?.ready_to_generate && interviewMode
                    ? "请先通过 LLM 引导确认必要工艺细节"
                    : undefined
            }
            onClick={() => void onGenerate()}
          >
            {busy ? "生成与校验中..." : onIntakeTurn ? "2. 确认逻辑并生成 AF V3.0 蓝图" : "2. 一键生成 AF V3.0 蓝图"}
          </button>
        </div>

        {analysis && (
          <div className="bp-analysis-box">
            <div className="bp-analysis-box__top">
              <strong>工艺解析预览</strong>
              <span className="bp-pill bp-pill--ok">
                AF V{analysis.af_version} · {analysis.source === "llm" ? "AI+规则" : "确定性引擎"}
              </span>
            </div>
            <p className="bp-muted">{analysis.project_summary}</p>
            {analysis.structure === "process" && (
              <p className="bp-sub-notice" data-structure="process">
                {structureSummary(analysis)}
              </p>
            )}

            <div className="bp-station-list">
              {analysis.structure === "process" && (
                <article className="bp-mini-card" data-node-role="process">
                  <div className="bp-mini-card__head">
                    <strong>调度节点 · {analysis.process?.name || "单元调度"}</strong>
                    <span className="bp-mono-tag">工位 0 · 只经端口协调</span>
                  </div>
                  <p className="bp-muted">
                    依次请求：
                    {(analysis.calls || []).map((call) => call.title).join(" → ") || "（没有可请求的服务）"}
                  </p>
                </article>
              )}
              {(analysis.stations || []).map((st) => (
                <article key={st.id} className="bp-mini-card">
                  <div className="bp-mini-card__head">
                    <strong>
                      {st.id} · {st.name}
                    </strong>
                    <span className="bp-mono-tag">
                      {st.unit} / EM{st.em_index ?? "自动"}
                      {st.stop_step ? ` · Stop:${st.stop_step}` : ""}
                    </span>
                  </div>
                  {(st.instances || []).length > 0 && (
                    <div className="bp-chip-row">
                      {(st.instances || []).map((inst) => (
                        <span key={inst.id} className="bp-badge">
                          {inst.id} · 工位 {inst.number} · {inst.name}
                        </span>
                      ))}
                    </div>
                  )}
                  <div className="bp-chip-row">
                    {(st.devices || []).map((dev) => (
                      <span key={dev.id} className="bp-badge">
                        {dev.label} ({DRIVER_LABEL[dev.driver] || dev.driver})
                      </span>
                    ))}
                  </div>
                  {(st.services || []).length > 0 && (
                    <div className="bp-chip-row">
                      <span className="bp-muted">服务：</span>
                      {(st.services || []).map((svc) => (
                        <span key={svc.key} className="bp-badge">
                          {svc.title}
                        </span>
                      ))}
                    </div>
                  )}
                </article>
              ))}
            </div>

            {(analysis.device_preview || []).length > 0 && (
              <div className="bp-mini-card">
                <div className="bp-mini-card__head">
                  <strong>物理设备唯一编号与位置分配</strong>
                  <span className="bp-mono-tag">{(analysis.device_preview || []).length} 台设备实例</span>
                </div>
                <div className="bp-chip-row">
                  {(analysis.device_preview || []).map((item) => (
                    <span key={item.device_id} className="bp-badge" title={`${item.station_name} · ${item.device}`}>
                      <code>{item.device_id}</code> · {item.label} @ {item.location}
                    </span>
                  ))}
                </div>
              </div>
            )}

            {(analysis.matched_io_preview || []).length > 0 && (
              <div className="bp-sub-notice">
                已从上传资料预匹配 <strong>{(analysis.matched_io_preview || []).length}</strong> 条物理 IO 点位，生成蓝图时将自动绑定至{" "}
                <code>IoMapping</code> 与 <code>PLC_IO.xml</code>。
              </div>
            )}

            {(analysis.clarifications || []).length > 0 && (
              <div className="bp-clarify-list">
                <h3>请确认以下关键工程策略（点击即更新预览）</h3>
                {(analysis.clarifications || []).map((item) => (
                  <div key={item.id} className="bp-clarify-item">
                    <p>{item.question}</p>
                    <div className="bp-clarify-options">
                      {item.options.map((opt) => {
                        const selected = (answers[item.id] ?? item.default) === opt.id;
                        return (
                          <button
                            key={opt.id}
                            type="button"
                            className={selected ? "bp-opt-btn is-selected" : "bp-opt-btn"}
                            disabled={busy}
                            onClick={() => onSelectAnswer(item.id, opt.id)}
                          >
                            <strong>{opt.label}</strong>
                            {opt.description && <span>{opt.description}</span>}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Right Card: Engineering Documents Dropzone & Provenance Facts */}
      <div className="bp-card">
        <div className="bp-card__header">
          <div>
            <span className="bp-eyebrow">STEP 1 · 工程资料解析</span>
            <h2>上传表格、博途 PDF 与上位机通信表</h2>
          </div>
          {ioCount > 0 && (
            <button type="button" onClick={() => onGoStep("binding")}>
              去绑定点位 ({ioCount}) →
            </button>
          )}
        </div>

        <div className="bp-doc-controls">
          <label className="bp-field" style={{ flex: 1 }}>
            <span>资料类型</span>
            <select
              value={docKind}
              disabled={busy}
              onChange={(e) => setDocKind(e.target.value as DocKind)}
            >
              <option value="auto">自动识别类型（推荐）</option>
              <option value="io_excel">Excel / CSV IO 点表</option>
              <option value="tia_pdf">博途导出 PDF（变量表 / DB块）</option>
              <option value="host_comm">上位机通信表（DB_Host）</option>
              <option value="db_scl">TIA DB 源文件 (.scl/.db)</option>
            </select>
          </label>
        </div>

        <div
          className={dragOver ? "bp-dropzone is-over" : "bp-dropzone"}
          onDragOver={(e) => {
            e.preventDefault();
            setDragOver(true);
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDragOver(false);
            void handleFileList(e.dataTransfer.files);
          }}
        >
          <p>
            <strong>拖拽文件到此处，或点击下方按钮选择资料</strong>
          </p>
          <p className="bp-muted">
            支持 <code>.xlsx / .xlsm / .csv / .pdf / .scl / .db</code> · 所有物理地址须源自已解析资料，禁止捏造
          </p>
          <label className="bp-file-button bp-primary" style={{ marginTop: "8px" }}>
            选择资料文件上传
            <input
              type="file"
              accept=".xlsx,.xlsm,.csv,.pdf,.scl,.db,.txt"
              multiple
              disabled={busy}
              onChange={(e) => {
                void handleFileList(e.target.files);
                e.target.value = "";
              }}
            />
          </label>
        </div>

        <div className="bp-kpi-strip" aria-label="资料提取摘要">
          <div className="bp-kpi">
            <span>解析文档</span>
            <strong>{documents.length}</strong>
          </div>
          <div className="bp-kpi">
            <span>物理 IO 点位</span>
            <strong>{ioCount}</strong>
          </div>
          <div className="bp-kpi">
            <span>非 IO 变量 · 未采用</span>
            <strong>{nonIoCount}</strong>
          </div>
          <div className="bp-kpi">
            <span>上位机字段</span>
            <strong>{hostCount}</strong>
          </div>
          <div className="bp-kpi">
            <span>DB 契约</span>
            <strong>{dbCount}</strong>
          </div>
        </div>

        {collisions.length > 0 && (
          <div className="bp-alert-banner" role="alert">
            发现 {collisions.length} 处跨文件地址/偏移冲突，请核查资料后重新上传。
          </div>
        )}

        <div className="bp-doc-list">
          {documents.length === 0 ? (
            <div className="bp-empty-inline">
              暂未上传资料。您也可以先生成逻辑蓝图，再于第 ③ 步上传 IO 表完成地址绑定。
            </div>
          ) : (
            documents.map((doc) => (
              <div key={doc.id} className="bp-doc-item">
                <div>
                  <strong>{doc.filename}</strong>
                  <div className="bp-doc-item__meta">
                    <span className="bp-badge">{DOC_KIND_LABEL[doc.doc_kind] || doc.doc_kind}</span>
                    {doc.stats.io_count > 0 && <span>IO 变量 {doc.stats.io_count} 个</span>}
                    {(doc.stats.non_io_count ?? 0) > 0 && (
                      <span>非 IO 变量 {doc.stats.non_io_count} 个 · 未采用</span>
                    )}
                    {doc.stats.host_comm_count > 0 && <span>上位机字段 {doc.stats.host_comm_count} 个</span>}
                    {doc.stats.db_count > 0 && <span>DB 契约 {doc.stats.db_count} 个</span>}
                  </div>
                  {(doc.warnings || []).map((warning) => (
                    <div key={warning} className="bp-doc-item__warning">
                      {warning}
                    </div>
                  ))}
                </div>
                <button
                  type="button"
                  className="bp-danger-ghost"
                  disabled={busy}
                  onClick={() => void onDeleteDocument(doc.id)}
                >
                  移除
                </button>
              </div>
            ))
          )}
        </div>
      </div>
    </section>
  );
}
