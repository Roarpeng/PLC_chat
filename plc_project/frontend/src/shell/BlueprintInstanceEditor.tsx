import { useState } from "react";
import type { BlueprintStation } from "../state/stationWorkspace";

export function BlueprintInstanceEditor({
  station,
  busy,
  submit,
  reservedStations,
}: {
  station: BlueprintStation;
  busy: boolean;
  submit: (op: Record<string, unknown>) => void;
  reservedStations?: BlueprintStation[];
}) {
  const devices = Object.entries(station.devices ?? {}).filter(
    ([, d]) => !Array.isArray(d.device_id) && !Array.isArray(d.location),
  );
  const [selected, select] = useState(0);
  const [position, setPosition] = useState("");

  const reservedTargets: { station: string; name: string }[] = [];
  const seenReserved = new Set<string>();
  const addReserved = (sid: string, name: string) => {
    if (!sid || seenReserved.has(sid)) return;
    seenReserved.add(sid);
    reservedTargets.push({ station: sid, name: name || sid });
  };
  if (station.reserved) {
    addReserved(station.station, station.name);
  }
  for (const inst of station.instances ?? []) {
    if ((inst as { reserved?: boolean }).reserved) {
      addReserved(inst.station, inst.name);
    }
  }
  for (const extra of reservedStations ?? []) {
    if (extra.reserved) {
      addReserved(extra.station, extra.name);
    }
  }

  if (!devices.length && !reservedTargets.length && !station.station_type) return null;
  const activeDevice = devices[selected] ?? devices[0];
  return (
    <details className="bp-card" open={reservedTargets.length > 0 || undefined}>
      <summary>位置与设备编号 · {station.name}</summary>
      {reservedTargets.length > 0 && (
        <div className="bp-sub-notice" role="region" aria-label="预留位置处理" style={{ marginBottom: 10 }}>
          {reservedTargets.map((item) => (
            <div
              key={item.station}
              className="bp-inline-row"
              style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 8, marginBottom: 6 }}
            >
              <span>
                <strong>预留位置：{item.name}（{item.station}）</strong>
                <span className="bp-muted" style={{ marginLeft: 8 }}>
                  当前处于预留状态，确认启用或删除后方可正式构建。
                </span>
              </span>
              <span className="bp-card__actions">
                <button
                  type="button"
                  className="bp-primary"
                  disabled={busy}
                  onClick={() =>
                    submit({
                      kind: "activate_position",
                      station: item.station,
                      prompt: `确认启用预留位置 ${item.name}（${item.station}）`,
                    })
                  }
                >
                  确认启用该位置
                </button>
                <button
                  type="button"
                  className="bp-danger-ghost"
                  disabled={busy}
                  onClick={() =>
                    submit({
                      kind: "delete_position",
                      station: item.station,
                      prompt: `删除预留位置 ${item.name}（${item.station}）`,
                    })
                  }
                >
                  删除预留位置
                </button>
              </span>
            </div>
          ))}
        </div>
      )}
      {station.instances?.length ? (
        <p>
          修改步序会影响整个模板，包括 {station.instances.map((i) => i.name).join("、")}
          。这里的设备编号与位置只修改 {station.name}。
        </p>
      ) : null}
      {activeDevice && (
      <form
        key={activeDevice[0]}
        style={{ display: "flex", alignItems: "end", gap: 10, flexWrap: "wrap" }}
        onSubmit={(event) => {
          event.preventDefault();
          const form = new FormData(event.currentTarget);
          submit({
            kind: "update_device",
            station: station.station,
            device: activeDevice[0],
            location: String(form.get("location")).trim(),
            device_id: String(form.get("device_id")).trim(),
            prompt: "核对单台设备编号和位置",
          });
        }}
      >
        <label>
          元器件
          <select value={selected} onChange={(e) => select(+e.target.value)}>
            {devices.map(([key, d], i) => (
              <option key={key} value={i}>
                {d.label || key}
              </option>
            ))}
          </select>
        </label>
        <label>
          设备编号
          <input name="device_id" defaultValue={activeDevice[1].device_id} required />
        </label>
        <label>
          现场位置
          <input name="location" defaultValue={activeDevice[1].location} required />
        </label>
        <button disabled={busy}>预览单台修改</button>
      </form>
      )}
      {station.station_type && (
        <div>
          <p>新增位置复用当前模板，接线留空。工具号、任务路径和调度关系需要另行确认。</p>
          <label>
            新位置名称 <input value={position} onChange={(e) => setPosition(e.target.value)} maxLength={60} />
          </label>
          <button
            type="button"
            disabled={busy || !position.trim()}
            onClick={() =>
              submit({
                kind: "reserve_position",
                station: station.station,
                location: position.trim(),
                prompt: "新增预留位置 " + position.trim() + "，不分配工具号",
              })
            }
          >
            预览新增位置
          </button>
        </div>
      )}
    </details>
  );
}
