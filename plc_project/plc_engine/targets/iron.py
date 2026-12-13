"""Bounded, offline ST probes. Emit only compiler-owned identifiers and checked literals."""

from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .projection import Execution, ordered

TOOL_DIR = Path(__file__).resolve().parents[2] / ".devctl/ironplc-0.241.0/bin"
TOOLS = {
    "ironplcc.exe": "2dd5fde06e65e216fa5fb677c42b427ebc91a3cceb15b61c008b3e0ff35d599a",
    "ironplcvm.exe": "3ddc690dcf564614418e61521f1b3cc8a7dbed558553c681a394695cc2c790df",
}
VERSION = "0.241.0"


def _command(name, args, root):
    path = TOOL_DIR / name
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != TOOLS[name]:
        raise ValueError(f"{name} 缺失或不是已校验的 {VERSION} 版")
    try:
        run = subprocess.run(
            [str(path), *args],
            cwd=root,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=12,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"{name} 无法执行或超时") from exc
    if run.returncode:
        raise ValueError((run.stderr or run.stdout or "运行失败")[:700])
    return run.stdout


def _st(declarations, body, outputs, count):
    if not 1 <= count <= 64:
        raise ValueError("仅支持 1 至 64 次测试扫描")
    local = ["cycleZ : INT := 0;", *declarations]
    capture = []
    for i in range(1, count + 1):
        capture.append(f"{i}:")
        for j, (name, kind) in enumerate(outputs):
            var = f"Trace{i}v{j}"
            local.append(f"{var} : {kind};")
            capture.append(f"    {var} := {name};")
    return "\n".join(
        [
            "PROGRAM FlowTest",
            "VAR",
            *["  " + x for x in local],
            "END_VAR",
            "cycleZ := cycleZ + 1;",
            *body,
            "CASE cycleZ OF",
            *capture,
            "END_CASE;",
            "END_PROGRAM",
            "CONFIGURATION FlowConfig",
            "RESOURCE FlowResource ON PLC",
            "TASK Tick(INTERVAL := T#1ms, PRIORITY := 1);",
            "PROGRAM RunFlow WITH Tick : FlowTest;",
            "END_RESOURCE",
            "END_CONFIGURATION",
            "",
        ]
    )


def run_st(source: str, count: int, keys: list[str]) -> list[dict]:
    with TemporaryDirectory(prefix="plc-offline-") as work:
        root = Path(work)
        (root / "input.st").write_text(source, encoding="ascii")
        _command("ironplcc.exe", ["compile", "-o", "test.iplc", "input.st"], root)
        dump = _command(
            "ironplcvm.exe", ["run", "test.iplc", "--scans", str(count), "--dump-vars"], root
        )
    values = {}
    for line in dump.splitlines():
        name, _, v = line.partition(": ")
        if re.fullmatch(r"Trace\d+v\d+", name):
            values[name] = v == "TRUE" if v in ("TRUE", "FALSE") else int(v)
    if len(values) != count * len(keys):
        raise ValueError("虚拟机未返回完整观测量")
    return [
        {key: values[f"Trace{i}v{j}"] for j, key in enumerate(keys)} for i in range(1, count + 1)
    ]


def _result(source, rows, expected, names, inputs):
    if not (len(expected) == len(rows) == len(inputs)):
        raise ValueError("输入与预期扫描数不一致")
    records = []
    first = None
    for i, (sample, actual, want) in enumerate(zip(inputs, rows, expected, strict=True), 1):
        delta = [key for key in names if actual.get(key) != want.get(key)]
        if delta and first is None:
            first = i
        records.append(
            {
                "scan": i,
                "inputs": sample,
                "expected": want,
                "observed": actual,
                "differences": delta,
            }
        )
    return {
        "st": source,
        "trace": records,
        "first_difference": first,
        "version": VERSION,
        "variables": names,
        "source_hash": hashlib.sha256(source.encode()).hexdigest(),
    }


def predicate(model: Execution, sid: str, step_no: int, samples: list[dict]) -> dict:
    """Test only one selected post-driver Boolean predicate. Missing data is explicit."""
    unit = next((s for s in model.units if s.id == sid and not s.data().get("reserved")), None)
    if not unit:
        raise ValueError("工站不存在")
    data = unit.data()
    step = next((s for s in data["steps"] if s["step"] == step_no), None)
    if not step or step.get("stable") or not step.get("wait"):
        raise ValueError(f"{sid} / {step_no} 无法提取固定时长等待条件")
    parts = re.split(r"\s+AND\s+", step["wait"], flags=re.IGNORECASE)
    matched = [re.fullmatch(r"(NOT\s+)?(\w+)\.Active", part, flags=re.IGNORECASE) for part in parts]
    if (
        len(parts) != 2
        or not all(matched)
        or len({m[2] for m in matched}) != 2
        or any(data["devices"].get(m[2], {}).get("driver") != "digital_sensor" for m in matched)
    ):
        raise ValueError(f"{sid} / {step_no} 仅支持双数字量合取条件")
    stable = int(step.get("stable_ms", 0))
    if not 0 <= stable <= 86400000:
        raise ValueError("确认时间超出范围")
    declarations = [
        "sensorX : BOOL;",
        "sensorY : BOOL;",
        "knownZ : BOOL;",
        "readyZ : BOOL;",
        "dtZ : DINT;",
        "elapsedZ : DINT := 0;",
    ]
    terms = [
        ("NOT " if m[1] else "") + name
        for name, m in zip(["sensorX", "sensorY"], matched, strict=True)
    ]
    body = ["CASE cycleZ OF"]
    expected = []
    elapsed = 0
    for n, vals in enumerate(samples, 1):
        a, b, dt = vals["a"], vals["b"], vals["dt_ms"]
        if (
            type(dt) is not int
            or not 1 <= dt <= 10000
            or any(v is not None and type(v) is not bool for v in (a, b))
        ):
            raise ValueError("探针只允许布尔或缺测输入和 1..10000 ms 的时长")
        known = None not in (a, b)
        value = known and all(x is (not bool(m[1])) for x, m in zip([a, b], matched, strict=True))
        elapsed = elapsed + dt if value else 0
        expected.append({"known": known, "met": value and elapsed >= stable, "elapsed_ms": elapsed})
        body.append(
            f"{n}: sensorX := {str(bool(a)).upper()}; sensorY := {str(bool(b)).upper()}; knownZ := {str(known).upper()}; dtZ := {dt};"
        )
    body += [
        "END_CASE;",
        f"IF knownZ AND {terms[0]} AND {terms[1]} THEN",
        "  elapsedZ := elapsedZ + dtZ;",
        "ELSE",
        "  elapsedZ := 0;",
        "END_IF;",
        f"readyZ := (elapsedZ > 0) AND (elapsedZ >= {stable});",
    ]
    keys = ["known", "met", "elapsed_ms"]
    source = _st(
        declarations,
        body,
        [("knownZ", "BOOL"), ("readyZ", "BOOL"), ("elapsedZ", "DINT")],
        len(samples),
    )
    result = _result(source, run_st(source, len(samples), keys), expected, keys, samples)
    result.update(
        scope="predicate",
        symbols={
            "known": "knownZ",
            "met": "readyZ",
            "elapsed_ms": "elapsedZ",
            matched[0][2] + ".Active": "sensorX",
            matched[1][2] + ".Active": "sensorY",
        },
        station=sid,
        step=step_no,
        expression=step["wait"],
        signals=[m[2] + ".Active" for m in matched],
    )
    return result


def handshake(model: Execution, starts: list[bool]) -> dict:
    """Compile the supported Boolean transfer subset, including entry actions and edge sampling."""
    from plc_engine.af.station.replay import replay_cell
    from plc_engine.af.station.spec import Workspace

    if len(model.protocols) != 1 or len(model.units) != 2 or len(model.links) != 2 or model.signals:
        raise ValueError("仅支持一对请求与回执、无现场 IO 的双站流程")
    if not 1 <= len(starts) <= 64 or any(type(x) is not bool for x in starts):
        raise ValueError("请输入 1 至 64 个布尔启动信号")
    outputs = {src: f"portZ{i}" for i, (src, _) in enumerate(model.links)}
    inputs = {dest: outputs[src] for src, dest in model.links}
    decl = ["startZ : BOOL;", "edgeZ : BOOL;", "lastZ : BOOL := FALSE;", "enterZ : BOOL;"]
    decl.extend(f"{name} : BOOL := FALSE;" for name in outputs.values())
    body = [
        "CASE cycleZ OF",
        *[f"{i}: startZ := {str(v).upper()};" for i, v in enumerate(starts, 1)],
        "END_CASE;",
        "edgeZ := startZ AND NOT lastZ;",
        "lastZ := startZ;",
    ]
    watch = [(v, "BOOL") for v in outputs.values()]
    keys = list(outputs)
    units = ordered(model)
    for index, unit in enumerate(units):
        sid = unit.id
        data = unit.data()
        if (
            any(
                data.get(k)
                for k in ("devices", "guards", "vars", "initial_step", "stop_step", "reserved")
            )
            or any(p.get("type") != "Bool" for p in data["ports"].values())
            or len(data["steps"]) > 32
        ):
            raise ValueError(f"{sid} 只支持最多 32 步的纯布尔端口流程")
        steps = {s["step"] for s in data["steps"]}
        if 0 not in steps or any(type(x) is not int or not 0 <= x <= 32767 for x in steps):
            raise ValueError(f"{sid} 步号超出支持范围")
        pos, prev = f"posZ{index}", f"prevZ{index}"
        decl.extend([f"{pos} : INT := 0;", f"{prev} : INT := -1;"])
        watch.append((pos, "INT"))
        keys.append(sid + ".step")
        body.extend([f"enterZ := {pos} <> {prev};", f"{prev} := {pos};", f"CASE {pos} OF"])

        def cond(expr, sid=sid):
            if expr == "Host.Start":
                return "edgeZ"
            m = re.fullmatch(r"(NOT )?Port\.(\w+)", expr)
            if not m or f"{sid}.{m[2]}" not in inputs:
                raise ValueError(f"{sid} 不支持条件 {expr}")
            return (m[1] or "") + inputs[f"{sid}.{m[2]}"]

        for step in data["steps"]:
            no = step["step"]
            why = f"{sid} / {no} 包含未支持的动作、分支或计时"
            if set(step) - {"step", "name", "do", "wait", "when", "next", "requirement"}:
                raise ValueError(why)
            body.append(f"{no}:")
            for act in step.get("do", []):
                dst = sid + "." + act.get("set", "").removeprefix("Port.")
                if (
                    set(act) != {"set", "value"}
                    or not act["set"].startswith("Port.")
                    or dst not in outputs
                    or type(act["value"]) is not bool
                ):
                    raise ValueError(why)
                body.append(
                    f"  IF enterZ THEN {outputs[dst]} := {str(act['value']).upper()}; END_IF;"
                )
            if step.get("when"):
                if len(step["when"]) != 1 or "next" in step or "wait" in step:
                    raise ValueError(why)
                branch = step["when"][0]
                if set(branch) != {"if", "goto"}:
                    raise ValueError(why)
                target = branch["goto"]
                check = cond(branch["if"])
            else:
                target = step.get("next")
                check = "NOT enterZ" + (" AND " + cond(step["wait"]) if "wait" in step else "")
            if type(target) is not int or target not in steps:
                raise ValueError(why)
            body.append(f"  IF {check} THEN {pos} := {target}; END_IF;")
        body.append("END_CASE;")
    source = _st(decl, body, watch, len(starts))
    scans = [{"host": {"Start": v}} for v in starts]
    ref = replay_cell(Workspace.from_files(dict(model.files)), scans)
    expected = []
    for row in ref["trace"]:
        observed = {}
        for src in outputs:
            station, port = src.split(".")
            observed[src] = row["stations"][station]["ports"][port]
        observed.update({u.id + ".step": row["stations"][u.id]["step"] for u in units})
        expected.append(observed)
    result = _result(source, run_st(source, len(starts), keys), expected, keys, scans)
    result["symbols"] = dict(zip(keys, [name for name, _ in watch], strict=True))
    result.update(
        scope="handshake", order=[u.id for u in units], violations=ref["handshake_violations"]
    )
    return result
