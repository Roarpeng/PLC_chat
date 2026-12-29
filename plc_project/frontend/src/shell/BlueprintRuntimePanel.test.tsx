import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { BlueprintRuntimePanel, downloadTargetText } from "./BlueprintRuntimePanel";
import type { MonitorMap, PlcSimStatus, RuntimeSnapshot } from "../state/runtimeDebug";
import type { RuntimeDebugController } from "../state/useRuntimeDebug";
import type { BlueprintProject } from "../state/stationWorkspace";

const project = {
  name: "",
  title: "",
  profile: {},
  signal_count: 0,
  signals: {},
  stations: [{ station: "S1", name: "上料", file: "s1.yaml", number: 1, sequences: {}, initial_step: 0, fault_step: 900, ports: {}, guards: [], steps: [] }],
  links: {},
} as unknown as BlueprintProject;

const jobs = [
  { job_id: "job-00000001", spec_hash: "abcdef0123456789", state: "done" as const, version_label: "v3" },
  { job_id: "job-00000002", spec_hash: "0123456789abcdef", state: "running" as const },
];

function controller(overrides: Partial<RuntimeDebugController> = {}): RuntimeDebugController {
  const noop = async () => undefined;
  const plcsim: PlcSimStatus = { ok: true, version: "8.0.0", notes: [], heldInstance: { name: "af_plcsim", state: "Run", ips: ["172.26.48.200"], mappedAdapter: "vEthernet (Default Switch)" } };
  return {
    bridge: { session: { ok: true }, plcsim },
    plcsim,
    session: null,
    snapshot: null,
    map: null,
    mapError: "",
    liveScan: null,
    connected: false,
    working: "",
    error: "",
    notice: "",
    lastDownload: null,
    pendingDownload: null,
    drift: null,
    driftAck: false,
    setDriftAck: vi.fn(),
    checkDrift: async () => null,
    refreshStatus: noop,
    refreshMap: noop,
    startSim: noop,
    requestDownload: vi.fn(),
    cancelDownload: vi.fn(),
    confirmDownload: vi.fn(),
    connect: noop,
    disconnect: noop,
    operate: noop,
    clearMessage: vi.fn(),
    ...overrides,
  };
}

function render(runtime: RuntimeDebugController) {
  return renderToStaticMarkup(
    <BlueprintRuntimePanel project={project} jobs={jobs} runtime={runtime} onLocateStep={() => undefined} onLocateProvider={() => undefined} />,
  );
}

const PART = '"IoImage".In.Part';
const map: MonitorMap = {
  schema: "af.monitor-map/1",
  opcUa: { defaultNamespace: 3, nodeId: "ns={namespace};s={node}" },
  enums: {},
  stations: [],
  signals: {},
  host: { commands: {}, task: {}, params: {}, status: {} },
  variables: {
    [PART]: { node: PART, db: "IoImage", path: "In.Part", type: "Bool", label: "有料", kind: "signal", station: "S1" },
  },
};

const snapshot: RuntimeSnapshot = {
  ok: true,
  connected: true,
  session: { connected: true, endpoint: "opc.tcp://172.26.48.200:4840", mode: "subscription", variables: 1 },
  project: { id: "p", endpoint: "opc.tcp://172.26.48.200:4840" },
  enums: {},
  stations: [
    {
      id: "S1", name: "上料", unit: "Unit1",
      step: { number: 10, name: "等待上料", state: 1 }, job: 1, stepElapsedMs: 3000, waitStableMs: 0,
      mode: { code: 1, name: "Production" }, unitState: { code: 6, name: "Execute" }, previousState: { code: 4, name: "Idle" },
      fault: false, blockCode: 0, alarmActive: false, firstAlarm: {}, blocked: true,
      blockedBy: [{ variable: PART, label: "有料", type: "Bool", value: false, known: true }],
      steps: [{ number: 10, name: "等待上料", current: true, waitSatisfied: false, hasNext: true, handlers: [] }],
      guards: [], commands: {},
    },
  ],
  values: { [PART]: false },
  at: "2026-12-05T19:30:01.123",
};

describe("Step 5 runtime panel", () => {
  it("renders without a download confirmation until the user asks for a download", () => {
    const idle = render(controller());
    expect(idle).not.toContain('role="dialog"');
    expect(idle).not.toContain("确认下载");
    expect(idle).toContain("监控未连接");
    expect(idle).toContain("只读");
    // 运行中的构建不能下载。
    expect(idle).toContain("v3 · job-0000");
    expect(idle).not.toContain("0123456789");
  });

  it("asks for an explicit confirmation that names the simulator instance", () => {
    const markup = render(controller({ pendingDownload: { jobId: "job-00000001", target: "plcsim" } }));
    expect(markup).toContain('role="dialog"');
    expect(markup).toContain("确认下载？");
    expect(markup).toContain("PLCSIM 仿真实例「af_plcsim」");
    expect(markup).toContain("job-00000001");
    expect(markup).toContain("确认下载");
    expect(markup).toContain("取消");
  });

  it("lists blockers without rendering a confirmation or a download action",()=>{
    const markup=render(controller({pendingDownload:{jobId:"job-00000001",target:"device",review:{
      project_id:"p",job_id:"job-00000001",spec_hash:"hash",archive:"a",source:"s",digest:"d",
      unbound:["Flow"],blockers:["现场信号未绑定"],notices:[]
    }}}));
    expect(markup).toContain("现场信号未绑定");
    expect(markup).toContain("没有执行下载");
    expect(markup).not.toContain('role="dialog"');
    expect(markup).not.toContain("确认下载");
  });

  it("spells out a real-device target and requires its address", () => {
    expect(downloadTargetText("device", "192.168.0.1")).toBe("真机 PLC（192.168.0.1）");
    expect(downloadTargetText("device", "  ")).toBe("真机 PLC（地址未填）");
    expect(downloadTargetText("plcsim", "", "af_plcsim")).toBe("PLCSIM 仿真实例「af_plcsim」");
  });

  it("shows the gateway's environment notes, including the administrator hint", () => {
    const plcsim: PlcSimStatus = { ok: true, version: "8.0.0", notes: ["PLCSIM 虚拟交换机绑定了多块网卡：以管理员运行 plcsim-repair"] };
    const markup = render(controller({ plcsim, bridge: { session: { ok: true }, plcsim } }));
    expect(markup).toContain("环境提示");
    expect(markup).toContain("以管理员运行 plcsim-repair");
  });

  it("lists blocked variables with their values and locate buttons once connected", () => {
    const markup = render(controller({ connected: true, map, snapshot, liveScan: { scan: 1, stations: {}, links: {} } }));
    expect(markup).toContain('data-connected="true"');
    expect(markup).toContain("阻塞等待");
    expect(markup).toContain("等待条件未满足");
    expect(markup).toContain("有料");
    expect(markup).toContain("= FALSE");
    expect(markup).toContain("追查 有料 (IO.Part)");
    expect(markup).toContain("步 10 · 等待上料");
    expect(markup).toContain("Production / Execute");
    expect(markup).toContain("3.0 s");
    expect(markup).toContain("19:30:01");
    expect(markup).toContain("1 / 1 变量");
  });

  it("explains an empty state instead of pretending to monitor", () => {
    const markup = render(controller({ mapError: "工程规格无效" }));
    expect(markup).toContain("监控映射表不可用：工程规格无效");
    expect(markup).toContain("连接监控后这里按秒刷新");
  });

  it("does not offer to connect an instance that has no address yet", () => {
    const plcsim: PlcSimStatus = { ok: true, version: "8.0.0", notes: [], heldInstance: { name: "af_plcsim", state: "Stop", ips: ["0.0.0.0"], mappedAdapter: "vEthernet (Default Switch)" } };
    const markup = render(controller({ plcsim, bridge: { session: { ok: true }, plcsim } }));
    expect(markup).toContain("实例尚未上电或尚未下载，还没有 IP 地址");
    expect(markup).toContain('aria-label="OPC UA 端点"');
    const at = markup.indexOf(">连接 OPC UA</button>");
    expect(at).toBeGreaterThan(0);
    const tag = markup.slice(markup.lastIndexOf("<button", at), at);
    expect(tag).toContain('disabled=""');
  });

  it("is read-only: no control writes or forces PLC variables", () => {
    const markup = render(controller({ connected: true, map, snapshot }));
    expect(markup).not.toContain("强制");
    expect(markup).not.toContain("写入");
    expect(markup).not.toContain("修改值");
    // 仅有的 CPU 操作是仿真器的 RUN / STOP。
    expect(markup).toContain("RUN");
    expect(markup).toContain("STOP");
  });

  it("renders fault physical device localization, blocking expectation, and numeric download errors", () => {
    const faultSnapshot: RuntimeSnapshot = {
      ...snapshot,
      stations: [
        {
          ...snapshot.stations![0],
          fault: true,
          alarmActive: true,
          blockedBy: [{ variable: PART, label: "有料", type: "Bool", value: false, known: true, expected: "TRUE", deviceId: "ST01-BG01", location: "A区入口" }],
          resolvedAlarm: {
            active: true,
            deviceId: "ST01-YV01",
            physicalLocation: "A区左侧气缸",
            summary: "[ST01-YV01 @ A区左侧气缸] 上料 · 步 10 · 保护气缸 / 动作超时",
          },
        },
      ],
    };
    const markup = render(
      controller({
        connected: true,
        map,
        snapshot: faultSnapshot,
        lastDownload: { ok: false, download: { ok: false, errors: 2, warnings: 1 } },
      }),
    );
    expect(markup).toContain("ST01-YV01");
    expect(markup).toContain("A区左侧气缸");
    expect(markup).toContain("ST01-BG01");
    expect(markup).toContain("A区入口");
    expect(markup).toContain("期望 TRUE");
    expect(markup).toContain("查看上次下载详情（失败）");
  });

  it("renders pre-download live drift UX states (drifted, unmanaged_plc, clean, unreachable) and requires overwrite checkbox on drifted device target", () => {
    const drifted = {
      status: "drifted" as const,
      reachable: true,
      drifted: true,
      requires_force_confirm: true,
      identity_match: false,
      expected_identity: "exp-11223344",
      live_identity: "live-99887766",
      changed_blocks: ["FB_ST01_Sequence.scl"],
      extra_live_blocks: [],
      missing_live_blocks: [],
      summary: "检测到现场程序漂移：sBuildIdentity 不一致",
    };

    const dialogDrifted = render(
      controller({
        drift: drifted,
        driftAck: false,
        pendingDownload: {
          jobId: "job-00000001",
          target: "device",
          targetAddress: "192.168.0.10",
          drift: drifted,
          review: {
            project_id: "p",
            job_id: "job-00000001",
            spec_hash: "abcdef0123456789",
            archive: "a",
            source: "s",
            digest: "d",
            unbound: [],
            blockers: [],
            notices: [],
            ticket: "t-1",
          },
        },
      }),
    );
    expect(dialogDrifted).toContain("现场漂移状态");
    expect(dialogDrifted).toContain("drifted");
    expect(dialogDrifted).toContain("exp-11223344");
    expect(dialogDrifted).toContain("live-99887766");
    expect(dialogDrifted).toContain("FB_ST01_Sequence.scl");
    expect(dialogDrifted).toContain("我已核对现场程序漂移与差异，确认覆盖下载");
    const confirmIdx = dialogDrifted.indexOf(">确认下载</button>");
    expect(confirmIdx).toBeGreaterThan(-1);
    const confirmTag = dialogDrifted.slice(dialogDrifted.lastIndexOf("<button", confirmIdx), confirmIdx);
    expect(confirmTag).toContain('disabled=""');

    const dialogAcked = render(
      controller({
        drift: drifted,
        driftAck: true,
        pendingDownload: {
          jobId: "job-00000001",
          target: "device",
          targetAddress: "192.168.0.10",
          drift: drifted,
          review: {
            project_id: "p",
            job_id: "job-00000001",
            spec_hash: "abcdef0123456789",
            archive: "a",
            source: "s",
            digest: "d",
            unbound: [],
            blockers: [],
            notices: [],
            ticket: "t-1",
          },
        },
      }),
    );
    const ackIdx = dialogAcked.indexOf(">确认下载</button>");
    const ackTag = dialogAcked.slice(dialogAcked.lastIndexOf("<button", ackIdx), ackIdx);
    expect(ackTag).not.toContain('disabled=""');

    const unmanaged = render(
      controller({
        pendingDownload: {
          jobId: "job-00000001",
          target: "device",
          targetAddress: "192.168.0.10",
          drift: {
            status: "unmanaged_plc",
            reachable: true,
            drifted: true,
            requires_force_confirm: true,
            identity_match: false,
            expected_identity: "exp-1122",
            live_identity: "",
            changed_blocks: [],
            extra_live_blocks: [],
            missing_live_blocks: [],
            summary: "真机未读到 DIAG_DB.sBuildIdentity",
          },
          review: {
            project_id: "p",
            job_id: "job-00000001",
            spec_hash: "abcdef0123456789",
            archive: "a",
            source: "s",
            digest: "d",
            unbound: [],
            blockers: [],
            notices: [],
            ticket: "t-1",
          },
        },
      }),
    );
    expect(unmanaged).toContain("unmanaged_plc");
    expect(unmanaged).toContain("真机未读到 DIAG_DB.sBuildIdentity");
  });

  it("keeps drift overwrite dialog and checkbox accessible when delivery-check returns drift-only blocker without ticket", () => {
    const driftOnlyReview = {
      project_id: "p",
      job_id: "job-00000001",
      spec_hash: "abcdef0123456789",
      archive: "a",
      source: "s",
      digest: "d",
      unbound: [],
      blockers: ["真机程序存在现场漂移（DIAG_DB.sBuildIdentity 或块哈希与基线不一致），请确认覆盖（acknowledge_drift=true）"],
      notices: [],
      ticket: undefined,
    };
    const driftPayload = {
      status: "drifted" as const,
      reachable: true,
      drifted: true,
      requires_force_confirm: true,
      identity_match: false,
      expected_identity: "exp-1",
      live_identity: "live-2",
      changed_blocks: ["FB_ST01.scl"],
      extra_live_blocks: [],
      missing_live_blocks: [],
      summary: "检测到现场程序漂移",
    };

    const unacked = render(
      controller({
        drift: driftPayload,
        driftAck: false,
        pendingDownload: {
          jobId: "job-00000001",
          target: "device",
          targetAddress: "192.168.0.10",
          drift: driftPayload,
          review: driftOnlyReview,
        },
      }),
    );
    expect(unacked).toContain('role="dialog"');
    expect(unacked).toContain("我已核对现场程序漂移与差异，确认覆盖下载");
    const disIdx = unacked.indexOf(">确认下载</button>");
    expect(unacked.slice(unacked.lastIndexOf("<button", disIdx), disIdx)).toContain('disabled=""');

    const acked = render(
      controller({
        drift: driftPayload,
        driftAck: true,
        pendingDownload: {
          jobId: "job-00000001",
          target: "device",
          targetAddress: "192.168.0.10",
          drift: driftPayload,
          review: driftOnlyReview,
        },
      }),
    );
    expect(acked).toContain('role="dialog"');
    const enIdx = acked.indexOf(">确认下载</button>");
    expect(acked.slice(acked.lastIndexOf("<button", enIdx), enIdx)).not.toContain('disabled=""');
  });
});
