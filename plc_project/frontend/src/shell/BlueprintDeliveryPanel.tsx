import { useEffect, useState } from "react";
import type { BlueprintProposal, BlueprintRecord, CompileReceipt, IoBindingView, NativeJob, Version } from "../state/stationWorkspace";

export type ExtendedNativeJob = NativeJob;

export interface BlueprintDeliveryPanelProps {
  bindingView?: IoBindingView | null;
  project: BlueprintRecord;
  proposal: BlueprintProposal | null;
  versions: Version[];
  jobs: ExtendedNativeJob[];
  busy: boolean;
  onBuild: (targetSpecHash: string) => Promise<void>;
  onDownload: (job: ExtendedNativeJob) => Promise<void>;
}

const short = (value?: string) => (value ? value.slice(0, 12) : "空白");

/** 判断构建任务归属当前保存版本还是历史版本快照。 */
export function resolveJobHistoryStatus(job: ExtendedNativeJob, currentSpecHash: string): boolean {
  if (typeof job.is_historical === "boolean") return job.is_historical;
  return Boolean(currentSpecHash) && job.spec_hash !== currentSpecHash;
}

/** 汇总待绑定现场 IO 摘要（D-04 / AC-08）。 */
export function summarizeIoBinding(project: BlueprintRecord, jobs: ExtendedNativeJob[], view?: IoBindingView | null): string {
  if (view?.summary) {
    const { bound, total, pending, conflicts } = view.summary;
    if (!total) return "暂无外部 IO 信号";
    return [`${bound}/${total} 已绑定`, pending && `${pending} 个待绑定`, conflicts && `${conflicts} 个冲突`]
      .filter(Boolean).join(" · ");
  }
  const latestReceiptIo = jobs.find((j) => j.spec_hash === project.spec_hash && j.receipt?.io_binding)?.receipt?.io_binding;
  const signalCount = project.project?.signal_count ?? Object.keys(project.project?.signals || {}).length;
  const pending = project.pending_relations || [];
  if (latestReceiptIo && pending.length > 0) {
    return `${latestReceiptIo}（${signalCount} 个逻辑信号；待确认：${pending.join("；")}）`;
  }
  if (latestReceiptIo) {
    return `${latestReceiptIo}（${signalCount} 个逻辑信号）`;
  }
  if (pending.length > 0) {
    return `逻辑信号待绑定现场 IO（${signalCount} 个信号；${pending.join("；")}）`;
  }
  return signalCount > 0 ? "暂未取得当前版本的绑定状态" : "暂无外部 IO 信号";
}

function renderCompileSummary(label: string, compile?: CompileReceipt) {
  if (!compile) {
    return (
      <div style={{ fontSize: "11px", color: "var(--bp-muted, #677469)" }}>
        {label}：待取得结果
      </div>
    );
  }
  const messages = compile.messages || [];
  return (
    <div style={{ fontSize: "11px" }}>
      <div>
        <strong>{label}</strong>：状态 {compile.state || "未知"} · {compile.errorCount ?? 0} 错误 ·{" "}
        {compile.warningCount ?? 0} 警告
      </div>
      {messages.length > 0 && (
        <details style={{ marginTop: "4px" }}>
          <summary>查看编译消息（{messages.length}）</summary>
          <ul style={{ margin: "4px 0 0", paddingLeft: "18px" }}>
            {messages.map((msg, idx) => (
              <li key={`${msg.path}:${msg.line}:${idx}`}>
                <code>[{msg.state}]</code> {msg.path}
                {msg.line ? `:${msg.line}` : ""} — {msg.description}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

export function BlueprintDeliveryPanel({
  bindingView,
  project,
  proposal,
  versions,
  jobs,
  busy,
  onBuild,
  onDownload,
}: BlueprintDeliveryPanelProps) {
  const [selectedVersion, setSelectedVersion] = useState(project.spec_hash);

  useEffect(() => {
    setSelectedVersion(project.spec_hash);
  }, [project.project_id, project.spec_hash]);

  const activeJob = jobs.find((item) => item.state === "running");
  const targetHash = selectedVersion || project.spec_hash;
  const buildingCurrent = targetHash === project.spec_hash;
  const buildBlockedByDraft = buildingCurrent && Boolean(proposal);
  const blockers = buildingCurrent ? project.release_blockers ?? [] : [];
  const ioBindingSummary = summarizeIoBinding(project, jobs, bindingView);

  return (
    <section className="bp-delivery" aria-label="版本与离线交付">
      <h2>版本与离线交付</h2>
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))",
          gap: "10px",
          padding: "12px",
          border: "1px solid var(--bp-line, #cbd3c8)",
          background: "#fffefa",
          margin: "10px 0 14px",
          fontSize: "12px",
        }}
      >
        <div>
          <strong>当前保存规格指纹</strong>
          <div>
            <code>{project.spec_hash || "空白（未生成规格）"}</code>
          </div>
        </div>
        <div>
          <strong>当前生成源码指纹</strong>
          <div>
            <code>{project.source_sha256 || "空白"}</code>
          </div>
        </div>
        <div>
          <strong>现场 IO 绑定状态</strong>
          <div>{ioBindingSummary}</div>
        </div>
      </div>

      <div style={{ display: "flex", flexWrap: "wrap", gap: "10px", alignItems: "end", marginBottom: "16px" }}>
        <label style={{ minWidth: "280px" }}>
          目标构建版本快照
          <select
            aria-label="目标构建版本快照"
            value={targetHash}
            onChange={(event) => setSelectedVersion(event.target.value)}
          >
            {project.spec_hash && (
              <option value={project.spec_hash}>
                当前版本 · {short(project.spec_hash)}
              </option>
            )}
            {versions
              .filter((v) => v.spec_hash !== project.spec_hash)
              .map((v) => (
                <option key={v.spec_hash} value={v.spec_hash}>
                  历史快照 · {short(v.spec_hash)} · {v.label}
                </option>
              ))}
          </select>
        </label>
        <button
          type="button"
          className="bp-primary"
          disabled={busy || buildBlockedByDraft || Boolean(activeJob) || !targetHash || blockers.length > 0}
          onClick={() => void onBuild(targetHash)}
        >
          {activeJob
            ? "构建进行中…"
            : buildingCurrent
              ? "构建当前保存版本的 V19 工程"
              : `构建历史快照 (${short(targetHash)}) 的 V19 工程`}
        </button>
        {blockers.map(message => <p role="alert" key={message}>{message}</p>)}
        {buildBlockedByDraft && (
          <span style={{ fontSize: "11px", color: "#8d3c2e" }}>
            当前对话存在未应用草案，请先应用或关闭草案再构建当前版本（或选择历史快照构建）。
          </span>
        )}
      </div>

      {!jobs.length && (
        <p style={{ fontSize: "12px", color: "var(--bp-muted, #677469)" }}>
          尚无离线 V19 构建记录。选择上方保存版本即可发起构建与归档校验。
        </p>
      )}

      {jobs.map((job) => {
        const builtSource = job.receipt?.source_sha256 || job.source_sha256;
        const sourceChanged = Boolean(builtSource && project.source_sha256 && builtSource !== project.source_sha256);
        const isHistorical = resolveJobHistoryStatus(job, project.spec_hash) || sourceChanged;
        const stateText =
          job.state === "done" ? "归档完成" : job.state === "running" ? "构建中" : "构建失败";
        const receipt = job.receipt;
        const specFingerprint = receipt?.spec_hash || job.spec_hash;
        const sourceFingerprint = receipt?.source_sha256 || job.source_sha256 || "待取";
        const archiveFingerprint = receipt?.archive_sha256 || "待取";

        return (
          <article key={job.job_id} data-job-id={job.job_id}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "8px" }}>
              <div>
                <strong>
                  {short(job.spec_hash)} · {isHistorical ? "历史" : "当前"}{sourceChanged && job.spec_hash === project.spec_hash ? "（旧源码）" : ""}
                </strong>
                <span>{stateText}</span>
                {job.created_at && <span style={{ fontSize: "10px" }}>{job.created_at}</span>}
              </div>
              {job.state === "done" && (
                <button type="button" onClick={() => void onDownload(job)}>
                  下载校验归档
                </button>
              )}
            </div>

            {job.error && (
              <p role="alert" style={{ color: "#8d3c2e", fontSize: "11px", marginTop: "6px" }}>
                {job.error}
              </p>
            )}

            <div style={{ marginTop: "8px", display: "grid", gap: "4px", fontSize: "11px" }}>
              <div>
                规格指纹：<code>{specFingerprint}</code> · 源码指纹：<code>{sourceFingerprint}</code> · 归档 SHA-256：
                <code>{archiveFingerprint}</code>
              </div>
              {receipt?.io_binding && (
                <div>
                  IO 绑定：<span>{receipt.io_binding}</span>
                </div>
              )}
              {receipt && renderCompileSummary("原生编译 (compile)", receipt.compile)}
              {receipt && renderCompileSummary("重开编译 (compile_after_reopen)", receipt.compile_after_reopen)}
            </div>
          </article>
        );
      })}
    </section>
  );
}
