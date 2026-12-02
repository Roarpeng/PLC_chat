import { useEffect, useMemo, useState } from "react";
import type { HostCommItem, IoBindingView } from "../state/stationWorkspace";

export interface BlueprintStepBindingProps {
  bindingView: IoBindingView | null;
  busy: boolean;
  onRefresh: (useLlm?: boolean) => Promise<void>;
  onApplyBindings: (
    bindings: { signal: string; address: string; tag_name?: string }[],
    allowManual: boolean,
  ) => Promise<void>;
  onApplyHostComm: (items: HostCommItem[]) => Promise<void>;
  onGoStep: (step: "intake" | "delivery") => void;
}

const STATUS_LABEL: Record<string, { text: string; tone: "ok" | "warn" | "err" | "muted" }> = {
  bound: { text: "已绑定", tone: "ok" },
  suggested: { text: "推荐待确认", tone: "warn" },
  conflict: { text: "冲突", tone: "err" },
  unbound: { text: "未绑定", tone: "muted" },
};

export function BlueprintStepBinding({
  bindingView,
  busy,
  onRefresh,
  onApplyBindings,
  onApplyHostComm,
  onGoStep,
}: BlueprintStepBindingProps) {
  const [subTab, setSubTab] = useState<"io" | "host" | "db">("io");
  const [allowManual, setAllowManual] = useState(false);
  const [drafts, setDrafts] = useState<Record<string, { address: string; tag_name: string }>>({});
  const [selectedHostIdx, setSelectedHostIdx] = useState<Record<number, boolean>>({});

  useEffect(() => {
    setDrafts({});
  }, [bindingView]);

  const rows = bindingView?.rows ?? [];
  const summary = bindingView?.summary ?? {
    total: 0,
    bound: 0,
    pending: 0,
    suggested_high: 0,
    conflicts: 0,
  };
  const availableEntries = bindingView?.available_entries ?? [];
  const hostComm = bindingView?.host_comm ?? [];
  const dbBlocks = bindingView?.db_blocks ?? [];

  const pendingDraftList = useMemo(() => {
    return Object.entries(drafts).map(([signal, val]) => ({
      signal,
      address: val.address.trim(),
      tag_name: val.tag_name.trim(),
    }));
  }, [drafts]);

  const suggestedBindings = useMemo(() => {
    return rows
      .filter((r) => r.status === "suggested" && r.suggestion?.address)
      .map((r) => ({
        signal: r.signal,
        address: r.suggestion!.address,
        tag_name: r.suggestion!.tag_name || r.signal,
      }));
  }, [rows]);

  const handleSaveDrafts = async () => {
    if (!pendingDraftList.length) return;
    await onApplyBindings(pendingDraftList, allowManual);
    setDrafts({});
  };

  const handleAdoptAllSuggested = async () => {
    if (!suggestedBindings.length) return;
    await onApplyBindings(suggestedBindings, false);
  };

  const handleSyncHostComm = async () => {
    const picked = hostComm.filter((_, idx) => selectedHostIdx[idx] ?? true);
    if (!picked.length) return;
    await onApplyHostComm(picked);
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
            <span>高置信推荐</span>
            <strong>{summary.suggested_high}</strong>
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
            上位机通信表 DB_Host ({hostComm.length})
          </button>
          <button
            type="button"
            aria-current={subTab === "db"}
            onClick={() => setSubTab("db")}
          >
            已解析博途 DB ({dbBlocks.length})
          </button>
        </div>

        {subTab === "io" && (
          <>
            <div className="bp-toolbar-inline">
              <div className="bp-card__actions">
                <button
                  type="button"
                  className="bp-primary"
                  disabled={busy || suggestedBindings.length === 0}
                  onClick={() => void handleAdoptAllSuggested()}
                >
                  一键采纳推荐匹配 ({suggestedBindings.length})
                </button>
                <button type="button" disabled={busy} onClick={() => void onRefresh(true)}>
                  AI 语义推荐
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
                    {rows.map((row) => {
                      const draft = drafts[row.signal];
                      const currentAddr = draft ? draft.address : row.address;
                      const currentTag = draft
                        ? draft.tag_name
                        : row.tag_name || row.suggestion?.tag_name || row.signal;
                      const compatEntries = availableEntries.filter((e) => e.dir === row.dir);
                      const statusMeta = STATUS_LABEL[row.status] || STATUS_LABEL.unbound;

                      return (
                        <tr key={row.signal}>
                          <td>
                            <span className={`bp-pill bp-pill--${statusMeta.tone}`}>
                              {statusMeta.text}
                            </span>
                          </td>
                          <td>
                            <div className="bp-mono">{row.signal}</div>
                            <div className="bp-muted">{row.label}</div>
                            {row.suggestion && !row.address && (
                              <div className="bp-hint-line">
                                推荐: <code>{row.suggestion.address}</code> ({row.suggestion.tag_name} ·{" "}
                                {Math.round(row.suggestion.score * 100)}%)
                              </div>
                            )}
                          </td>
                          <td>
                            <code>
                              {row.dir} · {row.type}
                            </code>
                          </td>
                          <td>
                            {row.station} · {row.component}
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
                                {compatEntries.map((entry) => (
                                  <option key={entry.id} value={entry.logical_address}>
                                    {entry.logical_address} · {entry.name}
                                    {entry.comment ? ` (${entry.comment})` : ""}
                                  </option>
                                ))}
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
                                  void onApplyBindings(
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
                                  void onApplyBindings([{ signal: row.signal, address: "" }], true)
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
            {hostComm.length === 0 ? (
              <div className="bp-empty-inline">
                暂未上传上位机通信表（可在第 ① 步上传 .xlsx / .csv 通信点表，或使用默认 AF DB_Host 契约）。
              </div>
            ) : (
              <>
                <div className="bp-toolbar-inline">
                  <p className="bp-muted">
                    勾选需要写入 <code>DB_Host</code>（Param / Status）的通信字段：
                  </p>
                  <button
                    type="button"
                    className="bp-primary"
                    disabled={busy}
                    onClick={() => void handleSyncHostComm()}
                  >
                    同步选中字段至 DB_Host
                  </button>
                </div>
                <div className="bp-table-wrap">
                  <table className="bp-data-table">
                    <thead>
                      <tr>
                        <th>启用</th>
                        <th>方向</th>
                        <th>字段名</th>
                        <th>数据类型</th>
                        <th>偏移</th>
                        <th>说明</th>
                      </tr>
                    </thead>
                    <tbody>
                      {hostComm.map((item, idx) => {
                        const checked = selectedHostIdx[idx] ?? true;
                        return (
                          <tr key={`${item.field_name}:${idx}`}>
                            <td>
                              <input
                                type="checkbox"
                                checked={checked}
                                onChange={(e) =>
                                  setSelectedHostIdx((prev) => ({ ...prev, [idx]: e.target.checked }))
                                }
                              />
                            </td>
                            <td>
                              <code>{item.direction}</code>
                            </td>
                            <td className="bp-mono">{item.field_name}</td>
                            <td>
                              <code>{item.data_type}</code>
                            </td>
                            <td className="bp-mono">{item.offset || "-"}</td>
                            <td>{item.comment || item.label || "-"}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </>
            )}
          </div>
        )}

        {subTab === "db" && (
          <div>
            {dbBlocks.length === 0 ? (
              <div className="bp-empty-inline">
                暂无已解析的博途 DB（可在第 ① 步上传博途打印 PDF 或 `.scl/.db` 源文件）。
              </div>
            ) : (
              <div className="bp-chip-row">
                {dbBlocks.map((db, idx) => (
                  <pre key={idx} className="bp-db-card">
                    {JSON.stringify(db, null, 2)}
                  </pre>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </section>
  );
}
