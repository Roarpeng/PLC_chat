import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { FlowTemplateModal, quickLocalMatch } from "./FlowTemplateModal";
import { FlowNodeTuner } from "./FlowNodeTuner";
import type { BlueprintStation, FlowTemplateSchema } from "../state/stationWorkspace";

const MOCK_TEMPLATES: FlowTemplateSchema[] = [
  {
    id: "std.pick_pair",
    version: 1,
    name: "标准取料流程（H2S / S2H）",
    short_badge: "STD-PICK v1",
    category: "物料搬运与防撞握手",
    description: "内置 00~70 步取料安全握手逻辑",
    roles: ["pair", "attach_hand", "station_only"],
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
    id: "std.place_pair",
    version: 1,
    name: "标准放料流程（H2S / S2H）",
    short_badge: "STD-PLACE v1",
    category: "物料搬运与防撞握手",
    description: "内置 00~70 步放料与授权锁紧逻辑",
    roles: ["pair", "attach_hand", "station_only"],
    capabilities: [],
    params: [],
    hooks: [],
    default_profile: {
      controller: "plc_direct",
      end_effector: "gripper",
      has_fixture: true,
      part_sensor: "single",
      force_guard: false,
    },
    default_params: { t_act_ms: 1500 },
  },
];

describe("FlowTemplateModal & FlowNodeTuner", () => {
  it("matches templates and hardware capabilities automatically by node name", () => {
    const pickHit = quickLocalMatch("真空上料取料位", MOCK_TEMPLATES);
    expect(pickHit?.template_id).toBe("std.pick_pair");
    expect(pickHit?.inferred_profile.end_effector).toBe("vacuum");
    expect(pickHit?.inferred_profile.has_fixture).toBe(true);

    const placeHit = quickLocalMatch("机器人无治具下料放料站", MOCK_TEMPLATES);
    expect(placeHit?.template_id).toBe("std.place_pair");
    expect(placeHit?.inferred_profile.controller).toBe("robot_job");
    expect(placeHit?.inferred_profile.has_fixture).toBe(false);
  });

  it("renders FlowTemplateModal with node name input and pairing options", () => {
    const html = renderToStaticMarkup(
      <FlowTemplateModal
        open={true}
        busy={false}
        initialTemplates={MOCK_TEMPLATES}
        stations={[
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
    expect(html).toContain("标准流程节点库 · 一键植入");
    expect(html).toContain("接入已有执行器（1对N复用）");
    expect(html).toContain("植入流程并生成提案");
  });

  it("renders FlowNodeTuner for attached vs detached flow nodes", () => {
    const baseStation: BlueprintStation = {
      station: "ST01",
      name: "取料工位",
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
          step_range: [0, 70],
          locked_steps: [20, 30, 50, 60, 70],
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
      ],
    };

    const attachedHtml = renderToStaticMarkup(
      <FlowNodeTuner
        station={baseStation}
        busy={false}
        draftPending={false}
        onTune={vi.fn()}
        onDetach={vi.fn()}
      />,
    );
    expect(attachedHtml).toContain("STD-PICK v1");
    expect(attachedHtml).toContain("对接：ST10");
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
