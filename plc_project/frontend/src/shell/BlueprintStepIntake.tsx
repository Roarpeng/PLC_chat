import { useEffect, useRef, useState } from "react";
import { intakeNames, intakeText } from "./stationLabels";
import {CoordinationCard} from "./Coordination";
import { CraftDraftBoard } from "./CraftDraftBoard";
import { IntakeGapList } from "./IntakeGapList";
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
    id: "power_tool_test_cell",
    title: "电动工具测试(KUKA+双休息位)",
    prompt:
      "电动工具自动化测试单元，由1个KUKA机器臂、2个工具休息工位、1台作业测试设备和1个上位机构成。上位机发送任务，工具休息工位只按标准互斥取放控制状态与Allow信号；KUKA专职移动并搬运指定任务工具执行自动化测试作业，完成后放回原休息工位。",
  },
  {
    id: "process_workstations",
    title: "多工具位调度",
    prompt:
      "调度节点负责协调所有工位。工具休息工位1、工具休息工位2、工具休息工位3 各有保护气缸（双电控）和工具在位传感器；换电位有换电完成反馈传感器。",
  },
  {
    id: "single_4dev",
    title: "单站视觉检测",
    prompt: "ST01 主工位包括上料气缸、视觉拍照、传送带和光电传感器，检测到物料到位后夹紧并拍照检测，传送带出料。",
  },
  {
    id: "multi_em_stop",
    title: "双站受控停机",
    prompt: "上料站配有上料气缸和光电传感器；加工站配有拧紧机和伺服定位轴，安全门断开触发受控停止。",
  },
  {
    id: "three_station_line",
    title: "三工位流水线交接",
    prompt: "上料站发出就绪请求后，加工站拧紧并回执，下料站输送带接料出站。",
  },
];

export function appendExample(value: string, example: string) {
  const current = value.trim();
  if (!current || CRAFT_PRESETS.some(preset => preset.prompt === current)) return example;
  return current.includes(example) ? value : value.trimEnd() + "\n" + example;
}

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
  onTransfer?: () => void;
  coordinationInput?:React.ReactNode;
  onUploadDocument: (files: File[], docKind: DocKind) => Promise<void>;
  onDeleteDocument: (docId: string) => Promise<void>;
  onGoStep: (step: "blueprint" | "binding") => void;
  onSkipToBuilder?: () => void;
  onDraftCommitted?: (specHash: string) => Promise<void> | void;
  onIntakeSessionChange?: (session: IntakeSession) => void;
  onError?: (message: string) => void;
  error?: string;
  confirmedRule?: string;
  onConfirmRule?: (rule: string) => void;
  /** 工作台模式下对话由右侧 Chat 栏承载，左侧仅保留结构预览、生成按钮与资料池。 */
  chatDocked?: boolean;
  autoApplyFlowTemplates?: boolean;
  onAutoApplyFlowTemplatesChange?: (value: boolean) => void;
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
  onTransfer,coordinationInput,
  onUploadDocument,
  onDeleteDocument,
  onGoStep,
  onSkipToBuilder,
  onDraftCommitted,
  onIntakeSessionChange,
  onError,
  error: externalError,
  confirmedRule: controlledConfirmedRule,
  onConfirmRule,
  chatDocked = false,
  autoApplyFlowTemplates = true,
  onAutoApplyFlowTemplatesChange,
}: BlueprintStepIntakeProps) {
  const [docKind, setDocKind] = useState<DocKind>("auto");
  const [dragOver, setDragOver] = useState(false);
  const [showOriginal, setShowOriginal] = useState(false);
  const [inlineError, setInlineError] = useState("");
  const [localDraftSession, setLocalDraftSession] = useState<IntakeSession | null>(null);
  const effectiveSession = localDraftSession && localDraftSession.session_id === intakeSession?.session_id
    ? localDraftSession
    : intakeSession;
  useEffect(() => {
    setLocalDraftSession(null);
  }, [intakeSession?.updated_at]);
  const transcript = useRef<HTMLDivElement>(null);
  const names = intakeNames(analysis, intakeSession);
  const explain = (value: string) => showOriginal ? value : intakeText(value, names);
  useEffect(() => {
    const list = transcript.current;
    if (list) list.scrollTop = list.scrollHeight;
  }, [intakeSession?.messages?.length, intakeSession?.project_id]);

  const llmUnconfigured = Boolean(llmStatus && !llmStatus.configured);
  const interviewMode = Boolean(onIntakeTurn || intakeSession);
  const blockingGaps = intakeSession?.blocking_gaps ?? [];
  const assumptions = intakeSession?.assumptions ?? [];
  const [localConfirmedRule, setLocalConfirmedRule] = useState("");
  const confirmedRule = controlledConfirmedRule ?? localConfirmedRule;
  const confirmRule = onConfirmRule ?? setLocalConfirmedRule;
  const activeRule = analysis?.coordination ? JSON.stringify(analysis.coordination) : "";
  const shownError = inlineError || externalError || "";
  const canGenerate = interviewMode
    ? !prompt.trim() && Boolean(intakeSession?.ready_to_generate) && blockingGaps.length === 0
    : Boolean(prompt.trim());

  const ioCount = facts?.io_entries?.length ?? 0;
  const hostCount = facts?.host_comm?.length ?? 0;
  const dbCount = facts?.db_blocks?.length ?? 0;
  // IO 表里没有被采用的变量（%M 中间变量等）：单独报数，不进物理 IO 点位。
  const nonIoCount = documents.reduce((sum, doc) => sum + (doc.stats.non_io_count ?? 0), 0);
  const collisions = facts?.collisions ?? [];

  const handleFileList = async (files: FileList | null) => {
    if (busy || !files || !files.length) return;
    await onUploadDocument(Array.from(files), docKind);
  };

  return (
    <section className="bp-intake-grid" aria-label="步骤 1：需求与资料">
      {/* Left Card: NL Craft Description (standalone) or Craft Preview + Generate (docked) */}
      <div className="bp-card">
        <div className="bp-card__header">
          <div>
            <span className="bp-eyebrow">01　工艺</span>
            <h2>{chatDocked ? "工艺结构预览与生成" : intakeSession?.turn_count ? "核对设备与动作" : "设备怎样协作？"}</h2>
          </div>
          <div className="bp-card__actions">
            {hasBlueprint && (
              <button type="button" onClick={() => onGoStep("blueprint")}>
                查看当前蓝图 →
              </button>
            )}
            {!hasBlueprint && onSkipToBuilder && (
              <button type="button" className="bp-chip-btn" disabled={busy} onClick={onSkipToBuilder}>
                跳过访谈，直接搭建工位 →
              </button>
            )}
          </div>
        </div>

        {!chatDocked && (
          <div className="bp-presets" aria-label="常用工艺模板">
            <span className="bp-presets__label">参考工艺</span>
            {CRAFT_PRESETS.map((preset) => (
              <button
                key={preset.id}
                type="button"
                className="bp-chip-btn"
                disabled={busy}
                aria-pressed={prompt === preset.prompt}
                onClick={() => onPromptChange(appendExample(prompt, preset.prompt))}
              >
                {preset.title}
              </button>
            ))}
          </div>
        )}

        {llmUnconfigured && (
          <div className="bp-llm-guide" role="status" style={{ margin: "0 0 10px" }}>
            <div className="bp-llm-guide__head">
              <strong>
                <span className="bp-pill bp-pill--accent" style={{ marginRight: 8 }}>离线规则模式</span>
                已启用本地确定性工艺引擎（连接模型后即可分析工艺语义增强，离线也可直接梳理并生成蓝图）
              </strong>
              {onRefreshLlm && (
                <button type="button" className="bp-chip-btn" disabled={busy} onClick={() => void onRefreshLlm()}>
                  重新检测
                </button>
              )}
            </div>
            <details className="bp-muted"><summary>可选：配置外部 LLM</summary>
              {llmStatus?.reason || "设置环境变量 DEEPSEEK_API_KEY 或 PLC_LLM_BASE_URL / PLC_LLM_API_KEY / PLC_LLM_MODEL 后可启用 AI 语义增强。"}
            </details>
          </div>
        )}

        {intakeSession && (
          <div className="bp-domain-strip" aria-label="工艺完备度">
            <span className="bp-pill bp-pill--accent">
              已梳理 {intakeSession.completeness_pct}%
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

        {shownError && (
          <div className="bp-error" role="alert" style={{ marginBottom: 10 }}>
            <div className="bp-error__main">
              <span>{shownError}</span>
              <button type="button" onClick={() => setInlineError("")} aria-label="关闭错误">
                ×
              </button>
            </div>
          </div>
        )}

        {effectiveSession?.craft_draft && (
          <CraftDraftBoard
            projectId={effectiveSession.project_id}
            draft={effectiveSession.craft_draft}
            busy={busy}
            onSessionChange={(next) => {
              setInlineError("");
              setLocalDraftSession(next);
              onIntakeSessionChange?.(next);
            }}
            onDraftCommitted={onDraftCommitted}
            onError={(msg) => {
              setInlineError(msg);
              onError?.(msg);
            }}
          />
        )}

        {(names.size > 0 || (!chatDocked && (intakeSession?.messages?.length || blockingGaps.length > 0))) && (
          <section className="bp-station-guide" aria-label="工位名称与编号">
            <div className="bp-split-line">
              <strong>{names.size ? "工位对照" : "工艺对话"}</strong>
              <button type="button" aria-pressed={showOriginal} onClick={() => setShowOriginal(value => !value)}>
                {showOriginal ? "按名称阅读" : "查看原文"}
              </button>
            </div>
            {names.size > 0 && <div className="bp-guide-items">
              {Array.from(names, ([id, name]) => (
                <span key={id}>{name} <code>{id}</code></span>
              ))}
            </div>}
          </section>
        )}
        {!chatDocked && (intakeSession?.messages || []).length > 0 && (
          <div className="bp-intake-chat" aria-label="多轮工艺引导对话" ref={transcript}>
            {(intakeSession?.messages || []).map((msg, idx) => (
              <div
                key={idx}
                className={`bp-intake-msg ${msg.role === "user" ? "is-user" : "is-assistant"}`}
              >
                <strong>{msg.role === "user" ? "你" : "工艺助手"}</strong>
                <span>{explain(msg.content)}</span>
              </div>
            ))}
          </div>
        )}

        {!chatDocked && blockingGaps.length > 0 && (
          <IntakeGapList
            gaps={blockingGaps}
            busy={busy}
            llmUnconfigured={llmUnconfigured}
            domainLabel={DOMAIN_LABEL}
            explain={explain}
            onSubmit={(msg, opts) => void onIntakeTurn?.(msg, opts)}
            turnCount={intakeSession?.turn_count}
            turnBudget={intakeSession?.turn_budget}
            interviewMode={intakeSession?.interview_mode}
          />
        )}

        {!chatDocked && assumptions.length > 0 && (
          <div className="bp-mini-card" style={{ marginTop: 8 }}>
            <div className="bp-mini-card__head">
              <strong>暂定条件 · 可在蓝图中调整</strong>
            </div>
            <div className="bp-chip-row">
              {assumptions.map((asm) => (
                <span key={asm.id} className="bp-badge">
                  {explain(asm.label)}
                </span>
              ))}
            </div>
          </div>
        )}

        {!chatDocked && (
          <label className="bp-field" style={{ marginTop: 8 }}>
            <span>{intakeSession?.turn_count ? "补充说明" : "工艺描述"}</span>
            <textarea
              rows={4}
              value={prompt}
              disabled={busy}
              placeholder="例如，上料站检测到工件后夹紧，收到加工站的就绪信号后再移交。"
              onKeyDown={e => {
                if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && !e.nativeEvent.isComposing &&
                    onIntakeTurn && prompt.trim() && !busy) {
                  e.preventDefault();
                  void onIntakeTurn(prompt);
                }
              }}
              onChange={(e) => onPromptChange(e.target.value)}
            />
          </label>
        )}

        {chatDocked && !analysis && (
          <div className="bp-empty-inline">
            请在右侧「初始化工艺访谈」描述设备与动作流程，或先在右侧资料区上传 IO 点表与通信表。梳理就绪后即可在下方生成蓝图。
          </div>
        )}

        {coordinationInput}
        {analysis?.coordination&&<>
           <CoordinationCard policy={analysis.coordination}/>
           <label><input type="checkbox" checked={activeRule===confirmedRule} onChange={e=>confirmRule(e.target.checked?activeRule:"")}/> 我已核对互斥区、优先级、释放条件与复核复位策略</label>
        </>}
        {onTransfer && !hasBlueprint && !documents.length && !intakeSession?.turn_count && <details>
          <summary>只验证两站交接</summary>
          <p>例如「上料站发出就绪请求后，加工站接收并回执」。启动上升沿发起请求，收到应答后撤销，双方复位后再接单。包含设备动作或异常分支时请使用工艺分析。</p>
          <button type="button" disabled={busy||!prompt.trim()} onClick={onTransfer}>预览双站交接</button>
        </details>}
        {interviewMode && <div className="bp-progress-note" role="status">
          {prompt.trim() ? (chatDocked ? "请先在右侧发送当前描述，再生成蓝图。" : "Ctrl + Enter 发送描述，分析后再生成蓝图。") :
            canGenerate ? "关键条件已明确，可以生成蓝图。" :
            blockingGaps.length ? `还有 ${blockingGaps.length} 项需要确认。${chatDocked ? "请在右侧选择或补充说明。" : "请选择上方选项或补充说明。"}` :
            "先在右侧说明有哪些设备、动作顺序和完成条件。"}
        </div>}
        {onAutoApplyFlowTemplatesChange && (
          <label className="bp-toggle-inline" style={{ marginBottom: 8 }}>
            <input
              type="checkbox"
              disabled={busy}
              checked={autoApplyFlowTemplates}
              onChange={(e) => onAutoApplyFlowTemplatesChange(e.target.checked)}
            />
            <span>自动为取放 / 休息工位植入标准 00–70 取放流程模板（STD-PICK / STD-PLACE）</span>
          </label>
        )}
        <div className="bp-card__actions">
          {!chatDocked && (onIntakeTurn ? (
            <>
              <button
                type="button"
                disabled={busy || !prompt.trim()}
                onClick={() => void onIntakeTurn(prompt)}
              >
                {busy
                  ? "处理中…"
                  : intakeSession?.turn_count
                    ? "发送补充"
                    : "分析工艺"}
              </button>
              {onResetIntake && (intakeSession?.turn_count ?? 0) > 0 && (
                <button type="button" disabled={busy} onClick={() => void onResetIntake()}>
                  重新梳理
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
          ))}
          <button
            type="button"
            className="bp-primary"
            disabled={busy || !canGenerate || !!activeRule&&activeRule!==confirmedRule}
            title={
              blockingGaps.length > 0
                ? "请先完成上述关键工艺逻辑确认"
                : !intakeSession?.ready_to_generate && interviewMode
                  ? "请先确认必要工艺细节"
                  : undefined
            }
            onClick={() => void onGenerate()}
          >
            {hasBlueprint ? "重新生成蓝图" : "生成蓝图"}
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
            <p className="bp-muted">{explain(analysis.project_summary)}</p>
            {analysis.structure === "process" && (
              <p className="bp-sub-notice" data-structure="process">
                {analysis.routes?.length ? analysis.routes.length === 1 ? "按工艺顺序执行一条路径" :
                  `根据上位机${analysis.selector === "ToolNo" ? "工具号" : "作业号"}选择一条路径。未选中的工位保持空闲。`
                  : structureSummary(analysis)}
              </p>
            )}

            <div className="bp-station-list">
              {analysis.structure === "process" && (
                <article className="bp-mini-card" data-node-role="process">
                  <div className="bp-mini-card__head">
                    <strong>{analysis.process?.name || "单元调度"}（{analysis.process?.id || "ST00"}）</strong>
                    <span className="bp-mono-tag">协调各工位</span>
                  </div>
                  {analysis.routes?.length ? analysis.routes.map((route, idx) => (
                    <details key={route.key ?? idx} open={!idx}>
                      <summary>{route.key == null ? "执行顺序" : `任务选择值 ${route.key}`} · {route.calls.length} 项操作</summary>
                      <ol>{route.calls.map((call, i) => <li key={i}>{call.title}</li>)}</ol>
                    </details>
                  )) : <p className="bp-muted">
                    依次请求：{(analysis.calls || []).map((call) => explain(call.title || call.station + " " + call.service)).join(" → ") || "（没有可请求的服务）"}
                  </p>}
                </article>
              )}
              {(analysis.stations || []).map((st) => (
                <article key={st.id} className="bp-mini-card">
                  <div className="bp-mini-card__head">
                    <strong>
                      {st.name}（{st.id}）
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
                          {inst.name}（{inst.id}）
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
                          {explain(svc.title)}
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
                {!!analysis.routes?.length && <details><summary>逐点核对来源与地址</summary>
                  {analysis.matched_io_preview.map(row => <p key={row.signal}>
                    {row.label} · <code>{row.address} {row.tag_name}</code>
                  </p>)}
                </details>}
              </div>
            )}

            {(analysis.clarifications || []).length > 0 && (
              <div className="bp-clarify-list">
                <h3>请确认以下关键工程策略（点击即更新预览）</h3>
                {(analysis.clarifications || []).map((item) => (
                  <div key={item.id} className="bp-clarify-item">
                    <p>{explain(item.question)}</p>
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
                            <strong>{explain(opt.label)}</strong>
                            {opt.description && <span>{explain(opt.description)}</span>}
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
            <span className="bp-eyebrow">资料　/　可选</span>
            <h2>点表与通信接口</h2>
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
            <strong>拖入 IO 点表、博途 PDF 或上位机通信表</strong>
          </p>
          <p className="bp-muted">
            <code>XLSX · XLSM · CSV · PDF · SCL · DB · TXT</code>
          </p>
          <label className="bp-file-button bp-primary" style={{ marginTop: "8px" }}>
            选择文件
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

        {documents.length > 0 && <div className="bp-kpi-strip" aria-label="资料提取摘要">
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
        </div>}

        {collisions.length > 0 && (
          <div className="bp-alert-banner" role="alert">
            发现 {collisions.length} 处跨文件地址/偏移冲突，请核查资料后重新上传。
          </div>
        )}

        <div className="bp-doc-list">
          {documents.length === 0 ? (
            <div className="bp-empty-inline">
              没有点表也可以先设计蓝图。上传后会自动匹配可确认的点位，其余交给你核对。
            </div>
          ) : (
            documents.map((doc) => (
              <div key={doc.doc_id} className="bp-doc-item">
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
                  aria-label={`移除 ${doc.filename}`}
                  onClick={() => void onDeleteDocument(doc.doc_id)}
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
