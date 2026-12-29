import { useEffect, useRef, useState } from "react";
import type { CanvasStateData } from "../canvas/types";
import { parseTiaXmlFiles, type TiaImportFile, type TiaImportResult } from "../state/tiaXmlImport";

export interface ImportableProjectItem {
  id: string;
  name?: string;
  project_name?: string;
  updated_at?: number;
  conversation_count?: number;
}

export type ImportMode = "kuka" | "yaml" | "tia";

export interface BlueprintImportModalProps {
  open: boolean;
  busy?: boolean;
  importable: ImportableProjectItem[];
  onClose: () => void;
  onImportKuka: (projectName: string) => Promise<void>;
  onImportYaml: (projectName: string, files: Record<string, string>) => Promise<void>;
  onAttachExisting: (projectId: string) => Promise<void>;
  onImportTiaXml: (projectName: string, canvas: CanvasStateData, files: TiaImportFile[]) => Promise<void>;
}

/**
 * 将上传的 YAML 文件映射为工作区路径键值：
 * `cell.yaml` 与 `af-driver-registry.yaml` 放在根路径；
 * `bindings/` 与 `stations/` 前缀按相对路径保留，其余默认放进 `stations/`。
 */
export function mapYamlFileEntries(
  entries: ReadonlyArray<{ name: string; text: string; webkitRelativePath?: string }>,
): Record<string, string> {
  const files: Record<string, string> = {};
  for (const entry of entries) {
    const rawPath = (entry.webkitRelativePath || entry.name || "").replace(/\\/g, "/");
    const segments = rawPath.split("/").filter(Boolean);
    const baseName = segments[segments.length - 1] || entry.name;
    let key: string;
    if (baseName === "cell.yaml" || baseName === "af-driver-registry.yaml") {
      key = baseName;
    } else {
      const bindingsIdx = segments.lastIndexOf("bindings");
      const stationsIdx = segments.lastIndexOf("stations");
      if (bindingsIdx >= 0 && bindingsIdx < segments.length - 1) {
        key = `bindings/${segments.slice(bindingsIdx + 1).join("/")}`;
      } else if (stationsIdx >= 0 && stationsIdx < segments.length - 1) {
        key = `stations/${segments.slice(stationsIdx + 1).join("/")}`;
      } else if (rawPath.startsWith("bindings/")) {
        key = rawPath;
      } else if (rawPath.startsWith("stations/")) {
        key = rawPath;
      } else {
        key = `stations/${baseName}`;
      }
    }
    files[key] = entry.text;
  }
  return files;
}

/** 验证工站 YAML 文件集合是否满足基本结构要求。 */
export function validateYamlBundle(files: Record<string, string>): {
  hasCell: boolean;
  hasRegistry: boolean;
  stationFiles: string[];
  bindingFiles: string[];
  ready: boolean;
} {
  const keys = Object.keys(files);
  const hasCell = keys.includes("cell.yaml");
  const hasRegistry = keys.includes("af-driver-registry.yaml");
  const stationFiles = keys.filter((k) => k.startsWith("stations/") && /\.(yaml|yml)$/i.test(k));
  const bindingFiles = keys.filter((k) => k.startsWith("bindings/") && /\.(yaml|yml)$/i.test(k));
  return {
    hasCell,
    hasRegistry,
    stationFiles,
    bindingFiles,
    ready: hasCell && hasRegistry && stationFiles.length > 0,
  };
}

export function BlueprintImportModal({
  open,
  busy = false,
  importable,
  onClose,
  onImportKuka,
  onImportYaml,
  onAttachExisting,
  onImportTiaXml,
}: BlueprintImportModalProps) {
  const [mode, setMode] = useState<ImportMode>("kuka");
  const [projectName, setProjectName] = useState("");
  const [yamlFiles, setYamlFiles] = useState<Record<string, string>>({});
  const [xmlFiles, setXmlFiles] = useState<TiaImportFile[]>([]);
  const [xmlResult, setXmlResult] = useState<TiaImportResult | null>(null);
  const [localBusy, setLocalBusy] = useState(false);
  const [localError, setLocalError] = useState("");
  const yamlInputRef = useRef<HTMLInputElement | null>(null);
  const xmlInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!open) return;
    setLocalError("");
    setLocalBusy(false);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy && !localBusy) onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, busy, localBusy, onClose]);

  if (!open) return null;

  const disabled = busy || localBusy;
  const yamlStatus = validateYamlBundle(yamlFiles);
  const resolvedName = (
    projectName.trim() ||
    (mode === "kuka" ? "KUKA 工具单元" : mode === "yaml" ? "导入工站工程" : "TIA 导入蓝图")
  ).slice(0, 120);

  async function handleReadYaml(fileList: FileList | null) {
    if (!fileList || !fileList.length) return;
    setLocalError("");
    const entries = await Promise.all(
      Array.from(fileList).map(async (f) => ({
        name: f.name,
        text: await f.text(),
        webkitRelativePath: (f as File & { webkitRelativePath?: string }).webkitRelativePath,
      })),
    );
    setYamlFiles((prev) => ({ ...prev, ...mapYamlFileEntries(entries) }));
  }

  async function handleReadXml(fileList: FileList | null) {
    if (!fileList || !fileList.length) return;
    setLocalError("");
    const loaded: TiaImportFile[] = await Promise.all(
      Array.from(fileList)
        .filter((f) => f.name.toLowerCase().endsWith(".xml"))
        .map(async (f) => ({ name: f.name, text: await f.text() })),
    );
    if (!loaded.length) {
      setLocalError("请选择 TIA Openness 导出的 .xml 块或标签表文件");
      return;
    }
    const mergedMap = new Map(xmlFiles.map((f) => [f.name, f]));
    for (const item of loaded) mergedMap.set(item.name, item);
    const merged = Array.from(mergedMap.values());
    setXmlFiles(merged);
    const parsed = await parseTiaXmlFiles(merged, resolvedName);
    setXmlResult(parsed);
  }

  async function submitKuka() {
    setLocalError("");
    setLocalBusy(true);
    try {
      await onImportKuka(resolvedName);
      onClose();
    } catch (caught) {
      setLocalError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setLocalBusy(false);
    }
  }

  async function submitYaml() {
    if (!yamlStatus.ready) {
      setLocalError("请同时提供 cell.yaml、af-driver-registry.yaml 以及至少一个工站 YAML 文件");
      return;
    }
    setLocalError("");
    setLocalBusy(true);
    try {
      await onImportYaml(resolvedName, yamlFiles);
      onClose();
    } catch (caught) {
      setLocalError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setLocalBusy(false);
    }
  }

  async function submitTiaXml() {
    if (!xmlResult || xmlResult.blocksParsed + xmlResult.tagsParsed === 0) {
      setLocalError("请先上传并解析至少一个有效的 TIA .xml 块或标签表");
      return;
    }
    setLocalError("");
    setLocalBusy(true);
    try {
      await onImportTiaXml(resolvedName, xmlResult.canvas, xmlFiles);
      onClose();
    } catch (caught) {
      setLocalError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setLocalBusy(false);
    }
  }

  async function submitAttach(projectId: string) {
    setLocalError("");
    setLocalBusy(true);
    try {
      await onAttachExisting(projectId);
      onClose();
    } catch (caught) {
      setLocalError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setLocalBusy(false);
    }
  }

  const overlayStyle: React.CSSProperties = {
    position: "fixed",
    inset: 0,
    background: "rgba(27, 48, 44, 0.42)",
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    padding: "20px",
    zIndex: 1000,
  };
  const cardStyle: React.CSSProperties = {
    width: "min(680px, 100%)",
    maxHeight: "88vh",
    overflow: "auto",
    background: "#fffefa",
    border: "1px solid var(--bp-line, #cbd3c8)",
    borderRadius: "4px",
    padding: "20px 22px",
    boxShadow: "0 18px 42px rgba(27, 48, 44, 0.22)",
    display: "flex",
    flexDirection: "column",
    gap: "14px",
  };

  return (
    <div
      className="bp-modal-overlay"
      style={overlayStyle}
      onClick={(event) => {
        if (event.target === event.currentTarget && !disabled) onClose();
      }}
    >
      <div
        className="bp-modal"
        role="dialog"
        aria-modal="true"
        aria-label="导入项目"
        style={cardStyle}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "12px" }}>
          <div>
            <small style={{ color: "var(--bp-muted, #677469)", fontSize: "11px", letterSpacing: "0.08em" }}>
              UNIFIED IMPORT
            </small>
            <h2 style={{ fontSize: "19px", fontWeight: 600 }}>导入项目到蓝图工作台</h2>
          </div>
          <button type="button" aria-label="关闭导入窗口" disabled={disabled} onClick={onClose}>
            ×
          </button>
        </div>

        <div className="bp-tabs" role="tablist" aria-label="导入来源">
          <button
            type="button"
            role="tab"
            aria-selected={mode === "kuka"}
            aria-current={mode === "kuka" ? "true" : undefined}
            onClick={() => {
              setMode("kuka");
              setLocalError("");
            }}
          >
            1. 导入 KUKA 工具单元示例
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === "yaml"}
            aria-current={mode === "yaml" ? "true" : undefined}
            onClick={() => {
              setMode("yaml");
              setLocalError("");
            }}
          >
            2. 上传工站 YAML
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === "tia"}
            aria-current={mode === "tia" ? "true" : undefined}
            onClick={() => {
              setMode("tia");
              setLocalError("");
            }}
          >
            3. 关联 / 导入 TIA 或 XML 工程
          </button>
        </div>

        <label>
          项目名称
          <input
            value={projectName}
            onChange={(event) => setProjectName(event.target.value)}
            placeholder={
              mode === "kuka" ? "KUKA 工具单元" : mode === "yaml" ? "导入工站工程" : "TIA 导入蓝图"
            }
          />
        </label>

        {localError && (
          <p className="bp-error" role="alert">
            {localError}
          </p>
        )}

        {mode === "kuka" && (
          <div style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
            <p style={{ fontSize: "12px", color: "var(--bp-muted, #677469)" }}>
              创建一份独立的 KUKA 示例，包含三个工具位和 ST60 步序。可在蓝图下方输入“再加一个工具位”，
              查看站号、选位与工具识别限制。现场 IO 尚未绑定。
            </p>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: "8px" }}>
              <button type="button" disabled={disabled} onClick={onClose}>
                取消
              </button>
              <button type="button" className="bp-primary" disabled={disabled} onClick={() => void submitKuka()}>
                {disabled ? "导入中…" : "导入 KUKA 工具单元"}
              </button>
            </div>
          </div>
        )}

        {mode === "yaml" && (
          <div style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
            <p style={{ fontSize: "12px", color: "var(--bp-muted, #677469)" }}>
              请上传 <code>cell.yaml</code>、<code>af-driver-registry.yaml</code> 及至少一个工站 YAML（将归入{" "}
              <code>stations/*.yaml</code>）。
            </p>
            <div style={{ display: "flex", gap: "8px", flexWrap: "wrap", alignItems: "center" }}>
              <button
                type="button"
                disabled={disabled}
                onClick={() => yamlInputRef.current?.click()}
              >
                选择 YAML 文件
              </button>
              <input
                ref={yamlInputRef}
                type="file"
                accept=".yaml,.yml"
                multiple
                style={{ display: "none" }}
                onChange={(event) => {
                  const list = event.target.files;
                  void handleReadYaml(list);
                  event.target.value = "";
                }}
              />
              <span style={{ fontSize: "11px", color: "var(--bp-muted, #677469)" }}>
                cell.yaml：{yamlStatus.hasCell ? "已选" : "缺少"} · af-driver-registry.yaml：
                {yamlStatus.hasRegistry ? "已选" : "缺少"} · 工站：{yamlStatus.stationFiles.length} 个
                {yamlStatus.bindingFiles.length > 0 ? ` · 硬件绑定：${yamlStatus.bindingFiles.length} 个` : ""}
              </span>
            </div>
            {Object.keys(yamlFiles).length > 0 && (
              <ul style={{ margin: 0, paddingLeft: "18px", fontSize: "11px" }}>
                {Object.keys(yamlFiles)
                  .sort()
                  .map((key) => (
                    <li key={key}>
                      <code>{key}</code> ({yamlFiles[key].length} 字符){" "}
                      <button
                        type="button"
                        style={{ padding: "1px 6px", fontSize: "10px" }}
                        onClick={() =>
                          setYamlFiles((prev) => {
                            const next = { ...prev };
                            delete next[key];
                            return next;
                          })
                        }
                      >
                        移除
                      </button>
                    </li>
                  ))}
              </ul>
            )}
            <div style={{ display: "flex", justifyContent: "flex-end", gap: "8px" }}>
              <button type="button" disabled={disabled} onClick={onClose}>
                取消
              </button>
              <button
                type="button"
                className="bp-primary"
                disabled={disabled || !yamlStatus.ready}
                onClick={() => void submitYaml()}
              >
                {disabled ? "导入中…" : "导入工站 YAML"}
              </button>
            </div>
          </div>
        )}

        {mode === "tia" && (
          <div style={{ display: "flex", flexDirection: "column", gap: "12px" }}>
            <section style={{ border: "1px solid var(--bp-line, #cbd3c8)", padding: "10px 12px" }}>
              <h3 style={{ fontSize: "13px", marginBottom: "6px" }}>已有 TIA / XML 工程（保留原项目身份）</h3>
              {importable.length > 0 ? (
                <div style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
                  {importable.map((item) => (
                    <div
                      key={item.id}
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                        gap: "8px",
                        borderTop: "1px solid var(--bp-line, #cbd3c8)",
                        paddingTop: "6px",
                      }}
                    >
                      <div>
                        <strong>{item.name || item.project_name || item.id}</strong>{" "}
                        <code style={{ fontSize: "10px", color: "var(--bp-muted, #677469)" }}>{item.id}</code>
                      </div>
                      <button
                        type="button"
                        className="bp-primary"
                        disabled={disabled}
                        onClick={() => void submitAttach(item.id)}
                      >
                        关联到蓝图
                      </button>
                    </div>
                  ))}
                </div>
              ) : (
                <p style={{ fontSize: "11px", color: "var(--bp-muted, #677469)" }}>
                  暂无未关联的既有 TIA 工程，可在下方直接上传 SimaticML <code>.xml</code> 文件解析。
                </p>
              )}
            </section>

            <section style={{ border: "1px solid var(--bp-line, #cbd3c8)", padding: "10px 12px" }}>
              <h3 style={{ fontSize: "13px", marginBottom: "6px" }}>上传 TIA SimaticML .xml（客户端解析并关联）</h3>
              <p style={{ fontSize: "11px", color: "var(--bp-muted, #677469)", marginBottom: "8px" }}>
                导入的块与标签将先标为「待确认 / 未还原执行规格」，进入工作区后再补充或核对可执行工站 YAML。
              </p>
              <div style={{ display: "flex", gap: "8px", alignItems: "center", flexWrap: "wrap" }}>
                <button type="button" disabled={disabled} onClick={() => xmlInputRef.current?.click()}>
                  选择 .xml 块 / 标签表
                </button>
                <input
                  ref={xmlInputRef}
                  type="file"
                  accept=".xml"
                  multiple
                  style={{ display: "none" }}
                  onChange={(event) => {
                    const list = event.target.files;
                    void handleReadXml(list);
                    event.target.value = "";
                  }}
                />
                {xmlResult && (
                  <span style={{ fontSize: "11px" }}>
                    已解析 {xmlResult.blocksParsed} 个块 · {xmlResult.tagsParsed} 个标签
                  </span>
                )}
              </div>
              {xmlResult && (
                <div style={{ marginTop: "8px", fontSize: "11px" }}>
                  {Object.keys(xmlResult.canvas.blocks).length > 0 && (
                    <p>
                      已识别对象（待确认执行语义）：
                      {Object.keys(xmlResult.canvas.blocks).join("、")}
                    </p>
                  )}
                  {xmlResult.errors.length > 0 && (
                    <ul style={{ color: "#8d3c2e", margin: "4px 0 0", paddingLeft: "18px" }}>
                      {xmlResult.errors.map((err, index) => (
                        <li key={`${err.file}:${index}`}>
                          {err.file}：{err.message}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}
            </section>

            <div style={{ display: "flex", justifyContent: "flex-end", gap: "8px" }}>
              <button type="button" disabled={disabled} onClick={onClose}>
                取消
              </button>
              <button
                type="button"
                className="bp-primary"
                disabled={disabled || !xmlResult || xmlResult.blocksParsed + xmlResult.tagsParsed === 0}
                onClick={() => void submitTiaXml()}
              >
                {disabled ? "导入中…" : "生成关联蓝图项目"}
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
