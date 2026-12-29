"""Bounded, offline ST probes. Emit only compiler-owned identifiers and checked literals."""

from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .projection import Execution, ordered

TOOL_DIR = Path(__file__).resolve().parents[2] / ".devctl/ironplc-0.241.0/bin"
TOOLS = {
    "ironplcc.exe": "2dd5fde06e65e216fa5fb677c42b427ebc91a3cceb15b61c008b3e0ff35d599a",
    "ironplcvm.exe": "3ddc690dcf564614418e61521f1b3cc8a7dbed558553c681a394695cc2c790df",
}
VERSION = "0.241.0"


def iron_status() -> dict[str, Any]:
    """Report availability and SHA-256 verification status of pinned IronPLC binaries."""
    tools_info: dict[str, dict[str, Any]] = {}
    available = True
    for name, expected_hash in TOOLS.items():
        path = TOOL_DIR / name
        exists = path.is_file()
        actual_hash = hashlib.sha256(path.read_bytes()).hexdigest() if exists else ""
        verified = exists and actual_hash == expected_hash
        if not verified:
            available = False
        tools_info[name] = {
            "path": str(path),
            "exists": exists,
            "verified": verified,
        }
    return {
        "available": available,
        "version": VERSION,
        "tool_dir": str(TOOL_DIR),
        "tools": tools_info,
    }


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


def _flatten_and(node: tuple) -> list[tuple]:
    if node[:2] == ("bin", "AND"):
        return _flatten_and(node[2]) + _flatten_and(node[3])
    return [node]


def _extract_predicate_terms(data: dict[str, Any], step: dict[str, Any]) -> list[tuple[str, bool]]:
    """Extract >=2 digital_sensor or 2-sensor actuator_2pos terms from wait expression."""
    from plc_engine.af.station import expr

    wait_expr = str(step.get("wait") or "")
    tree = expr.parse(wait_expr)
    devices = data.get("devices") or {}
    branches = _flatten_and(tree)

    sensor_terms: list[tuple[str, bool]] = []
    seen_sensors: set[str] = set()
    actuator_terms: dict[tuple[str, str], dict[str, tuple[str, bool]]] = {}

    for branch in branches:
        negated = False
        ref_node = branch
        if branch[:2] == ("un", "NOT") and branch[2][0] == "ref":
            negated = True
            ref_node = branch[2]
        if ref_node[0] != "ref":
            continue
        dev_name, idx_node, member = ref_node[1], ref_node[2], ref_node[3]
        dev_spec = devices.get(dev_name)
        if not isinstance(dev_spec, dict) or not member:
            continue
        driver = dev_spec.get("driver")
        if driver == "digital_sensor" and member == "Active" and idx_node is None:
            if dev_name not in seen_sensors:
                seen_sensors.add(dev_name)
                sensor_terms.append((f"{dev_name}.Active", negated))
        elif driver == "actuator_2pos" and member in {"AtA", "AtB"}:
            if idx_node is not None and idx_node[0] != "lit":
                continue
            idx_key = str(idx_node[1]) if idx_node is not None else ""
            sig_name = f"{dev_name}[{idx_key}].{member}" if idx_key else f"{dev_name}.{member}"
            actuator_terms.setdefault((dev_name, idx_key), {})[member] = (sig_name, negated)

    if len(sensor_terms) >= 2:
        return sensor_terms
    for (_dev_name, _idx_key), members in actuator_terms.items():
        if {"AtA", "AtB"} <= members.keys():
            return [members["AtA"], members["AtB"]]
    raise ValueError(f"{data.get('station')} / {step.get('step')} 仅支持双数字量或双反馈合取条件")


def _select_two_terms(terms: list[tuple[str, bool]]) -> list[tuple[str, bool]]:
    if len(terms) <= 2:
        return terms
    pos = [t for t in terms if not t[1]]
    neg = [t for t in terms if t[1]]
    if pos and neg:
        return [pos[0], neg[0]]
    return terms[:2]


def predicate(model: Execution, sid: str, step_no: int, samples: list[dict]) -> dict:
    """Test only one selected post-driver Boolean predicate. Missing data is explicit."""
    unit = next((s for s in model.units if s.id == sid and not s.data().get("reserved")), None)
    if not unit:
        raise ValueError("工站不存在")
    data = unit.data()
    step = next((s for s in data["steps"] if s["step"] == step_no), None)
    if not step or step.get("stable") or not step.get("wait"):
        raise ValueError(f"{sid} / {step_no} 无法提取固定时长等待条件")
    all_terms = _extract_predicate_terms(data, step)
    stable = int(step.get("stable_ms", 0))
    if not 0 <= stable <= 86400000:
        raise ValueError("确认时间超出范围")

    use_multi = len(all_terms) > 2 and samples and all(
        (isinstance(s.get("values"), list) and len(s["values"]) == len(all_terms))
        or "c" in s
        for s in samples
    )
    active_terms = all_terms if use_multi else _select_two_terms(all_terms)
    var_names = (
        ["sensorX", "sensorY"]
        if len(active_terms) == 2
        else [f"sensor{i}" for i in range(len(active_terms))]
    )

    declarations = [
        *[f"{vname} : BOOL;" for vname in var_names],
        "knownZ : BOOL;",
        "readyZ : BOOL;",
        "dtZ : DINT;",
        "elapsedZ : DINT := 0;",
    ]
    expr_terms = [
        ("NOT " if neg else "") + vname
        for vname, (_sig, neg) in zip(var_names, active_terms, strict=True)
    ]
    body = ["CASE cycleZ OF"]
    expected = []
    elapsed = 0
    for n, vals in enumerate(samples, 1):
        dt = vals.get("dt_ms")
        if len(active_terms) == 2:
            raw_vals = [vals["a"], vals["b"]]
        elif isinstance(vals.get("values"), list):
            raw_vals = list(vals["values"])
        else:
            raw_vals = [vals.get(chr(97 + idx)) for idx in range(len(active_terms))]
        if (
            type(dt) is not int
            or not 1 <= dt <= 10000
            or len(raw_vals) != len(active_terms)
            or any(v is not None and type(v) is not bool for v in raw_vals)
        ):
            raise ValueError("探针只允许布尔或缺测输入和 1..10000 ms 的时长")
        known = None not in raw_vals
        value = known and all(x is (not neg) for x, (_sig, neg) in zip(raw_vals, active_terms, strict=True))
        elapsed = elapsed + dt if value else 0
        expected.append({"known": known, "met": value and elapsed >= stable, "elapsed_ms": elapsed})
        assigns = " ".join(
            f"{vname} := {str(bool(val)).upper()};"
            for vname, val in zip(var_names, raw_vals, strict=True)
        )
        body.append(f"{n}: {assigns} knownZ := {str(known).upper()}; dtZ := {dt};")
    body += [
        "END_CASE;",
        f"IF knownZ AND {' AND '.join(expr_terms)} THEN",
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
            **{sig: vname for (sig, _neg), vname in zip(active_terms, var_names, strict=True)},
        },
        station=sid,
        step=step_no,
        expression=step["wait"],
        signals=[sig for sig, _neg in active_terms],
    )
    return result


def _default_stub_value(ref_key: str) -> bool:
    low = ref_key.lower()
    if any(
        tok in low
        for tok in (
            "error",
            "fault",
            "mismatch",
            "alarm",
            "low",
            "timeout",
            "lost",
            "empty",
            "cancel",
        )
    ):
        return False
    return True


def _prepare_handshake(
    model: Execution,
    station_pair: tuple[str, str] | None = None,
) -> tuple[list[Any], list[tuple[str, str]], dict[str, str], dict[str, str], dict[str, dict[str, bool]]]:
    """Validate and prepare a 2-station handshake model for ST projection & replay."""
    units_by_id = {u.id: u for u in model.units}
    if station_pair is not None:
        if len(station_pair) != 2 or station_pair[0] == station_pair[1]:
            raise ValueError("station_pair 必须是两个不同的工站 ID")
        pair_set = set(station_pair)
        if not pair_set <= units_by_id.keys():
            raise ValueError("station_pair 包含不存在的工站")
        if any(units_by_id[s].data().get("reserved") for s in station_pair):
            raise ValueError("预留工站不能参与握手验证")
        selected_links = [
            (src, dst)
            for src, dst in model.links
            if src.split(".")[0] in pair_set and dst.split(".")[0] in pair_set
        ]
        selected_protocols = [
            p
            for p in model.protocols
            if p[1].split(".")[0] in pair_set and p[2].split(".")[0] in pair_set
        ]
        if not selected_protocols or len(selected_links) < 2:
            raise ValueError("指定的双站之间缺少请求与回执链路")
        selected_units = [u for u in ordered(model) if u.id in pair_set]
    else:
        if len(model.protocols) != 1 or len(model.units) != 2 or len(model.links) < 2:
            raise ValueError("仅支持一对请求与回执的双站流程")
        if any(u.data().get("reserved") for u in model.units):
            raise ValueError("预留工站不能参与握手验证")
        selected_links = list(model.links)
        selected_units = ordered(model)

    outputs = {src: f"portZ{i}" for i, (src, _) in enumerate(selected_links)}
    inputs = {dest: outputs[src] for src, dest in selected_links}
    stub_status: dict[str, dict[str, bool]] = {u.id: {} for u in selected_units}
    return selected_units, selected_links, outputs, inputs, stub_status


def _build_handshake_st(
    model: Execution,
    starts: list[bool],
    selected_units: list[Any],
    outputs: dict[str, str],
    inputs: dict[str, str],
    stub_status: dict[str, dict[str, bool]],
) -> tuple[str, list[tuple[str, str]], list[str]]:
    from plc_engine.af.station import expr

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
    ext_vars: dict[tuple[str, str], str] = {}
    ext_counter = 0

    for index, unit in enumerate(selected_units):
        sid = unit.id
        data = unit.data()
        if data.get("initial_step", 0) != 0 or data.get("stop_step") is not None or data.get("reserved"):
            raise ValueError(f"{sid} 不支持非 0 初始步、停止步或预留工站")
        local_vars = data.get("vars") or {}
        if any(t not in {"Bool", "Int", "DInt"} for t in local_vars.values()):
            raise ValueError(f"{sid} 包含未支持的变量类型")
        var_map: dict[str, str] = {}
        for vname, vtype in sorted(local_vars.items()):
            st_var = f"varZ{index}_{vname}"
            st_type = {"Bool": "BOOL", "Int": "INT", "DInt": "DINT"}[vtype]
            init_lit = "FALSE" if vtype == "Bool" else "0"
            decl.append(f"{st_var} : {st_type} := {init_lit};")
            var_map[vname] = st_var

        fault_step = int(data.get("fault_step", 999))
        active_steps = [
            s
            for s in data["steps"]
            if not (int(s["step"]) == fault_step and (s.get("no_guard") or any("Reset" in str(h.get("if", "")) for h in (s.get("when") or []))))
        ]
        if len(active_steps) > 32:
            raise ValueError(f"{sid} 只支持最多 32 步的流程")
        steps = {s["step"] for s in active_steps}
        if 0 not in steps or any(type(x) is not int or not 0 <= x <= 32767 for x in steps):
            raise ValueError(f"{sid} 步号超出支持范围")

        pos, prev = f"posZ{index}", f"prevZ{index}"
        decl.extend([f"{pos} : INT := 0;", f"{prev} : INT := -1;"])
        watch.append((pos, "INT"))
        keys.append(sid + ".step")
        body.extend([f"enterZ := {pos} <> {prev};", f"{prev} := {pos};", f"CASE {pos} OF"])

        def _compile_node(node: tuple, sid: str = sid, var_map: dict[str, str] = var_map) -> str:
            nonlocal ext_counter
            kind = node[0]
            if kind == "lit":
                lit = node[1]
                if lit in {"TRUE", "FALSE"}:
                    return lit
                if lit.upper().startswith("T#"):
                    raise ValueError(f"{sid} 不支持时间字面量 {lit}")
                return lit
            if kind == "un":
                op, inner = node[1], node[2]
                sub = _compile_node(inner)
                return f"(NOT {sub})" if op == "NOT" else f"(-{sub})"
            if kind == "bin":
                _, op, left, right = node
                return f"({_compile_node(left)} {op} {_compile_node(right)})"
            if kind == "ref":
                name, idx_node, member = node[1], node[2], node[3]
                if name == "Host":
                    if member == "Start":
                        return "edgeZ"
                    if member in {"Cancel", "Reset"}:
                        return "FALSE"
                    raise ValueError(f"{sid} 不支持条件 Host.{member}")
                if name == "Port":
                    ep = f"{sid}.{member}"
                    if ep in inputs:
                        return inputs[ep]
                    if ep in outputs:
                        return outputs[ep]
                    raise ValueError(f"{sid} 不支持未连接端口 Port.{member}")
                if name in var_map and idx_node is None and member is None:
                    return var_map[name]
                if name == "IO" and member:
                    ref_key = f"IO.{member}"
                elif name in (data.get("devices") or {}) and member:
                    if idx_node is not None and idx_node[0] != "lit":
                        raise ValueError(f"{sid} 不支持动态下标设备 {name}")
                    idx_sfx = f"[{idx_node[1]}]" if idx_node is not None else ""
                    ref_key = f"{name}{idx_sfx}.{member}"
                else:
                    raise ValueError(f"{sid} 不支持引用 {name}")
                ekey = (sid, ref_key)
                if ekey not in ext_vars:
                    val = _default_stub_value(ref_key)
                    stub_status[sid][ref_key] = val
                    st_ext = f"extZ{ext_counter}"
                    ext_counter += 1
                    decl.append(f"{st_ext} : BOOL := {str(val).upper()};")
                    ext_vars[ekey] = st_ext
                return ext_vars[ekey]
            raise ValueError(f"{sid} 不支持表达式节点 {kind}")

        def cond(expr_text: str) -> str:
            return _compile_node(expr.parse(expr_text))

        def _compile_stmt(act: dict[str, Any], why: str) -> str | None:
            if act.get("call"):
                # Field device calls actuate physical devices; field feedbacks are stubbed as scan inputs
                return None
            if act.get("set") is not None and "value" in act and act.get("if") is None and not act.get("do"):
                target_name = str(act["set"])
                if target_name.startswith("Port."):
                    dst = sid + "." + target_name.removeprefix("Port.")
                    if dst not in outputs:
                        raise ValueError(why)
                    rhs = _compile_node(expr.parse(str(act["value"]).upper() if isinstance(act["value"], bool) else str(act["value"])))
                    return f"{outputs[dst]} := {rhs};"
                if target_name in var_map:
                    rhs = _compile_node(expr.parse(str(act["value"]).upper() if isinstance(act["value"], bool) else str(act["value"])))
                    return f"{var_map[target_name]} := {rhs};"
            raise ValueError(why)

        supported_step_keys = {
            "step", "name", "requirement", "do", "then", "wait", "when", "next",
            "no_guard", "timeout_ms", "on_timeout", "stable_ms", "placeholder",
        }
        for step in active_steps:
            no = step["step"]
            why = f"{sid} / {no} 包含未支持的动作、分支或计时"
            bad_step_keys = {
                k for k in set(step) - supported_step_keys
                if step[k] not in (None, False, [], (), {})
            }
            if bad_step_keys:
                raise ValueError(why)
            body.append(f"{no}:")
            for act in step.get("do") or ():
                stmt_line = _compile_stmt(act, why)
                if stmt_line:
                    body.append(f"  IF enterZ THEN {stmt_line} END_IF;")

            when_branches = [
                h
                for h in (step.get("when") or [])
                if h.get("goto") is None or int(h["goto"]) in steps
            ]
            then_lines = [line for act in (step.get("then") or ()) if (line := _compile_stmt(act, why))]

            if when_branches:
                branch_conds: list[str] = []
                for idx_h, branch in enumerate(when_branches):
                    bad_branch_keys = {
                        k for k in set(branch) - {"if", "goto", "do", "alarm"}
                        if branch[k] not in (None, False, [], (), {})
                    }
                    if bad_branch_keys:
                        raise ValueError(why)
                    if branch.get("goto") is None and not branch.get("do"):
                        raise ValueError(why)
                    if branch.get("alarm") is not None and branch.get("goto") is None:
                        # Fault-raising alarm branch without explicit goto is ignored when no fault is injected
                        continue
                    c_expr = cond(branch["if"])
                    branch_conds.append(c_expr)
                    kw = "IF" if not (idx_h > 0 and branch_conds[:-1]) else "ELSIF"
                    if len(branch_conds) == 1:
                        kw = "IF"
                    else:
                        kw = "ELSIF"
                    body.append(f"  {kw} {c_expr} THEN")
                    for h_act in branch.get("do") or []:
                        h_line = _compile_stmt(h_act, why)
                        if h_line:
                            body.append(f"    {h_line}")
                    if branch.get("goto") is not None:
                        target_g = int(branch["goto"])
                        if target_g not in steps:
                            raise ValueError(why)
                        body.append(f"    {pos} := {target_g};")
                if branch_conds:
                    body.append("  END_IF;")
                if step.get("next") is not None:
                    target = int(step["next"])
                    if target not in steps:
                        raise ValueError(why)
                    wait_expr = "NOT enterZ" + (" AND " + cond(step["wait"]) if step.get("wait") else "")
                    if branch_conds:
                        guard_neg = " AND ".join(f"NOT ({c})" for c in branch_conds)
                        wait_expr = f"({guard_neg}) AND {wait_expr}"
                    if then_lines:
                        body.append(f"  IF {wait_expr} THEN {' '.join(then_lines)} {pos} := {target}; END_IF;")
                    else:
                        body.append(f"  IF {wait_expr} THEN {pos} := {target}; END_IF;")
            else:
                target = step.get("next")
                if type(target) is not int or target not in steps:
                    raise ValueError(why)
                check = "NOT enterZ" + (" AND " + cond(step["wait"]) if step.get("wait") else "")
                if then_lines:
                    body.append(f"  IF {check} THEN {' '.join(then_lines)} {pos} := {target}; END_IF;")
                else:
                    body.append(f"  IF {check} THEN {pos} := {target}; END_IF;")
        body.append("END_CASE;")
    return _st(decl, body, watch, len(starts)), watch, keys


def _sub_workspace_files(model: Execution, selected_units: list[Any]) -> dict[str, str]:
    import yaml

    raw_files = dict(model.files)
    pair_ids = {u.id for u in selected_units}
    if set(u.id for u in model.units) == pair_ids and len(model.units) == 2:
        return raw_files

    cell = yaml.safe_load(raw_files["cell.yaml"])
    pair_nums = {int(u.data()["number"]): u.id for u in selected_units}
    kept_links = {
        lid: lspec
        for lid, lspec in (cell.get("links") or {}).items()
        if isinstance(lspec, dict)
        and str(lspec.get("source", "")).split(".")[0] in pair_ids
        and str(lspec.get("target", "")).split(".")[0] in pair_ids
    }
    kept_hs = {
        hid: hspec
        for hid, hspec in (cell.get("handshakes") or {}).items()
        if isinstance(hspec, dict)
        and hspec.get("request") in kept_links
        and hspec.get("ack") in kept_links
    }
    kept_signals = {
        sname: sspec
        for sname, sspec in (cell.get("signals") or {}).items()
        if isinstance(sspec, dict)
        and (sspec.get("station") in pair_nums or sspec.get("owner_station") in pair_ids)
    }
    for sspec in kept_signals.values():
        if sspec.get("dir") == "Q" and not sspec.get("owner_station"):
            st_no = sspec.get("station")
            if st_no in pair_nums:
                sspec["owner_station"] = pair_nums[st_no]
    kept_comps = {
        cname: cspec
        for cname, cspec in (cell.get("components") or {}).items()
        if isinstance(cspec, dict) and (cspec.get("station") in pair_nums or cspec.get("station") == "self")
    }
    sub_cell = {
        **cell,
        "stations": {num: (cell.get("stations") or {}).get(num, sid) for num, sid in pair_nums.items()},
        "components": kept_comps,
        "signals": kept_signals,
        "host": {"status": {}},
        "links": kept_links,
        "handshakes": kept_hs,
        "allocations": {},
        "coordination": None,
        "pid_loops": {},
        "motion_axes": {},
        "motion_groups": {},
    }
    out = {
        "af-driver-registry.yaml": raw_files["af-driver-registry.yaml"],
        "cell.yaml": yaml.safe_dump(sub_cell, allow_unicode=True, sort_keys=False),
    }
    for u in selected_units:
        udata = u.data()
        for pname, pspec in (udata.get("ports") or {}).items():
            if isinstance(pspec, dict) and pspec.get("direction") == "in":
                pspec["optional"] = True
        out[f"stations/{u.id}.yaml"] = yaml.safe_dump(udata, allow_unicode=True, sort_keys=False)
    return out


def handshake(
    model: Execution,
    starts: list[bool],
    station_pair: tuple[str, str] | None = None,
) -> dict:
    """Compile the supported Boolean transfer subset, including entry actions and edge sampling."""
    from plc_engine.af.station.replay import replay_cell
    from plc_engine.af.station.spec import Workspace

    if not 1 <= len(starts) <= 64 or any(type(x) is not bool for x in starts):
        raise ValueError("请输入 1 至 64 个布尔启动信号")

    selected_units, _selected_links, outputs, inputs, stub_status = _prepare_handshake(
        model, station_pair=station_pair
    )
    source, watch, keys = _build_handshake_st(
        model, starts, selected_units, outputs, inputs, stub_status
    )
    sub_files = _sub_workspace_files(model, selected_units)
    scans = [{"host": {"Start": v}, "status": stub_status} for v in starts]
    ref = replay_cell(Workspace.from_files(sub_files), scans)
    expected = []
    for row in ref["trace"]:
        observed = {}
        for src in outputs:
            station, port = src.split(".")
            observed[src] = row["stations"][station]["ports"][port]
        observed.update({u.id + ".step": row["stations"][u.id]["step"] for u in selected_units})
        expected.append(observed)
    result = _result(source, run_st(source, len(starts), keys), expected, keys, scans)
    result["symbols"] = dict(zip(keys, [name for name, _ in watch], strict=True))
    result.update(
        scope="handshake",
        order=[u.id for u in selected_units],
        violations=ref["handshake_violations"],
    )
    return result


def list_probe_targets(model: Execution) -> list[dict[str, Any]]:
    """List only runnable offline IronPLC predicate and handshake probe targets for a workspace model."""
    targets: list[dict[str, Any]] = []
    for unit in model.units:
        data = unit.data()
        if data.get("reserved"):
            continue
        for step in data.get("steps") or []:
            if not step.get("wait") or step.get("stable"):
                continue
            stable = int(step.get("stable_ms") or 0)
            if not 0 <= stable <= 86400000:
                continue
            try:
                terms = _extract_predicate_terms(data, step)
            except ValueError:
                continue
            targets.append(
                {
                    "kind": "predicate",
                    "station": unit.id,
                    "station_name": unit.name,
                    "step": int(step["step"]),
                    "step_name": str(step.get("name") or ""),
                    "expression": str(step["wait"]),
                    "signals": [sig for sig, _neg in terms],
                    "stable_ms": stable,
                    "runnable": True,
                }
            )

    seen_pairs: set[tuple[str, str]] = set()
    for hs_id, req_src, ack_src in model.protocols:
        s1 = req_src.split(".")[0]
        s2 = ack_src.split(".")[0]
        pair = (min(s1, s2), max(s1, s2))
        if s1 == s2 or pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        try:
            selected_units, _links, outputs, inputs, stub_status = _prepare_handshake(
                model, station_pair=(s1, s2)
            )
            _build_handshake_st(
                model, [True, False], selected_units, outputs, inputs, stub_status
            )
        except ValueError:
            continue
        targets.append(
            {
                "kind": "handshake",
                "handshake": hs_id,
                "station_pair": [u.id for u in selected_units],
                "request": req_src,
                "ack": ack_src,
                "runnable": True,
            }
        )
    return targets
