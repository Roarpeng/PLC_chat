import { useState } from "react";
import type { BlueprintStation } from "../state/stationWorkspace";

export function BlueprintInstanceEditor({
  station,
  busy,
  submit,
}: {
  station: BlueprintStation;
  busy: boolean;
  submit: (op: Record<string, unknown>) => void;
}) {
  const devices = Object.entries(station.devices ?? {}).filter(
    ([, d]) => !Array.isArray(d.device_id) && !Array.isArray(d.location),
  );
  const [selected, select] = useState(0);
  const [position, setPosition] = useState("");
  if (!devices.length) return null;
  const [name, dev] = devices[selected];
  return (
    <details className="bp-card">
      <summary>位置与设备编号 · {station.name}</summary>
      {station.instances?.length ? (
        <p>
          修改步序会影响整个模板，包括 {station.instances.map((i) => i.name).join("、")}
          。这里的设备编号与位置只修改 {station.name}。
        </p>
      ) : null}
      <form
        key={name}
        style={{ display: "flex", alignItems: "end", gap: 10, flexWrap: "wrap" }}
        onSubmit={(event) => {
          event.preventDefault();
          const form = new FormData(event.currentTarget);
          submit({
            kind: "update_device",
            station: station.station,
            device: name,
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
          <input name="device_id" defaultValue={dev.device_id} required />
        </label>
        <label>
          现场位置
          <input name="location" defaultValue={dev.location} required />
        </label>
        <button disabled={busy}>预览单台修改</button>
      </form>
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
