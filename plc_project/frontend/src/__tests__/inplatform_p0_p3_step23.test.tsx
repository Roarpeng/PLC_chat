import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import {
  BlueprintCanvas,
  buildSfcBranchEditOp,
  isTargetPortOccupied,
  planStationBatchConnectionOp,
  suggestFreePortName,
} from "../shell/BlueprintCanvas";
import { BlueprintInstanceEditor } from "../shell/BlueprintInstanceEditor";
import {
  BlueprintStepBinding,
  buildPendingBindingItems,
  buildUnbindBindingItem,
  collectInitialHostComm,
  isIoTypeCompatible,
  retainUnsavedDrafts,
  saveBindingDrafts,
} from "../shell/BlueprintStepBinding";
import { BlueprintStepEditor } from "../shell/BlueprintStepEditor";
import { FlowNodeTuner } from "../shell/FlowNodeTuner";
import { FlowTemplateModal } from "../shell/FlowTemplateModal";
import {
  buildBindingSavePayload,
  HardwareProfilePanel,
  serializeSafetyChannels,
} from "../shell/HardwareProfilePanel";
import { draftToStep, stepEdit, stepToDraft } from "../shell/stepEditor";
import type {
  BlueprintProject,
  BlueprintStation,
  FlowTemplateSchema,
  HardwareBindingSpec,
  IoBindingView,
  StationStep,
} from "../state/stationWorkspace";

function makeStep(fields: Partial<StationStep> & Record<string, unknown> = {}): StationStep {
  return {
    step: 10,
    name: "上料准备",
    do: [],
    then: [],
    stable_ms: 0,
    return: false,
    tool_on: false,
    when: [],
    next: 20,
    ...fields,
  } as StationStep;
}

function makeStation(overrides: Partial<BlueprintStation> = {}): BlueprintStation {
  return {
    station: "ST01",
    name: "上料工位",
    file: "stations/ST01.yaml",
    number: 1,
    initial_step: 10,
    fault_step: 999,
    ports: {
      Out_Ready: { direction: "out", type: "Bool", label: "就绪" },
      In_Ack: { direction: "in", type: "Bool", label: "应答" },
    },
    sequences: {},
    steps: [makeStep(), makeStep({ step: 20, name: "完成", next: 10 })],
    ...overrides,
  } as BlueprintStation;
}

function makeProject(stations: BlueprintStation[] = [makeStation()]): BlueprintProject {
  return {
    name: "TestCell",
    title: "测试单元",
    profile: {},
    signal_count: 0,
    signals: {},
    stations,
    links: {},
  } as BlueprintProject;
}

describe("P0-2 stepEditor & BlueprintStepEditor", () => {
  it("preserves timeoutAlarmReaction, requirement, unknown fields, and standalone timeout_ms", () => {
    const step = makeStep({
      requirement: "REQ-01: 上料到位超时 5s 停机",
      wait: "PartSen.Active",
      timeout_ms: 5000,
      on_timeout: null,
      custom_tag: "keep-me",
      placeholder: true,
    });
    const draft = stepToDraft(step);
    expect(draft.requirement).toBe("REQ-01: 上料到位超时 5s 停机");
    expect(draft.timeoutOn).toBe(false);
    expect(draft.timeoutMs).toBe("5000");
    expect(draft.extraFields).toEqual({ custom_tag: "keep-me", placeholder: true });

    // Editing another field must NOT wipe timeout_ms or unknown fields
    const edited = stepEdit(step, { ...draft, name: "上料等待" }, "ST01");
    expect(edited?.changes).toEqual({ name: "上料等待" });
    expect(edited?.changes).not.toHaveProperty("timeout_ms");

    const rebuilt = draftToStep({ ...draft, name: "上料等待" }) as StationStep & Record<string, unknown>;
    expect(rebuilt.timeout_ms).toBe(5000);
    expect(rebuilt.requirement).toBe("REQ-01: 上料到位超时 5s 停机");
    expect(rebuilt.custom_tag).toBe("keep-me");
    expect(rebuilt.placeholder).toBe(true);

    // Explicitly clearing timeoutMs clears timeout_ms
    const cleared = stepEdit(step, { ...draft, timeoutMs: "" }, "ST01");
    expect(cleared?.changes).toEqual({ timeout_ms: null });
  });

  it("preserves and edits on_timeout.alarm.reaction and when[].alarm.reaction", () => {
    const step = makeStep({
      wait: "Cyl.AtA",
      timeout_ms: 3000,
      on_timeout: {
        alarm: { component: "Cyl", problem: "伸出超时", reaction: "stop" },
        goto: undefined,
      },
      when: [
        {
          if: "Door.Open",
          alarm: { component: "Door", problem: "安全门打开", reaction: "hold" },
        },
      ],
    });
    const draft = stepToDraft(step);
    expect(draft.timeoutAlarmReaction).toBe("stop");
    expect(draft.when[0].alarmReaction).toBe("hold");
    expect(stepEdit(step, draft, "ST01")).toBeNull();

    const changed = stepEdit(
      step,
      {
        ...draft,
        timeoutAlarmReaction: "hold",
        when: [{ ...draft.when[0], alarmReaction: "abort" }],
      },
      "ST01",
    );
    expect(changed?.changes.on_timeout).toEqual({
      alarm: { component: "Cyl", problem: "伸出超时", reaction: "hold" },
    });
    expect(changed?.changes.when).toEqual([
      { if: "Door.Open", alarm: { component: "Door", problem: "安全门打开", reaction: "abort" } },
    ]);

    const st = makeStation({ steps: [step, makeStep({ step: 20, name: "结束" })] });
    const html = renderToStaticMarkup(
      <BlueprintStepEditor
        project={makeProject([st])}
        station={st}
        step={step}
        busy={false}
        draftPending={false}
        onSubmit={vi.fn()}
        onInsertAfter={vi.fn()}
        onDelete={vi.fn()}
        onMove={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    expect(html).toContain('aria-label="需求依据"');
    expect(html).toContain('aria-label="超时报警反应"');
    expect(html).toContain('aria-label="周期检查报警反应"');
    expect(html).not.toContain("在源码里维护");
  });
});

describe("BlueprintCanvas batch connect, region re-collapse & SFC branch wiring", () => {
  it("plans batch upsert_port + link when target in-port is occupied or missing", () => {
    const st1 = makeStation({ station: "ST01" });
    const st2 = makeStation({
      station: "ST02",
      ports: { In_Req: { direction: "in", type: "Bool", label: "请求" } },
    });
    const proj = makeProject([st1, st2]);
    proj.links = {
      L1: { source: "ST03.Out", target: "ST02.In_Req", relation: "占用", role: "request" },
    };

    expect(isTargetPortOccupied(proj, "ST02", "In_Req")).toBe(true);
    expect(isTargetPortOccupied(proj, "ST02", "In_Free")).toBe(false);
    const freePort = suggestFreePortName(st2, "In_ST01");
    expect(freePort).toBe("In_ST01");

    const op = planStationBatchConnectionOp({
      project: proj,
      sourceStation: "ST01",
      sourcePort: "Out_Ready",
      needCreateSourcePort: false,
      targetStation: "ST02",
      targetPort: freePort,
      needCreateTargetPort: true,
      portType: "Bool",
      role: "ack",
      relation: "握手回执",
    });
    expect(op.kind).toBe("batch");
    expect(op.operations).toHaveLength(2);
    expect((op.operations as Record<string, unknown>[])[0]).toMatchObject({
      kind: "upsert_port",
      station: "ST02",
      name: "In_ST01",
      direction: "in",
    });
    expect((op.operations as Record<string, unknown>[])[1]).toMatchObject({
      kind: "link",
      source: "ST01.Out_Ready",
      target: "ST02.In_ST01",
      role: "ack",
      relation: "握手回执",
    });
  });

  it("builds edit_step when wiring SFC branch handle and renders region re-collapse controls", () => {
    const st = makeStation({
      station: "ST01",
      region: "上料区",
      steps: [
        makeStep({ step: 10, name: "等待", when: [{ if: "Host.Cancel", goto: 999 }] }),
        makeStep({ step: 20, name: "旁路" }),
      ],
    });
    const branchOp = buildSfcBranchEditOp(st, 10, 20, "Part.NG");
    expect(branchOp).toMatchObject({
      kind: "edit_step",
      station: "ST01",
      step: 10,
      changes: {
        when: [
          { if: "Host.Cancel", goto: 999 },
          { if: "Part.NG", goto: 20 },
        ],
      },
    });

    const html = renderToStaticMarkup(
      <BlueprintCanvas
        project={makeProject([st])}
        view={{ level: "project", collapsed: [] }}
        onView={vi.fn()}
        onEnter={vi.fn()}
        onStep={vi.fn()}
        onConnect={vi.fn()}
        onPropose={vi.fn()}
        onLocate={vi.fn()}
      />,
    );
    expect(html).toContain("收起区域 上料区");
  });
});

describe("FlowNodeTuner, FlowTemplateModal & BlueprintInstanceEditor (P0-8)", () => {
  it("allows save-as-template from zero-template or detached stations", () => {
    const noFlowStation = makeStation({ flow_nodes: [] });
    const htmlNoFlow = renderToStaticMarkup(
      <FlowNodeTuner
        projectId="proj-1"
        station={noFlowStation}
        busy={false}
        draftPending={false}
        onTune={vi.fn()}
        onDetach={vi.fn()}
      />,
    );
    expect(htmlNoFlow).toContain("存为自定义模板");

    const detachedStation = makeStation({
      flow_nodes: [
        {
          id: "fn-1",
          template: "std.general_work_station",
          version: 1,
          role: "standalone",
          step_range: [10, 20],
          locked_steps: [],
          profile: {},
          params: {},
          hooks: {},
          detached: true,
        },
      ],
    });
    const htmlDetached = renderToStaticMarkup(
      <FlowNodeTuner
        projectId="proj-1"
        station={detachedStation}
        busy={false}
        draftPending={false}
        onTune={vi.fn()}
        onDetach={vi.fn()}
      />,
    );
    expect(htmlDetached).toContain("存为自定义模板");
  });

  it("renders delete button for custom templates in FlowTemplateModal", () => {
    const customTpl: FlowTemplateSchema = {
      id: "custom.dock_v1",
      version: 1,
      name: "自定义休息位",
      short_badge: "CUSTOM v1",
      category: "自定义工位模板",
      description: "测试自定义模板",
      is_custom: true,
      roles: ["station_only"],
      capabilities: [],
      params: [],
      hooks: [],
      default_profile: {},
      default_params: {},
    };
    const html = renderToStaticMarkup(
      <FlowTemplateModal
        open={true}
        busy={false}
        stations={[makeStation()]}
        initialTemplates={[customTpl]}
        onClose={vi.fn()}
        onSubmit={vi.fn()}
      />,
    );
    expect(html).toContain('aria-label="删除自定义模板 自定义休息位"');
  });

  it("renders activate_position and delete_position buttons for reserved stations (P0-8)", () => {
    const reservedStation = makeStation({
      station: "ST04",
      name: "预留工位4",
      reserved: true,
      devices: {},
    });
    const html = renderToStaticMarkup(
      <BlueprintInstanceEditor
        station={reservedStation}
        busy={false}
        submit={vi.fn()}
      />,
    );
    expect(html).toContain("确认启用该位置");
    expect(html).toContain("删除预留位置");
  });
});

describe("P0-3 & P0-5 BlueprintStepBinding", () => {
  it("sets manual: true when allowManual is enabled and preserves other unsaved drafts", async () => {
    const items = buildPendingBindingItems(
      {
        ST01_PartSen: { address: "%I0.5", tag_name: "PartSen" },
        ST01_Empty: { address: "", tag_name: "" },
      },
      true,
    );
    expect(items).toEqual([
      { signal: "ST01_PartSen", address: "%I0.5", tag_name: "PartSen", manual: true },
      { signal: "ST01_Empty", address: "", tag_name: "" },
    ]);
    expect(buildUnbindBindingItem("ST01_PartSen")).toEqual({
      signal: "ST01_PartSen",
      address: "",
      tag_name: "",
    });

    const applyMock = vi.fn().mockResolvedValue(true);
    const clearMock = vi.fn();
    await saveBindingDrafts(items, true, applyMock, clearMock);
    expect(applyMock).toHaveBeenCalledWith(items, true);
    expect(clearMock).toHaveBeenCalledTimes(1);

    const remaining = retainUnsavedDrafts(
      {
        SigA: { address: "%I0.0", tag_name: "A" },
        SigB: { address: "%I0.1", tag_name: "B" },
      },
      new Set(["SigA", "SigB"]),
      new Set(["SigA"]),
    );
    expect(remaining).toEqual({ SigB: { address: "%I0.1", tag_name: "B" } });
  });

  it("filters IO types compatibly, renders search/collisions, cell.yaml DB_Host & structured DB table", () => {
    expect(isIoTypeCompatible("Bool", "Bool")).toBe(true);
    expect(isIoTypeCompatible("Bool", "Int")).toBe(false);
    expect(isIoTypeCompatible("Real", "Int")).toBe(true);

    const view: IoBindingView = {
      summary: { total: 1, bound: 0, pending: 1, suggested_high: 0, conflicts: 0 },
      rows: [
        {
          signal: "ST01_Temp",
          dir: "I",
          type: "Real",
          station: "ST01",
          component: "TempSen",
          label: "温度",
          address: "",
          tag_name: "",
          source_file: "",
          status: "unbound",
        },
      ],
      available_entries: [
        {
          id: "e1",
          name: "AI_Temp",
          data_type: "Int",
          logical_address: "%IW64",
          dir: "I",
          byte: 64,
          bit: null,
          width: "W",
          comment: "温度通道",
          source_file: "io.xlsx",
        },
        {
          id: "e2",
          name: "DI_WrongType",
          data_type: "Bool",
          logical_address: "%I0.0",
          dir: "I",
          byte: 0,
          bit: 0,
          width: "X",
          comment: "开关量",
          source_file: "io.xlsx",
        },
      ],
      host_comm: [],
      db_blocks: [
        {
          name: "DB1900_Host",
          role: "host",
          optimized_access: "FALSE",
          members: [{ name: "Send.Heart", data_type: "Bool", offset: "0.0", initial_value: "FALSE", comment: "心跳" }],
        },
      ],
      collisions: [{ address: "%I0.0", entries: [{ file: "a.xlsx", row: 2, name: "S1" }, { file: "b.xlsx", row: 5, name: "S2" }] }],
    };

    const proj = {
      ...makeProject(),
      host: { status: { Ready: { type: "Bool", value: "ST01.Ready", label: "系统就绪" } }, cmds: { CycleStart: { type: "Bool", comment: "循环启动" } } },
      params: { DwellMs: { type: "Int", default: "500", label: "保压时间" } },
    } as unknown as BlueprintProject;

    const mergedHost = collectInitialHostComm(view, proj);
    expect(mergedHost.map((m) => [m.direction, m.field_name])).toEqual([
      ["cmd", "CycleStart"],
      ["status", "Ready"],
      ["param", "DwellMs"],
    ]);

    const ioHtml = renderToStaticMarkup(
      <BlueprintStepBinding
        projectId="p1"
        project={proj}
        bindingView={view}
        busy={false}
        activeSubTab="io"
        onRefresh={vi.fn()}
        onAutoBind={vi.fn()}
        onApplyBindings={vi.fn()}
        onApplyHostComm={vi.fn()}
        onGoStep={vi.fn()}
      />,
    );
    expect(ioHtml).toContain('aria-label="筛选 IO 点位"');
    expect(ioHtml).toContain("物理地址冲突");
    expect(ioHtml).toContain("%IW64");
    expect(ioHtml).not.toContain("DI_WrongType");

    const hostHtml = renderToStaticMarkup(
      <BlueprintStepBinding
        projectId="p1"
        project={proj}
        bindingView={view}
        busy={false}
        activeSubTab="host"
        onRefresh={vi.fn()}
        onAutoBind={vi.fn()}
        onApplyBindings={vi.fn()}
        onApplyHostComm={vi.fn()}
        onGoStep={vi.fn()}
      />,
    );
    expect(hostHtml).toContain("CycleStart");
    expect(hostHtml).toContain("Ready");
    expect(hostHtml).toContain("DwellMs");
    expect(hostHtml).toContain("+ 新增通信字段");

    const dbHtml = renderToStaticMarkup(
      <BlueprintStepBinding
        projectId="p1"
        project={proj}
        bindingView={view}
        busy={false}
        activeSubTab="db"
        onRefresh={vi.fn()}
        onAutoBind={vi.fn()}
        onApplyBindings={vi.fn()}
        onApplyHostComm={vi.fn()}
        onBindDbBlocks={vi.fn()}
        onGoStep={vi.fn()}
      />,
    );
    expect(dbHtml).toContain("Send.Heart");
    expect(dbHtml).toContain("绑定为外部 DB 契约");
    expect(dbHtml).not.toContain("<pre");
  });
});

describe("P0-4 HardwareProfilePanel non-destructive save", () => {
  it("preserves tasks, profile, opcua, custom logical_signal and multi-channel safety_channels", () => {
    const existingBinding = {
      binding_id: "line-1",
      display_name: "1号产线",
      target: "siemens",
      controller_model_id: "siemens_s7_1515f",
      profile: { tia_version: "V19", cpu_type_id: "OrderNumber:6ES7 515-2FM02-0AB0/V2.9" },
      io_bindings: { ST01_PartSen: { address: "%I0.0", tag_name: "PartSen" } },
      tasks: [{ name: "MainTask", type: "cyclic", interval: "T#10ms", priority: 10 }],
      opcua: { endpoint: "opc.tcp://192.168.0.10:4840", address_style: "siemens_s7", namespace: 3 },
      safety_channels: [
        { logical_signal: "Safety.EStopOk", channel_type: "HARDWIRED_SAFETY_RELAY", physical_address: "%I0.0", safety_module: "Relay1" },
        { logical_signal: "Safety.GateOk", channel_type: "F_DI", physical_address: "%I10.0", safety_module: "F-DI 8x24VDC" },
        { logical_signal: "Safety.StoOut", channel_type: "F_DO", physical_address: "%Q10.0", safety_module: "F-DQ 4x24VDC" },
        { logical_signal: "Safety.RobotSafe", channel_type: "PROFISAFE", physical_address: "%I20.0", safety_module: "PROFIsafe" },
      ],
    } as HardwareBindingSpec & { tasks: unknown[] };

    const payload = buildBindingSavePayload({
      target: "siemens",
      displayName: "1号产线",
      controllerModelId: "siemens_s7_1515f",
      safetyChannels: existingBinding.safety_channels!,
      currentBinding: existingBinding,
    });

    expect(payload.tasks).toEqual(existingBinding.tasks);
    expect(payload.profile).toEqual(existingBinding.profile);
    expect(payload.opcua).toEqual(existingBinding.opcua);
    expect(payload.io_bindings).toEqual(existingBinding.io_bindings);
    expect(payload.safety_channels).toHaveLength(4);
    expect(payload.safety_channels?.map((c) => c.logical_signal)).toEqual([
      "Safety.EStopOk",
      "Safety.GateOk",
      "Safety.StoOut",
      "Safety.RobotSafe",
    ]);
    expect(serializeSafetyChannels(existingBinding.safety_channels!)).toHaveLength(4);

    const html = renderToStaticMarkup(
      <HardwareProfilePanel projectId="p1" specHash="h1" onError={vi.fn()} />,
    );
    expect(html).toContain("+ 添加安全通道");
    expect(html).toContain("PROFISAFE");
    expect(html).toContain("F_DO");
    expect(html).toContain("F_DI");
  });
});
