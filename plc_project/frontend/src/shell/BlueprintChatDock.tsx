import { useEffect, useRef, useState } from "react";
import { CapacityReview } from "./BlueprintAssistant";
import { appendExample, CRAFT_PRESETS } from "./BlueprintStepIntake";
import { intakeNames, intakeText } from "./stationLabels";
import { IntakeGapList } from "./IntakeGapList";
import type { DockStepId } from "./WorkspaceRightDock";
import type {
  BlueprintAnalysis,
  BlueprintConversation,
  ClarifyCandidate,
  ClarifyPayload,
  ConfirmPlanPayload,
  IntakeSession,
  LlmStatus,
} from "../state/stationWorkspace";
import {
  detectConflictCollisions,
  type ConflictState,
  type ExtendedBlueprintConversation,
  type ExtendedBlueprintProposal,
  type GatewayDiagnostic,
} from "./BlueprintWorkspace";

const DOMAIN_LABEL: Record<string, string> = {
  architecture: "架构与调度",
  stations: "物理工位",
  devices: "共享驱动与 ID",
  safety: "安全与异常",
  interfaces: "外部接口",
};

const short = (value?: string) => (value ? value.slice(0, 12) : "空白");

/** 将对话 scope 格式化为面向工程师的可读标签。 */
export function formatConversationScope(
  scope: BlueprintConversation["scope"],
  stationText: (id: string) => string,
): string {
  if (!scope || scope === "project") return "项目总图";
  if (typeof scope === "string") {
    const [stationPart, stepPart] = scope.split(":");
    if (!stationPart) return "项目总图";
    const stationLabel = stationText(stationPart);
    return stepPart ? `${stationLabel} · 步 ${stepPart}` : stationLabel;
  }
  if (scope.station) {
    const stationLabel = stationText(scope.station);
    return scope.step != null ? `${stationLabel} · 步 ${scope.step}` : stationLabel;
  }
  return "项目总图";
}

/** 汇总单条对话的草案、基线过期与归档状态，供多对话列表渲染徽标。 */
export function summarizeConversationBadges(
  item: Pick<BlueprintConversation, "pending_draft_id" | "pending_draft_stale" | "status" | "drafts"> & {
    closed?: boolean;
  },
  _currentSpecHash?: string,
): { hasDraft: boolean; stale: boolean; closed: boolean } {
  const closed = Boolean(item.closed || item.status === "closed");
  const hasDraft =
    item.pending_draft_id !== undefined
      ? Boolean(item.pending_draft_id)
      : Boolean(item.drafts && item.drafts.length > 0);
  const stale = Boolean(hasDraft && item.pending_draft_stale);
  return { hasDraft, stale, closed };
}

export interface BlueprintChatDockProps {
  hasBlueprint: boolean;
  activeStep: DockStepId;
  busy: boolean;
  error?: string;
  specHash: string;
  llmStatus?: LlmStatus | null;
  onRefreshLlm: () => void;

  // 建站前：单一初始化工艺访谈
  intakePrompt: string;
  onIntakePromptChange: (value: string) => void;
  intakeSession: IntakeSession | null;
  intakeAnalysis: BlueprintAnalysis | null;
  pendingIntakeMessage?: string;
  onIntakeTurn: (message: string, selectedOptions?: Record<string, string>) => void;
  onResetIntake: () => void;
  onGenerateFromIntake?: () => void;
  canGenerateFromIntake?: boolean;
  coordinationNeedsConfirm?: boolean;

  // 建站后：多议题工程对话
  conversations: ExtendedBlueprintConversation[];
  activeConversation: ExtendedBlueprintConversation | null;
  pendingUserMessage?: string;
  currentScopeLabel: string;
  currentViewScope: BlueprintConversation["scope"];
  showClosedConversations: boolean;
  onToggleShowClosed: () => void;
  onCreateConversation: (title: string, scope: BlueprintConversation["scope"]) => void;
  onSwitchConversation: (id: string) => void;
  onRenameConversation: (id: string, title: string) => void;
  onToggleArchiveConversation: (id: string, closed: boolean) => void;
  onDeleteConversation: (id: string) => void;

  // 对话输入与内联交互卡片
  prompt: string;
  onPromptChange: (value: string) => void;
  onSubmitPrompt: () => void;
  quickPrompts?: string[];
  proposal: ExtendedBlueprintProposal | null;
  conflict: ConflictState | null;
  rebasedFrom: {
    proposal_id?: string;
    base_hash?: string;
    candidate_hash?: string;
    diff?: string;
  } | null;
  rebaseReviewed: boolean;
  onRebaseReviewedChange: (checked: boolean) => void;
  onApplyProposal: (safetyConfirmation?: { confirmSafety: boolean; reason: string; confirmedBy?: string }) => void;
  onRebaseProposal: () => void;
  onDiscardProposal: () => void;
  onAckAssumption?: (id: string, status: "confirmed" | "rejected") => void;
  activeConfirmPlan: ConfirmPlanPayload | null;
  onConfirmPlan: (planId: string) => void;
  onCancelPlan: () => void;
  activeClarify: ClarifyPayload | null;
  activeCandidates: ClarifyCandidate[];
  onSelectCandidate: (station: string, step: number) => void;
  onLocateStep: (station: string, step: number) => void;
  onScopeReview: (choice: "position" | "tool") => void;
  onCloseReview: () => void;
  onGoBlueprint?: () => void;
  stationText: (id: string) => string;
  explain: (text: string) => string;
}

export function BlueprintChatDock(props: BlueprintChatDockProps) {
  const {
    hasBlueprint,
    activeStep,
    busy,
    error,
    specHash,
    llmStatus,
    onRefreshLlm,
    intakePrompt,
    onIntakePromptChange,
    intakeSession,
    intakeAnalysis,
    pendingIntakeMessage,
    onIntakeTurn,
    onResetIntake,
    onGenerateFromIntake,
    canGenerateFromIntake,
    coordinationNeedsConfirm = false,
    conversations,
    activeConversation,
    pendingUserMessage,
    currentScopeLabel,
    currentViewScope,
    showClosedConversations,
    onToggleShowClosed,
    onCreateConversation,
    onSwitchConversation,
    onRenameConversation,
    onToggleArchiveConversation,
    onDeleteConversation,
    prompt,
    onPromptChange,
    onSubmitPrompt,
    quickPrompts,
    proposal,
    conflict,
    rebasedFrom,
    rebaseReviewed,
    onRebaseReviewedChange,
    onApplyProposal,
    onRebaseProposal,
    onDiscardProposal,
    onAckAssumption,
    activeConfirmPlan,
    onConfirmPlan,
    onCancelPlan,
    activeClarify,
    activeCandidates,
    onSelectCandidate,
    onLocateStep,
    onScopeReview,
    onCloseReview,
    onGoBlueprint,
    stationText,
    explain,
  } = props;

  const [showOriginal, setShowOriginal] = useState(false);
  const [listOpen, setListOpen] = useState(false);
  const [newChatTitle, setNewChatTitle] = useState("");
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renamingTitle, setRenamingTitle] = useState("");
  const [safetyConfirmed, setSafetyConfirmed] = useState(false);
  const [safetyAckReason, setSafetyAckReason] = useState("");
  const [safetyConfirmedBy, setSafetyConfirmedBy] = useState("");
  const [showConfirmedAssumptions, setShowConfirmedAssumptions] = useState(false);
  const threadRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    setSafetyConfirmed(false);
    setSafetyAckReason("");
    setSafetyConfirmedBy("");
  }, [proposal?.proposal_id]);

  const riskLevel = proposal?.graph_diff?.risk_level || "PROCESS_LOGIC";
  const requiresSafetyConfirmation = Boolean(
    proposal?.graph_diff?.requires_second_confirmation || riskLevel === "SAFETY_CRITICAL",
  );
  const riskReasons = proposal?.graph_diff?.risk_reasons || [];

  const llmUnconfigured = Boolean(llmStatus && !llmStatus.configured);
  const names = intakeNames(intakeAnalysis, intakeSession);
  const explainIntake = (value: string) => (showOriginal ? value : intakeText(value, names));

  const visibleConversations = conversations.filter(
    (item) => showClosedConversations || (!item.closed && item.status !== "closed"),
  );
  const openCount = conversations.filter(
    (item) => !item.closed && item.status !== "closed",
  ).length;

  const touchedStationsList = Array.from(
    new Set([
      ...(proposal?.graph_diff?.touched_stations || []),
      ...(proposal?.preview?.touched_stations || []),
    ]),
  );
  const reviewDiagnostics: GatewayDiagnostic[] =
    proposal?.diagnostics || proposal?.preview?.diagnostics || [];
  const conflictWarnings =
    conflict && proposal
      ? detectConflictCollisions(
          conflict.current_diff,
          proposal.diff,
          [...(conflict.warnings || []), ...(conflict.collisions || [])],
        )
      : [];

  useEffect(() => {
    const el = threadRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [
    hasBlueprint,
    busy,
    error,
    pendingIntakeMessage,
    pendingUserMessage,
    intakeSession?.messages?.length,
    activeConversation?.id,
    activeConversation?.messages?.length,
    proposal?.proposal_id,
    activeConfirmPlan?.plan_id,
    activeClarify?.message,
    activeCandidates.length,
  ]);

  // -------------------------------------------------------------------------
  // 模式 A：建站前 —— 单一「初始化工艺访谈」
  // -------------------------------------------------------------------------
  if (!hasBlueprint) {
    const blockingGaps = intakeSession?.blocking_gaps ?? [];
    const assumptions = intakeSession?.assumptions ?? [];
    const turnCount = intakeSession?.turn_count ?? 0;

    return (
      <section className="bp-chat-dock" aria-label="初始化工艺访谈">
        <div className="bp-chat-dock__head">
          <div className="bp-chat-dock__title">
            <strong>初始化工艺访谈</strong>
            <span className="bp-pill bp-pill--accent">
              已梳理 {intakeSession?.completeness_pct ?? 0}%
            </span>
          </div>
          <div className="bp-chat-dock__head-actions">
            {(names.size > 0 || (intakeSession?.messages?.length ?? 0) > 0) && (
              <button
                type="button"
                className="bp-chip-btn"
                aria-pressed={showOriginal}
                onClick={() => setShowOriginal((v) => !v)}
              >
                {showOriginal ? "按名称" : "原文"}
              </button>
            )}
            {turnCount > 0 && (
              <button type="button" disabled={busy} onClick={onResetIntake}>
                重新梳理
              </button>
            )}
          </div>
        </div>

        {intakeSession && (
          <div className="bp-chat-domain-bar" aria-label="工艺完备度">
            {Object.entries(intakeSession.domain_status || {}).map(([dom, st]) => (
              <span
                key={dom}
                className={`bp-domain-pill ${
                  st === "complete" ? "is-complete" : st === "assumed" ? "is-assumed" : ""
                }`}
              >
                {DOMAIN_LABEL[dom] || dom}
              </span>
            ))}
          </div>
        )}

        <div className="bp-chat-subhint">
          生成蓝图后，可在此开启多个主题修订对话。
        </div>

        <div className="bp-chat-thread" ref={threadRef}>
          {llmUnconfigured && (
            <div className="bp-llm-guide" role="status">
              <div className="bp-llm-guide__head">
                <strong>
                  <span className="bp-pill bp-pill--accent" style={{ marginRight: 8 }}>离线规则模式</span>
                  已启用本地确定性工艺引擎（可选连接模型）
                </strong>
                <button
                  type="button"
                  className="bp-chip-btn"
                  disabled={busy}
                  onClick={onRefreshLlm}
                >
                  重新检测
                </button>
              </div>
              <p className="bp-muted">
                {llmStatus?.reason ||
                  "未配置外部 LLM 时，仍可进行确定性工艺分析、白板编辑并生成 AF 蓝图。"}
              </p>
            </div>
          )}

          {turnCount === 0 && (
            <div className="bp-chat-presets" aria-label="常用工艺模板">
              <span className="bp-presets__label">参考工艺</span>
              <div className="bp-chip-row">
                {CRAFT_PRESETS.map((preset) => (
                  <button
                    key={preset.id}
                    type="button"
                    className="bp-chip-btn"
                    disabled={busy}
                    aria-pressed={intakePrompt === preset.prompt}
                    onClick={() => onIntakePromptChange(appendExample(intakePrompt, preset.prompt))}
                  >
                    {preset.title}
                  </button>
                ))}
              </div>
            </div>
          )}

          {(intakeSession?.messages || []).length === 0 && !pendingIntakeMessage && !busy ? (
            <div className="bp-chat-empty">
              描述设备组成、工位动作顺序、互锁与完成条件。系统会先逐轮核对缺口，确认后再生成蓝图。
            </div>
          ) : (
            (intakeSession?.messages || []).map((msg, idx) => (
              <div
                key={idx}
                className={`bp-chat-msg ${msg.role === "user" ? "is-user" : "is-assistant"}`}
              >
                <div className="bp-chat-msg__meta">
                  <strong>{msg.role === "user" ? "你" : "工艺助手"}</strong>
                </div>
                <div className="bp-chat-msg__body">{explainIntake(msg.content)}</div>
              </div>
            ))
          )}

          {blockingGaps.length > 0 && (
            <IntakeGapList
              gaps={blockingGaps}
              busy={busy}
              llmUnconfigured={llmUnconfigured}
              domainLabel={DOMAIN_LABEL}
              explain={explainIntake}
              onSubmit={onIntakeTurn}
              turnCount={intakeSession?.turn_count}
              turnBudget={intakeSession?.turn_budget}
              interviewMode={intakeSession?.interview_mode}
            />
          )}

          {assumptions.length > 0 && (() => {
            const settled = assumptions.filter((a) => a.confirmed || a.status === "confirmed" || a.status === "rejected");
            const pendingList = assumptions.filter((a) => !a.confirmed && a.status !== "confirmed" && a.status !== "rejected");
            return (
              <div className="bp-mini-card">
                <div className="bp-mini-card__head">
                  <strong>暂定条件 ({pendingList.length} 待核对)</strong>
                  <button
                    type="button"
                    className="bp-chip-btn"
                    onClick={() => setShowConfirmedAssumptions((v) => !v)}
                  >
                    {showConfirmedAssumptions ? "收起已确认假设" : `查看已确认假设 (${settled.length})`}
                  </button>
                </div>
                <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 6 }}>
                  {pendingList.map((asm) => (
                    <div key={asm.id} className="bp-chip-row" style={{ justifyContent: "space-between" }}>
                      <span className="bp-badge">{explainIntake(asm.label)}</span>
                      {onAckAssumption && (
                        <div className="bp-chip-row">
                          <button type="button" className="bp-chip-btn" disabled={busy} onClick={() => onAckAssumption(asm.id, "confirmed")}>
                            确认
                          </button>
                          <button type="button" className="bp-chip-btn" disabled={busy} onClick={() => onAckAssumption(asm.id, "rejected")}>
                            驳回
                          </button>
                        </div>
                      )}
                    </div>
                  ))}
                  {showConfirmedAssumptions && (settled.length > 0 ? settled.map((asm) => (
                    <div key={asm.id} className="bp-chip-row" style={{ justifyContent: "space-between", opacity: 0.85 }}>
                      <span>{explainIntake(asm.label)}</span>
                      <span className={`bp-pill ${asm.status === "rejected" ? "bp-pill--err" : "bp-pill--ok"}`}>
                        {asm.status === "rejected" ? "已驳回" : "已确认"}
                      </span>
                    </div>
                  )) : (
                    <span className="bp-muted">暂无已确认或驳回的假设</span>
                  ))}
                </div>
              </div>
            );
          })()}

          {pendingIntakeMessage && (
            <div className="bp-chat-msg is-user is-pending">
              <div className="bp-chat-msg__meta">
                <strong>你</strong>
                <span>发送中</span>
              </div>
              <div className="bp-chat-msg__body">{pendingIntakeMessage}</div>
            </div>
          )}

          {busy && (
            <div className="bp-chat-msg is-assistant is-pending" role="status" aria-live="polite">
              <div className="bp-chat-msg__meta">
                <strong>工艺助手</strong>
              </div>
              <div className="bp-chat-msg__body">正在分析工艺并校验工序结构，请稍候…</div>
            </div>
          )}
        </div>

        {error && (
          <div className="bp-error" role="alert" style={{ margin: "0 12px 8px" }}>
            {error}
          </div>
        )}

        <div className="bp-chat-input">
          <div className="bp-chat-input__status">
            {intakePrompt.trim()
              ? "Ctrl + Enter 发送描述，分析后再生成蓝图"
              : canGenerateFromIntake && coordinationNeedsConfirm
                ? "请先在左侧核对互斥区、优先级、释放条件与复核复位策略"
                : canGenerateFromIntake
                  ? "关键条件已明确，可在左侧或下方点击「生成蓝图」"
                  : blockingGaps.length
                    ? `还有 ${blockingGaps.length} 项需确认`
                    : "先说明设备、动作顺序与完成条件"}
          </div>
          <textarea
            rows={3}
            aria-label="工艺描述或补充说明"
            value={intakePrompt}
            disabled={busy}
            placeholder={
              turnCount > 0
                ? "补充上一轮工艺细节（Ctrl+Enter 发送）…"
                : "例如：上料站检测到工件后夹紧，收到加工站就绪信号后移交（Ctrl+Enter 发送）…"
            }
            onChange={(e) => onIntakePromptChange(e.target.value)}
            onKeyDown={(e) => {
              if (
                (e.ctrlKey || e.metaKey) &&
                e.key === "Enter" &&
                !e.nativeEvent.isComposing &&
                intakePrompt.trim() &&
                !busy
              ) {
                e.preventDefault();
                onIntakeTurn(intakePrompt);
              }
            }}
          />
          <div className="bp-chat-input__actions">
            <button
              type="button"
              className="bp-primary"
              disabled={busy || !intakePrompt.trim()}
              onClick={() => onIntakeTurn(intakePrompt)}
            >
              {busy ? "处理中…" : turnCount > 0 ? "发送补充" : "分析工艺"}
            </button>
            {onGenerateFromIntake && (canGenerateFromIntake || coordinationNeedsConfirm) && (
              <button
                type="button"
                disabled={busy || !canGenerateFromIntake || coordinationNeedsConfirm}
                title={
                  coordinationNeedsConfirm
                    ? "请先核对互斥区、优先级、释放条件与复核复位策略"
                    : undefined
                }
                onClick={onGenerateFromIntake}
              >
                生成蓝图
              </button>
            )}
          </div>
        </div>
      </section>
    );
  }

  // -------------------------------------------------------------------------
  // 模式 B：建站后 —— 多议题工程对话 + 内联草案审查
  // -------------------------------------------------------------------------
  const activeSummary = activeConversation
    ? summarizeConversationBadges(activeConversation, specHash)
    : { hasDraft: false, stale: false, closed: false };

  const validCandidates = activeCandidates.filter(
    (item) =>
      Boolean(item) &&
      typeof item === "object" &&
      typeof item.station === "string" &&
      item.station.trim().length > 0,
  );
  const showEmptyHint =
    (!activeConversation || activeConversation.messages.length === 0) &&
    !proposal &&
    !pendingUserMessage &&
    !busy &&
    !activeClarify &&
    validCandidates.length === 0;

  return (
    <section className="bp-chat-dock" aria-label="工程多对话助手">
      <div className="bp-chat-dock__head">
        <button
          type="button"
          className="bp-chat-picker-btn"
          aria-expanded={listOpen}
          onClick={() => setListOpen((v) => !v)}
          title="切换或管理项目内对话"
        >
          <span className="bp-chat-picker-btn__title">
            {activeConversation?.title || "工程对话"}
          </span>
          <span className="bp-badge">
            {activeConversation
              ? formatConversationScope(activeConversation.scope, stationText)
              : currentScopeLabel}
          </span>
          {llmUnconfigured && (
            <span className="bp-pill bp-pill--accent" title={llmStatus?.reason}>
              离线规则模式
            </span>
          )}
          {activeSummary.hasDraft && (
            <span
              className={
                activeSummary.stale ? "bp-pill bp-pill--err" : "bp-pill bp-pill--warn"
              }
            >
              {activeSummary.stale ? "草案过期" : "待审"}
            </span>
          )}
          <span className="bp-muted">({openCount}) ▾</span>
        </button>
        <button
          type="button"
          className="bp-chip-btn"
          disabled={busy}
          onClick={() => {
            setListOpen(true);
          }}
        >
          + 新对话
        </button>
      </div>

      {listOpen && (
        <div className="bp-chat-list-panel" aria-label="项目对话列表">
          <div className="bp-chat-subhint">
            同一项目下的对话共享当前最新蓝图版本；平行方案对比请用顶栏「创建验证副本」。
          </div>
          <div className="bp-inline-row">
            <input
              aria-label="新对话主题"
              value={newChatTitle}
              disabled={busy}
              onChange={(e) => setNewChatTitle(e.target.value)}
              placeholder={`新主题（绑定：${currentScopeLabel}）`}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.nativeEvent.isComposing && !busy) {
                  e.preventDefault();
                  const title = newChatTitle.trim() || `对话 ${conversations.length + 1}`;
                  onCreateConversation(title, currentViewScope);
                  setNewChatTitle("");
                }
              }}
            />
            <button
              type="button"
              className="bp-primary"
              disabled={busy}
              onClick={() => {
                const title = newChatTitle.trim() || `对话 ${conversations.length + 1}`;
                onCreateConversation(title, currentViewScope);
                setNewChatTitle("");
              }}
            >
              新建
            </button>
          </div>

          <div className="bp-chat-list-items">
            {visibleConversations.map((item) => {
              const badge = summarizeConversationBadges(item, specHash);
              const isActive = activeConversation?.id === item.id;
              return (
                <div
                  key={item.id}
                  className={isActive ? "bp-mini-card is-active" : "bp-mini-card"}
                >
                  {renamingId === item.id ? (
                    <div className="bp-inline-row">
                      <input
                        aria-label="重命名对话"
                        value={renamingTitle}
                        onChange={(e) => setRenamingTitle(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" && !e.nativeEvent.isComposing && renamingTitle.trim()) {
                            e.preventDefault();
                            onRenameConversation(item.id, renamingTitle.trim());
                            setRenamingId(null);
                            setRenamingTitle("");
                          }
                        }}
                      />
                      <button
                        type="button"
                        disabled={busy || !renamingTitle.trim()}
                        onClick={() => {
                          onRenameConversation(item.id, renamingTitle.trim());
                          setRenamingId(null);
                          setRenamingTitle("");
                        }}
                      >
                        保存
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setRenamingId(null);
                          setRenamingTitle("");
                        }}
                      >
                        取消
                      </button>
                    </div>
                  ) : (
                    <div className="bp-chat-list-row">
                      <button
                        type="button"
                        className="bp-chat-list-row__main"
                        onClick={() => {
                          onSwitchConversation(item.id);
                          setListOpen(false);
                        }}
                      >
                        <strong>{item.title}</strong>
                        <span className="bp-chat-list-row__meta">
                          <span className="bp-badge">
                            {formatConversationScope(item.scope, stationText)}
                          </span>
                          {badge.hasDraft && (
                            <span
                              className={
                                badge.stale ? "bp-pill bp-pill--err" : "bp-pill bp-pill--warn"
                              }
                            >
                              {badge.stale ? "基线已过期，需重算" : "草稿待审"}
                            </span>
                          )}
                          {badge.closed && <span className="bp-badge">已归档</span>}
                        </span>
                      </button>
                      <div className="bp-chat-list-row__ops">
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => {
                            setRenamingId(item.id);
                            setRenamingTitle(item.title);
                          }}
                        >
                          改名
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => onToggleArchiveConversation(item.id, !badge.closed)}
                        >
                          {badge.closed ? "恢复" : "归档"}
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => onDeleteConversation(item.id)}
                        >
                          删
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </div>

          <div className="bp-inline-row" style={{ justifyContent: "space-between" }}>
            <button type="button" onClick={onToggleShowClosed}>
              {showClosedConversations ? "隐藏已归档" : "显示全部对话"}
            </button>
            <button type="button" onClick={() => setListOpen(false)}>
              收起列表
            </button>
          </div>
        </div>
      )}

      {activeStep !== "blueprint" && (
        <div className="bp-chat-crossstep">
          <span>当前对话修改将生成逻辑蓝图草案，应用后可在逻辑蓝图查看。</span>
          {onGoBlueprint && (
            <button type="button" className="bp-chip-btn" onClick={onGoBlueprint}>
              去 ② 蓝图
            </button>
          )}
        </div>
      )}

      {(intakeSession?.messages?.length ?? 0) > 0 && (
        <details className="bp-chat-intake-archive">
          <summary>查看建站访谈记录 ({intakeSession?.messages.length})</summary>
          <div className="bp-chat-intake-archive__list">
            {(intakeSession?.messages || []).map((msg, idx) => (
              <div key={idx} className="bp-chat-intake-archive__item">
                <strong>{msg.role === "user" ? "你" : "工艺助手"}：</strong>
                <span>{explainIntake(msg.content)}</span>
              </div>
            ))}
          </div>
        </details>
      )}

      <div className="bp-chat-thread" ref={threadRef}>
        {showEmptyHint ? (
          <div className="bp-chat-empty">
            <p>围绕「{currentScopeLabel}」描述你想调整的控制逻辑，系统会先生成草案与差异预览。</p>
            <div className="bp-chip-row">
              {(quickPrompts && quickPrompts.length > 0
                ? quickPrompts
                : [
                    "将当前等待稳定时间改为 500ms",
                    "为当前工站补充超时报警分支",
                    "检查站间互锁与释放条件",
                  ]
              ).map((sample) => (
                <button
                  key={sample}
                  type="button"
                  className="bp-chip-btn"
                  disabled={busy}
                  onClick={() => onPromptChange(sample)}
                >
                  {sample}
                </button>
              ))}
            </div>
          </div>
        ) : (
          (activeConversation?.messages || []).map((msg) => (
            <div
              key={msg.id}
              className={`bp-chat-msg ${msg.role === "user" ? "is-user" : "is-assistant"}`}
            >
              <div className="bp-chat-msg__meta">
                <strong>{msg.role === "user" ? "你" : "工程助手"}</strong>
                <span>{msg.ts ? msg.ts.slice(11, 16) : ""}</span>
                {msg.proposal_id && (
                  <code className="bp-badge">草案 {msg.proposal_id.slice(0, 8)}</code>
                )}
              </div>
              <div className="bp-chat-msg__body">{explain(msg.text)}</div>
            </div>
          ))
        )}

        {pendingUserMessage && (
          <div className="bp-chat-msg is-user is-pending">
            <div className="bp-chat-msg__meta">
              <strong>你</strong>
              <span>发送中</span>
            </div>
            <div className="bp-chat-msg__body">{pendingUserMessage}</div>
          </div>
        )}

        {busy && (
          <div className="bp-chat-msg is-assistant is-pending" role="status" aria-live="polite">
            <div className="bp-chat-msg__meta">
              <strong>工程助手</strong>
            </div>
            <div className="bp-chat-msg__body">正在理解需求并规划蓝图修改，请稍候…</div>
          </div>
        )}

        {activeClarify?.review && (
          <CapacityReview
            data={activeClarify}
            busy={busy}
            onLocate={onLocateStep}
            onScope={onScopeReview}
            onClose={onCloseReview}
          />
        )}

        {activeConfirmPlan && (
          <div className="bp-confirm-plan" role="region" aria-label="待确认执行计划">
            <div className="bp-confirm-plan__head">
              <strong>先核对影响范围</strong>
              <div className="bp-chip-row">
                {(activeConfirmPlan.affected_stations || []).map((sid) => (
                  <span key={sid} className="bp-badge">
                    影响：{stationText(sid)}
                  </span>
                ))}
              </div>
            </div>
            <p style={{ margin: 0 }}>{explain(activeConfirmPlan.understood_summary || "")}</p>
            {(activeConfirmPlan.impact_reasons || []).length > 0 && (
              <ul>
                {(activeConfirmPlan.impact_reasons || []).map((reason, idx) => (
                  <li key={idx}>{explain(reason)}</li>
                ))}
              </ul>
            )}
            <div className="bp-card__actions">
              <button
                type="button"
                className="bp-primary"
                disabled={busy}
                onClick={() => onConfirmPlan(activeConfirmPlan.plan_id)}
              >
                生成草案并查看差异
              </button>
              <button type="button" disabled={busy} onClick={onCancelPlan}>
                重新说明
              </button>
            </div>
          </div>
        )}

        {activeClarify && !activeClarify.review && (
          <div className="bp-clarify-card" role="status" aria-label="需要补充理解的细节">
            {activeClarify.understood_summary ? (
              <div>{explain(activeClarify.understood_summary)}</div>
            ) : (
              !(activeClarify.questions || []).length &&
              !(activeClarify.unmapped_clauses || []).length &&
              activeClarify.message && <div>{explain(activeClarify.message)}</div>
            )}
            {(activeClarify.unmapped_clauses || []).length > 0 && (
              <div className="bp-clarify-warn">
                未完整映射的要求（不会静默忽略）：{(activeClarify.unmapped_clauses || []).join("；")}
              </div>
            )}
            {(activeClarify.questions || []).length > 0 && (
              <ul style={{ margin: 0, paddingLeft: 18 }}>
                {(activeClarify.questions || []).map((q, idx) => (
                  <li key={idx}>{explain(q)}</li>
                ))}
              </ul>
            )}
            <div className="bp-muted">在下方补充说明，继续核对这次修改。</div>
          </div>
        )}

        {validCandidates.length > 0 && (
          <div className="bp-candidates" aria-label="歧义候选目标">
            <p>存在多个匹配路径，请选择目标生成草案：</p>
            {validCandidates.map((item) => (
              <div key={`${item.station}:${item.step ?? 0}`} className="bp-candidate-row">
                <div className="bp-candidate-info">
                  <strong>
                    {item.station_name || stationText(item.station)}（{item.station}）
                    {item.step !== undefined && item.step !== null ? ` · 步 ${item.step}` : ""}
                    {item.name ? ` · ${item.name}` : ""}
                  </strong>
                  {item.call_path && (
                    <div className="bp-candidate-meta">{explain(item.call_path)}</div>
                  )}
                  {(item.wait || item.actions || item.timeout_ms != null) && (
                    <div className="bp-candidate-detail">
                      {item.wait && (
                        <div>
                          <span>等待条件：</span>
                          <code>{item.wait}</code>
                        </div>
                      )}
                      {item.actions && (
                        <div>
                          <span>当前动作：</span>
                          <code>{item.actions}</code>
                        </div>
                      )}
                      {item.timeout_ms != null && (
                        <div>
                          <span>超时时间：</span>
                          <code>{item.timeout_ms} ms</code>
                        </div>
                      )}
                    </div>
                  )}
                  {(item.behavior_diff || item.reason) && (
                    <div className="bp-muted">{explain(item.behavior_diff || item.reason || "")}</div>
                  )}
                </div>
                <div className="bp-card__actions">
                  <button type="button" onClick={() => onLocateStep(item.station, item.step)}>
                    定位
                  </button>
                  <button
                    type="button"
                    className="bp-primary"
                    disabled={busy}
                    onClick={() => onSelectCandidate(item.station, item.step)}
                  >
                    选择此步骤
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}

        {proposal && (
          <section className="bp-chat-proposal" aria-label="内联草案变更审查">
            <div className="bp-chat-proposal__head">
              <strong>待审查草案</strong>
              <span
                className={`bp-pill ${
                  riskLevel === "SAFETY_CRITICAL"
                    ? "bp-pill--danger"
                    : riskLevel === "TIMING_ONLY"
                      ? "bp-pill--ok"
                      : "bp-pill--accent"
                }`}
              >
                {riskLevel === "SAFETY_CRITICAL"
                  ? "安全关键 SAFETY_CRITICAL"
                  : riskLevel === "TIMING_ONLY"
                    ? "仅时序参数 TIMING_ONLY"
                    : "工艺逻辑 PROCESS_LOGIC"}
              </span>
              <span className="bp-mono">
                {short(proposal.base_hash)} → {short(proposal.candidate_hash)}
              </span>
            </div>
            <div className="bp-muted">
              触及工站：
              {touchedStationsList.length
                ? touchedStationsList.map(stationText).join("、")
                : "项目与站间关系"}
            </div>
            {riskReasons.length > 0 && (
              <ul style={{ margin: "6px 0", paddingLeft: 18, fontSize: 12 }}>
                {riskReasons.map((r, idx) => (
                  <li key={idx}>
                    <code>{r.rule}</code>：{r.message}
                  </li>
                ))}
              </ul>
            )}

            {reviewDiagnostics.length > 0 && (
              <div className="bp-alert-banner">
                {reviewDiagnostics.map((d, idx) => (
                  <div key={idx}>
                    [{d.severity || "error"}] {d.station ? stationText(d.station) : "总图"}:{" "}
                    {d.message}
                  </div>
                ))}
              </div>
            )}

            <details className="bp-chat-diff">
              <summary>YAML 差异预览</summary>
              <pre>{proposal.diff || "规格无文本变化"}</pre>
            </details>

            {conflict && (
              <div className="bp-conflict">
                <strong>版本冲突</strong>
                <p>另一操作已更新版本 {short(conflict.current_hash)}。</p>
                {conflictWarnings.length > 0 && (
                  <ul>
                    {conflictWarnings.map((w, idx) => (
                      <li key={idx}>{w}</li>
                    ))}
                  </ul>
                )}
                <button type="button" disabled={busy} onClick={onRebaseProposal}>
                  基于新版本重算
                </button>
              </div>
            )}

            {rebasedFrom && (
              <div className="bp-sub-notice">
                <p>
                  已重算：原 {short(rebasedFrom.base_hash)} → 新 {short(proposal.base_hash)}
                </p>
                <label className="bp-toggle-inline">
                  <input
                    type="checkbox"
                    checked={rebaseReviewed}
                    onChange={(e) => onRebaseReviewedChange(e.target.checked)}
                  />
                  <span>我已核对重算后差异</span>
                </label>
              </div>
            )}

            {requiresSafetyConfirmation && (
              <div
                className="bp-craft-warn"
                role="group"
                aria-label="安全关键变更二次确认"
                style={{ marginTop: 8, marginBottom: 8 }}
              >
                <label className="bp-toggle-inline">
                  <input
                    type="checkbox"
                    checked={safetyConfirmed}
                    onChange={(e) => setSafetyConfirmed(e.target.checked)}
                  />
                  <span>我已复核上述安全关键变更并确认签核（SAFETY_CRITICAL）</span>
                </label>
                <input
                  type="text"
                  placeholder="可选：签核人姓名 (confirmed_by)"
                  value={safetyConfirmedBy}
                  onChange={(e) => setSafetyConfirmedBy(e.target.value)}
                  style={{ width: "100%", marginTop: 6 }}
                />
                <input
                  type="text"
                  placeholder="可选：填写安全变更签核说明/依据"
                  value={safetyAckReason}
                  onChange={(e) => setSafetyAckReason(e.target.value)}
                  style={{ width: "100%", marginTop: 6 }}
                />
              </div>
            )}

            <div className="bp-chat-proposal__actions">
              <button
                type="button"
                className="bp-primary"
                disabled={
                  busy ||
                  Boolean(conflict) ||
                  (Boolean(rebasedFrom) && !rebaseReviewed) ||
                  (requiresSafetyConfirmation && !safetyConfirmed)
                }
                onClick={() =>
                  onApplyProposal(
                    requiresSafetyConfirmation
                      ? { confirmSafety: safetyConfirmed, reason: safetyAckReason, confirmedBy: safetyConfirmedBy.trim() }
                      : undefined,
                  )
                }
              >
                确认应用到工程版本
              </button>
              <button type="button" disabled={busy} onClick={onDiscardProposal}>
                关闭提案
              </button>
            </div>
          </section>
        )}
      </div>

      {error && (
        <div className="bp-error" role="alert" style={{ margin: "0 12px 8px" }}>
          {error}
        </div>
      )}

      <div className="bp-chat-input">
        <div className="bp-chat-input__head">
          <span className="bp-scope">{currentScopeLabel}</span>
          {activeClarify?.review && (
            <span className="bp-muted">请先完成上方工具位扩展核对</span>
          )}
        </div>
        <textarea
          rows={2}
          aria-label="描述蓝图修改"
          value={prompt}
          disabled={busy || Boolean(activeClarify?.review)}
          placeholder={
            activeClarify
              ? "补充上一条需求…"
              : "描述修改，例如让换电完成信号连续保持 500 ms（Enter 发送，Shift+Enter 换行）"
          }
          onChange={(e) => onPromptChange(e.target.value)}
          onKeyDown={(e) => {
            if (
              e.key === "Enter" &&
              !e.shiftKey &&
              !e.nativeEvent.isComposing &&
              prompt.trim() &&
              !busy &&
              !activeClarify?.review
            ) {
              e.preventDefault();
              onSubmitPrompt();
            }
          }}
        />
        <div className="bp-chat-input__actions">
          <button
            type="button"
            className="bp-primary"
            disabled={busy || !prompt.trim() || Boolean(activeClarify?.review)}
            onClick={onSubmitPrompt}
          >
            {busy ? "处理中…" : "预览修改"}
          </button>
        </div>
      </div>
    </section>
  );
}
