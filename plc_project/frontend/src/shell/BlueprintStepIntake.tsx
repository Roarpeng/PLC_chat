import { useState } from "react";
import type {
  BlueprintAnalysis,
  DocKind,
  DocumentListPayload,
  ProjectDocument,
} from "../state/stationWorkspace";

export const CRAFT_PRESETS: { id: string; title: string; prompt: string }[] = [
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
  onAnalyze,
  onGenerate,
  onUploadDocument,
  onDeleteDocument,
  onGoStep,
}: BlueprintStepIntakeProps) {
  const [docKind, setDocKind] = useState<DocKind>("auto");
  const [dragOver, setDragOver] = useState(false);

  const ioCount = facts?.io_entries?.length ?? 0;
  const hostCount = facts?.host_comm?.length ?? 0;
  const dbCount = facts?.db_blocks?.length ?? 0;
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

        <label className="bp-field">
          <span>工艺流程与执行元件描述</span>
          <textarea
            rows={5}
            value={prompt}
            disabled={busy}
            placeholder="例如：ST01 上料工位包含上料气缸、光电传感器和视觉拍照；安全门断开触发受控停止..."
            onChange={(e) => onPromptChange(e.target.value)}
          />
        </label>

        <div className="bp-card__actions">
          <button
            type="button"
            disabled={busy || !prompt.trim()}
            onClick={() => void onAnalyze()}
          >
            {busy ? "分析中..." : "1. 分析工艺需求"}
          </button>
          <button
            type="button"
            className="bp-primary"
            disabled={busy || !prompt.trim()}
            onClick={() => void onGenerate()}
          >
            {busy ? "生成与校验中..." : "2. 一键生成 AF V3.0 蓝图"}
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

            <div className="bp-station-list">
              {(analysis.stations || []).map((st) => (
                <article key={st.id} className="bp-mini-card">
                  <div className="bp-mini-card__head">
                    <strong>
                      {st.id} · {st.name}
                    </strong>
                    <span className="bp-mono-tag">
                      {st.unit} / EM{st.em_index}
                      {st.stop_step ? ` · Stop:${st.stop_step}` : ""}
                    </span>
                  </div>
                  <div className="bp-chip-row">
                    {(st.devices || []).map((dev) => (
                      <span key={dev.id} className="bp-badge">
                        {dev.label} ({DRIVER_LABEL[dev.driver] || dev.driver})
                      </span>
                    ))}
                  </div>
                </article>
              ))}
            </div>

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
                    {doc.stats.io_count > 0 && <span>IO {doc.stats.io_count} 条</span>}
                    {doc.stats.host_count > 0 && <span>上位机 {doc.stats.host_count} 条</span>}
                    {doc.stats.db_count > 0 && <span>DB {doc.stats.db_count} 个</span>}
                  </div>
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
