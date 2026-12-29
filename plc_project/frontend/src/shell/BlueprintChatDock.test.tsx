import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import {
  BlueprintChatDock,
  formatConversationScope,
  summarizeConversationBadges,
} from "./BlueprintChatDock";
import { WorkspaceRightDock, resolveStepDockOpen } from "./WorkspaceRightDock";
import type { ExtendedBlueprintConversation, ExtendedBlueprintProposal } from "./BlueprintWorkspace";
import type { IntakeSession } from "../state/stationWorkspace";

const stationText = (id: string) => (id === "ST01" ? "上料站" : id === "ST60" ? "工具站" : id);
const explain = (t: string) => t;

describe("WorkspaceRightDock & 5-step smart visibility", () => {
  it("resolves default dock open state across all 5 steps and overview", () => {
    expect(resolveStepDockOpen("overview", true)).toBe(false);
    expect(resolveStepDockOpen("intake", false)).toBe(true);
    expect(resolveStepDockOpen("blueprint", true)).toBe(true);
    expect(resolveStepDockOpen("blueprint", false)).toBe(false);
    expect(resolveStepDockOpen("binding", true)).toBe(false);
    expect(resolveStepDockOpen("delivery", true)).toBe(false);
    expect(resolveStepDockOpen("runtime", false)).toBe(true);
  });

  it("renders collapsed slim rail with attention badge when dock is hidden", () => {
    const html = renderToStaticMarkup(
      <WorkspaceRightDock
        open={false}
        activeTab="chat"
        tabs={[{ id: "chat", label: "对话", badge: 1 }]}
        onTabChange={vi.fn()}
        onToggleOpen={vi.fn()}
        railTitle="互锁优化"
        attentionCount={2}
      >
        <div>ignored</div>
      </WorkspaceRightDock>,
    );
    expect(html).toContain("bp-dock-rail");
    expect(html).toContain("互锁优化");
    expect(html).toContain("有 2 项待处理");
  });

  it("renders tabs in open dock without duplicating panels", () => {
    const html = renderToStaticMarkup(
      <WorkspaceRightDock
        open={true}
        activeTab="editor"
        tabs={[
          { id: "chat", label: "对话", badge: 1 },
          { id: "editor", label: "步骤编辑 · 53" },
        ]}
        onTabChange={vi.fn()}
        onToggleOpen={vi.fn()}
      >
        <div>步骤编辑器内容</div>
      </WorkspaceRightDock>,
    );
    expect(html).toContain("步骤编辑 · 53");
    expect(html).toContain("步骤编辑器内容");
    expect(html).toContain("收起");
  });
});

describe("BlueprintChatDock pre-blueprint & multi-conversation mode", () => {
  const sampleIntake: IntakeSession = {
    session_id: "s1",
    project_id: "p1",
    turn_count: 1,
    messages: [
      { role: "user", content: "上料站抓取工件" },
      { role: "assistant", content: "请确认安全门触发后的停机方式" },
    ],
    spec: {},
    domain_status: {
      architecture: "complete",
      stations: "complete",
      devices: "incomplete",
      safety: "incomplete",
      interfaces: "assumed",
    },
    blocking_gaps: [
      {
        id: "gap_1",
        domain: "safety",
        question: "安全门断开如何处理？",
        options: [{ id: "o1", label: "受控停机", value: "stop_step=900" }],
      },
    ],
    assumptions: [],
    ready_to_generate: false,
    completeness_pct: 60,
  };

  it("locks pre-blueprint chat to single intake interview and renders intake messages", () => {
    const html = renderToStaticMarkup(
      <BlueprintChatDock
        hasBlueprint={false}
        activeStep="intake"
        busy={false}
        specHash=""
        llmStatus={{ configured: true, model: "deepseek-chat", base_url: "https://api.deepseek.com/v1" }}
        onRefreshLlm={vi.fn()}
        intakePrompt=""
        onIntakePromptChange={vi.fn()}
        intakeSession={sampleIntake}
        intakeAnalysis={null}
        onIntakeTurn={vi.fn()}
        onResetIntake={vi.fn()}
        conversations={[]}
        activeConversation={null}
        currentScopeLabel="项目总图"
        currentViewScope="project"
        showClosedConversations={false}
        onToggleShowClosed={vi.fn()}
        onCreateConversation={vi.fn()}
        onSwitchConversation={vi.fn()}
        onRenameConversation={vi.fn()}
        onToggleArchiveConversation={vi.fn()}
        onDeleteConversation={vi.fn()}
        prompt=""
        onPromptChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        proposal={null}
        conflict={null}
        rebasedFrom={null}
        rebaseReviewed={false}
        onRebaseReviewedChange={vi.fn()}
        onApplyProposal={vi.fn()}
        onRebaseProposal={vi.fn()}
        onDiscardProposal={vi.fn()}
        activeConfirmPlan={null}
        onConfirmPlan={vi.fn()}
        onCancelPlan={vi.fn()}
        activeClarify={null}
        activeCandidates={[]}
        onSelectCandidate={vi.fn()}
        onLocateStep={vi.fn()}
        onScopeReview={vi.fn()}
        onCloseReview={vi.fn()}
        stationText={stationText}
        explain={explain}
      />,
    );

    expect(html).toContain("初始化工艺访谈");
    expect(html).toContain("已梳理 60%");
    expect(html).toContain("生成蓝图后，可在此开启多个主题修订对话");
    expect(html).toContain("上料站抓取工件");
    expect(html).toContain("安全门断开如何处理？");
    expect(html).not.toContain("+ 新对话");
  });

  it("formats conversation scope and badges, renders messages and inline proposal review", () => {
    expect(formatConversationScope("project", stationText)).toBe("项目总图");
    expect(formatConversationScope({ level: "station", station: "ST01", step: 30 }, stationText)).toBe(
      "上料站 · 步 30",
    );
    expect(
      summarizeConversationBadges({
        pending_draft_id: "prop-1",
        pending_draft_stale: true,
        status: "open",
        drafts: ["prop-1"],
      }),
    ).toEqual({ hasDraft: true, stale: true, closed: false });

    const conv: ExtendedBlueprintConversation = {
      id: "c1",
      project_id: "p1",
      title: "换电稳态优化",
      scope: { level: "station", station: "ST60", step: 53 },
      status: "open",
      drafts: ["prop-99"],
      pending_draft_id: "prop-99",
      pending_draft_stale: false,
      messages: [
        { id: "m1", role: "user", text: "把等待换电完成改为 500ms", ts: "2026-12-16T10:15:00Z" },
        {
          id: "m2",
          role: "assistant",
          text: "已生成草案，请确认差异。",
          proposal_id: "prop-99",
          ts: "2026-12-16T10:15:05Z",
        },
      ],
    };

    const proposal: ExtendedBlueprintProposal = {
      proposal_id: "prop-99",
      project_id: "p1",
      conversation_id: "c1",
      base_hash: "aaaa11112222",
      candidate_hash: "bbbb33334444",
      operation: { kind: "nl", station: "ST60" },
      files: {},
      diff: "--- a/stations/ST60.yaml\n+++ b/stations/ST60.yaml\n-stable_ms: 300\n+stable_ms: 500",
      state: "draft",
      preview: {
        spec_hash: "bbbb33334444",
        source_sha256: "src",
        project: {
          name: "Cell",
          title: "Cell",
          profile: {},
          signal_count: 0,
          signals: {},
          stations: [],
        },
        manifest: { blocks: [] },
        alarms: [],
        scl: {},
        signals_csv: "",
        source_map: { entries: [] },
        touched_stations: ["ST60"],
      },
    };

    const html = renderToStaticMarkup(
      <BlueprintChatDock
        hasBlueprint={true}
        activeStep="blueprint"
        busy={false}
        specHash="aaaa11112222"
        onRefreshLlm={vi.fn()}
        intakePrompt=""
        onIntakePromptChange={vi.fn()}
        intakeSession={sampleIntake}
        intakeAnalysis={null}
        onIntakeTurn={vi.fn()}
        onResetIntake={vi.fn()}
        conversations={[conv]}
        activeConversation={conv}
        currentScopeLabel="工具站 / 第 53 步"
        currentViewScope={{ level: "station", station: "ST60", step: 53 }}
        showClosedConversations={false}
        onToggleShowClosed={vi.fn()}
        onCreateConversation={vi.fn()}
        onSwitchConversation={vi.fn()}
        onRenameConversation={vi.fn()}
        onToggleArchiveConversation={vi.fn()}
        onDeleteConversation={vi.fn()}
        prompt=""
        onPromptChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        proposal={proposal}
        conflict={null}
        rebasedFrom={null}
        rebaseReviewed={false}
        onRebaseReviewedChange={vi.fn()}
        onApplyProposal={vi.fn()}
        onRebaseProposal={vi.fn()}
        onDiscardProposal={vi.fn()}
        activeConfirmPlan={null}
        onConfirmPlan={vi.fn()}
        onCancelPlan={vi.fn()}
        activeClarify={null}
        activeCandidates={[]}
        onSelectCandidate={vi.fn()}
        onLocateStep={vi.fn()}
        onScopeReview={vi.fn()}
        onCloseReview={vi.fn()}
        stationText={stationText}
        explain={explain}
      />,
    );

    expect(html).toContain("换电稳态优化");
    expect(html).toContain("+ 新对话");
    expect(html).toContain("把等待换电完成改为 500ms");
    expect(html).toContain("已生成草案，请确认差异。");
    expect(html).toContain("待审查草案");
    expect(html).toContain("确认应用到工程版本");
    expect(html).toContain("查看建站访谈记录 (2)");
  });

  it("renders auto-repair recovery button when workflow blocking gap has no preset options", () => {
    const stuckIntake: IntakeSession = {
      session_id: "sess-stuck",
      project_id: "prj-stuck",
      turn_count: 2,
      messages: [{ role: "assistant", content: "已保留需求，但工序预检未通过：缺少操作" }],
      spec: {},
      domain_status: { architecture: "complete", stations: "incomplete" },
      blocking_gaps: [
        {
          id: "workflow",
          domain: "stations",
          question: "没有参与任何动作或条件的元件：工具侧作业设备",
          reason: "工序预检未通过",
          options: [],
        },
      ],
      assumptions: [],
      ready_to_generate: false,
      completeness_pct: 90,
    };

    const html = renderToStaticMarkup(
      <BlueprintChatDock
        hasBlueprint={false}
        activeStep="intake"
        busy={false}
        specHash=""
        onRefreshLlm={vi.fn()}
        intakePrompt=""
        onIntakePromptChange={vi.fn()}
        intakeSession={stuckIntake}
        intakeAnalysis={null}
        onIntakeTurn={vi.fn()}
        onResetIntake={vi.fn()}
        conversations={[]}
        activeConversation={null}
        currentScopeLabel="项目总图"
        currentViewScope="project"
        showClosedConversations={false}
        onToggleShowClosed={vi.fn()}
        onCreateConversation={vi.fn()}
        onSwitchConversation={vi.fn()}
        onRenameConversation={vi.fn()}
        onToggleArchiveConversation={vi.fn()}
        onDeleteConversation={vi.fn()}
        prompt=""
        onPromptChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        proposal={null}
        conflict={null}
        rebasedFrom={null}
        rebaseReviewed={false}
        onRebaseReviewedChange={vi.fn()}
        onApplyProposal={vi.fn()}
        onRebaseProposal={vi.fn()}
        onDiscardProposal={vi.fn()}
        activeConfirmPlan={null}
        onConfirmPlan={vi.fn()}
        onCancelPlan={vi.fn()}
        activeClarify={null}
        activeCandidates={[]}
        onSelectCandidate={vi.fn()}
        onLocateStep={vi.fn()}
        onScopeReview={vi.fn()}
        onCloseReview={vi.fn()}
        stationText={stationText}
        explain={explain}
      />,
    );

    expect(html).toContain("没有参与任何动作或条件的元件：工具侧作业设备");
    expect(html).not.toContain("自动整理并修复工序");
    expect(html).toContain("提交完整工位逻辑");
    expect(html).toContain("填入速写模板");
  });

  it("renders immediate pending status bubble and inline error banner during intake processing", () => {
    const stuckIntake: IntakeSession = {
      session_id: "sess-busy",
      project_id: "prj-busy",
      turn_count: 1,
      messages: [{ role: "user", content: "按作业号取放工具并运行" }],
      spec: {},
      domain_status: { architecture: "complete", stations: "incomplete" },
      blocking_gaps: [
        {
          id: "workflow",
          domain: "stations",
          question: "松开工具并回执 缺少对应的交接请求",
          reason: "工序预检未通过",
          options: [],
        },
      ],
      assumptions: [],
      ready_to_generate: false,
      completeness_pct: 90,
    };

    const html = renderToStaticMarkup(
      <BlueprintChatDock
        hasBlueprint={false}
        activeStep="intake"
        busy={true}
        error="无法连接后台网关（gateway:8000）"
        specHash=""
        onRefreshLlm={vi.fn()}
        intakePrompt=""
        onIntakePromptChange={vi.fn()}
        intakeSession={stuckIntake}
        intakeAnalysis={null}
        onIntakeTurn={vi.fn()}
        onResetIntake={vi.fn()}
        conversations={[]}
        activeConversation={null}
        currentScopeLabel="项目总图"
        currentViewScope="project"
        showClosedConversations={false}
        onToggleShowClosed={vi.fn()}
        onCreateConversation={vi.fn()}
        onSwitchConversation={vi.fn()}
        onRenameConversation={vi.fn()}
        onToggleArchiveConversation={vi.fn()}
        onDeleteConversation={vi.fn()}
        prompt=""
        onPromptChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        proposal={null}
        conflict={null}
        rebasedFrom={null}
        rebaseReviewed={false}
        onRebaseReviewedChange={vi.fn()}
        onApplyProposal={vi.fn()}
        onRebaseProposal={vi.fn()}
        onDiscardProposal={vi.fn()}
        activeConfirmPlan={null}
        onConfirmPlan={vi.fn()}
        onCancelPlan={vi.fn()}
        activeClarify={null}
        activeCandidates={[]}
        onSelectCandidate={vi.fn()}
        onLocateStep={vi.fn()}
        onScopeReview={vi.fn()}
        onCloseReview={vi.fn()}
        stationText={stationText}
        explain={explain}
      />,
    );

    expect(html).toContain("正在按最新描述重算…");
    expect(html).toContain("正在分析工艺并校验工序结构，请稍候…");
    expect(html).toContain("无法连接后台网关（gateway:8000）");
  });

  it("renders optimistic user bubble immediately in Mode B and filters malformed candidates while showing rich step details", () => {
    const emptyConv: ExtendedBlueprintConversation = {
      id: "c-opt",
      project_id: "p1",
      title: "工具位放回逻辑",
      scope: "project",
      status: "open",
      drafts: [],
      messages: [],
    };

    const html = renderToStaticMarkup(
      <BlueprintChatDock
        hasBlueprint={true}
        activeStep="blueprint"
        busy={true}
        specHash="aaaa11112222"
        onRefreshLlm={vi.fn()}
        intakePrompt=""
        onIntakePromptChange={vi.fn()}
        intakeSession={null}
        intakeAnalysis={null}
        onIntakeTurn={vi.fn()}
        onResetIntake={vi.fn()}
        conversations={[emptyConv]}
        activeConversation={emptyConv}
        pendingUserMessage="工具休息工位增加旋转气缸松开保护步骤"
        currentScopeLabel="项目总图"
        currentViewScope="project"
        showClosedConversations={false}
        onToggleShowClosed={vi.fn()}
        onCreateConversation={vi.fn()}
        onSwitchConversation={vi.fn()}
        onRenameConversation={vi.fn()}
        onToggleArchiveConversation={vi.fn()}
        onDeleteConversation={vi.fn()}
        prompt=""
        onPromptChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        proposal={null}
        conflict={null}
        rebasedFrom={null}
        rebaseReviewed={false}
        onRebaseReviewedChange={vi.fn()}
        onApplyProposal={vi.fn()}
        onRebaseProposal={vi.fn()}
        onDiscardProposal={vi.fn()}
        activeConfirmPlan={null}
        onConfirmPlan={vi.fn()}
        onCancelPlan={vi.fn()}
        activeClarify={null}
        activeCandidates={[
          "修改步骤" as unknown as never,
          {
            station: "ST01",
            station_name: "工具休息工位1",
            step: 18,
            name: "确认工具放回在位",
            call_path: "主流程 (18 · 确认工具放回在位)",
            wait: "ToolPresent.Active",
            actions: "ClampValve.Home()",
            timeout_ms: 5000,
            behavior_diff: "在确认工具放回在位前插入旋转气缸伸出步骤",
          },
        ]}
        onSelectCandidate={vi.fn()}
        onLocateStep={vi.fn()}
        onScopeReview={vi.fn()}
        onCloseReview={vi.fn()}
        stationText={stationText}
        explain={explain}
      />,
    );

    expect(html).not.toContain("描述你想调整的控制逻辑，系统会先生成草案与差异预览");
    expect(html).toContain("工具休息工位增加旋转气缸松开保护步骤");
    expect(html).toContain("正在理解需求并规划蓝图修改，请稍候…");
    expect(html).not.toContain("· 步 ·");
    expect(html).toContain("工具休息工位1（ST01） · 步 18 · 确认工具放回在位");
    expect(html).toContain("等待条件：");
    expect(html).toContain("ToolPresent.Active");
    expect(html).toContain("当前动作：");
    expect(html).toContain("ClampValve.Home()");
    expect(html).toContain("5000 ms");
  });

  it("renders progressive single-question hint and multi-question batch submit controls", () => {
    const multiIntake: IntakeSession = {
      ...sampleIntake,
      blocking_gaps: [
        sampleIntake.blocking_gaps[0],
        {
          id: "gap_2",
          domain: "devices",
          question: "休息工位是否配置保护盖锁紧气缸？",
          options: [{ id: "o2", label: "带双到位锁紧气缸", value: "has_dock=true" }],
        },
      ],
    };
    const multiHtml = renderToStaticMarkup(
      <BlueprintChatDock
        hasBlueprint={false}
        activeStep="intake"
        busy={false}
        specHash=""
        llmStatus={{ configured: true, model: "deepseek-chat", base_url: "https://api.deepseek.com/v1" }}
        onRefreshLlm={vi.fn()}
        intakePrompt=""
        onIntakePromptChange={vi.fn()}
        intakeSession={multiIntake}
        intakeAnalysis={null}
        onIntakeTurn={vi.fn()}
        onResetIntake={vi.fn()}
        conversations={[]}
        activeConversation={null}
        currentScopeLabel="项目总图"
        currentViewScope="project"
        showClosedConversations={false}
        onToggleShowClosed={vi.fn()}
        onCreateConversation={vi.fn()}
        onSwitchConversation={vi.fn()}
        onRenameConversation={vi.fn()}
        onToggleArchiveConversation={vi.fn()}
        onDeleteConversation={vi.fn()}
        prompt=""
        onPromptChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        proposal={null}
        conflict={null}
        rebasedFrom={null}
        rebaseReviewed={false}
        onRebaseReviewedChange={vi.fn()}
        onApplyProposal={vi.fn()}
        onRebaseProposal={vi.fn()}
        onDiscardProposal={vi.fn()}
        activeConfirmPlan={null}
        onConfirmPlan={vi.fn()}
        onCancelPlan={vi.fn()}
        activeClarify={null}
        activeCandidates={[]}
        onSelectCandidate={vi.fn()}
        onLocateStep={vi.fn()}
        onScopeReview={vi.fn()}
        onCloseReview={vi.fn()}
        stationText={stationText}
        explain={explain}
      />,
    );
    expect(multiHtml).toContain("共 <strong>2</strong> 项待确认");
    expect(multiHtml).toContain("问题 1/2");
    expect(multiHtml).toContain("问题 2/2");
    expect(multiHtml).toContain("提交已选回答 (0/2)");
  });

  it("renders SAFETY_CRITICAL badge and requires secondary confirmation checkbox on safety proposals", () => {
    const safetyProposal: ExtendedBlueprintProposal = {
      proposal_id: "prop-safety-1",
      project_id: "p1",
      conversation_id: "c1",
      base_hash: "aaaa11112222",
      candidate_hash: "bbbb33334444",
      operation: { kind: "delete_step", station: "ST60", step: 35 },
      files: {},
      diff: "- step 35",
      state: "draft",
      graph_diff: {
        touched_stations: ["ST60"],
        risk_level: "SAFETY_CRITICAL",
        requires_second_confirmation: true,
        risk_reasons: [
          { rule: "removed_step_or_device", level: "SAFETY_CRITICAL", where: "ST60#35", message: "删除工艺步骤: ST60#35" },
        ],
      },
      preview: {
        spec_hash: "bbbb33334444",
        source_sha256: "src1",
        project: { name: "P", title: "P", profile: {}, signal_count: 0, signals: {}, stations: [] },
        manifest: { blocks: [] },
        alarms: [],
        scl: {},
        signals_csv: "",
        source_map: { entries: [] },
      },
    };
    const safetyConv: ExtendedBlueprintConversation = {
      id: "c1",
      project_id: "p1",
      title: "安全审查",
      scope: "project",
      drafts: ["prop-safety-1"],
      messages: [],
    };
    const html = renderToStaticMarkup(
      <BlueprintChatDock
        hasBlueprint={true}
        activeStep="blueprint"
        busy={false}
        specHash="aaaa11112222"
        llmStatus={{ configured: true, model: "deepseek-chat", base_url: "https://api.deepseek.com/v1" }}
        onRefreshLlm={vi.fn()}
        intakePrompt=""
        onIntakePromptChange={vi.fn()}
        intakeSession={null}
        intakeAnalysis={null}
        onIntakeTurn={vi.fn()}
        onResetIntake={vi.fn()}
        conversations={[safetyConv]}
        activeConversation={safetyConv}
        currentScopeLabel="项目总图"
        currentViewScope="project"
        showClosedConversations={false}
        onToggleShowClosed={vi.fn()}
        onCreateConversation={vi.fn()}
        onSwitchConversation={vi.fn()}
        onRenameConversation={vi.fn()}
        onToggleArchiveConversation={vi.fn()}
        onDeleteConversation={vi.fn()}
        prompt=""
        onPromptChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        proposal={safetyProposal}
        conflict={null}
        rebasedFrom={null}
        rebaseReviewed={false}
        onRebaseReviewedChange={vi.fn()}
        onApplyProposal={vi.fn()}
        onRebaseProposal={vi.fn()}
        onDiscardProposal={vi.fn()}
        activeConfirmPlan={null}
        onConfirmPlan={vi.fn()}
        onCancelPlan={vi.fn()}
        activeClarify={null}
        activeCandidates={[]}
        onSelectCandidate={vi.fn()}
        onLocateStep={vi.fn()}
        onScopeReview={vi.fn()}
        onCloseReview={vi.fn()}
        stationText={stationText}
        explain={explain}
      />,
    );
    expect(html).toContain("安全关键 SAFETY_CRITICAL");
    expect(html).toContain("删除工艺步骤: ST60#35");
    expect(html).toContain("我已复核上述安全关键变更并确认签核（SAFETY_CRITICAL）");
  });

  it("gates BlueprintChatDock 生成蓝图 button when coordinationNeedsConfirm is true (H-G2)", () => {
    const readyIntake: IntakeSession = {
      ...sampleIntake,
      blocking_gaps: [],
      ready_to_generate: true,
      completeness_pct: 100,
    };
    const html = renderToStaticMarkup(
      <BlueprintChatDock
        hasBlueprint={false}
        activeStep="intake"
        busy={false}
        specHash=""
        llmStatus={{ configured: true, model: "deepseek-chat", base_url: "https://api.deepseek.com/v1" }}
        onRefreshLlm={vi.fn()}
        intakePrompt=""
        onIntakePromptChange={vi.fn()}
        intakeSession={readyIntake}
        intakeAnalysis={null}
        onIntakeTurn={vi.fn()}
        onResetIntake={vi.fn()}
        onGenerateFromIntake={vi.fn()}
        canGenerateFromIntake={true}
        coordinationNeedsConfirm={true}
        conversations={[]}
        activeConversation={null}
        currentScopeLabel="项目总图"
        currentViewScope="project"
        showClosedConversations={false}
        onToggleShowClosed={vi.fn()}
        onCreateConversation={vi.fn()}
        onSwitchConversation={vi.fn()}
        onRenameConversation={vi.fn()}
        onToggleArchiveConversation={vi.fn()}
        onDeleteConversation={vi.fn()}
        prompt=""
        onPromptChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        proposal={null}
        conflict={null}
        rebasedFrom={null}
        rebaseReviewed={false}
        onRebaseReviewedChange={vi.fn()}
        onApplyProposal={vi.fn()}
        onRebaseProposal={vi.fn()}
        onDiscardProposal={vi.fn()}
        activeConfirmPlan={null}
        onConfirmPlan={vi.fn()}
        onCancelPlan={vi.fn()}
        activeClarify={null}
        activeCandidates={[]}
        onSelectCandidate={vi.fn()}
        onLocateStep={vi.fn()}
        onScopeReview={vi.fn()}
        onCloseReview={vi.fn()}
        stationText={stationText}
        explain={explain}
      />,
    );
    expect(html).toContain("请先在左侧核对互斥区、优先级、释放条件与复核复位策略");
    const idx = html.indexOf(">生成蓝图</button>");
    expect(idx).toBeGreaterThan(-1);
    const btnTag = html.slice(html.lastIndexOf("<button", idx), idx);
    expect(btnTag).toContain('disabled=""');
  });
});
