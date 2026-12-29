/**
 * 步骤编辑器的纯函数：表单里的行和步序模型互相转换、算出真正改动的字段、规划挪动顺序和新步号。
 * 不依赖 React，方便单独测试。
 */
import type { BlueprintStation, StationStep, StepHandler, StepStatement } from "../state/stationWorkspace";

export type Scalar = boolean | number | string | null;

interface Original {
  /** 这个值在表单里显示出来的文本 */
  text: string;
  /** 文本没被改过时沿用的原值 */
  value: Scalar;
}

/** 一条动作（置位 / 调用 / 条件）在表单里的行；条件动作的子动作放在 body 里。 */
export interface StatementRow {
  id: string;
  kind: "set" | "call" | "if";
  /** set 的目标变量，call 的「设备.动作」 */
  target: string;
  /** set 的值 */
  value: string;
  originalValue: Original | null;
  /** call 的参数，逗号分隔 */
  args: string;
  originalArgs: { text: string; values: Scalar[] } | null;
  /** call 的实例下标（变量名或数字），数组设备才要 */
  index: string;
  originalIndex: Original | null;
  /** if 的条件 */
  cond: string;
  body: StatementRow[];
}

/** 一条周期检查处理器（when）在表单里的行。空着的项表示这一项不存在。 */
export interface HandlerRow {
  id: string;
  cond: string;
  goto: string;
  call: string;
  /** 调用子流程后回到哪一步；空表示回到本步骤的下一步 */
  ret: string;
  alarmComponent: string;
  alarmProblem: string;
  alarmStation: string;
  originalStation: Original | null;
  alarmExtra: string;
  originalExtra: Original | null;
  alarmDevice: string;
  /** 报警反应（abort / stop / hold），表单里不改，原样带着 */
  alarmReaction: string | null;
  do: StatementRow[];
}

export interface StepDraft {
  name: string;
  requirement: string;
  /** none 不等待（动作步）；cond 等条件；time 等一段时间 */
  waitMode: "none" | "cond" | "time";
  wait: string;
  /** 条件要连续保持多久才算数：毫秒数，或时间表达式（T#500ms / Param.X） */
  stable: string;
  after: string;
  /** 顺序出口：下一步的步号，空表示不接 */
  next: string;
  /** 调用的子流程名，空表示不调用 */
  call: string;
  isReturn: boolean;
  toolOn: boolean;
  noGuard: boolean;
  timeoutOn: boolean;
  timeoutMs: string;
  timeoutAlarmComponent: string;
  timeoutAlarmProblem: string;
  timeoutAlarmStation: string;
  timeoutAlarmExtra: string;
  timeoutAlarmReaction: string;
  timeoutAlarmDevice: string;
  timeoutGoto: string;
  do: StatementRow[];
  then: StatementRow[];
  when: HandlerRow[];
  extraFields?: Record<string, unknown>;
}

export interface StepEdit {
  changes: Record<string, unknown>;
  prompt: string;
}

export interface ExitEdit {
  step: number;
  next: number | null;
}

export type MovePlan = { edits: ExitEdit[]; swappedWith: number } | { reason: string };

const text = (value: unknown): string =>
  value === null || value === undefined ? "" : String(value);
const trim = (value: unknown): string => text(value).trim();
const has = (value: unknown): boolean => trim(value) !== "";

let nextId = 1;
const newId = () => `r${nextId++}`;

function original(value: unknown): Original | null {
  return value === null || value === undefined ? null : { text: text(value), value: value as Scalar };
}

function resolve(valueText: string, orig: Original | null): Scalar {
  return orig && valueText.trim() === orig.text ? orig.value : parseScalar(valueText);
}

/** 表单里的文本按 YAML 裸值的规矩理解：true/false 是布尔，数字是数值，其余（带引号的字面量、变量、表达式）原样当字符串。 */
export function parseScalar(valueText: string): Scalar {
  const raw = valueText.trim();
  if (raw === "") return null;
  if (raw === "true") return true;
  if (raw === "false") return false;
  if (/^[+-]?\d+$/.test(raw) || /^[+-]?(\d+\.\d*|\.\d+)([eE][+-]?\d+)?$/.test(raw)) return Number(raw);
  return raw;
}

export function scalarText(value: unknown): string {
  return value === null || value === undefined ? "" : typeof value === "string" ? value : String(value);
}

/** 按顶层逗号切开参数，引号和括号里的逗号不算。 */
export function splitArgs(argsText: string): string[] {
  const parts: string[] = [];
  let current = "";
  let depth = 0;
  let quote: string | null = null;
  for (const ch of argsText) {
    if (quote) {
      current += ch;
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      current += ch;
      continue;
    }
    if (ch === "[" || ch === "{") depth += 1;
    if (ch === "]" || ch === "}") depth = Math.max(0, depth - 1);
    if (ch === "," && depth === 0) {
      parts.push(current.trim());
      current = "";
      continue;
    }
    current += ch;
  }
  if (current.trim() || parts.length) parts.push(current.trim());
  return parts;
}

function argsText(args: unknown): string {
  return Array.isArray(args) ? args.map(scalarText).join(", ") : "";
}

function statementKind(statement: StepStatement): StatementRow["kind"] | null {
  if (has(statement.if)) return "if";
  if (has(statement.call)) return "call";
  if (has(statement.set)) return "set";
  return null;
}

const blankStatement = (): StatementRow => ({
  id: newId(),
  kind: "set",
  target: "",
  value: "",
  originalValue: null,
  args: "",
  originalArgs: null,
  index: "",
  originalIndex: null,
  cond: "",
  body: [],
});

export function newStatementRow(kind: StatementRow["kind"] = "set"): StatementRow {
  return { ...blankStatement(), kind };
}

export const newHandlerRow = (): HandlerRow => ({
  id: newId(),
  cond: "",
  goto: "",
  call: "",
  ret: "",
  alarmComponent: "",
  alarmProblem: "",
  alarmStation: "",
  originalStation: null,
  alarmExtra: "",
  originalExtra: null,
  alarmDevice: "",
  alarmReaction: null,
  do: [],
});

export function statementsToRows(list: StepStatement[] | null | undefined): StatementRow[] {
  return (list ?? []).flatMap((statement) => {
    const kind = statementKind(statement);
    if (kind === null) return [];
    const row = blankStatement();
    row.kind = kind;
    if (kind === "if") {
      row.cond = text(statement.if);
      row.body = statementsToRows(statement.do);
    } else if (kind === "call") {
      row.target = text(statement.call);
      row.args = argsText(statement.args);
      row.originalArgs = Array.isArray(statement.args) && statement.args.length
        ? { text: row.args, values: [...statement.args] as Scalar[] }
        : null;
      row.index = text(statement.index);
      row.originalIndex = original(statement.index);
    } else {
      row.target = text(statement.set);
      row.value = scalarText(statement.value);
      row.originalValue = original(statement.value);
    }
    return [row];
  });
}

/** 行变回语句。没填内容的空行直接丢掉；填了一半的记进 errors，由调用方决定怎么提示。 */
export function rowsToStatements(rows: StatementRow[], errors: string[] = []): StepStatement[] {
  const out: StepStatement[] = [];
  rows.forEach((row, index) => {
    const where = `第 ${index + 1} 条动作`;
    if (row.kind === "if") {
      if (!row.cond.trim()) {
        errors.push(`${where}：条件动作要写条件`);
        return;
      }
      out.push({ if: row.cond.trim(), do: rowsToStatements(row.body, errors) });
      return;
    }
    if (row.kind === "call") {
      if (!row.target.trim()) {
        if (row.args.trim() || row.index.trim()) errors.push(`${where}：调用动作要写「设备.动作」`);
        return;
      }
      const statement: StepStatement = { call: row.target.trim() };
      if (row.index.trim()) statement.index = resolve(row.index, row.originalIndex) as string | number;
      const args = row.args.trim()
        ? row.args.trim() === row.originalArgs?.text
          ? row.originalArgs.values
          : splitArgs(row.args).map(parseScalar)
        : [];
      if (args.length) statement.args = args;
      out.push(statement);
      return;
    }
    if (!row.target.trim()) {
      if (row.value.trim()) errors.push(`${where}：置位动作要写被置位的变量`);
      return;
    }
    const value = resolve(row.value, row.originalValue);
    if (value === null) {
      errors.push(`${where}：${row.target.trim()} 还没有填值`);
      return;
    }
    out.push({ set: row.target.trim(), value });
  });
  return out;
}

export function handlersToRows(list: StepHandler[] | null | undefined): HandlerRow[] {
  return (list ?? []).map((handler) => ({
    id: newId(),
    cond: text(handler.if),
    goto: text(handler.goto),
    call: text(handler.call),
    ret: text(handler.return),
    alarmComponent: text(handler.alarm?.component),
    alarmProblem: text(handler.alarm?.problem),
    alarmStation: text(handler.alarm?.station),
    originalStation: original(handler.alarm?.station),
    alarmExtra: text(handler.alarm?.extra),
    originalExtra: original(handler.alarm?.extra),
    alarmDevice: text(handler.alarm?.device),
    alarmReaction: trim((handler.alarm as { reaction?: unknown } | null | undefined)?.reaction) || null,
    do: statementsToRows(handler.do),
  }));
}

export function rowsToHandlers(rows: HandlerRow[], errors: string[] = []): StepHandler[] {
  const out: StepHandler[] = [];
  rows.forEach((row, index) => {
    const where = `第 ${index + 1} 条周期检查`;
    const filled = [row.goto, row.call, row.ret, row.alarmComponent, row.alarmProblem, row.alarmStation, row.alarmExtra]
      .some((item) => item.trim()) || hasContent(row.do);
    if (!row.cond.trim()) {
      if (filled) errors.push(`${where}：要写条件`);
      return;
    }
    const handler: Record<string, unknown> = { if: row.cond.trim() };
    const body = rowsToStatements(row.do, errors);
    if (body.length) handler.do = body;
    const alarm = compactAlarm({
      component: row.alarmComponent,
      problem: row.alarmProblem,
      station: resolve(row.alarmStation, row.originalStation),
      extra: resolve(row.alarmExtra, row.originalExtra),
      reaction: row.alarmReaction,
      device: row.alarmDevice,
    });
    if (alarm) handler.alarm = alarm;
    if (row.goto.trim()) handler.goto = stepRef(row.goto, `${where}的跳转目标`, errors);
    if (row.call.trim()) handler.call = row.call.trim();
    if (row.ret.trim()) handler.return = stepRef(row.ret, `${where}的返回步骤`, errors);
    out.push(handler as unknown as StepHandler);
  });
  return out;
}

/** 列表里有没有任何一条填了内容的动作（含条件动作的子动作）。 */
export function hasContent(rows: StatementRow[]): boolean {
  return rows.some((row) =>
    [row.target, row.value, row.args, row.index, row.cond].some((item) => item.trim()) || hasContent(row.body),
  );
}

type AlarmLike = {
  component?: unknown;
  problem?: unknown;
  station?: unknown;
  extra?: unknown;
  reaction?: unknown;
  device?: unknown;
};

/** 报警只保留写了的项；网关回读的对象每一项都带（空串 / null），直接提交会把它们写成噪音。 */
function compactAlarm(alarm: AlarmLike | null | undefined): Record<string, unknown> | null {
  if (!alarm || (!has(alarm.component) && !has(alarm.problem))) return null;
  const out: Record<string, unknown> = {};
  if (has(alarm.component)) out.component = trim(alarm.component);
  if (has(alarm.problem)) out.problem = trim(alarm.problem);
  if (has(alarm.station)) out.station = alarm.station;
  if (has(alarm.extra)) out.extra = alarm.extra;
  if (has(alarm.reaction)) out.reaction = trim(alarm.reaction);
  if (has(alarm.device)) out.device = trim(alarm.device);
  return out;
}

function compactStatements(list: StepStatement[] | null | undefined): Record<string, unknown>[] {
  return (list ?? []).flatMap((statement) => {
    if (has(statement.if)) {
      const body = compactStatements(statement.do);
      return [body.length ? { if: statement.if, do: body } : { if: statement.if }];
    }
    if (has(statement.call)) {
      const out: Record<string, unknown> = { call: statement.call };
      if (has(statement.index)) out.index = statement.index;
      if (Array.isArray(statement.args) && statement.args.length) out.args = [...statement.args];
      return [out];
    }
    if (has(statement.set)) {
      const out: Record<string, unknown> = { set: statement.set };
      if (statement.value !== null && statement.value !== undefined) out.value = statement.value;
      return [out];
    }
    return [];
  });
}

function compactHandlers(list: StepHandler[] | null | undefined): Record<string, unknown>[] {
  return (list ?? []).flatMap((handler) => {
    if (!has(handler.if)) return [];
    const out: Record<string, unknown> = { if: handler.if };
    const body = compactStatements(handler.do);
    if (body.length) out.do = body;
    const alarm = compactAlarm(handler.alarm);
    if (alarm) out.alarm = alarm;
    if (has(handler.goto)) out.goto = handler.goto;
    if (has(handler.call)) out.call = handler.call;
    if (has(handler.return)) out.return = handler.return;
    return [out];
  });
}

function compactTimeout(timeout: StationStep["on_timeout"]): Record<string, unknown> | null {
  if (!timeout) return null;
  const out: Record<string, unknown> = {};
  const alarm = compactAlarm(timeout.alarm);
  if (alarm) out.alarm = alarm;
  if (has(timeout.goto)) out.goto = timeout.goto;
  return Object.keys(out).length ? out : null;
}

/** 空值（没写 / false / 空列表）一律当成「这一项不存在」。 */
function normalize(value: unknown): unknown {
  if (value === undefined || value === null || value === false) return null;
  if (Array.isArray(value) && value.length === 0) return null;
  return value;
}

function same(left: unknown, right: unknown): boolean {
  return JSON.stringify(normalize(left)) === JSON.stringify(normalize(right));
}

function stepRef(valueText: string, label: string, errors: string[]): number | undefined {
  if (!valueText.trim()) return undefined;
  if (!/^\d+$/.test(valueText.trim())) {
    errors.push(`${label}要写步号（整数）`);
    return undefined;
  }
  return Number(valueText.trim());
}

function milliseconds(valueText: string, label: string, errors: string[]): number | undefined {
  if (!valueText.trim()) return undefined;
  if (!/^\d+$/.test(valueText.trim())) {
    errors.push(`${label}要写非负整数（毫秒）`);
    return undefined;
  }
  return Number(valueText.trim());
}

/** 连续确认时间：纯数字按毫秒数（stable_ms），其余按时间表达式（stable）。 */
function parseStable(valueText: string, errors: string[]): { expression?: string; ms?: number } {
  const raw = valueText.trim();
  if (!raw) return {};
  if (/^\d+$/.test(raw)) return { ms: milliseconds(raw, "连续确认时间", errors) };
  if (/^T#/.test(raw) || /^[A-Za-z_][\w.]*$/.test(raw)) return { expression: raw };
  errors.push("连续确认时间要写毫秒数，或时间表达式（如 T#500ms、Param.StableTime）");
  return {};
}

const KNOWN_STEP_KEYS = new Set([
  "requirement",
  "step",
  "name",
  "do",
  "then",
  "wait",
  "stable",
  "stable_ms",
  "after",
  "next",
  "call",
  "return",
  "tool_on",
  "no_guard",
  "timeout_ms",
  "on_timeout",
  "when",
]);

export function stepToDraft(step: StationStep): StepDraft {
  const wait = trim(step.wait);
  const after = trim(step.after);
  const extraFields: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(step as unknown as Record<string, unknown>)) {
    if (!KNOWN_STEP_KEYS.has(k) && v !== undefined) {
      extraFields[k] = v;
    }
  }
  return {
    name: text(step.name),
    requirement: text(step.requirement),
    waitMode: wait ? "cond" : after ? "time" : "none",
    wait,
    stable: has(step.stable) ? trim(step.stable) : String(step.stable_ms ?? 0) === "0" ? "" : String(step.stable_ms),
    after,
    next: text(step.next),
    call: trim(step.call),
    isReturn: Boolean(step.return),
    toolOn: Boolean(step.tool_on),
    noGuard: Boolean(step.no_guard),
    timeoutOn: step.on_timeout !== null && step.on_timeout !== undefined,
    timeoutMs: text(step.timeout_ms),
    timeoutAlarmComponent: text(step.on_timeout?.alarm?.component),
    timeoutAlarmProblem: text(step.on_timeout?.alarm?.problem),
    timeoutAlarmStation: text(step.on_timeout?.alarm?.station),
    timeoutAlarmExtra: text(step.on_timeout?.alarm?.extra),
    timeoutAlarmReaction: trim(step.on_timeout?.alarm?.reaction),
    timeoutAlarmDevice: text(step.on_timeout?.alarm?.device),
    timeoutGoto: text(step.on_timeout?.goto),
    do: statementsToRows(step.do),
    then: statementsToRows(step.then),
    when: handlersToRows(step.when),
    ...(Object.keys(extraFields).length ? { extraFields } : {}),
  };
}

/** 表单变回步骤，表单上写了什么就是什么；字段间的搭配是否成立由 draftIssues 判断。填错数值时抛 Error，消息可以直接给用户看。 */
export function draftToStep(draft: StepDraft): StationStep {
  const errors: string[] = [];
  const stable = parseStable(draft.stable, errors);
  const timeoutMs = draft.timeoutMs.trim() ? milliseconds(draft.timeoutMs, "超时时间", errors) : undefined;
  const timeoutAlarm = compactAlarm({
    component: draft.timeoutAlarmComponent,
    problem: draft.timeoutAlarmProblem,
    station: resolve(draft.timeoutAlarmStation, null),
    extra: resolve(draft.timeoutAlarmExtra, null),
    reaction: draft.timeoutAlarmReaction || null,
    device: draft.timeoutAlarmDevice,
  });
  if (draft.timeoutOn && !timeoutAlarm) errors.push("超时处理要写报警的执行元件和问题");
  const step: StationStep = {
    ...(draft.extraFields ? { ...draft.extraFields } : {}),
    requirement: trim(draft.requirement) || undefined,
    step: 0,
    name: draft.name.trim(),
    do: rowsToStatements(draft.do, errors),
    then: rowsToStatements(draft.then, errors),
    wait: draft.waitMode === "cond" ? draft.wait.trim() || undefined : undefined,
    stable: stable.expression,
    stable_ms: stable.ms ?? 0,
    after: draft.waitMode === "time" ? draft.after.trim() || undefined : undefined,
    next: stepRef(draft.next, "下一步", errors),
    call: draft.call.trim() || undefined,
    return: draft.isReturn,
    tool_on: draft.toolOn,
    no_guard: draft.noGuard,
    timeout_ms: timeoutMs,
    on_timeout: draft.timeoutOn && timeoutMs !== undefined
      ? {
          alarm: timeoutAlarm as NonNullable<StationStep["on_timeout"]>["alarm"],
          goto: stepRef(draft.timeoutGoto, "超时后的跳转目标", errors),
        }
      : undefined,
    when: rowsToHandlers(draft.when, errors),
  };
  if (errors.length) throw new Error(errors.join("；"));
  return step;
}

/** 提交前必须解决的搭配问题：只说规则上肯定过不了的情况，最终的校验在网关。 */
export function draftIssues(draft: StepDraft): string[] {
  const issues: string[] = [];
  if (!draft.name.trim()) issues.push("步骤名称不能为空");
  if (draft.call.trim()) {
    if (draft.waitMode !== "none") issues.push("调用子流程的步骤不能再设等待条件或延时");
    if (draft.timeoutOn) issues.push("调用子流程的步骤不能再设超时");
    if (draft.when.some((row) => row.cond.trim())) issues.push("调用子流程的步骤不能再带周期检查");
    if (!draft.next.trim()) issues.push("调用子流程的步骤要写子流程返回后回到哪一步");
    if (draft.isReturn) issues.push("同一步不能既调用子流程又是返回步骤");
  }
  if (draft.isReturn && draft.next.trim()) issues.push("返回步骤回到调用处，不再接下一步");
  if (draft.stable.trim() && draft.waitMode !== "cond") issues.push("连续确认时间只对「等条件」有意义，请先选择等条件");
  if (draft.timeoutOn && draft.waitMode === "none") issues.push("超时只对「等条件」或「等一段时间」有意义，请先选择等待方式");
  if (draft.timeoutOn && (!draft.timeoutAlarmComponent.trim() || !draft.timeoutAlarmProblem.trim())) {
    issues.push("超时处理要写报警的执行元件和问题");
  }
  return issues;
}

const FIELD_LABEL: Record<string, string> = {
  name: "名称",
  requirement: "需求依据",
  wait: "等待条件",
  stable: "稳定时间表达式",
  stable_ms: "连续确认时间",
  after: "延时",
  next: "下一步",
  do: "进入动作",
  then: "离开动作",
  when: "周期检查",
  call: "调用子流程",
  return: "返回标志",
  timeout_ms: "超时时间",
  on_timeout: "超时处理",
  tool_on: "工具使能",
  no_guard: "免常驻监视",
};

function showValue(value: unknown): string {
  if (value === null) return "清除";
  if (value === true) return "开";
  if (value === false) return "关";
  if (Array.isArray(value)) return `${value.length} 条`;
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

/** 表单和原步骤比较，只挑出真正改动的字段；没改动的字段不提交，它们在源码里的写法和注释原样保留。 */
export function stepEdit(before: StationStep, draft: StepDraft, stationId: string): StepEdit | null {
  const after = draftToStep(draft);
  const changes: Record<string, unknown> = {};
  const put = (field: string, value: unknown, prev: unknown) => {
    if (same(value, prev)) return;
    // 没写的项发 null：网关把这一行从源码里摘掉，而不是写一个默认值进去
    changes[field] = field === "stable_ms" && value === 0 ? null : normalize(value);
  };
  const effectiveTimeoutMs =
    before.on_timeout != null && !draft.timeoutOn && trim(draft.timeoutMs) === trim(text(before.timeout_ms))
      ? undefined
      : after.timeout_ms;
  put("name", after.name, trim(before.name));
  put("requirement", after.requirement, trim(before.requirement) || undefined);
  put("wait", after.wait, before.wait);
  put("stable", after.stable, before.stable);
  put("stable_ms", after.stable_ms ?? 0, before.stable_ms ?? 0);
  put("after", after.after, before.after);
  put("next", after.next, before.next);
  put("call", after.call, before.call);
  put("return", after.return, before.return);
  put("timeout_ms", effectiveTimeoutMs, before.timeout_ms);
  put("on_timeout", compactTimeout(after.on_timeout), compactTimeout(before.on_timeout));
  put("tool_on", after.tool_on, before.tool_on);
  put("no_guard", after.no_guard, before.no_guard);
  put("do", compactStatements(after.do), compactStatements(before.do));
  put("then", compactStatements(after.then), compactStatements(before.then));
  put("when", compactHandlers(after.when), compactHandlers(before.when));
  const extraKeys = new Set([
    ...Object.keys(before as unknown as Record<string, unknown>).filter((k) => !KNOWN_STEP_KEYS.has(k)),
    ...Object.keys(draft.extraFields ?? {}),
  ]);
  for (const key of extraKeys) {
    put(key, (after as unknown as Record<string, unknown>)[key], (before as unknown as Record<string, unknown>)[key]);
  }
  const fields = Object.keys(changes);
  if (!fields.length) return null;
  const parts = fields.map((field) => {
    const prev = (before as unknown as Record<string, unknown>)[field];
    return `${FIELD_LABEL[field] ?? field} ${showValue(normalize(prev))} → ${showValue(changes[field])}`;
  });
  return {
    changes,
    prompt: `${stationId} 步骤 ${before.step}（${trim(before.name)}）：${parts.join("；")}`,
  };
}

// ---------------------------------------------------------------------------
// 增删步与调顺序
// ---------------------------------------------------------------------------

/** 工站级的固定入口：初始 / 故障 / 停止 / 复位等步骤，以及各子流程的入口步骤。 */
function stationRefs(station: BlueprintStation): Set<number> {
  const refs = new Set<number>();
  const record = station as unknown as Record<string, unknown>;
  for (const [key, value] of Object.entries(record)) {
    if (key === "sequences" && value && typeof value === "object") {
      for (const entry of Object.values(value as Record<string, unknown>)) {
        if (typeof entry === "number") refs.add(entry);
      }
    } else if (key.endsWith("_step") && typeof value === "number") {
      refs.add(value);
    }
  }
  return refs;
}

/** 除了顺序出口（next）之外，所有指向某一步的引用：goto、子流程返回、工站入口。 */
function jumpTargets(station: BlueprintStation): Map<number, string[]> {
  const refs = new Map<number, string[]>();
  const add = (target: unknown, what: string) => {
    if (typeof target === "number") refs.set(target, [...(refs.get(target) ?? []), what]);
  };
  const fromHandlers = (handlers: StepHandler[] | undefined, where: string) => {
    for (const handler of handlers ?? []) {
      add(handler.goto, `${where} 的 goto`);
      add(handler.return, `${where} 的子流程返回`);
    }
  };
  for (const key of stationRefs(station)) add(key, "工站入口");
  for (const step of station.steps) {
    const label = `步骤 ${step.step}`;
    fromHandlers(step.when, label);
    add(step.on_timeout?.goto, `${label} 的超时跳转`);
  }
  fromHandlers(station.guards, "常驻监视");
  return refs;
}

/**
 * 把一步在顺序链里往前（up）或往后（down）挪一个位置，返回要改的顺序出口。
 * 有 goto / 子流程返回 / 工站入口指向这一段时不挪：那会改变别处的去向，应该逐步改「下一步」。
 */
export function planStepMove(
  station: BlueprintStation,
  stepNo: number,
  direction: "up" | "down",
): MovePlan {
  const byNo = new Map(station.steps.map((step) => [step.step, step]));
  const target = byNo.get(stepNo);
  if (!target) return { reason: `步骤 ${stepNo} 不存在` };
  const reserved = stationRefs(station);
  if (reserved.has(stepNo)) return { reason: "入口步骤（初始、故障、子流程入口）的位置是固定的，不能挪动" };
  if (target.return) return { reason: "序列的返回步骤只能排在末尾，不能挪动" };
  const jumps = jumpTargets(station);
  const preds = (n: number) => station.steps.filter((step) => step.next === n).map((step) => step.step);
  const none = (value: number | null | undefined) => value === null || value === undefined;
  const blocked = (numbers: number[]) => {
    for (const n of numbers) {
      const refs = jumps.get(n);
      if (refs?.length) {
        return `有别的去向直接指向步骤 ${n}（${refs.join("、")}），挪动会改变它的含义；请改用「下一步」逐个调整`;
      }
    }
    return "";
  };

  if (direction === "up") {
    const before = preds(stepNo);
    if (!before.length) return { reason: "没有步骤经顺序出口进入这一步，它已经是这一段的第一步" };
    if (before.length > 1) {
      return { reason: `步骤 ${before.join("、")} 都走到这一步，它是一个汇合点，不能直接往前挪；请改用「下一步」调整` };
    }
    if (reserved.has(before[0])) return { reason: `再往前是入口步骤 ${before[0]}，不能挪到它前面` };
    const reason = blocked([stepNo, before[0]]);
    if (reason) return { reason };
    const incoming = preds(before[0]);
    if (!incoming.length) return { reason: "找不到顺序进入前一步的位置，这一段不能直接挪动" };
    // … → 前一步 → 本步 → 后继  变成  … → 本步 → 前一步 → 后继
    return {
      swappedWith: before[0],
      edits: [
        ...incoming.map((n) => ({ step: n, next: stepNo })),
        { step: stepNo, next: before[0] },
        { step: before[0], next: target.next ?? null },
      ],
    };
  }

  const after = target.next;
  if (none(after)) return { reason: "这一步后面没有顺序出口，已经是这一段的最后一步" };
  const successor = byNo.get(after);
  if (!successor) return { reason: `下一步 ${after} 不存在` };
  if (reserved.has(after)) return { reason: `下一步 ${after} 是入口步骤，不能挪到它后面` };
  if (successor.return) return { reason: `下一步 ${after} 是返回步骤，不能挪到它后面` };
  if (none(successor.next)) return { reason: `步骤 ${after} 后面没有顺序出口，不能和它交换` };
  const reason = blocked([stepNo, after]);
  if (reason) return { reason };
  // … → 本步 → 后继 → 再后继  变成  … → 后继 → 本步 → 再后继
  return {
    swappedWith: after,
    edits: [
      ...preds(stepNo).map((n) => ({ step: n, next: after })),
      { step: stepNo, next: successor.next as number },
      { step: after, next: stepNo },
    ],
  };
}

/** 子流程在画布上按步号归组：从入口步号到下一个子流程入口（最多 30）之间的步骤都算它的成员。 */
function insideSequenceRange(station: Pick<BlueprintStation, "steps" | "sequences">, number: number): boolean {
  const starts = Object.values(station.sequences || {}).sort((a, b) => a - b);
  return starts.some((start, index) => {
    const bound = Math.min(starts[index + 1] ?? start + 30, start + 30);
    return number >= start && number < bound;
  });
}

/**
 * 新步骤的步号。优先落在前一步和它的下一步之间，编号顺序和执行顺序一致；
 * 挤不进去就往后找空号，避开别的子流程的步号段（那会把新步骤归到别人的子流程里）。
 */
export function freeStepNumber(
  station: Pick<BlueprintStation, "steps" | "sequences">,
  afterStep: number,
): number | null {
  const taken = new Set(station.steps.map((step) => step.step));
  const next = station.steps.find((step) => step.step === afterStep)?.next;
  const ok = (number: number) =>
    number > 0 && number < 999 && !taken.has(number) &&
    (insideSequenceRange(station, afterStep) || !insideSequenceRange(station, number));
  if (next !== null && next !== undefined && next > afterStep + 1) {
    const middle = Math.floor((afterStep + next) / 2);
    if (ok(middle)) return middle;
    for (let number = next - 1; number > afterStep; number -= 1) {
      if (ok(number)) return number;
    }
  }
  for (let number = afterStep + 1; number < 999; number += 1) {
    if (ok(number)) return number;
  }
  return null;
}
