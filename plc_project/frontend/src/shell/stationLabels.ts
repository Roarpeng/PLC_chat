import type { BlueprintAnalysis, IntakeSession } from "../state/stationWorkspace";

type StationRef = { station: string; name: string; role?: string };
type Names = ReadonlyMap<string, string>;

// Keep the identifier at engineering boundaries. Only natural-language text is rewritten.
function readable(id: string, name?: string, process = false) {
  const label = name?.trim();
  if (label && label.toUpperCase() !== id.toUpperCase()) return label;
  if (process) return "单元调度";
  if (/^ST\d+$/i.test(id)) return "工位 " + Number(id.slice(2));
  return id;
}

export function stationLabel({ station, name, role }: StationRef) {
  const title = readable(station, name, role === "process");
  return title === station ? station : title + "（" + station + "）";
}

export function stationLookup(stations: StationRef[]) {
  const index = new Map(stations.map(st => [st.station, stationLabel(st)]));
  return (id: string) => index.get(id) ?? stationLabel({ station: id, name: "" });
}

export function intakeNames(analysis: BlueprintAnalysis | null, session?: Pick<IntakeSession, "preview_analysis" | "spec"> | null) {
  const names = new Map<string, string>();
  const preview = analysis ?? session?.preview_analysis;
  const spec = session?.spec;
  const structure = preview?.structure ?? spec?.structure;
  const process = preview?.process ?? spec?.process;
  const add = (item: unknown, coordinator = false) => {
    const entry = item as {id?: unknown; name?: unknown} | undefined;
    const id = typeof entry?.id === "string" && entry.id.trim() ? entry.id.trim() : coordinator ? "ST00" : "";
    if (id) names.set(id.toUpperCase(), readable(id, typeof entry?.name === "string" ? entry.name : "", coordinator));
  };
  if (structure === "process") add(process, true);
  const stations = preview?.stations ?? spec?.stations;
  if (Array.isArray(stations)) {
    for (const st of stations) {
      if (st?.instances?.length && Array.isArray(st.instances)) st.instances.forEach((item: unknown) => add(item));
      else if (st) add(st);
    }
  }
  // Ambiguous labels must still identify the individual machine.
  const counts = new Map<string, number>();
  for (const name of names.values()) counts.set(name, (counts.get(name) ?? 0) + 1);
  for (const [id, name] of names) {
    if ((counts.get(name) ?? 0) > 1) names.set(id, name + "（" + id + "）");
  }
  return names;
}

export function explainStations(text: string, names: Names) {
  // Preserve addresses, port paths and device tags such as ST03-RB01 and ST01.Ack.
  const refs = /(?<![a-z0-9_.-])ST\d+(?![a-z0-9_]|[.-][a-z0-9_])(?:\/ST\d+(?![a-z0-9_]|[.-][a-z0-9_]))*/gi;
  let result = "";
  let cursor = 0;
  for (const match of text.matchAll(refs)) {
    const ids = match[0].split("/");
    const labels = ids.map(id => names.get(id.toUpperCase()) ?? readable(id) + "（" + id + "）");
    const start = match.index;
    result += text.slice(cursor, start);
    cursor = start + match[0].length;
    const rest = text.slice(cursor);
    // A model can introduce an ID with its name, e.g. ST03为机器人作业工位.
    const stem = labels[0].replace(/\s*\d+$/, "");
    const common = labels.length > 1 && labels.every(s => s.replace(/\s*\d+$/, "") === stem);
    const noun = common ? stem : labels.length === 1 ? labels[0] : "";
    if (noun && rest.startsWith("为" + noun)) cursor += noun.length + 1;
    else if (noun && rest.startsWith(noun)) cursor += noun.length;
    else if (noun.endsWith("调度") && rest.startsWith("调度节点")) cursor += 2;
    result += labels.join("、");
  }
  return result + text.slice(cursor);
}

export function intakeText(text: string, names: Names) {
  const natural = text
    .replace(/\[已选澄清项\]\s*/g, "已选择 · ")
    .replace(/\bgap_\w+\s*=\s*/g, "")
    .replace(/[，,]\s*structure\s*=\s*process\b/g, "（统一调度）")
    .replace(/[，,]\s*structure\s*=\s*line\b/g, "（工位直接交接）")
    .replace(/\bstructure\s*=\s*process\b/g, "统一调度")
    .replace(/\bstructure\s*=\s*line\b/g, "工位直接交接")
    .replace(/fault_reaction\s*=\s*stop\b/g, "故障时受控停止")
    .replace(/fault_reaction\s*=\s*abort\b/g, "故障时中止")
    .replace(/无剩余\s*L1\s*阻塞缺口/g, "关键条件已确认")
    .replace(/L1\s*阻塞缺口/g, "必须确认的问题")
    .replace(/L2\s*(?:非阻塞)?假设/g, "暂定条件");
  return explainStations(natural, names);
}
