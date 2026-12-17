import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { FlowTemplateModal, quickLocalMatch } from "./FlowTemplateModal";
import { FlowNodeTuner } from "./FlowNodeTuner";
import type { BlueprintStation, FlowTemplateSchema } from "../state/stationWorkspace";

const MOCK_TEMPLATES: FlowTemplateSchema[] = [
  {
    id: "std.pick_place_station",
    version: 1,
    name: "标准取放工位（取料 + 放料双流程）",
    short_badge: "STD-P&P v1",
    category: "标准工位节点",
    description: "内置 00~70 取料+放料双流程与 H2S/S2H 安全互锁",
    is_custom: false,
    base_template_id: "",
    roles: ["pair", "attach_hand", "attach_existing", "station_only"],
    capabilities: [
      {
        key: "controller",
        label: "执行器控制方式",
        kind: "enum",
        default: "plc_direct",
        options: [
          { value: "plc_direct", label: "PLC 直控轴/执行器" },
          { value: "robot_job", label: "机器人 Job 模式" },
        ],
      },
      {
        key: "end_effector",
        label: "末端执行形式",
        kind: "enum",
        default: "gripper",
        options: [
          { value: "gripper", label: "机械夹爪（双位气缸）" },
          { value: "vacuum", label: "真空吸盘（含破真空吹气）" },
        ],
      },
      {
        key: "has_fixture",
        label: "工位定位/夹紧治具",
        kind: "bool",
        default: true,
        options: [],
      },
      {
        key: "part_sensor",
        label: "工位物料检测方式",
        kind: "enum",
        default: "single",
        options: [
          { value: "single", label: "单光电（反相判空）" },
          { value: "dual", label: "有/无双传感（带互斥防呆）" },
        ],
      },
      {
        key: "force_guard",
        label: "切入/落位接触力监控",
        kind: "bool",
        default: false,
        options: [],
      },
    ],
    params: [
      { key: "stable_ms", label: "Step 40 夹持/负压稳定延时", type: "int", default: 120, unit: "ms" },
      { key: "t_act_ms", label: "Step 40 抓取与闭环超时", type: "int", default: 1500, unit: "ms" },
    ],
    hooks: [
      {
        key: "on_pre_pick",
        label: "取料前附加条件",
        step_no: 0,
        description: "附加在待机自检跃迁判据上",
        fields: [{ key: "extra_wait", label: "附加等待条件表达式", type: "str" }],
      },
    ],
    default_profile: {
      controller: "plc_direct",
      end_effector: "gripper",
      has_fixture: true,
      part_sensor: "single",
      force_guard: false,
    },
    default_params: {
      stable_ms: 120,
      t_act_ms: 1500,
    },
  },
  {
    id: "std.general_work_station",
    version: 1,
    name: "通用作业工位（加工 / 检测 / 装配）",
    short_badge: "STD-WORK v1",
    category: "标准工位节点",
    description: "面向拧紧、焊接、视觉检测的 00~40 标准作业工位骨架",
    is_custom: false,
    base_template_id: "",
    roles: ["station_only", "attach_existing"],
    capabilities: [
      { key: "has_fixture", label: "定位/夹紧气缸", kind: "bool", default: true, options: [] },
      { key: "has_result_ok", label: "工艺合格结果信号 (OK)", kind: "bool", default: false, options: [] },
    ],
    params: [{ key: "work_dwell_ms", label: "Step 20 作业保持/稳态时间", type: "int", default: 500, unit: "ms" }],
    hooks: [],
    default_profile: { has_fixture: true, has_part_sensor: true, has_result_ok: false, fault_fixture_policy: "hold" },
    default_params: { work_dwell_ms: 500 },
  },
  {
    id: "custom.dock01",
    version: 1,
    name: "定制真空换爪位",
    short_badge: "VAC-DOCK",
    category: "自定义工位模板",
    description: "已调好真空防摔默认值",
    is_custom: true,
    base_template_id: "std.pick_place_station",
    keywords: ["真空换爪", "定制换爪"],
    roles: ["pair", "attach_existing", "station_only"],
    capabilities: [],
    params: [],
    hooks: [],
    default_profile: { controller: "robot_job", end_effector: "vacuum", has_fixture: false },
    default_params: { stable_ms: 180 },
  },
];

describe("FlowTemplateModal & FlowNodeTuner", () => {
  it("matches station templates and custom keywords automatically by node name", () => {
    const pickHit = quickLocalMatch("真空上料取料位", MOCK_TEMPLATES);
    expect(pickHit?.template_id).toBe("std.pick_place_station");
    expect(pickHit?.inferred_profile.end_effector).toBe("vacuum");
    expect(pickHit?.inferred_profile.has_fixture).toBe(true);

    const dockHit = quickLocalMatch("工具休息工位 旋转气缸保护 KUKA机器人", MOCK_TEMPLATES);
    expect(dockHit?.template_id).toBe("std.pick_place_station");
    expect(dockHit?.inferred_profile.controller).toBe("robot_job");
    expect(dockHit?.inferred_profile.has_fixture).toBe(true);

    const workHit = quickLocalMatch("视觉拍照检测拧紧工位", MOCK_TEMPLATES);
    expect(workHit?.template_id).toBe("std.general_work_station");
    expect(workHit?.inferred_profile.has_result_ok).toBe(true);

    const customHit = quickLocalMatch("3号定制换爪工作台", MOCK_TEMPLATES);
    expect(customHit?.template_id).toBe("custom.dock01");
    expect(customHit?.inferred_profile.end_effector).toBe("vacuum");
  });

  it("renders FlowTemplateModal with station catalog, custom actions, and instance count", () => {
    const html = renderToStaticMarkup(
      <FlowTemplateModal
        open={true}
        busy={false}
        initialTemplates={MOCK_TEMPLATES}
        stations={[
          {
            station: "ST00",
            name: "主调度",
            file: "stations/ST00.yaml",
            number: 0,
            role: "process",
            steps: [],
            sequences: {},
            ports: {},
          },
          {
            station: "ST10",
            name: "标准移栽执行器",
            file: "stations/ST10.yaml",
            number: 10,
            steps: [],
            sequences: {},
            ports: {},
            flow_nodes: [
              {
                id: "fn_pick_hand_ST01",
                template: "std.pick_pair",
                version: 1,
                role: "hand",
                step_range: [100, 170],
                locked_steps: [120, 130, 150, 160, 170],
                profile: {},
                params: {},
                hooks: {},
              },
            ],
          },
        ]}
        onClose={vi.fn()}
        onSubmit={vi.fn()}
      />,
    );
    expect(html).toContain("新建 / 植入标准工位节点");
    expect(html).toContain("STD-P&amp;P v1");
    expect(html).toContain("STD-WORK v1");
    expect(html).toContain("VAC-DOCK");
    expect(html).toContain("同类实例数量");
    expect(html).toContain("自动接入单元调度");
    expect(html).toContain("+ 新增自定义模板");
    expect(html).not.toContain("仅取料");

    const attachHtml = renderToStaticMarkup(
      <FlowTemplateModal
        open={true}
        busy={false}
        initialTemplates={MOCK_TEMPLATES}
        initialMode="attach_existing"
        initialTargetStation="ST01"
        initialNodeName="工具休息工位1"
        stations={[
          {
            station: "ST01",
            name: "工具休息工位1",
            file: "stations/T01.yaml",
            number: 1,
            steps: [],
            sequences: {},
            ports: {},
          },
          {
            station: "ST03",
            name: "机器人单元",
            file: "stations/T02.yaml",
            number: 3,
            steps: [],
            sequences: {},
            ports: {},
            devices: { Robot: { driver: "robot_job", label: "KUKA" } },
          },
        ]}
        onClose={vi.fn()}
        onSubmit={vi.fn()}
      />,
    );
    expect(attachHtml).toContain("目标物理工位");
    expect(attachHtml).toContain("配对执行器 / 机器人");
    expect(attachHtml).toContain("成套挂载 00–70 取料 + 放料双流程到现有工位");
  });

  it("renders FlowNodeTuner with flow tabs and save-as-template button", () => {
    const baseStation: BlueprintStation = {
      station: "ST01",
      name: "取放工位",
      file: "stations/ST01.yaml",
      number: 1,
      steps: [],
      sequences: {},
      ports: {},
      flow_nodes: [
        {
          id: "fn_pick_ST01",
          template: "std.pick_pair",
          version: 1,
          label: "真空上料取料位",
          role: "station",
          peer_station: "ST10",
          step_range: [100, 170],
          locked_steps: [120, 130, 150, 160, 170],
          profile: {
            controller: "plc_direct",
            end_effector: "vacuum",
            has_fixture: true,
            part_sensor: "single",
            force_guard: false,
          },
          params: { stable_ms: 120, t_act_ms: 1500 },
          hooks: { on_pre_pick: { extra_wait: "Host.Start" } },
          detached: false,
        },
        {
          id: "fn_place_ST01",
          template: "std.place_pair",
          version: 1,
          label: "真空上料放料位",
          role: "station",
          peer_station: "ST10",
          step_range: [200, 270],
          locked_steps: [220, 230, 250, 260, 270],
          profile: {},
          params: { blow_ms: 80 },
          hooks: {},
          detached: false,
        },
      ],
    };

    const attachedHtml = renderToStaticMarkup(
      <FlowNodeTuner
        projectId="prj-test"
        station={baseStation}
        busy={false}
        draftPending={false}
        onTune={vi.fn()}
        onDetach={vi.fn()}
      />,
    );
    expect(attachedHtml).toContain("取料流程（步 100–170）");
    expect(attachedHtml).toContain("放料流程（步 200–270）");
    expect(attachedHtml).toContain("STD-PICK v1");
    expect(attachedHtml).toContain("对接：ST10");
    expect(attachedHtml).toContain("存为自定义模板");
    expect(attachedHtml).toContain("L1 参数微调");
    expect(attachedHtml).toContain("L3 逃生舱：拆解为普通步骤");

    const detachedStation: BlueprintStation = {
      ...baseStation,
      flow_nodes: [{ ...baseStation.flow_nodes![0], detached: true }],
    };
    const detachedHtml = renderToStaticMarkup(
      <FlowNodeTuner
        station={detachedStation}
        busy={false}
        draftPending={false}
        onTune={vi.fn()}
        onDetach={vi.fn()}
        onSwitchRawEditor={vi.fn()}
      />,
    );
    expect(detachedHtml).toContain("已拆解（自由编辑）");
    expect(detachedHtml).toContain("前往单步编辑");
  });
});
