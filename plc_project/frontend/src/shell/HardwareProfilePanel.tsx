import { useEffect, useState } from "react";
import { requestPlc } from "../lib/plcGateway";
import { STATION_API } from "../state/stationWorkspace";

export interface HardwareController {
  model_id: string;
  vendor: string;
  display_name: string;
  target_family: "siemens" | "codesys" | string;
  delivery_level: "L1" | "L2" | string;
  fieldbus: string;
  address_syntax: string;
  max_di: number;
  max_do: number;
  max_axes: number;
  min_cycle_ms: number;
  supports_safety_f_cpu: boolean;
  order_number: string;
}

export interface HardwareFitFinding {
  code: string;
  severity: "error" | "warn" | "info" | string;
  message: string;
}

export interface HardwareFitReport {
  passed: boolean;
  target_family: string;
  delivery_level: string;
  usage: {
    di: number;
    max_di: number;
    do: number;
    max_do: number;
    axes: number;
    max_axes: number;
    unbound: number;
  };
  findings: HardwareFitFinding[];
}

interface HardwareProfilePanelProps {
  projectId: string;
  specHash: string;
  onError: (msg: string) => void;
}

export function HardwareProfilePanel({ projectId, specHash, onError }: HardwareProfilePanelProps) {
  const [catalog, setCatalog] = useState<HardwareController[]>([]);
  const [modelId, setModelId] = useState("siemens_s7_1511");
  const [safetyType, setSafetyType] = useState("HARDWIRED_SAFETY_RELAY");
  const [safetyAddr, setSafetyAddr] = useState("%I0.0");
  const [safetyModule, setSafetyModule] = useState("Pilz PNOZ s3 只读反馈");
  const [fit, setFit] = useState<HardwareFitReport | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const [catRes, profRes] = await Promise.all([
          requestPlc<{ controllers: HardwareController[] }>(`${STATION_API}/hardware/catalog`),
          requestPlc<{
            profile: {
              controller_model_id: string;
              safety_channels?: { channel_type: string; physical_address: string; safety_module?: string }[];
            };
          }>(`${STATION_API}/projects/${projectId}/hardware/profile`),
        ]);
        if (!active) return;
        setCatalog(catRes.controllers || []);
        if (profRes.profile?.controller_model_id) {
          setModelId(profRes.profile.controller_model_id);
        }
        const ch = profRes.profile?.safety_channels?.[0];
        if (ch) {
          setSafetyType(ch.channel_type || "HARDWIRED_SAFETY_RELAY");
          setSafetyAddr(ch.physical_address || "");
          setSafetyModule(ch.safety_module || "");
        }
      } catch (err) {
        if (active) onError(err instanceof Error ? err.message : String(err));
      }
    }
    if (projectId) void load();
    return () => {
      active = false;
    };
  }, [projectId]);

  async function saveAndCheck() {
    if (!projectId || busy) return;
    setBusy(true);
    try {
      const payload = {
        controller_model_id: modelId,
        profile_name: modelId,
        safety_channels: safetyAddr.trim()
          ? [{ logical_signal: "Safety.EStopOk", channel_type: safetyType, physical_address: safetyAddr.trim(), safety_module: safetyModule }]
          : [],
      };
      const res = await requestPlc<{ fit: HardwareFitReport | null }>(
        `${STATION_API}/projects/${projectId}/hardware/profile`,
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        },
      );
      setFit(res.fit || null);
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  const selected = catalog.find((c) => c.model_id === modelId);

  return (
    <div className="bp-card" style={{ border: "1px solid var(--line-subtle)", marginTop: 4 }} aria-label="硬件与平台绑定台">
      <div className="bp-card__header">
        <div>
          <span className="bp-eyebrow">1 份 AF-IR 蓝图 × N 份硬件绑定档</span>
          <h3>物理 PLC 控制器选型与安全通道隔离检查（H001–H007）</h3>
        </div>
        <button type="button" className="bp-primary" disabled={busy || !specHash} onClick={() => void saveAndCheck()}>
          {busy ? "校验中…" : "保存并执行 Fit Check"}
        </button>
      </div>

      <div className="bp-std-node-grid" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(220px, 1fr))", marginBottom: 12 }}>
        {catalog.map((ctrl) => (
          <button
            key={ctrl.model_id}
            type="button"
            className={`bp-std-node-btn${ctrl.model_id === modelId ? " is-active" : ""}`}
            style={{
              borderColor: ctrl.model_id === modelId ? "#1d4ed8" : undefined,
              background: ctrl.model_id === modelId ? "#eff6ff" : undefined,
            }}
            onClick={() => setModelId(ctrl.model_id)}
          >
            <small>{ctrl.vendor} · {ctrl.target_family.toUpperCase()} · {ctrl.delivery_level}</small>
            <strong>{ctrl.display_name}</strong>
            <span className="bp-muted" style={{ fontSize: 11 }}>
              {ctrl.fieldbus} · DI≤{ctrl.max_di} / DO≤{ctrl.max_do} / 轴≤{ctrl.max_axes}
            </span>
          </button>
        ))}
      </div>

      <div
        role="group"
        aria-label="安全通道独立绑定区"
        style={{
          border: "2px solid #eab308",
          background: "#fefce8",
          borderRadius: 6,
          padding: 10,
          marginBottom: 12,
        }}
      >
        <div style={{ fontSize: 12, fontWeight: 700, color: "#854d0e", marginBottom: 6 }}>
          安全通道独立栏位（AF-05 / AF-16 只读隔离 · 严禁与普通 IO 混排）
        </div>
        <div className="bp-node-inspector__grid">
          <label>
            <span>逻辑安全信号</span>
            <input value="Safety.EStopOk" readOnly />
          </label>
          <label>
            <span>通道类型</span>
            <select value={safetyType} onChange={(e) => setSafetyType(e.target.value)}>
              <option value="HARDWIRED_SAFETY_RELAY">硬线安全继电器反馈</option>
              <option value="F_DI">安全模块 F_DI（需 F-CPU）</option>
            </select>
          </label>
          <label>
            <span>物理地址</span>
            <input
              value={safetyAddr}
              placeholder={selected?.target_family === "codesys" ? "%IX0.0" : "%I0.0"}
              onChange={(e) => setSafetyAddr(e.target.value)}
            />
          </label>
          <label>
            <span>安全模块说明</span>
            <input value={safetyModule} onChange={(e) => setSafetyModule(e.target.value)} />
          </label>
        </div>
      </div>

      {fit && (
        <div>
          <div className="bp-kpi-strip">
            <div className="bp-kpi">
              <span>Fit Gate 结论</span>
              <strong className={fit.passed ? "bp-text-ok" : "bp-text-err"}>
                {fit.passed ? "通过" : "存在阻塞项"}
              </strong>
            </div>
            <div className="bp-kpi">
              <span>锁定目标后端</span>
              <strong>{fit.target_family.toUpperCase()} ({fit.delivery_level})</strong>
            </div>
            <div className="bp-kpi">
              <span>DI / DO 占用</span>
              <strong>{fit.usage.di}/{fit.usage.max_di} · {fit.usage.do}/{fit.usage.max_do}</strong>
            </div>
            <div className="bp-kpi">
              <span>未绑定信号</span>
              <strong>{fit.usage.unbound}</strong>
            </div>
          </div>

          {fit.findings.length > 0 && (
            <ul style={{ margin: "10px 0 0", paddingLeft: 18, fontSize: 12 }}>
              {fit.findings.map((f, i) => (
                <li
                  key={i}
                  style={{
                    color: f.severity === "error" ? "#b91c1c" : f.severity === "warn" ? "#b45309" : "#374151",
                  }}
                >
                  <code>{f.code}</code>：{f.message}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
