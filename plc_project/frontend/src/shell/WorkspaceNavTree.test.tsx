import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { WorkspaceNavTree, resolveDefaultNavOpen } from "./WorkspaceNavTree";
import { WorkspaceOverview } from "./WorkspaceOverview";
import type { BlueprintStation } from "../state/stationWorkspace";

const stations: BlueprintStation[] = [
  {
    station: "ST00",
    number: 0,
    name: "单元调度",
    file: "cell.yaml",
    role: "process",
    ports: {},
    steps: [],
    sequences: {},
  },
  {
    station: "ST01",
    number: 1,
    name: "上料站",
    file: "stations/ST01.yaml",
    ports: {},
    steps: [],
    sequences: {},
  },
];

const stationText = (id: string) => (id === "ST00" ? "单元调度" : id === "ST01" ? "上料站" : id);

describe("WorkspaceNavTree", () => {
  it("resolves default open state across 1440, 1280 and 390 viewports", () => {
    expect(resolveDefaultNavOpen(1440, null)).toBe(true);
    expect(resolveDefaultNavOpen(1440, false)).toBe(false);
    expect(resolveDefaultNavOpen(1280, true)).toBe(false);
    expect(resolveDefaultNavOpen(390, true)).toBe(false);
  });

  it("renders expanded project tree with overview, 5 step groups, stations and sub-tabs", () => {
    const html = renderToStaticMarkup(
      <WorkspaceNavTree
        open={true}
        onToggleOpen={vi.fn()}
        activeStep="blueprint"
        view={{ level: "station", station: "ST01" }}
        stations={stations}
        stationText={stationText}
        hasBlueprint={true}
        documentsCount={1}
        intakePct={100}
        ioSummary={{ total: 26, bound: 18, pending: 8, conflicts: 0 }}
        afChecked={true}
        afViolationsCount={0}
        jobsCount={1}
        runtimeConnected={false}
        bindingSubTab="io"
        deliverySubTab="replay"
        onSelectOverview={vi.fn()}
        onSelectIntake={vi.fn()}
        onSelectBlueprintOverview={vi.fn()}
        onSelectBlueprintStation={vi.fn()}
        onSelectBinding={vi.fn()}
        onSelectDelivery={vi.fn()}
        onSelectRuntimeOverview={vi.fn()}
        onSelectRuntimeStation={vi.fn()}
      />,
    );

    expect(html).toContain("工程目录");
    expect(html).toContain("工程总览（5 步卡片）");
    expect(html).toContain("① 需求与资料");
    expect(html).toContain("② 逻辑蓝图");
    expect(html).toContain("项目总图");
    expect(html).toContain("上料站");
    expect(html).toContain("③ 实体 IO 与通信");
    expect(html).toContain("18/26");
    expect(html).toContain("④ 验证与生成博途");
    expect(html).toContain("⑤ 调试运行");
  });

  it("includes codesys and hardware sub-items under delivery in the nav tree (H-G3)", () => {
    const html = renderToStaticMarkup(
      <WorkspaceNavTree
        open={true}
        onToggleOpen={vi.fn()}
        activeStep="delivery"
        view={{ level: "project" }}
        stations={stations}
        stationText={stationText}
        hasBlueprint={true}
        documentsCount={0}
        intakePct={100}
        ioSummary={null}
        afChecked={true}
        afViolationsCount={0}
        jobsCount={0}
        runtimeConnected={false}
        bindingSubTab="io"
        deliverySubTab="codesys"
        onSelectOverview={vi.fn()}
        onSelectIntake={vi.fn()}
        onSelectBlueprintOverview={vi.fn()}
        onSelectBlueprintStation={vi.fn()}
        onSelectBinding={vi.fn()}
        onSelectDelivery={vi.fn()}
        onSelectRuntimeOverview={vi.fn()}
        onSelectRuntimeStation={vi.fn()}
      />,
    );
    expect(html).toContain("导出 CODESYS (L1)");
    expect(html).toContain("硬件与平台绑定");
  });

  it("renders 48px icon rail when collapsed", () => {
    const html = renderToStaticMarkup(
      <WorkspaceNavTree
        open={false}
        onToggleOpen={vi.fn()}
        activeStep="overview"
        view={{ level: "project" }}
        stations={stations}
        stationText={stationText}
        hasBlueprint={true}
        documentsCount={0}
        intakePct={80}
        ioSummary={null}
        afChecked={false}
        afViolationsCount={0}
        jobsCount={0}
        runtimeConnected={false}
        bindingSubTab="io"
        deliverySubTab="native"
        onSelectOverview={vi.fn()}
        onSelectIntake={vi.fn()}
        onSelectBlueprintOverview={vi.fn()}
        onSelectBlueprintStation={vi.fn()}
        onSelectBinding={vi.fn()}
        onSelectDelivery={vi.fn()}
        onSelectRuntimeOverview={vi.fn()}
        onSelectRuntimeStation={vi.fn()}
      />,
    );

    expect(html).toContain("bp-nav-rail");
    expect(html).toContain("工程总览");
    expect(html).toContain("①");
    expect(html).toContain("⑤");
  });
});

describe("WorkspaceOverview", () => {
  it("renders 5 engineering flow cards with KPIs and station shortcuts", () => {
    const html = renderToStaticMarkup(
      <WorkspaceOverview
        projectName="电动工具自动化测试台架"
        sourceLabelText="AF V3.0 工程"
        specHash="45012df45821abcdef"
        stations={stations}
        stationText={stationText}
        unconfirmedAssumptionsCount={0}
        documentsCount={2}
        intakePct={100}
        ioSummary={{ total: 26, bound: 18, pending: 8, conflicts: 0 }}
        afChecked={true}
        afViolationsCount={0}
        jobsCount={1}
        runtimeConnected={false}
        dockOpen={false}
        onSelectStep={vi.fn()}
        onSelectStation={vi.fn()}
        onSelectDeliveryTab={vi.fn()}
        onOpenChat={vi.fn()}
      />,
    );

    expect(html).toContain("电动工具自动化测试台架");
    expect(html).toContain("① 需求与资料");
    expect(html).toContain("② 逻辑蓝图");
    expect(html).toContain("③ 实体 IO 与通信绑定");
    expect(html).toContain("④ 验证与生成博途");
    expect(html).toContain("⑤ 调试运行");
    expect(html).toContain("18/26 已绑定");
    expect(html).toContain("0 违规 · 通过");
    expect(html).toContain("生成 .zap19");
    expect(html).toContain("仿真回放");
    expect(html).toContain("展开对话助手");
  });
});
