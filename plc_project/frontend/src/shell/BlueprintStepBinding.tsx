import { useEffect, useMemo, useRef, useState } from "react";
import { requestPlc } from "../lib/plcGateway";
import {
  STATION_API,
  type BlueprintProject,
  type HostCommItem,
  type IoBindingRow,
  type IoBindingView,
  orderEntriesForPicking,
} from "../state/stationWorkspace";

export type BindingSubTab = "io" | "host" | "db";

export interface BlueprintStepBindingProps {
  hasBlueprint?: boolean;
  projectId?: string;
  project?: BlueprintProject | null;
  stationText?: (id: string) => string;
  bindingView: IoBindingView | null;
  busy: boolean;
  activeSubTab?: BindingSubTab;
  onSubTabChange?: (tab: BindingSubTab) => void;
  onRefresh: (useLlm?: boolean) => Promise<void>;
  /** 再跑一轮自动绑定：只绑拿得准的，已经绑过的不动。 */
  onAutoBind: (useLlm: boolean) => Promise<void>;
  onApplyBindings: (
    bindings: { signal: string; address: string; tag_name?: string; manual?: boolean }[],
    allowManual: boolean,
  ) => Promise<boolean | void>;
  onApplyHostComm: (items: HostCommItem[]) => Promise<boolean | void>;
  onBindDbBlocks?: (dbBlocks: Record<string, unknown>[]) => Promise<boolean | void>;
  onGoStep: (step: "intake" | "delivery") => void;
}

const STATUS_LABEL: Record<string, { text: string; tone: "ok" | "warn" | "err" | "muted" }> = {
  bound: { text: "已绑定", tone: "ok" },
  suggested: { text: "推荐待确认", tone: "warn" },
  conflict: { text: "冲突", tone: "err" },
  unbound: { text: "未绑定", tone: "muted" },
};

/** 状态标签：自动绑上去的写明是按符号名对上的还是 AI 语义匹配的，人工绑的就是「已绑定」。 */
export function bindingStatus(row: IoBindingRow): { text: string; tone: "ok" | "warn" | "err" | "muted"; basis?: string } {
  const auto = row.auto_binding;
  if (row.status !== "bound" || !auto) return STATUS_LABEL[row.status] || STATUS_LABEL.unbound;
  const percent = typeof auto.score === "number" ? ` · ${Math.round(auto.score * 100)}%` : "";
  return {
    text: auto.method === "ai" ? "已绑定 · AI 语义" : "已绑定 · 规则匹配",
    tone: "ok",
    basis: `${auto.reason || (auto.method === "ai" ? "AI 语义推荐匹配" : "符号名匹配")}${percent}`,
  };
}

export function isIoTypeCompatible(sigType: string, docType: string): boolean {
  if (!docType || sigType === docType) return true;
  if (sigType === "Real" && ["Real", "LReal", "Int", "DInt", "UInt", "Word", "DWord"].includes(docType)) {
    return true;
  }
  if (sigType === "DInt" && ["DInt", "Int", "UDInt", "Word", "DWord"].includes(docType)) {
    return true;
  }
  if (sigType === "Int" && ["Int", "UInt", "USInt", "SInt", "Word", "Byte"].includes(docType)) {
    return true;
  }
  return false;
}

export async function saveBindingDrafts(
  pendingDraftList: { signal: string; address: string; tag_name: string; manual?: boolean }[],
  allowManual: boolean,
  onApplyBindings: BlueprintStepBindingProps["onApplyBindings"],
  clearDrafts: () => void,
): Promise<boolean> {
  if (!pendingDraftList.length) return false;
  const ok = await onApplyBindings(pendingDraftList, allowManual);
  if (ok !== false) {
    clearDrafts();
    return true;
  }
  return false;
}

export function buildUnbindBindingItem(signal: string): { signal: string; address: string; tag_name: string } {
  return { signal, address: "", tag_name: "" };
}

export function buildPendingBindingItems(
  drafts: Record<string, { address: string; tag_name: string }>,
  allowManual: boolean,
): { signal: string; address: string; tag_name: string; manual?: boolean }[] {
  return Object.entries(drafts).map(([signal, val]) => ({
    signal,
    address: val.address.trim(),
    tag_name: val.tag_name.trim(),
    ...(allowManual && val.address.trim() ? { manual: true } : {}),
  }));
}

export function retainUnsavedDrafts(
  prev: Record<string, { address: string; tag_name: string }>,
  validSignals: ReadonlySet<string>,
  clearedSignals?: ReadonlySet<string> | null,
): Record<string, { address: string; tag_name: string }> {
  if (!validSignals.size) return {};
  const next: Record<string, { address: string; tag_name: string }> = {};
  for (const [sig, val] of Object.entries(prev)) {
    if (validSignals.has(sig) && (!clearedSignals || !clearedSignals.has(sig))) {
      next[sig] = val;
    }
  }
  return next;
}

export function collectInitialHostComm(
  bindingView: IoBindingView | null,
  project?: BlueprintProject | null,
): HostCommItem[] {
  const merged: HostCommItem[] = [];
  const seen = new Set<string>();
  const push = (item: HostCommItem) => {
    const dir = String(item.direction || "status").toLowerCase();
    const fname = String(item.field_name || "").trim();
    if (!fname) return;
    const key = `${dir}:${fname.toLowerCase()}`;
    if (seen.has(key)) return;
    seen.add(key);
    merged.push({ ...item, direction: dir, field_name: fname });
  };

  for (const item of bindingView?.host_comm ?? []) {
    push(item);
  }

  const rawView = bindingView as unknown as Record<string, unknown> | null;
  const viewParams = (rawView?.params ?? rawView?.cell_params) as Record<string, Record<string, unknown>> | undefined;
  const viewStatus = (rawView?.host_status ?? (rawView?.host as Record<string, unknown> | undefined)?.status) as
    | Record<string, Record<string, unknown>>
    | undefined;
  const viewCmds = (rawView?.host_cmds ?? (rawView?.host as Record<string, unknown> | undefined)?.cmds) as
    | Record<string, Record<string, unknown>>
    | undefined;

  const projectAny = project as unknown as Record<string, unknown> | null | undefined;
  const projParams = (projectAny?.params ?? viewParams) as Record<string, Record<string, unknown>> | undefined;
  const projHost = (project?.host as unknown as Record<string, unknown> | undefined) ?? undefined;
  const projStatus = (project?.host?.status ?? viewStatus) as Record<string, Record<string, unknown>> | undefined;
  const projCmds = (projHost?.cmds ?? viewCmds) as Record<string, Record<string, unknown>> | undefined;

  for (const [name, spec] of Object.entries(projCmds || {})) {
    if (!spec || typeof spec !== "object") continue;
    push({
      direction: "cmd",
      field_name: name,
      data_type: String(spec.type || "Bool"),
      offset: (spec.offset as string | number | undefined) ?? "",
      default: spec.init != null ? String(spec.init) : "",
      comment: String(spec.comment || spec.label || ""),
      label: String(spec.label || spec.comment || ""),
      source_file: "cell.yaml",
    });
  }
  for (const [name, spec] of Object.entries(projStatus || {})) {
    if (!spec || typeof spec !== "object") continue;
    push({
      direction: "status",
      field_name: name,
      data_type: String(spec.type || "Bool"),
      value: spec.value != null ? String(spec.value) : "",
      label: String(spec.label || ""),
      comment: String(spec.label || ""),
      source_file: "cell.yaml",
    });
  }
  for (const [name, spec] of Object.entries(projParams || {})) {
    if (!spec || typeof spec !== "object") continue;
    push({
      direction: "param",
      field_name: name,
      data_type: String(spec.type || "Int"),
      default: spec.default != null ? String(spec.default) : "",
      label: String(spec.label || ""),
      comment: String(spec.label || ""),
      source_file: "cell.yaml",
    });
  }
  return merged;
}

export function BlueprintStepBinding({
  hasBlueprint = true,
  projectId,
  project,
  stationText,
  bindingView,
  busy,
  activeSubTab,
  onSubTabChange,
  onRefresh,
  onAutoBind,
  onApplyBindings,
  onApplyHostComm,
  onBindDbBlocks,
  onGoStep,
}: BlueprintStepBindingProps) {
  const [internalSubTab, setInternalSubTab] = useState<BindingSubTab>("io");
  const subTab = activeSubTab ?? internalSubTab;
  const setSubTab = (tab: BindingSubTab) => {
    setInternalSubTab(tab);
    onSubTabChange?.(tab);
  };
  const [allowManual, setAllowManual] = useState(false);
  const [ioSearch, setIoSearch] = useState("");
  const [drafts, setDrafts] = useState<Record<string, { address: string; tag_name: string }>>({});
  const clearingSignalsRef = useRef<Set<string> | null>(null);
  const [hostRows, setHostRows] = useState<HostCommItem[]>(() => collectInitialHostComm(bindingView, project));
  const [selectedHostIdx, setSelectedHostIdx] = useState<Record<number, boolean>>({});
  const [dbBusy, setDbBusy] = useState(false);
  const [dbNotice, setDbNotice] = useState("");
  const [dbError, setDbError] = useState("");

  useEffect(() => {
    setDrafts((prev) => {
      const validSignals = new Set((bindingView?.rows ?? []).map((r) => r.signal));
      const toClear = clearingSignalsRef.current;
      clearingSignalsRef.current = null;
      return retainUnsavedDrafts(prev, validSignals, toClear);
    });
  }, [bindingView]);

  useEffect(() => {
    setHostRows(collectInitialHostComm(bindingView, project));
    setSelectedHostIdx({});
  }, [bindingView, project]);

  const rows = bindingView?.rows ?? [];
  const summary = bindingView?.summary ?? {
    total: 0,
    bound: 0,
    pending: 0,
    suggested_high: 0,
    conflicts: 0,
  };
  const availableEntries = bindingView?.available_entries ?? [];
  const dbBlocks = bindingView?.db_blocks ?? [];
  const collisions = bindingView?.collisions ?? [];

  const filteredRows = useMemo(() => {
    const q = ioSearch.trim().toLowerCase();
    if (!q) return rows;
    return rows.filter((row) =>
      [
        row.signal,
        row.label,
        row.station,
        row.component,
        row.address,
        row.tag_name,
        row.suggestion?.address,
        row.suggestion?.tag_name,
      ]
        .filter(Boolean)
        .some((v) => String(v).toLowerCase().includes(q)),
    );
  }, [rows, ioSearch]);

  const pendingDraftList = useMemo(
    () => buildPendingBindingItems(drafts, allowManual),
    [drafts, allowManual],
  );

  const aiBoundCount = useMemo(
    () => rows.filter((r) => r.status === "bound" && r.auto_binding?.method === "ai").length,
    [rows],
  );

  const handleSaveDrafts = async () => {
    const savedKeys = new Set(pendingDraftList.map((d) => d.signal));
    clearingSignalsRef.current = savedKeys;
    const ok = await saveBindingDrafts(pendingDraftList, allowManual, onApplyBindings, () =>
      setDrafts((prev) => {
        const next = { ...prev };
        for (const key of savedKeys) delete next[key];
        return next;
      }),
    );
    if (!ok) clearingSignalsRef.current = null;
  };

  const handleSingleRowApply = async (
    signal: string,
    bindings: { signal: string; address: string; tag_name?: string; manual?: boolean }[],
    rowAllowManual: boolean,
  ) => {
    clearingSignalsRef.current = new Set([signal]);
    const ok = await onApplyBindings(bindings, rowAllowManual);
    if (ok !== false) {
      setDrafts((prev) => {
        if (!(signal in prev)) return prev;
        const next = { ...prev };
        delete next[signal];
        return next;
      });
    } else {
      clearingSignalsRef.current = null;
    }
  };

  const handleAutoBind = async () => {
    await onAutoBind(true);
  };

  const handleSyncHostComm = async () => {
    const picked = hostRows
      .filter((_, idx) => selectedHostIdx[idx] ?? true)
      .filter((item) => item.field_name.trim());
    if (!picked.length) return;
    await onApplyHostComm(picked);
  };

  const handleAddHostRow = () => {
    setHostRows((prev) => [
      ...prev,
      {
        direction: "cmd",
        field_name: "",
        data_type: "Bool",
        offset: "",
        default: "",
        value: "",
        comment: "",
        source_file: "manual",
      },
    ]);
  };

  const handleBindDbBlock = async (db: Record<string, unknown>) => {
    setDbError("");
    setDbNotice("");
    setDbBusy(true);
    try {
      if (onBindDbBlocks) {
        const ok = await onBindDbBlocks([db]);
        if (ok !== false) {
          setDbNotice(`已将 ${String(db.name || "外部 DB")} 绑定为外部 DB 契约`);
        }
      } else if (projectId) {
        await requestPlc(`${STATION_API}/projects/${encodeURIComponent(projectId)}/db-blocks/bind`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ db_blocks: [db] }),
        });
        setDbNotice(`已将 ${String(db.name || "外部 DB")} 绑定为外部 DB 契约`);
        await onRefresh(false);
      } else {
        setDbError("缺少项目上下文，无法提交外部 DB 绑定");
      }
    } catch (err) {
      setDbError(err instanceof Error ? err.message : "绑定外部 DB 契约失败");
    } finally {
      setDbBusy(false);
    }
  };

  return (
    <section className="bp-stage-card" aria-label="步骤 3：实体 IO 与通信绑定">
      <div className="bp-card">
        <div className="bp-card__header">
          <div>
            <span className="bp-eyebrow">STEP 3 · 实体 IO 与上位机通信映射</span>
            <h2>根据解析资料绑定真实 %I / %Q 物理地址，生成 IoMapping 与 PLC_IO.xml</h2>
          </div>
          <div className="bp-card__actions">
            <button type="button" onClick={() => onGoStep("intake")}>
              上传更多资料
            </button>
            <button type="button" className="bp-primary" onClick={() => onGoStep("delivery")}>
              下一步：验证与生成博途 →
            </button>
          </div>
        </div>

        <div className="bp-kpi-strip" aria-label="IO 绑定统计">
          <div className="bp-kpi">
            <span>逻辑信号总数</span>
            <strong>{summary.total}</strong>
          </div>
          <div className="bp-kpi">
            <span>已绑定</span>
            <strong className="bp-text-ok">{summary.bound}</strong>
          </div>
          <div className="bp-kpi">
            <span>待绑定</span>
            <strong className={summary.pending > 0 ? "bp-text-warn" : ""}>{summary.pending}</strong>
          </div>
          <div className="bp-kpi">
            <span>其中 AI 语义绑定</span>
            <strong>{aiBoundCount}</strong>
          </div>
          <div className="bp-kpi">
            <span>冲突检查</span>
            <strong className={summary.conflicts > 0 ? "bp-text-err" : "bp-text-ok"}>
              {summary.conflicts}
            </strong>
          </div>
        </div>

        <div className="bp-subtabs">
          <button
            type="button"
            aria-current={subTab === "io"}
            onClick={() => setSubTab("io")}
          >
            实体 IO 点位表 ({rows.length})
          </button>
          <button
            type="button"
            aria-current={subTab === "host"}
            onClick={() => setSubTab("host")}
          >
            上位机通信表 DB_Host ({hostRows.length})
          </button>
          <button
            type="button"
            aria-current={subTab === "db"}
            onClick={() => setSubTab("db")}
          >
            已解析博途 DB ({dbBlocks.length})
          </button>
        </div>

        {collisions.length > 0 && (
          <div className="bp-error" role="alert" aria-label="物理地址冲突提示" style={{ marginBottom: 12 }}>
            <strong>检测到 {collisions.length} 处物理地址冲突（多份资料定义不一致）：</strong>
            <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>
              {collisions.map((c, idx) => {
                const addr = String(c.address || "");
                const msg = typeof c.message === "string" ? c.message : "";
                const entries = Array.isArray(c.entries) ? (c.entries as Record<string, unknown>[]) : [];
                return (
                  <li key={`${addr}:${idx}`}>
                    <code>{addr || `冲突 #${idx + 1}`}</code>
                    {msg ? `：${msg}` : ""}
                    {entries.length > 0 && (
                      <span>
                        {" "}—{" "}
                        {entries
                          .map((e) => `${String(e.name || "")} (${String(e.file || "")}${e.row ? `:#${e.row}` : ""})`)
                          .join(" vs ")}
                      </span>
                    )}
                  </li>
                );
              })}
            </ul>
          </div>
        )}

        {subTab === "io" && (
          <>
            <div className="bp-toolbar-inline">
              <p className="bp-binding-rule">
                已绑定的点位不会被覆盖。点表有同类设备或相似名称时，建议先按符号名匹配，再逐项核对地址和工位。
              </p>
              <div className="bp-card__actions">
                <input
                  type="search"
                  aria-label="筛选 IO 点位"
                  placeholder="按信号名、说明、工位或地址筛选…"
                  value={ioSearch}
                  onChange={(e) => setIoSearch(e.target.value)}
                />
                <button type="button" disabled={busy || summary.pending === 0}
                  onClick={() => void onAutoBind(false)}>按符号名自动绑定</button>
                <button
                  type="button"
                  className="bp-primary"
                  disabled={busy || summary.pending === 0}
                  onClick={() => void handleAutoBind()}
                >
                  自动绑定剩余信号
                </button>
                <button type="button" disabled={busy} onClick={() => void onRefresh(false)}>
                  刷新列表
                </button>
                {pendingDraftList.length > 0 && (
                  <button
                    type="button"
                    className="bp-primary"
                    disabled={busy}
                    onClick={() => void handleSaveDrafts()}
                  >
                    保存改动 ({pendingDraftList.length})
                  </button>
                )}
              </div>
              <label className="bp-toggle-inline">
                <input
                  type="checkbox"
                  checked={allowManual}
                  onChange={(e) => setAllowManual(e.target.checked)}
                />
                <span>允许手工录入非资料地址</span>
              </label>
            </div>

            {rows.length === 0 ? (
              <div className="bp-empty-inline">
                当前蓝图暂无外部逻辑 IO 信号（请先在第 ① 步或第 ② 步生成/添加执行元件）。
              </div>
            ) : (
              <div className="bp-table-wrap">
                <table className="bp-data-table">
                  <thead>
                    <tr>
                      <th>状态</th>
                      <th>逻辑信号 / 说明</th>
                      <th>方向/类型</th>
                      <th>工位 · 元件</th>
                      <th>物理地址 (%I/%Q)</th>
                      <th>博途符号名</th>
                      <th>来源溯源</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredRows.map((row) => {
                      const draft = drafts[row.signal];
                      const currentAddr = draft ? draft.address : row.address;
                      const currentTag = draft
                        ? draft.tag_name
                        : row.tag_name || row.suggestion?.tag_name || row.signal;
                      const compatEntries = availableEntries.filter(
                        (e) =>
                          e.dir === row.dir &&
                          isIoTypeCompatible(row.type, e.data_type || (e as { type?: string }).type || ""),
                      );
                      // 没绑过的点位排在前面，已经绑给别的信号的排在最后
                      const groups = orderEntriesForPicking(compatEntries, rows, row.signal);
                      const statusMeta = bindingStatus(row);

                      return (
                        <tr key={row.signal}>
                          <td>
                            <span
                              className={`bp-pill bp-pill--${statusMeta.tone}`}
                              title={statusMeta.basis ? `自动绑定依据：${statusMeta.basis}` : undefined}
                            >
                              {statusMeta.text}
                            </span>
                          </td>
                          <td>
                            <div className="bp-mono">{row.signal}</div>
                            <div className="bp-muted">{row.label?.replace(/模拟量模拟量输入$/, "模拟量输入").replace(/检测(\d*)检测输入$/, "检测$1输入")}</div>
                            {statusMeta.basis && (
                              <div className="bp-muted">自动绑定依据：{statusMeta.basis}</div>
                            )}
                            {row.suggestion && !row.address && (
                              <div className="bp-hint-line">
                                待确认推荐: <code>{row.suggestion.address}</code> ({row.suggestion.tag_name} ·{" "}
                                {row.suggestion.reason} · {Math.round(row.suggestion.score * 100)}%)
                              </div>
                            )}
                          </td>
                          <td>
                            <code>
                              {row.dir} · {row.type}
                            </code>
                          </td>
                          <td>
                            {stationText?.(row.station) ?? row.station} · {row.component}
                          </td>
                          <td>
                            {allowManual ? (
                              <input
                                type="text"
                                className="bp-mono"
                                placeholder={row.dir === "I" ? "%I0.0" : "%Q0.0"}
                                value={currentAddr}
                                disabled={busy}
                                onChange={(e) =>
                                  setDrafts((prev) => ({
                                    ...prev,
                                    [row.signal]: { address: e.target.value, tag_name: currentTag },
                                  }))
                                }
                              />
                            ) : (
                              <select
                                aria-label={`为 ${row.signal} 选择物理地址`}
                                value={currentAddr}
                                disabled={busy}
                                onChange={(e) => {
                                  const picked = compatEntries.find(
                                    (entry) => entry.logical_address === e.target.value,
                                  );
                                  setDrafts((prev) => ({
                                    ...prev,
                                    [row.signal]: {
                                      address: e.target.value,
                                      tag_name: picked?.name || currentTag,
                                    },
                                  }));
                                }}
                              >
                                <option value="">-- 从已解析资料选择 --</option>
                                {row.address &&
                                  !compatEntries.some((e) => e.logical_address === row.address) && (
                                    <option value={row.address}>
                                      {row.address} ({row.tag_name || row.signal})
                                    </option>
                                  )}
                                {groups.free.length > 0 && (
                                  <optgroup label="未绑定（优先）">
                                    {groups.free.map((entry) => (
                                      <option key={entry.id} value={entry.logical_address}>
                                        {entry.logical_address} · {entry.name}
                                        {entry.comment ? ` (${entry.comment})` : ""}
                                      </option>
                                    ))}
                                  </optgroup>
                                )}
                                {groups.taken.length > 0 && (
                                  <optgroup label="已绑定给其它信号">
                                    {groups.taken.map(({ entry, owner }) => (
                                      <option key={entry.id} value={entry.logical_address}>
                                        {entry.logical_address} · {entry.name}（已绑定给 {owner}）
                                      </option>
                                    ))}
                                  </optgroup>
                                )}
                              </select>
                            )}
                          </td>
                          <td>
                            <input
                              type="text"
                              value={currentTag}
                              disabled={busy}
                              onChange={(e) =>
                                setDrafts((prev) => ({
                                  ...prev,
                                  [row.signal]: { address: currentAddr, tag_name: e.target.value },
                                }))
                              }
                            />
                          </td>
                          <td className="bp-muted">
                            {row.source_file
                              ? `${row.source_file}${row.source_row ? `:#${row.source_row}` : ""}`
                              : row.suggestion?.source_file
                              ? `推荐: ${row.suggestion.source_file}`
                              : "未绑定"}
                          </td>
                          <td>
                            {row.suggestion && !row.address && (
                              <button
                                type="button"
                                disabled={busy}
                                onClick={() =>
                                  void handleSingleRowApply(
                                    row.signal,
                                    [
                                      {
                                        signal: row.signal,
                                        address: row.suggestion!.address,
                                        tag_name: row.suggestion!.tag_name || row.signal,
                                      },
                                    ],
                                    false,
                                  )
                                }
                              >
                                采纳
                              </button>
                            )}
                            {row.address && (
                              <button
                                type="button"
                                disabled={busy}
                                onClick={() =>
                                  void handleSingleRowApply(
                                    row.signal,
                                    [buildUnbindBindingItem(row.signal)],
                                    true,
                                  )
                                }
                              >
                                解绑
                              </button>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}

        {subTab === "host" && (
          <div>
            <div className="bp-toolbar-inline">
              <p className="bp-muted">
                维护 <code>DB_Host</code>（Param / Status / Cmd）通信字段：支持直接查看、编辑或新增字段并同步至工程规格。
              </p>
              <div className="bp-card__actions">
                <button type="button" className="bp-chip-btn" disabled={busy} onClick={handleAddHostRow}>
                  + 新增通信字段
                </button>
                <button
                  type="button"
                  className="bp-primary"
                  disabled={
                    busy ||
                    !hasBlueprint ||
                    !hostRows.some((item, i) => (selectedHostIdx[i] ?? true) && item.field_name.trim())
                  }
                  title={hasBlueprint ? undefined : "请先生成蓝图，再同步通信字段"}
                  onClick={() => void handleSyncHostComm()}
                >
                  同步选中字段至 DB_Host
                </button>
              </div>
            </div>
            {hostRows.length === 0 ? (
              <div className="bp-empty-inline">
                暂无上位机通信字段（可点击「+ 新增通信字段」手工添加，或在第 ① 步上传 .xlsx / .csv 通信点表）。
              </div>
            ) : (
              <div className="bp-table-wrap">
                <table className="bp-data-table">
                  <thead>
                    <tr>
                      <th>启用</th>
                      <th>方向</th>
                      <th>字段名</th>
                      <th>数据类型</th>
                      <th>偏移</th>
                      <th>默认值 / 表达式</th>
                      <th>说明</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {hostRows.map((item, idx) => {
                      const checked = selectedHostIdx[idx] ?? true;
                      const isStatus = item.direction === "status";
                      const exprVal = isStatus ? (item.value ?? item.default ?? "") : (item.default ?? item.value ?? "");
                      return (
                        <tr key={`${item.id || "hc"}:${idx}`}>
                          <td>
                            <input
                              type="checkbox"
                              aria-label={`启用通信字段 ${item.field_name || idx + 1}`}
                              checked={checked}
                              disabled={busy}
                              onChange={(e) =>
                                setSelectedHostIdx((prev) => ({ ...prev, [idx]: e.target.checked }))
                              }
                            />
                          </td>
                          <td>
                            <select
                              aria-label={`通信方向 ${idx + 1}`}
                              value={item.direction}
                              disabled={busy}
                              onChange={(e) =>
                                setHostRows((prev) =>
                                  prev.map((r, i) => (i === idx ? { ...r, direction: e.target.value } : r)),
                                )
                              }
                            >
                              <option value="param">param</option>
                              <option value="status">status</option>
                              <option value="cmd">cmd</option>
                            </select>
                          </td>
                          <td>
                            <input
                              type="text"
                              className="bp-mono"
                              aria-label={`通信字段名 ${idx + 1}`}
                              value={item.field_name}
                              disabled={busy}
                              placeholder="如 TargetSpeed"
                              onChange={(e) =>
                                setHostRows((prev) =>
                                  prev.map((r, i) => (i === idx ? { ...r, field_name: e.target.value } : r)),
                                )
                              }
                            />
                          </td>
                          <td>
                            <select
                              aria-label={`通信数据类型 ${idx + 1}`}
                              value={item.data_type || "Bool"}
                              disabled={busy}
                              onChange={(e) =>
                                setHostRows((prev) =>
                                  prev.map((r, i) => (i === idx ? { ...r, data_type: e.target.value } : r)),
                                )
                              }
                            >
                              {["Bool", "Int", "DInt", "Real", "Time", "Word", "DWord", "String"].map((t) => (
                                <option key={t} value={t}>
                                  {t}
                                </option>
                              ))}
                            </select>
                          </td>
                          <td>
                            <input
                              type="text"
                              className="bp-mono"
                              aria-label={`通信偏移 ${idx + 1}`}
                              value={item.offset === undefined || item.offset === null ? "" : String(item.offset)}
                              disabled={busy}
                              placeholder="-"
                              style={{ maxWidth: 72 }}
                              onChange={(e) =>
                                setHostRows((prev) =>
                                  prev.map((r, i) => (i === idx ? { ...r, offset: e.target.value } : r)),
                                )
                              }
                            />
                          </td>
                          <td>
                            <input
                              type="text"
                              className="bp-mono"
                              aria-label={`通信表达式 ${idx + 1}`}
                              value={exprVal}
                              disabled={busy}
                              placeholder={isStatus ? "状态表达式" : "默认值"}
                              onChange={(e) =>
                                setHostRows((prev) =>
                                  prev.map((r, i) =>
                                    i === idx
                                      ? isStatus
                                        ? { ...r, value: e.target.value }
                                        : { ...r, default: e.target.value }
                                      : r,
                                  ),
                                )
                              }
                            />
                          </td>
                          <td>
                            <input
                              type="text"
                              aria-label={`通信说明 ${idx + 1}`}
                              value={item.comment || item.label || ""}
                              disabled={busy}
                              placeholder="说明"
                              onChange={(e) =>
                                setHostRows((prev) =>
                                  prev.map((r, i) =>
                                    i === idx ? { ...r, comment: e.target.value, label: e.target.value } : r,
                                  ),
                                )
                              }
                            />
                          </td>
                          <td>
                            <button
                              type="button"
                              className="bp-danger-ghost"
                              aria-label={`移除通信字段 ${item.field_name || idx + 1}`}
                              disabled={busy}
                              onClick={() =>
                                setHostRows((prev) => prev.filter((_, i) => i !== idx))
                              }
                            >
                              ×
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}

        {subTab === "db" && (
          <div>
            {dbError && (
              <div className="bp-error" role="alert" style={{ marginBottom: 8 }}>
                {dbError}
              </div>
            )}
            {dbNotice && (
              <div className="bp-notice" role="status" style={{ marginBottom: 8 }}>
                {dbNotice}
              </div>
            )}
            {dbBlocks.length === 0 ? (
              <div className="bp-empty-inline">
                暂无已解析的博途 DB（可在第 ① 步上传博途打印 PDF 或 `.scl/.db` 源文件）。
              </div>
            ) : (
              <div style={{ display: "grid", gap: 12 }}>
                {dbBlocks.map((db, idx) => {
                  const dbName = String(db.name || `DB_${idx + 1}`);
                  const role = typeof db.role === "string" ? db.role : "";
                  const optAccess = String(db.optimized_access ?? "");
                  const externalDbs = (bindingView as unknown as { external_dbs?: Record<string, unknown> } | null)?.external_dbs;
                  const isBoundExternalDb = Boolean(externalDbs && dbName in externalDbs);
                  const members = Array.isArray(db.members)
                    ? (db.members as Record<string, unknown>[])
                    : [];
                  return (
                    <div key={`${dbName}:${idx}`} className="bp-mini-card" style={{ padding: 12 }}>
                      <div className="bp-card__header" style={{ marginBottom: 8 }}>
                        <div className="bp-chip-row">
                          <strong>{dbName}</strong>
                          {isBoundExternalDb && <span className="bp-badge bp-badge--ready">已绑定外部契约</span>}
                          {role && <span className="bp-badge">{role === "host" ? "上位机 DB" : "设备 DB"}</span>}
                          {optAccess && (
                            <span className="bp-badge">
                              {optAccess.toUpperCase() === "FALSE" ? "非优化访问" : "优化访问"}
                            </span>
                          )}
                          <span className="bp-muted">成员 {members.length} 项</span>
                        </div>
                        <button
                          type="button"
                          className="bp-primary"
                          disabled={busy || dbBusy || !hasBlueprint}
                          onClick={() => void handleBindDbBlock(db)}
                        >
                          {dbBusy ? "绑定中…" : "绑定为外部 DB 契约"}
                        </button>
                      </div>
                      {members.length === 0 ? (
                        <p className="bp-muted" style={{ margin: 0 }}>该 DB 暂无可展开成员。</p>
                      ) : (
                        <div className="bp-table-wrap">
                          <table className="bp-data-table">
                            <thead>
                              <tr>
                                <th>成员路径</th>
                                <th>数据类型</th>
                                <th>偏移</th>
                                <th>初始值</th>
                                <th>注释</th>
                              </tr>
                            </thead>
                            <tbody>
                              {members.map((m, mIdx) => (
                                <tr key={`${String(m.name || mIdx)}:${mIdx}`}>
                                  <td className="bp-mono">{String(m.name || "-")}</td>
                                  <td><code>{String(m.data_type || "-")}</code></td>
                                  <td className="bp-mono">
                                    {m.offset === undefined || m.offset === null || m.offset === "" ? "-" : String(m.offset)}
                                  </td>
                                  <td className="bp-mono">{String(m.initial_value || "-")}</td>
                                  <td>{String(m.comment || "-")}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </div>
    </section>
  );
}
