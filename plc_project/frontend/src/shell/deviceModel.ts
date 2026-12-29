import type {
  BlueprintProject,
  BlueprintStation,
  CellReplay,
  ConditionTree,
  StationStep,
  StepStatement,
} from "../state/stationWorkspace";
export type Frame = CellReplay["trace"][number];
export type Values = Record<string, unknown>;
export type PathGroup = {
  entry: number;
  title: string;
  steps: StationStep[];
  condition?: string;
  priority?: number;
  special?: boolean;
};
export function display(value: unknown) {
  if (value == null) return "未知";
  return typeof value === "boolean" ? (value ? "1" : "0") : String(value);
}
export function describe(node: ConditionTree): string {
  if (node[0] === "lit") return node[1];
  if (node[0] === "ref")
    return node[1] + (node[2] ? "[" + describe(node[2]) + "]" : "") + (node[3] ? "." + node[3] : "");
  if (node[0] === "un") return node[1] + " " + describe(node[2]);
  return "(" + describe(node[2]) + " " + node[1] + " " + describe(node[3]) + ")";
}
export function refName(node: Extract<ConditionTree, ["ref", ...unknown[]]>, values: Values): string {
  const i = node[2] ? read(node[2], values) : null;
  return node[1] + (node[2] ? "[" + (i ?? describe(node[2])) + "]" : "") + (node[3] ? "." + node[3] : "");
}
// Evaluate only the compiler's validated expression tree. Do not turn absent data into zero.
export function read(node: ConditionTree, values: Values): unknown {
  if (node[0] === "ref") return values[refName(node, values)] ?? null;
  if (node[0] === "lit") {
    if (node[1] === "TRUE" || node[1] === "FALSE") return node[1] === "TRUE";
    return Number.isFinite(+node[1]) ? +node[1] : null;
  }
  const a = read(node[2], values);
  if (node[0] === "un") return a == null ? null : node[1] === "NOT" ? !a : -Number(a);
  const b = read(node[3], values);
  if(node[1]==="AND" && ((a!=null&&!a)||(b!=null&&!b)))return false;
  if(node[1]==="OR" && (a||b))return true;
  if(a==null||b==null)return null;
  switch (node[1]) {
    case "AND":
      return !!a && !!b;
    case "OR":
      return !!a || !!b;
    case "=":
      return a === b;
    case "<>":
      return a !== b;
    case "<":
      return +a < +b;
    case ">":
      return +a > +b;
    case "<=":
      return +a <= +b;
    case ">=":
      return +a >= +b;
    case "+":
      return +a + +b;
    case "-":
      return +a - +b;
    case "*":
      return +a * +b;
    case "/":
      return +b === 0 ? null : +a / +b;
    default:
      return null;
  }
}
export function references(n: ConditionTree | undefined, v: Values = {}): string[] {
  if (!n || n[0] === "lit") return [];
  if (n[0] === "ref") return [refName(n, v), ...references(n[2] ?? undefined, v)];
  return [...references(n[2], v), ...(n[0] === "bin" ? references(n[3], v) : [])];
}
export function actionText(a: StepStatement): string {
  if (a.if) return "若 " + a.if + "，" + (a.do ?? []).map(actionText).join("、");
  if (a.call)
    return a.call + (a.index != null ? "[" + a.index + "]" : "") + "(" + (a.args ?? []).join(", ") + ")";
  return a.set + " ← " + display(a.value);
}
export function readable(st: BlueprintStation, text: string) {
  return text
    .replace(/\bPort\.(\w+)\b/g, (raw, k) => st.ports?.[k]?.label || raw)
    .replace(/\bNOT\s+/g, "非 ")
    .replace(/\s+AND\s+/g, " 且 ")
    .replace(/\s+OR\s+/g, " 或 ")
    .replace(/回执回执/g, "回执");
}
export function blockedContact(n: ConditionTree | undefined, values: Values): string | undefined {
  if (!n) return;
  const value = read(n, values);
  if (value == null || Boolean(value)) return;
  if (n[0] === "bin" && n[1] === "AND") return blockedContact(n[2], values) ?? blockedContact(n[3], values);
  if (n[0] === "ref" || (n[0] === "un" && n[1] === "NOT" && n[2][0] === "ref"))
    return references(n, values)[0];
}
export function labelOf(st: BlueprintStation, ref: string) {
  const [key, member] = ref.split(".");
  if (key === "Port") return st.ports?.[member]?.label || ref;
  const dev = st.devices?.[key.split("[")[0]];
  return dev?.label
    ? dev.label +
        (key.includes("[") ? key.slice(key.indexOf("[")) : "") +
        (member && member !== "Active" ? " · " + member : "")
    : ref;
}
export function groups(st: BlueprintStation): PathGroup[] {
  const by = new Map(st.steps.map((s) => [s.step, s]));
  const initial = st.initial_step ?? st.steps[0]?.step;
  const roots = new Map<number, Omit<PathGroup, "steps">>();
  function add(
    entry: number | null | undefined,
    title?: string,
    condition?: string,
    priority?: number,
    special = false,
  ) {
    if (entry == null || !by.has(entry) || roots.has(entry)) return;
    roots.set(entry, { entry, title: title || by.get(entry)!.name, condition, priority, special });
  }
  add(initial);
  add(st.stop_step, undefined, undefined, undefined, true);
  add(st.fault_step, undefined, undefined, undefined, true);
  for (const [label, n] of Object.entries(st.sequences || {})) add(n, by.get(n)?.name || label);
  for (const s of st.steps) {
    (s.when ?? []).forEach((branch, i) => {
      if (branch.goto == null || branch.goto === initial) return;
      const port = branch.if.match(/^Port\.(\w+)$/)?.[1];
      const label = port ? st.ports[port]?.label?.replace(/请求$/, "") : undefined;
      add(branch.goto, label || by.get(branch.goto)?.name, branch.if, i + 1);
    });
    add(s.on_timeout?.goto, undefined, undefined, undefined, true);
  }
  for (const h of st.guards ?? []) add(h.goto, undefined, undefined, undefined, true);
  const result: PathGroup[] = [],
    seen = new Set<number>();
  function walk(root: Omit<PathGroup, "steps">) {
    const steps: StationStep[] = [];
    let s = by.get(root.entry);
    while (s && !seen.has(s.step)) {
      seen.add(s.step);
      steps.push(s);
      s = s.next != null && !roots.has(s.next) && !s.return ? by.get(s.next) : undefined;
    }
    if (steps.length) result.push({ ...root, steps });
  }
  roots.forEach(walk);
  for (const s of st.steps) if (!seen.has(s.step)) walk({ entry: s.step, title: s.name });
  return result.sort((a, b) => Number(!!a.special) - Number(!!b.special));
}
export type WiringPin = {
  pin: string;
  key: string;
  id: string;
  location: string;
  contract?: string;
  signal: BlueprintProject["signals"][string] | undefined;
};

export function wiring(project: BlueprintProject, st: BlueprintStation, ref: string): WiringPin[] {
  const [name] = ref.split(".");
  if (name === "IO")
    return [
      { pin: "IO", key: ref.slice(3), id: "", location: st.name, contract: undefined, signal: project.signals[ref.slice(3)] },
    ];
  const [base, idx] = name.replace("]", "").split("[");
  const dev = st.devices?.[base];
  if (!dev) return [];
  const io = Array.isArray(dev.io) ? dev.io : [dev.io ?? {}];
  return io.flatMap((row, i) => {
    if (idx != null && +idx !== i + 1) return [];
    const id = (Array.isArray(dev.device_id) ? dev.device_id[i] : dev.device_id) || "";
    const location = (Array.isArray(dev.location) ? dev.location[i] : dev.location) || st.name;
    const pins = Object.entries(row);
    return (pins.length ? pins : [["", ""]]).map(([pin, key]) => {
      const isContract = typeof key === "string" && key.startsWith("@");
      return {
        pin,
        key,
        id,
        location,
        contract: isContract ? "报文块契约" : undefined,
        signal: project.signals[key],
      };
    });
  });
}
export function refsAt(st: BlueprintStation, step: StationStep, v: Values = {}) {
  const expressions = [step.wait, ...(step.when ?? []).map((h) => h.if)];
  return [...new Set(expressions.flatMap((exp) => (exp ? references(st.condition_trees?.[exp], v) : [])))];
}
/** Stable lanes include required but completely absent channels. */
export function traceKeys(frames:Frame[],sid:string){
  const keys=new Set<string>();
  for(const frame of frames){
    const sample=frame.stations[sid];
    for(const name of sample?.capture?.channels??[])keys.add("IO."+name);
  }
  for(const frame of frames){
    const sample=frame.stations[sid];
    for(const name of Object.keys(sample?.observations??{}))keys.add(name);
  }
  return [...keys]
}

export function valuesAt(frame: Frame | undefined, sid: string): Values {
  const state = frame?.stations[sid];
  if (!state) return {};
  return {
    ...Object.fromEntries(Object.entries(state.ports ?? {}).map(([k, v]) => ["Port." + k, v])),
    ...state.observations,
  };
}
export function matchesStep(project: BlueprintProject, sid: string, port: string, num: number) {
  return project.references?.[sid + ".Port." + port]?.uses.some((u) => u.station === sid && u.step === num);
}
export type Target = {
  station: string;
  step: number;
  port: string;
  label: string;
  role: string;
  source: string;
  target: string;
  direction: "in" | "out";
  active: boolean;
  value: unknown;
  reason?: string;
};

export function connections(
  project: BlueprintProject,
  st: BlueprintStation,
  step: StationStep,
  frame?: Frame,
): Target[] {
  const links = project.links ?? {},
    sid = st.station;
  const group = groups(st).find((g) => g.steps.some((x) => x.step === step.step));
  const ports = new Set(refsAt(st, step));
  if (group?.condition) references(st.condition_trees?.[group.condition]).forEach((ref) => ports.add(ref));
  const names = new Set<string>();
  for (const [key, l] of Object.entries(links)) {
    for (const end of [l.source, l.target]) {
      const [id, port] = end.split(".");
      if (id === sid && (ports.has("Port." + port) || matchesStep(project, sid, port, step.step)))
        names.add(key);
    }
  }
  for (const pair of Object.values(project.handshakes ?? {})) {
    if (names.has(pair.ack) || names.has(pair.request)) {
      names.add(pair.ack);
      names.add(pair.request);
    }
  }
  const targets: Target[] = [];
  for (const key of names) {
    const link = links[key];
    if (!link) continue;
    const incoming = link.target.startsWith(sid + ".");
    if (!incoming && !link.source.startsWith(sid + ".")) continue;
    const [remote, port] = (incoming ? link.source : link.target).split(".");
    const peer = project.stations.find((s) => s.station === remote);
    if (!peer) continue;
    const [writer, out] = link.source.split(".");
    const value =
      frame?.links?.[key] ?? frame?.stations[writer]?.ports?.[out] ?? valuesAt(frame, writer)["Port." + out];
    const remoteGroups = groups(peer);
    const service = remoteGroups.find(
      (g) => g.condition && references(peer.condition_trees?.[g.condition]).includes("Port." + port),
    );
    const used = peer.steps.filter((t) => matchesStep(project, remote, port, t.step));
    const normal = used.filter((t) => ![peer.stop_step, peer.fault_step].includes(t.step));
    const first =
      normal.find((t) => t.do?.some((a) => a.set === "Port." + port && a.value !== false)) ??
      normal[0] ??
      used[0];
    const active = frame?.stations[remote]?.step;
    const related =
      active != null &&
      active !== peer.initial_step &&
      (normal.some((t) => t.step === active) ||
        remoteGroups.some(
          (g) =>
            g.condition &&
            g.steps.some((t) => t.step === active) &&
            (g === service || (peer.role !== "process" && g.steps.some((t) => normal.includes(t)))),
        ));
    const num = related ? active : (service?.entry ?? first?.step ?? peer.initial_step);
    if (num == null || !peer.steps.some((t) => t.step === num)) continue;
    const [reader, input] = link.target.split(".");
    const sampled = frame?.stations[reader]?.observations?.["Port." + input];
    const reason =
      sampled != null && value != null && sampled !== value
        ? "本步读取 " + display(sampled) + " · 扫描结束 " + display(value)
        : undefined;
    targets.push({
      station: remote,
      step: num,
      port,
      label: peer.ports[port]?.label || link.relation || port,
      role: link.role,
      source: link.source,
      target: link.target,
      direction: incoming ? "in" : "out",
      active: !!related,
      value,
      reason,
    });
  }
  return targets.sort(
    (a, b) =>
      Number(b.active) - Number(a.active) || Number(a.direction === "out") - Number(b.direction === "out"),
  );
}
type BlockedPortWait = { port: string; expected: boolean };

function findBlockedPortInTree(
  node: ConditionTree | undefined,
  values: Values,
  negated = false,
): BlockedPortWait | undefined {
  if (!node) return undefined;
  if (node[0] === "un" && node[1] === "NOT") {
    return findBlockedPortInTree(node[2], values, !negated);
  }
  if (node[0] === "ref") {
    if (node[1] === "Port" && !node[2] && node[3]) {
      const raw = values["Port." + node[3]];
      const expected = !negated;
      if (raw != null && Boolean(raw) !== expected) {
        return { port: node[3], expected };
      }
      if (raw == null) {
        return { port: node[3], expected };
      }
    }
    return undefined;
  }
  if (node[0] === "bin" && (node[1] === "AND" || node[1] === "OR")) {
    const isAnd = node[1] === "AND";
    const effectiveAnd = negated ? !isAnd : isAnd;
    const leftVal = read(node[2], values);
    const rightVal = read(node[3], values);
    const leftBlocked = leftVal == null ? true : negated ? Boolean(leftVal) : !Boolean(leftVal);
    const rightBlocked = rightVal == null ? true : negated ? Boolean(rightVal) : !Boolean(rightVal);
    if (effectiveAnd) {
      return (
        (leftBlocked ? findBlockedPortInTree(node[2], values, negated) : undefined) ??
        (rightBlocked ? findBlockedPortInTree(node[3], values, negated) : undefined)
      );
    }
    if (leftBlocked && rightBlocked) {
      return (
        findBlockedPortInTree(node[2], values, negated) ??
        findBlockedPortInTree(node[3], values, negated)
      );
    }
  }
  return undefined;
}

function findBlockedPortWait(
  station: BlueprintStation,
  wait: string,
  values: Values,
): BlockedPortWait | undefined {
  const tree = station.condition_trees?.[wait];
  if (tree) {
    const found = findBlockedPortInTree(tree, values);
    if (found) return found;
  }
  const matches = [...wait.matchAll(/\b(NOT\s+)?Port\.(\w+)\b/gi)];
  if (!matches.length) return undefined;
  for (const match of matches) {
    const port = match[2];
    const expected = !match[1];
    const raw = values["Port." + port];
    if (raw == null || Boolean(raw) !== expected) {
      return { port, expected };
    }
  }
  return undefined;
}

export function causeChain(project: BlueprintProject, sid: string, frame: Frame) {
  const visited = new Set<string>(),
    path: { station: string; step: number; wait?: string; cycle: boolean; changed: boolean }[] = [];
  while (!visited.has(sid)) {
    visited.add(sid);
    const station = project.stations.find((item) => item.station === sid);
    const state = frame.stations[sid];
    const step = station?.steps.find((s) => s.step === state?.step);
    if (!station || !step) break;
    const cond = state.condition;
    const wait = step.wait && cond?.step === state.step && cond.observed === false ? step.wait : undefined;
    const node = { station: sid, step: state.step, wait, cycle: false, changed: false };
    path.push(node);
    if (!wait) break;
    const blocked = findBlockedPortWait(station, wait, valuesAt(frame, sid));
    if (!blocked) break;
    const link = Object.values(project.links ?? {}).find((l) => l.target === sid + "." + blocked.port);
    if (!link) break;
    const [source, output] = link.source.split(".");
    const end = frame.stations[source]?.ports?.[output];
    const atRead = state.observations?.["Port." + blocked.port];
    // A later producer can have satisfied this wait after the consumer's turn.
    if (end != null && Boolean(end) === blocked.expected) {
      node.changed = true;
      break;
    }
    sid = source;
    if (visited.has(sid)) {
      node.cycle = atRead != null && end != null && atRead === end;
      break;
    }
  }
  return path;
}
/** Compare only paired scans; missing evidence is not a digital low. */
export function firstDivergence(frames: Frame[], other: Frame[], sid: string) {
  let incomplete = false;
  const count = Math.min(frames.length, other.length);
  for (let i = 0; i < count; i++) {
    const a = frames[i],
      b = other[i];
    if (a.scan !== b.scan || a.dt_ms !== b.dt_ms) return { count: i, incomplete: true, unaligned: true };
    const x = a.stations[sid],
      y = b.stations[sid];
    if (!x || !y) {
      incomplete = true;
      continue;
    }
    const v = valuesAt(a, sid),
      w = valuesAt(b, sid);
    if (!x.observations || !y.observations) incomplete = true;
    const fields = ["当前步", "报警", ...new Set([...Object.keys(v), ...Object.keys(w)])];
    for (const name of fields) {
      const left = name === "当前步" ? x.step : name === "报警" ? x.alarm : v[name];
      const right = name === "当前步" ? y.step : name === "报警" ? y.alarm : w[name];
      if (left == null || right == null) {
        incomplete = true;
        continue;
      }
      if (left !== right) return { count: i + 1, incomplete, index: i, name, left, right };
    }
  }
  return { count, incomplete };
}

export function changes<T>(items: T[], get: (entry: T) => unknown) {
  let last: unknown;
  const indexes: number[] = [];
  items.forEach((item, i) => {
    const next = get(item);
    if (!i || !Object.is(last, next)) indexes.push(i);
    last = next;
  });
  return indexes;
}
