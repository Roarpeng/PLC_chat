import { useEffect, useState } from "react";
import {
  codesysDownloadUrl,
  exportCodesysL1,
  type CodesysExportResult,
} from "../state/stationWorkspace";

interface CodesysExportPanelProps {
  projectId: string;
  specHash: string;
  onError: (msg: string) => void;
  initialResult?: CodesysExportResult | null;
}

export function CodesysExportPanel({
  projectId,
  specHash,
  onError,
  initialResult = null,
}: CodesysExportPanelProps) {
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<CodesysExportResult | null>(initialResult);

  useEffect(() => {
    setBusy(false);
    setResult(initialResult);
  }, [projectId, specHash, initialResult]);

  async function runExport() {
    if (!projectId || busy) return;
    setBusy(true);
    try {
      const data = await exportCodesysL1(projectId);
      setResult(data);
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  const lintViolations = result?.lint_report?.violations ?? [];
  const lintPassed = result ? result.lint_report.passed && lintViolations.length === 0 : false;
  const tc6Errors = result?.manifest.verification?.tc6_deep?.errors ?? [];
  const tc6Passed = result?.manifest.verification?.tc6_deep ? result.manifest.verification.tc6_deep.passed : true;
  const stErrors = result?.manifest.verification?.full_st_static?.errors ?? [];
  const stPassed = result?.manifest.verification?.full_st_static?.checked
    ? result.manifest.verification.full_st_static.passed
    : true;
  const hasVerificationErrors = Boolean(result && (!lintPassed || !tc6Passed || !stPassed));

  return (
    <div className="bp-card" style={{ border: "1px solid var(--line-subtle)", marginTop: 4 }}>
      <div className="bp-card__header">
        <div>
          <span className="bp-eyebrow">标准 CODESYS V3.5 · L1 离线可导入包</span>
          <h3>导出遵守 Automation Framework 架构的 PLCopen TC6 XML 与 IEC 61131-3 ST</h3>
        </div>
        <div className="bp-card__actions">
          <button type="button" className="bp-primary" disabled={busy || !specHash} onClick={() => void runExport()}>
            {busy ? "正在确定性编译…" : result ? "重新编译 CODESYS L1" : "编译 CODESYS V3.5 (L1)"}
          </button>
          {result && !hasVerificationErrors && (
            <a className="bp-chip-btn" href={codesysDownloadUrl(projectId)} download>
              下载 ZIP 工程包
            </a>
          )}
          {result && hasVerificationErrors && (
            <button type="button" className="bp-chip-btn" disabled title="请先修复下方静态校验或合规门禁错误后再下载">
              存在校验错误，已阻止下载
            </button>
          )}
        </div>
      </div>

      <p className="bp-muted" style={{ fontSize: 13 }}>
        交付等级：<strong>L1（离线可导入包，尚未经本机 CODESYS IDE 原生编译）</strong>。
        导入路径：在 CODESYS V3.5 新建 Standard Project → <code>Project → Import PLCopenXML</code> 选择包内{" "}
        <code>generated/codesys/project.xml</code>。
      </p>

      <div className="bp-craft-warn" role="note" style={{ marginTop: 8 }}>
        <strong>L1 占位与限制提示（导出前请知悉）</strong>
        <ul>
          <li>
            <code>AF_ReadSysTime</code> 当前返回固定占位时间 <code>DT#1970-01-01-00:00:00</code>；L2 实机前需绑定{" "}
            <code>SysTimeRtc.SysTimeRtcHighResGet</code> 或 <code>CAA DTUtil</code>。
          </li>
          <li>本导出尚未经过本机 CODESYS V3.5 IDE 原生编译，导入后请执行 Build 复核。</li>
          {(result?.manifest.warnings || []).map((w, i) => (
            <li key={i}>{w}</li>
          ))}
        </ul>
      </div>

      {result && (
        <div style={{ marginTop: 12 }}>
          {result.manifest.sys_time_dependency?.uses_sys_time && (
            <div className="bp-craft-warn" role="alert" style={{ marginBottom: 10 }}>
              <strong>系统时间强警告（AF_ReadSysTime 依赖检测）</strong>
              <p style={{ margin: "4px 0 0", fontSize: 12 }}>
                以下生成的块调用了时间占位函数（返回固定值 <code>DT#1970-01-01-00:00:00</code>）：{" "}
                <code>{result.manifest.sys_time_dependency.callers.join("、")}</code>。L2 实机前必须绑定{" "}
                <code>SysTimeRtc.SysTimeRtcHighResGet</code> 或 <code>CAA DTUtil</code>。
              </p>
            </div>
          )}

          <div className="bp-kpi-strip">
            <div className="bp-kpi">
              <span>CODESYS AF 门禁</span>
              <strong className={result.lint_report.passed ? "bp-text-ok" : "bp-text-err"}>
                {result.lint_report.passed
                  ? `CDS-01~10 · 通过`
                  : `${result.lint_report.violations.length} 项违规`}
              </strong>
            </div>
            <div className="bp-kpi">
              <span>TC6 与全量 ST 静态校验</span>
              <strong
                className={
                  result.manifest.verification?.tc6_deep?.passed &&
                  result.manifest.verification?.full_st_static?.passed
                    ? "bp-text-ok"
                    : "bp-text-err"
                }
              >
                {result.manifest.verification?.tc6_deep?.passed ? "TC6 引用通过" : "TC6 待检"}
                {result.manifest.verification?.full_st_static?.checked
                  ? result.manifest.verification.full_st_static.passed
                    ? ` · 全量 ST (${result.manifest.verification.full_st_static.files_checked ?? 0} 文件) 通过`
                    : ` · 全量 ST 失败 (${result.manifest.verification.full_st_static.error_count ?? 0})`
                  : ""}
              </strong>
            </div>
            <div className="bp-kpi">
              <span>IronPLC 探针 (helpers_only)</span>
              <strong className="bp-text-warn">
                {result.manifest.verification?.ironplc?.checked
                  ? result.manifest.verification.ironplc.passed
                    ? "仅辅助函数 (helpers_only) · 通过"
                    : "仅辅助函数 (helpers_only) · 提示"
                  : "仅辅助函数 (helpers_only) · 未安装"}
              </strong>
            </div>
            <div className="bp-kpi">
              <span>DUT / GVL / POU</span>
              <strong>
                {result.manifest.duts.length} / {result.manifest.gvls.length} / {result.manifest.pous.length}
              </strong>
            </div>
            <div className="bp-kpi">
              <span>文件 / 报警</span>
              <strong>{result.file_count} / {result.alarm_count}</strong>
            </div>
          </div>

          {hasVerificationErrors && (
            <div className="bp-alert-banner" role="alert" style={{ marginTop: 10 }}>
              <strong>CODESYS 静态校验 / AF 门禁未通过，暂不允许直接下载 ZIP：</strong>
              <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>
                {lintViolations.map((v, idx) => (
                  <li key={`lint-${idx}`}>
                    <code>{v.rule}</code> {v.where ? `(${v.where})` : ""}：{v.message}
                  </li>
                ))}
                {tc6Errors.map((err, idx) => (
                  <li key={`tc6-${idx}`}>
                    <code>TC6</code>：{err}
                  </li>
                ))}
                {stErrors.map((err, idx) => (
                  <li key={`st-${idx}`}>
                    <code>ST-STATIC</code>：{err}
                  </li>
                ))}
              </ul>
            </div>
          )}

          <details style={{ marginTop: 10 }}>
            <summary className="bp-mono" style={{ cursor: "pointer", fontSize: 12 }}>
              查看导出文件清单（{result.files.length} 个文件）
            </summary>
            <pre style={{ maxHeight: 240, overflow: "auto", fontSize: 12, marginTop: 6 }}>
              {result.files.join("\n")}
            </pre>
          </details>
        </div>
      )}
    </div>
  );
}
