import { useId, useMemo, useState, type ReactNode } from "react";
import type { BlueprintProject, BlueprintStation, StationStep } from "../state/stationWorkspace";
import {
  draftIssues,
  freeStepNumber,
  hasContent,
  newHandlerRow,
  newStatementRow,
  planStepMove,
  stepEdit,
  stepToDraft,
  type ExitEdit,
  type HandlerRow,
  type StatementRow,
  type StepDraft,
} from "./stepEditor";

export interface BlueprintStepEditorProps {
  project: BlueprintProject;
  station: BlueprintStation;
  step: StationStep;
  busy: boolean;
  /** 画面上显示的是还没应用的草案：这里改出来的草案以已应用版本为基础，不叠在那个草案上。 */
  draftPending: boolean;
  onSubmit: (changes: Record<string, unknown>, prompt: string) => void;
  onInsertAfter: (afterStep: number, newStep: number, prompt: string) => void;
  onDelete: (stepNo: number, prompt: string) => void;
  onMove: (edits: ExitEdit[], prompt: string) => void;
  onClose: () => void;
}

interface SuggestionLists {
  vars: string;
  calls: string;
  components: string;
  devices: { name: string; label: string }[];
}

const STEP_OPTIONS_SORT = (a: StationStep, b: StationStep) => a.step - b.step;

/** 输入提示只来自工程里已经在用的名字：设备.动作、报警的执行元件。 */
export function collectSuggestions(project: BlueprintProject): {
  calls: string[];
  components: string[];
} {
  const calls = new Set<string>();
  const components = new Set<string>();
  const fromStatements = (statements: StationStep["do"]) => {
    for (const statement of statements ?? []) {
      if (statement.call) calls.add(statement.call);
      if (statement.do) fromStatements(statement.do);
    }
  };
  const fromHandlers = (handlers: BlueprintStation["guards"], withBody: boolean) => {
    for (const handler of handlers ?? []) {
      if (handler.alarm?.component) components.add(handler.alarm.component);
      if (withBody) fromStatements(handler.do);
    }
  };
  for (const item of project.stations) {
    fromHandlers(item.guards, false);
    for (const itemStep of item.steps) {
      fromStatements(itemStep.do);
      fromStatements(itemStep.then);
      fromHandlers(itemStep.when, true);
      if (itemStep.on_timeout?.alarm?.component) components.add(itemStep.on_timeout.alarm.component);
    }
  }
  return { calls: [...calls].sort(), components: [...components].sort() };
}

function Field({ label, children, hint }: { label: string; children: ReactNode; hint?: string }) {
  return (
    <label className="bp-editor-field">
      <span>{label}</span>
      {children}
      {hint && <small className="bp-muted">{hint}</small>}
    </label>
  );
}

function RowButtons({
  onUp,
  onDown,
  onRemove,
  upTitle,
  downTitle,
  removeTitle,
}: {
  onUp: () => void;
  onDown: () => void;
  onRemove: () => void;
  upTitle: string;
  downTitle: string;
  removeTitle: string;
}) {
  return (
    <span className="bp-editor-rowbtns">
      <button type="button" title={upTitle} aria-label={upTitle} onClick={onUp}>↑</button>
      <button type="button" title={downTitle} aria-label={downTitle} onClick={onDown}>↓</button>
      <button type="button" title={removeTitle} aria-label={removeTitle} onClick={onRemove}>×</button>
    </span>
  );
}

function moveRow<T>(rows: T[], index: number, delta: number): T[] {
  const to = index + delta;
  if (to < 0 || to >= rows.length) return rows;
  const next = [...rows];
  [next[index], next[to]] = [next[to], next[index]];
  return next;
}

/** 当前值指向的步骤不在列表里（规格有问题时不该发生）：也原样列出来，免得下拉显示成「不跳转」。 */
function stepChoices(options: StationStep[], current: string): StationStep[] {
  if (!current || options.some((item) => String(item.step) === current)) return options;
  return [...options, { step: Number(current), name: "（工程里没有这一步）" } as StationStep];
}

/** 动作列表：置位 / 调用 / 条件（条件下面可以再挂子动作）。 */
function StatementList({
  rows,
  onChange,
  depth,
  lists,
  disabled,
}: {
  rows: StatementRow[];
  onChange: (rows: StatementRow[]) => void;
  depth: number;
  lists: SuggestionLists;
  disabled: boolean;
}) {
  const patchRow = (id: string, patch: Partial<StatementRow>) =>
    onChange(rows.map((row) => (row.id === id ? { ...row, ...patch } : row)));

  return (
    <div className="bp-editor-list">
      {rows.map((row, index) => (
        <div key={row.id} className="bp-editor-item">
          <div className="bp-editor-row">
            <select
              aria-label="动作类型"
              disabled={disabled}
              value={row.kind}
              onChange={(e) => patchRow(row.id, { kind: e.target.value as StatementRow["kind"] })}
            >
              <option value="set">置位</option>
              <option value="call">调用</option>
              <option value="if">条件</option>
            </select>
            {row.kind === "set" && (
              <>
                <input
                  aria-label="被置位的变量"
                  title="变量或输出信号"
                  list={lists.vars}
                  placeholder="变量"
                  disabled={disabled}
                  value={row.target}
                  onChange={(e) => patchRow(row.id, { target: e.target.value })}
                />
                <span className="bp-editor-op">=</span>
                <input
                  aria-label="值"
                  title="值：数字、true/false 直接写；变量或表达式照写；字符串字面量加引号"
                  placeholder="值"
                  disabled={disabled}
                  value={row.value}
                  onChange={(e) => patchRow(row.id, { value: e.target.value })}
                />
              </>
            )}
            {row.kind === "call" && (
              <>
                <input
                  aria-label="设备.动作"
                  title="设备.动作，如 Robot.RunJob"
                  list={lists.calls}
                  placeholder="设备.动作"
                  disabled={disabled}
                  value={row.target}
                  onChange={(e) => patchRow(row.id, { target: e.target.value })}
                />
                <input
                  aria-label="参数"
                  title="参数，逗号分隔"
                  placeholder="参数（逗号分隔）"
                  disabled={disabled}
                  value={row.args}
                  onChange={(e) => patchRow(row.id, { args: e.target.value })}
                />
                <input
                  aria-label="下标"
                  title="实例下标（数组设备才要），变量名或数字"
                  placeholder="下标"
                  disabled={disabled}
                  value={row.index}
                  onChange={(e) => patchRow(row.id, { index: e.target.value })}
                />
              </>
            )}
            {row.kind === "if" && (
              <input
                aria-label="条件"
                title="条件表达式，满足时执行下面的子动作"
                placeholder="条件，如 ToolId.Valid"
                disabled={disabled}
                value={row.cond}
                onChange={(e) => patchRow(row.id, { cond: e.target.value })}
              />
            )}
            <RowButtons
              upTitle="上移"
              downTitle="下移"
              removeTitle="删除这条动作"
              onUp={() => onChange(moveRow(rows, index, -1))}
              onDown={() => onChange(moveRow(rows, index, 1))}
              onRemove={() => onChange(rows.filter((item) => item.id !== row.id))}
            />
          </div>
          {row.kind === "if" && (
            <div className="bp-editor-nested">
              <StatementList
                rows={row.body}
                onChange={(body) => patchRow(row.id, { body })}
                depth={depth + 1}
                lists={lists}
                disabled={disabled}
              />
              <button
                type="button"
                className="bp-editor-add"
                disabled={disabled}
                onClick={() => patchRow(row.id, { body: [...row.body, newStatementRow("set")] })}
              >
                + 子动作
              </button>
            </div>
          )}
        </div>
      ))}
      <button
        type="button"
        className="bp-editor-add"
        disabled={disabled}
        onClick={() => onChange([...rows, newStatementRow("set")])}
      >
        + 添加动作
      </button>
    </div>
  );
}

/** 周期检查处理器列表：每个扫描周期都检查，满足就跳转 / 调子流程 / 报警 / 执行动作。 */
function HandlerList({
  rows,
  onChange,
  stepOptions,
  sequences,
  lists,
  disabled,
}: {
  rows: HandlerRow[];
  onChange: (rows: HandlerRow[]) => void;
  stepOptions: StationStep[];
  sequences: string[];
  lists: SuggestionLists;
  disabled: boolean;
}) {
  const patchRow = (id: string, patch: Partial<HandlerRow>) =>
    onChange(rows.map((row) => (row.id === id ? { ...row, ...patch } : row)));

  return (
    <div className="bp-editor-list">
      {rows.map((row, index) => (
        <div key={row.id} className="bp-editor-item bp-editor-card">
          <div className="bp-editor-row">
            <span className="bp-muted">当</span>
            <input
              aria-label="周期检查的条件"
              title="每个扫描周期都检查的条件"
              placeholder="条件，如 Host.Cancel OR CancelQueued"
              disabled={disabled}
              value={row.cond}
              onChange={(e) => patchRow(row.id, { cond: e.target.value })}
            />
            <RowButtons
              upTitle="上移"
              downTitle="下移"
              removeTitle="删除这条周期检查"
              onUp={() => onChange(moveRow(rows, index, -1))}
              onDown={() => onChange(moveRow(rows, index, 1))}
              onRemove={() => onChange(rows.filter((item) => item.id !== row.id))}
            />
          </div>
          <div className="bp-editor-grid">
            <Field label="跳转到步">
              <select
                aria-label="周期检查的跳转目标"
                disabled={disabled}
                value={row.goto}
                onChange={(e) => patchRow(row.id, { goto: e.target.value })}
              >
                <option value="">不跳转</option>
                {stepChoices(stepOptions, row.goto).map((item) => (
                  <option key={item.step} value={item.step}>
                    步 {item.step} · {item.name}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="调用子流程">
              <select
                aria-label="周期检查调用的子流程"
                disabled={disabled}
                value={row.call}
                onChange={(e) => patchRow(row.id, { call: e.target.value })}
              >
                <option value="">不调用</option>
                {sequences.map((name) => (
                  <option key={name} value={name}>{name}</option>
                ))}
              </select>
            </Field>
            <Field label="返回到步" hint={row.call && !row.ret ? "回到本步骤的下一步" : undefined}>
              <select
                aria-label="子流程返回到的步骤"
                disabled={disabled || !row.call}
                value={row.ret}
                onChange={(e) => patchRow(row.id, { ret: e.target.value })}
              >
                <option value="">本步骤的下一步</option>
                {stepChoices(stepOptions, row.ret).map((item) => (
                  <option key={item.step} value={item.step}>
                    步 {item.step} · {item.name}
                  </option>
                ))}
              </select>
            </Field>
          </div>
          <div className="bp-editor-grid">
            <Field label="报警 · 执行元件">
              <input
                aria-label="报警的执行元件"
                list={lists.components}
                placeholder="执行元件"
                disabled={disabled}
                value={row.alarmComponent}
                onChange={(e) => patchRow(row.id, { alarmComponent: e.target.value })}
              />
            </Field>
            <Field label="问题">
              <input
                aria-label="报警的问题"
                placeholder="问题"
                disabled={disabled}
                value={row.alarmProblem}
                onChange={(e) => patchRow(row.id, { alarmProblem: e.target.value })}
              />
            </Field>
            <Field label="工位">
              <input
                aria-label="报警的工位"
                title="执行元件属于工具休息工位这类多工位设备时才填；可以写变量名"
                placeholder="工位（可空）"
                disabled={disabled}
                value={row.alarmStation}
                onChange={(e) => patchRow(row.id, { alarmStation: e.target.value })}
              />
            </Field>
            <Field label="报警反应">
              <select
                aria-label="周期检查报警反应"
                disabled={disabled}
                value={row.alarmReaction ?? ""}
                onChange={(e) => patchRow(row.id, { alarmReaction: e.target.value || null })}
              >
                <option value="">默认 (abort)</option>
                <option value="abort">abort · 全单元中止</option>
                <option value="stop">stop · 受控停止</option>
                <option value="hold">hold · 原位保持</option>
              </select>
            </Field>
            <Field label="附加">
              <input
                aria-label="报警的附加信息"
                placeholder="附加（可空）"
                disabled={disabled}
                value={row.alarmExtra}
                onChange={(e) => patchRow(row.id, { alarmExtra: e.target.value })}
              />
            </Field>
            {lists.devices.length > 0 && (
              <Field label="关联设备">
                <select
                  aria-label="报警关联设备"
                  disabled={disabled}
                  value={row.alarmDevice}
                  onChange={(e) => patchRow(row.id, { alarmDevice: e.target.value })}
                >
                  <option value="">自动匹配</option>
                  {lists.devices.map((dev) => (
                    <option key={dev.name} value={dev.name}>{dev.label}</option>
                  ))}
                </select>
              </Field>
            )}
          </div>
          <div className="bp-editor-sub">
            <span className="bp-muted">满足时执行的动作</span>
            <StatementList
              rows={row.do}
              onChange={(body) => patchRow(row.id, { do: body })}
              depth={1}
              lists={lists}
              disabled={disabled}
            />
          </div>
        </div>
      ))}
      <button
        type="button"
        className="bp-editor-add"
        disabled={disabled}
        onClick={() => onChange([...rows, newHandlerRow()])}
      >
        + 添加周期检查
      </button>
    </div>
  );
}

/** 有内容的小节默认展开，空的小节收起，免得一进来就是一张长表。 */
function Section({
  title,
  count,
  children,
}: {
  title: string;
  count: number;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(count > 0);
  return (
    <details className="bp-editor-section" open={open} onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>
        {title}
        <span className="bp-muted">{count ? ` ${count} 条` : " 空"}</span>
      </summary>
      <div className="bp-editor-section__body">{children}</div>
    </details>
  );
}

export function BlueprintStepEditor({
  project,
  station,
  step,
  busy,
  draftPending,
  onSubmit,
  onInsertAfter,
  onDelete,
  onMove,
  onClose,
}: BlueprintStepEditorProps) {
  const [draft, setDraft] = useState<StepDraft>(() => stepToDraft(step));
  const ids = useId();
  const deviceChoices = useMemo(
    () =>
      Object.entries(station.devices ?? {}).map(([name, dev]) => {
        const devId = Array.isArray(dev.device_id) ? dev.device_id.join(",") : (dev.device_id || "");
        const loc = Array.isArray(dev.location) ? dev.location.join(",") : (dev.location || "");
        return {
          name,
          label: `${devId ? `[${devId}] ` : ""}${dev.label || name}${loc ? ` @ ${loc}` : ""}`,
        };
      }),
    [station.devices],
  );
  const lists: SuggestionLists = {
    vars: `${ids}-vars`,
    calls: `${ids}-calls`,
    components: `${ids}-components`,
    devices: deviceChoices,
  };
  const suggestions = useMemo(() => collectSuggestions(project), [project]);

  const update = (patch: Partial<StepDraft>) => setDraft((prev) => ({ ...prev, ...patch }));

  const stepOptions = useMemo(() => [...station.steps].sort(STEP_OPTIONS_SORT), [station.steps]);
  const sequences = useMemo(
    () => [...Object.keys(station.sequences ?? {})].sort(),
    [station.sequences],
  );

  const issues = draftIssues(draft);
  const conversion = useMemo(() => {
    try {
      return { edit: stepEdit(step, draft, station.station), error: "" };
    } catch (caught) {
      return { edit: null, error: caught instanceof Error ? caught.message : String(caught) };
    }
  }, [step, draft, station.station]);
  const canSubmit = !busy && issues.length === 0 && !conversion.error && conversion.edit !== null;

  const reserved = new Set<number>();
  for (const [key, value] of Object.entries(station as unknown as Record<string, unknown>)) {
    if (key === "sequences" && value && typeof value === "object") {
      for (const entry of Object.values(value as Record<string, unknown>)) {
        if (typeof entry === "number") reserved.add(entry);
      }
    } else if (key.endsWith("_step") && typeof value === "number") {
      reserved.add(value);
    }
  }
  const insertNo = step.next === null || step.next === undefined ? null : freeStepNumber(station, step.step);
  const insertTitle = step.next === null || step.next === undefined
    ? "这一步没有顺序出口，不能在它后面插入"
    : insertNo === null
      ? "没有可用的步号"
      : `插入在步骤 ${step.step} 和它的下一步之间，新步骤号为 ${insertNo}`;
  const deletable = !reserved.has(step.step);
  const up = planStepMove(station, step.step, "up");
  const down = planStepMove(station, step.step, "down");
  const label = `步骤 ${step.step}（${step.name.trim()}）`;

  return (
    <aside className="bp-step-editor" aria-label="步骤编辑器" data-step={step.step}>
      <datalist id={lists.vars}>
        {Object.keys(station.vars ?? {}).map((name) => (
          <option key={name} value={name} />
        ))}
      </datalist>
      <datalist id={lists.calls}>
        {suggestions.calls.map((name) => (
          <option key={name} value={name} />
        ))}
      </datalist>
      <datalist id={lists.components}>
        {suggestions.components.map((name) => (
          <option key={name} value={name} />
        ))}
      </datalist>

      <div className="bp-step-editor__head">
        <div>
          <span className="bp-eyebrow">{station.name}（{station.station}）</span>
          <h3>步 {step.step}</h3>
        </div>
        <button type="button" onClick={onClose} title="收起编辑器">×</button>
      </div>

      {station.role === "process" ? (
        <p className="bp-muted bp-step-editor__note" data-role-note="process">
          这是调度节点：只写对物理工位的请求、等它们的回执（端口），不直接操作设备。
        </p>
      ) : station.station_type && (station.instances ?? []).length > 1 ? (
        <p className="bp-muted bp-step-editor__note" data-role-note="instance">
          这份步序属于工位类型「{station.station_type_name || station.station_type}」，由 {(station.instances ?? [])
            .map((item) => item.name + "（" + item.station + "）")
            .join("、")}{" "}
          共用：在这里改一步，全部实例跟着变。
        </p>
      ) : null}

      {step.requirement && <p className="bp-step-editor__note">需求原句　{step.requirement}</p>}
      {step.placeholder && <div className="bp-step-editor__note" role="alert">
        此处是临时节拍。请设置实际完成条件，或确认工艺确实需要当前延时。
        {step.after && <button type="button" disabled={busy || draftPending}
          onClick={() => onSubmit({after:step.after}, `确认步骤 ${step.step} 使用工艺延时 ${step.after}`)}>
          确认工艺延时 {step.after}
        </button>}
      </div>}
      {draftPending && (
        <p className="bp-muted bp-step-editor__note">
          画面上显示的是还没应用的草案。这里生成的草案以已应用的版本为基础，不会叠在那个草案上。
        </p>
      )}

      <Field label="步骤名称">
        <input
          aria-label="步骤名称"
          disabled={busy}
          value={draft.name}
          onChange={(e) => update({ name: e.target.value })}
        />
      </Field>

      <Field label="需求依据 (requirement)" hint="追溯需求原句或条款编号，可编辑">
        <input
          aria-label="需求依据"
          placeholder="例如：上料到位后夹紧气缸伸出"
          disabled={busy}
          value={draft.requirement}
          onChange={(e) => update({ requirement: e.target.value })}
        />
      </Field>

      <fieldset className="bp-editor-group" disabled={busy}>
        <legend>等待</legend>
        <div className="bp-editor-radios">
          {(
            [
              ["cond", "等条件"],
              ["time", "等一段时间"],
              ["none", "不等待"],
            ] as const
          ).map(([mode, title]) => (
            <label key={mode} className="bp-toggle-inline">
              <input
                type="radio"
                name={`${ids}-wait`}
                checked={draft.waitMode === mode}
                onChange={() => update({ waitMode: mode })}
              />
              <span>{title}</span>
            </label>
          ))}
        </div>
        {draft.waitMode === "cond" && (
          <div className="bp-editor-grid">
            <Field label="条件" hint="Bool 表达式，为真才算等到">
              <input
                aria-label="等待条件"
                placeholder="如 Robot.Running"
                value={draft.wait}
                onChange={(e) => update({ wait: e.target.value })}
              />
            </Field>
            <Field label="连续确认" hint="条件连续保持多久才算数：毫秒数，或 T#500ms / Param.X">
              <input
                aria-label="连续确认时间"
                placeholder="0"
                value={draft.stable}
                onChange={(e) => update({ stable: e.target.value })}
              />
            </Field>
          </div>
        )}
        {draft.waitMode === "time" && (
          <Field label="时长" hint="时间，如 T#2s；也可以是上位机参数">
            <input
              aria-label="延时时长"
              placeholder="T#2s"
              value={draft.after}
              onChange={(e) => update({ after: e.target.value })}
            />
          </Field>
        )}
      </fieldset>

      <fieldset className="bp-editor-group" disabled={busy}>
        <legend>
          <label className="bp-toggle-inline">
            <input
              type="checkbox"
              checked={draft.timeoutOn}
              onChange={(e) =>
                update({
                  timeoutOn: e.target.checked,
                  ...(e.target.checked ? {} : { timeoutMs: "" }),
                })
              }
            />
            <span>超时处理</span>
          </label>
        </legend>
        {!draft.timeoutOn && draft.timeoutMs.trim() !== "" && (
          <Field label="超时时间（ms）" hint="当前未启用超时报警，仅保留超时时间">
            <input
              aria-label="超时时间"
              placeholder="60000"
              inputMode="numeric"
              value={draft.timeoutMs}
              onChange={(e) => update({ timeoutMs: e.target.value })}
            />
          </Field>
        )}
        {draft.timeoutOn && (
          <>
            <Field label="超时时间（ms）">
              <input
                aria-label="超时时间"
                placeholder="60000"
                inputMode="numeric"
                value={draft.timeoutMs}
                onChange={(e) => update({ timeoutMs: e.target.value })}
              />
            </Field>
            <div className="bp-editor-grid">
              <Field label="报警 · 执行元件">
                <input
                  aria-label="超时报警的执行元件"
                  list={lists.components}
                  placeholder="执行元件"
                  value={draft.timeoutAlarmComponent}
                  onChange={(e) => update({ timeoutAlarmComponent: e.target.value })}
                />
              </Field>
              <Field label="问题">
                <input
                  aria-label="超时报警的问题"
                  placeholder="问题"
                  value={draft.timeoutAlarmProblem}
                  onChange={(e) => update({ timeoutAlarmProblem: e.target.value })}
                />
              </Field>
              <Field label="工位">
                <input
                  aria-label="超时报警的工位"
                  placeholder="工位（可空）"
                  value={draft.timeoutAlarmStation}
                  onChange={(e) => update({ timeoutAlarmStation: e.target.value })}
                />
              </Field>
              <Field label="附加">
                <input
                  aria-label="超时报警的附加信息"
                  placeholder="附加（可空）"
                  value={draft.timeoutAlarmExtra}
                  onChange={(e) => update({ timeoutAlarmExtra: e.target.value })}
                />
              </Field>
              <Field label="报警反应">
                <select
                  aria-label="超时报警反应"
                  value={draft.timeoutAlarmReaction}
                  onChange={(e) => update({ timeoutAlarmReaction: e.target.value })}
                >
                  <option value="">默认 (abort)</option>
                  <option value="abort">abort · 全单元中止</option>
                  <option value="stop">stop · 受控停止</option>
                  <option value="hold">hold · 原位保持</option>
                </select>
              </Field>
              {deviceChoices.length > 0 && (
                <Field label="关联设备">
                  <select
                    aria-label="超时报警关联设备"
                    value={draft.timeoutAlarmDevice}
                    onChange={(e) => update({ timeoutAlarmDevice: e.target.value })}
                  >
                    <option value="">自动匹配</option>
                    {deviceChoices.map((dev) => (
                      <option key={dev.name} value={dev.name}>{dev.label}</option>
                    ))}
                  </select>
                </Field>
              )}
              <Field label="超时后跳到" hint="不选就按报警的反应处理（中止去故障步）">
                <select
                  aria-label="超时后的跳转目标"
                  value={draft.timeoutGoto}
                  onChange={(e) => update({ timeoutGoto: e.target.value })}
                >
                  <option value="">不跳转</option>
                  {stepChoices(stepOptions, draft.timeoutGoto).map((item) => (
                    <option key={item.step} value={item.step}>
                      步 {item.step} · {item.name}
                    </option>
                  ))}
                </select>
              </Field>
            </div>
          </>
        )}
      </fieldset>

      <fieldset className="bp-editor-group bp-editor-group--flow" disabled={busy}>
        <legend>跳转与调用</legend>
        <div className="bp-editor-grid">
          <Field label="下一步" hint={draft.isReturn ? "返回步骤回到调用处，不接下一步" : undefined}>
            <select
              aria-label="下一步"
              disabled={draft.isReturn}
              value={draft.next}
              onChange={(e) => update({ next: e.target.value })}
            >
              <option value="">不接（这一段的最后一步）</option>
              {stepChoices(stepOptions, draft.next).map((item) => (
                <option key={item.step} value={item.step}>
                  步 {item.step} · {item.name}
                </option>
              ))}
            </select>
          </Field>
          <Field label="调用子流程">
            <select
              aria-label="调用的子流程"
              value={draft.call}
              onChange={(e) => update({ call: e.target.value })}
            >
              <option value="">不调用</option>
              {sequences.map((name) => (
                <option key={name} value={name}>{name}</option>
              ))}
            </select>
          </Field>
        </div>
        <div className="bp-editor-radios">
          <label className="bp-toggle-inline">
            <input
              type="checkbox"
              checked={draft.isReturn}
              onChange={(e) => update({ isReturn: e.target.checked })}
            />
            <span>序列的返回步骤（回到调用处）</span>
          </label>
          <label className="bp-toggle-inline">
            <input
              type="checkbox"
              checked={draft.toolOn}
              onChange={(e) => update({ toolOn: e.target.checked })}
            />
            <span>作业进行中（tool_on）</span>
          </label>
          <label className="bp-toggle-inline">
            <input
              type="checkbox"
              checked={draft.noGuard}
              onChange={(e) => update({ noGuard: e.target.checked })}
            />
            <span>不检查常驻监视（no_guard）</span>
          </label>
        </div>
      </fieldset>

      <Section title="周期检查" count={draft.when.length}>
        <p className="bp-muted">
          每个扫描周期都检查，先写的先判；满足就跳转、调用子流程或报警。
        </p>
        <HandlerList
          rows={draft.when}
          onChange={(when) => update({ when })}
          stepOptions={stepOptions}
          sequences={sequences}
          lists={lists}
          disabled={busy}
        />
      </Section>

      <Section title="进入动作 do" count={draft.do.length}>
        <p className="bp-muted">进入这一步时执行一次。</p>
        <StatementList
          rows={draft.do}
          onChange={(doRows) => update({ do: doRows })}
          depth={0}
          lists={lists}
          disabled={busy}
        />
      </Section>

      <Section title="离开动作 then" count={draft.then.length}>
        <p className="bp-muted">等待满足、离开这一步时执行一次。</p>
        <StatementList
          rows={draft.then}
          onChange={(thenRows) => update({ then: thenRows })}
          depth={0}
          lists={lists}
          disabled={busy}
        />
      </Section>

      {(issues.length > 0 || conversion.error) && (
        <ul className="bp-editor-issues" role="alert">
          {[...issues, ...(conversion.error ? [conversion.error] : [])].map((item, index) => (
            <li key={index}>{item}</li>
          ))}
        </ul>
      )}
      <div className="bp-editor-actions">
        <button
          type="button"
          className="bp-primary"
          disabled={!canSubmit}
          title={conversion.edit === null && !conversion.error && issues.length === 0 ? "还没有改动" : undefined}
          onClick={() => conversion.edit && onSubmit(conversion.edit.changes, conversion.edit.prompt)}
        >
          生成改动草案
        </button>
        <button type="button" disabled={busy} onClick={() => setDraft(stepToDraft(step))}>
          还原
        </button>
      </div>
      <p className="bp-muted bp-step-editor__note">
        改动先成为草案，在右侧审查抽屉里看过差异再应用。没改的字段在源码里原样保留。
      </p>

      <div className="bp-editor-flow">
        <h4>步序调整</h4>
        <div className="bp-card__actions">
          <button
            type="button"
            disabled={busy || "reason" in up}
            title={"reason" in up ? up.reason : `和步骤 ${up.swappedWith} 交换位置`}
            onClick={() => !("reason" in up) && onMove(up.edits, `把 ${station.station} ${label} 挪到步骤 ${up.swappedWith} 前面`)}
          >
            ↑ 上移
          </button>
          <button
            type="button"
            disabled={busy || "reason" in down}
            title={"reason" in down ? down.reason : `和步骤 ${down.swappedWith} 交换位置`}
            onClick={() => !("reason" in down) && onMove(down.edits, `把 ${station.station} ${label} 挪到步骤 ${down.swappedWith} 后面`)}
          >
            ↓ 下移
          </button>
          <button
            type="button"
            disabled={busy || insertNo === null}
            title={insertTitle}
            onClick={() => insertNo !== null && onInsertAfter(step.step, insertNo, `在 ${station.station} ${label} 后面插入步骤 ${insertNo}`)}
          >
            在后面插入一步
          </button>
          <button
            type="button"
            className="bp-danger-ghost"
            disabled={busy || !deletable}
            title={deletable ? "删除这一步，前后的顺序出口自动接上" : "入口步骤（初始 / 故障 / 子流程入口）不能删除"}
            onClick={() => onDelete(step.step, `删除 ${station.station} ${label}`)}
          >
            删除这一步
          </button>
        </div>
      </div>
    </aside>
  );
}
