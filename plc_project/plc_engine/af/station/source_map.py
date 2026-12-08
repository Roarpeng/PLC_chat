"""Map deterministic SCL lines back to the authored station and cell YAML."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml
from yaml.nodes import MappingNode, ScalarNode, SequenceNode

from .scope import DIAG_DB, HOST_DB, IO_DB, RELATIONS_DB, SIGNAL_PREFIX
from .spec import Workspace

_STEP_LABEL = re.compile(r"^(\d+):$")
_SECTION_RE = re.compile(r"^// ===== (\d+)\. ")
_LINKS_REF_RE = re.compile(rf'"{RELATIONS_DB}"\.([A-Za-z_]\w*)')
_HOST_STS_RE = re.compile(rf'"{HOST_DB}"\.Sts\.([A-Za-z_]\w*)')
_HOST_PAR_RE = re.compile(rf'"{HOST_DB}"\.Par\.([A-Za-z_]\w*)')
_STATION_DIAG_RE = re.compile(rf'"{DIAG_DB}"\.([A-Za-z_]\w*)')
_IO_RE = re.compile(rf'"{IO_DB}"\.(?:In|Out)\.([A-Za-z_]\w*)')
_DEV_CALL_RE = re.compile(r"#inst([A-Za-z_]\w*)(?:\[[^\]]+\])?\(")
_NODE_RE = re.compile(r'"[A-Za-z_]\w*_(?:ControlNodes|Config|HmiInterface)"\.([A-Za-z_]\w*)')
_DECL_RE = re.compile(r"^([A-Za-z_]\w*) : ")
# 步序块里的分节：3 是步序引擎，4 是报警请求，5 是输出，其余是和 Unit 的接线
_SEQUENCE_SECTIONS = {3: "engine", 4: "alarm", 5: "output"}


def _mapping_children(node: MappingNode) -> dict[str, tuple[int, Any]]:
    out: dict[str, tuple[int, Any]] = {}
    for key, value in node.value:
        if isinstance(key, ScalarNode):
            out[str(key.value)] = (key.start_mark.line + 1, value)
    return out


def _station_meta(text: str) -> dict[str, Any]:
    root = yaml.compose(text)
    meta: dict[str, Any] = {
        "steps": {},
        "guards_line": 1,
        "guard_items": [],
        "devices_line": 1,
        "devices": {},
        "ports": {},
        "vars": {},
        "tool_line": 1,
    }
    if not isinstance(root, MappingNode):
        return meta
    top = _mapping_children(root)
    if "tool" in top:
        meta["tool_line"] = top["tool"][0]
    for section in ("devices", "ports", "vars"):
        if section in top:
            sec_line, sec_node = top[section]
            if section == "devices":
                meta["devices_line"] = sec_line
            if isinstance(sec_node, MappingNode):
                meta[section] = {k: v_line for k, (v_line, _) in _mapping_children(sec_node).items()}
    if "guards" in top:
        g_line, g_node = top["guards"]
        meta["guards_line"] = g_line
        if isinstance(g_node, SequenceNode):
            meta["guard_items"] = [item.start_mark.line + 1 for item in g_node.value]
    if "steps" in top:
        _, steps_node = top["steps"]
        if isinstance(steps_node, SequenceNode):
            steps_map: dict[int, dict[str, int]] = {}
            for item in steps_node.value:
                if not isinstance(item, MappingNode):
                    continue
                fields = {
                    key.value: value.start_mark.line + 1
                    for key, value in item.value
                    if isinstance(key, ScalarNode)
                }
                number = next(
                    (
                        value.value
                        for key, value in item.value
                        if isinstance(key, ScalarNode) and key.value == "step" and isinstance(value, ScalarNode)
                    ),
                    None,
                )
                if number is not None:
                    steps_map[int(number)] = {"step": item.start_mark.line + 1, **fields}
            meta["steps"] = steps_map
    return meta


def _cell_meta(text: str) -> dict[str, Any]:
    root = yaml.compose(text)
    meta: dict[str, Any] = {
        "links_line": 1,
        "links": {},
        "host_line": 1,
        "host_status": {},
        "params": {},
        "signals": {},
    }
    if not isinstance(root, MappingNode):
        return meta
    top = _mapping_children(root)
    if "links" in top:
        l_line, l_node = top["links"]
        meta["links_line"] = l_line
        if isinstance(l_node, MappingNode):
            meta["links"] = {k: v_line for k, (v_line, _) in _mapping_children(l_node).items()}
    if "host" in top:
        h_line, h_node = top["host"]
        meta["host_line"] = h_line
        if isinstance(h_node, MappingNode):
            h_children = _mapping_children(h_node)
            if "status" in h_children and isinstance(h_children["status"][1], MappingNode):
                meta["host_status"] = {k: v_line for k, (v_line, _) in _mapping_children(h_children["status"][1]).items()}
    for section in ("params", "signals"):
        if section in top and isinstance(top[section][1], MappingNode):
            meta[section] = {k: v_line for k, (v_line, _) in _mapping_children(top[section][1]).items()}
    return meta


def build_source_map(ws: Workspace, files: dict[str, str]) -> dict[str, Any]:
    """Return one location for each SCL line, including its combined native line."""
    station_files: dict[str, str] = {}
    station_meta: dict[str, dict[str, Any]] = {}
    for rel in ws.station_rel_paths():
        text = ws.read_text(rel)
        document = yaml.compose(text)
        if not isinstance(document, MappingNode):
            continue
        meta: dict[str, Any] | None = None
        # 工位类型的多个实例共用一份文件：每个实例都指到它
        for sid, station_rel in ws.station_files.items():
            if station_rel != rel or sid not in ws.stations:
                continue
            if meta is None:
                meta = _station_meta(text)
            station_files[sid] = rel
            station_meta[sid] = meta
    cell_meta = _cell_meta(ws.read_text("cell.yaml"))
    link_by_port_token = {
        link.source.replace(".", "_"): (link.id or lid)
        for lid, link in ws.cell.links.items()
    }

    entries: list[dict[str, Any]] = []
    native_line = 1
    for name, source in sorted(files.items()):
        if not name.endswith(".scl") or "/scl/" not in name:
            continue
        stem = Path(name).stem
        sid = next(
            (candidate for candidate in sorted(ws.stations, key=len, reverse=True) if f"_{candidate}_" in stem),
            None,
        )
        # 00 是驱动库的数据类型，01 是按驱动生成的 CM 类型，02 是驱动库的块，来源都是注册表
        yaml_file = (
            station_files[sid]
            if sid
            else ("af-driver-registry.yaml" if stem.startswith(("00_", "01_", "02_")) else "cell.yaml")
        )
        is_sequence = bool(sid) and stem.endswith("_Sequence")
        smeta = station_meta.get(sid or "", {})
        steps_loc: dict[int, dict[str, int]] = smeta.get("steps", {})
        devices_loc: dict[str, int] = smeta.get("devices", {})
        ports_loc: dict[str, int] = smeta.get("ports", {})
        guard_items: list[int] = smeta.get("guard_items", [])

        section = ""
        in_step_case = False
        case_kind = "step"
        current_step: int | None = None
        current_field: str | None = None
        current_device: str | None = None
        structs: list[str] = []
        in_guards = False
        guard_index = -1
        in_timeout_branch = False
        lines = source.splitlines()

        for line_no, line in enumerate(lines, 1):
            stripped = line.strip()
            line_yaml_file = yaml_file
            line_yaml_line: int | None = None
            line_field: str | None = None
            line_device: str | None = None
            line_link_id: str | None = None
            line_station: str | None = sid

            if is_sequence:
                m_section = _SECTION_RE.match(stripped)
                if m_section:
                    section = _SEQUENCE_SECTIONS.get(int(m_section.group(1)), "frame")
                    in_guards = False

                if section == "engine":
                    if not in_step_case and stripped.startswith("IF ") and "#stat_iStep <>" in stripped:
                        in_guards = True
                        guard_index = -1
                    elif in_guards and stripped == "IF NOT #tmp_bJump THEN":
                        in_guards = False
                    elif in_guards:
                        if stripped.startswith(("IF ", "ELSIF ")):
                            guard_index += 1
                        line_field = "guards"
                        if 0 <= guard_index < len(guard_items):
                            line_yaml_line = guard_items[guard_index]
                        else:
                            line_yaml_line = smeta.get("guards_line", 1)

                    if stripped == "IF #tmp_bWaitCond AND #stat_tonWait.Q THEN":
                        in_timeout_branch = False
                    elif stripped.startswith("ELSIF #tmp_bHasTimeout"):
                        in_timeout_branch = True

                    if stripped == "CASE #stat_iStep OF":
                        in_step_case = True
                        current_step = None
                        if in_timeout_branch:
                            case_kind = "on_timeout"
                        elif line_no > 1 and any(
                            prev.strip() == "IF #tmp_bWaitCond AND #stat_tonWait.Q THEN"
                            for prev in lines[max(0, line_no - 4):line_no - 1]
                        ):
                            case_kind = "then"
                        else:
                            case_kind = "step"
                        current_field = case_kind
                    elif in_step_case and stripped == "END_CASE;":
                        in_step_case = False
                        current_step = None
                        current_field = None
                    elif in_step_case:
                        label = _STEP_LABEL.fullmatch(stripped)
                        if label:
                            current_step = int(label.group(1))
                            current_field = case_kind
                        elif case_kind == "step" and current_step is not None:
                            loc = steps_loc.get(current_step, {})
                            if stripped == "IF #tmp_bEnter THEN":
                                current_field = "do"
                            elif stripped.startswith("IF (#stat_iRetSp <") and "call" in loc and current_field == "do":
                                current_field = "call"
                            elif stripped == "IF NOT #tmp_bJump THEN":
                                current_field = "when"
                            elif stripped.startswith("#tmp_bWaitCond :="):
                                current_field = "after" if ("after" in loc and "wait" not in loc) else "wait"
                            elif stripped.startswith("#tmp_tWaitPt :="):
                                if "stable_ms" in loc:
                                    current_field = "stable_ms"
                                elif "stable" in loc:
                                    current_field = "stable"
                                elif "after" in loc:
                                    current_field = "after"
                                else:
                                    current_field = "wait"
                            elif stripped == "#tmp_bHasNext := TRUE;":
                                current_field = "next" if "next" in loc else "wait"
                            elif stripped == "#tmp_bReturn := TRUE;":
                                current_field = "wait" if "wait" in loc else "return"
                            elif stripped.startswith("#tmp_iNext :="):
                                current_field = "next"
                            elif stripped in {"#tmp_bHasTimeout := TRUE;"} or stripped.startswith("#tmp_tTimeout :="):
                                current_field = "timeout_ms" if "timeout_ms" in loc else "on_timeout"
                            elif stripped.startswith("#tmp_iOnTimeout :="):
                                current_field = "on_timeout"
                        if current_step is not None:
                            line_field = current_field
                elif section == "output":
                    if stripped.startswith('"') and f".{SIGNAL_PREFIX}" in stripped and ".commands.signal :=" in stripped:
                        line_field = "tool"
                        line_yaml_line = smeta.get("tool_line", 1)
                    elif stripped.startswith("#o_port_"):
                        port_name = stripped[8:].split(" ", 1)[0]
                        if port_name in ports_loc:
                            line_field = "port"
                            line_yaml_line = ports_loc[port_name]
                elif section == "":
                    # 接口声明：端口和参数能对回 YAML
                    m_decl = _DECL_RE.match(stripped)
                    token = m_decl.group(1) if m_decl else ""
                    if token.startswith(("i_port_", "o_port_", "stat_port_")) and token.split("port_", 1)[1] in ports_loc:
                        line_field = "port"
                        line_yaml_line = ports_loc[token.split("port_", 1)[1]]
                    elif token.startswith("i_p_") and token[4:] in cell_meta["params"]:
                        line_yaml_file = "cell.yaml"
                        line_yaml_line = cell_meta["params"][token[4:]]
                        line_field = "params"
            else:
                # 数据块里的结构体：成员属于哪个设备、哪组上位机字段，看它在哪个结构体里
                m_decl = _DECL_RE.match(stripped)
                token = m_decl.group(1) if m_decl else ""
                opens = bool(m_decl) and stripped.endswith("Struct")
                group = structs[0] if structs else (token if opens else "")
                if opens:
                    structs.append(token)
                elif stripped == "END_STRUCT;" and structs:
                    structs.pop()

                # 驱动调用占多行：从实例名那一行到下一条语句之前都属于这个设备
                m_call = _DEV_CALL_RE.match(stripped)
                if m_call and m_call.group(1) in devices_loc:
                    current_device = m_call.group(1)
                elif not stripped or stripped.startswith(('"', "#", "//", "IF ", "ELSE", "END_")):
                    current_device = None

                m_link = _LINKS_REF_RE.search(stripped)
                m_sts = _HOST_STS_RE.search(stripped)
                m_par = _HOST_PAR_RE.search(stripped)
                m_node = _NODE_RE.search(stripped)
                m_io = _IO_RE.search(stripped)
                m_diag = _STATION_DIAG_RE.search(stripped)
                node = m_node.group(1) if m_node else ""
                device = next(
                    (candidate for candidate in (current_device, node, group, token.removeprefix("inst"))
                     if candidate and candidate in devices_loc),
                    None,
                )
                signal = next(
                    (candidate for candidate in (
                        node.removeprefix(SIGNAL_PREFIX), group.removeprefix(SIGNAL_PREFIX),
                        token.removeprefix(SIGNAL_PREFIX) if token.startswith(SIGNAL_PREFIX) else "",
                        m_io.group(1) if m_io else "", token if stem.endswith(f"_{IO_DB}") else "",
                    ) if candidate and candidate in cell_meta["signals"]),
                    None,
                )
                if current_device is not None and device is not None:
                    line_device, line_field, line_yaml_line = device, "device", devices_loc[device]
                elif m_link or (stem.endswith(f"_{RELATIONS_DB}") and token in link_by_port_token):
                    lid = link_by_port_token.get(m_link.group(1) if m_link else token, "")
                    line_yaml_file = "cell.yaml"
                    line_yaml_line = cell_meta["links"].get(lid, cell_meta["links_line"])
                    line_field = "links"
                    line_link_id = lid or None
                elif m_sts or (stem.endswith(f"_{HOST_DB}") and group == "Sts"):
                    line_yaml_file = "cell.yaml"
                    line_yaml_line = cell_meta["host_status"].get(m_sts.group(1) if m_sts else token, cell_meta["host_line"])
                    line_field = "host"
                elif m_par or (stem.endswith(f"_{HOST_DB}") and group == "Par"):
                    line_yaml_file = "cell.yaml"
                    line_yaml_line = cell_meta["params"].get(m_par.group(1) if m_par else token, 1)
                    line_field = "params"
                elif device is not None:
                    line_device, line_field, line_yaml_line = device, "device", devices_loc[device]
                elif signal is not None:
                    line_yaml_file = "cell.yaml"
                    line_yaml_line = cell_meta["signals"][signal]
                    line_field = "signals"
                elif f'"{HOST_DB}".' in stripped or stripped.startswith(("#o_bFault", "#o_iStep")):
                    line_yaml_file = "cell.yaml"
                    line_yaml_line = cell_meta["host_line"]
                    line_field = "host"
                elif m_diag and m_diag.group(1) in station_files:
                    line_yaml_file = station_files[m_diag.group(1)]
                    line_station = m_diag.group(1)
                    line_yaml_line = 1
                    line_field = "station"

            location = steps_loc.get(current_step or -1, {})
            if line_yaml_line is None:
                line_yaml_line = location.get(current_field or "step", location.get("step", 1))
            entry: dict[str, Any] = {
                "scl_file": name,
                "scl_line": line_no,
                "native_line": native_line,
                "yaml_file": line_yaml_file,
                "yaml_line": line_yaml_line,
            }
            if current_step is not None:
                entry.update(step=current_step, field=line_field or current_field)
            elif line_field is not None:
                entry["field"] = line_field
            if line_device is not None:
                entry["device"] = line_device
                st_obj = ws.stations.get(line_station or "")
                dev_plan = ws.plans.get(line_station or "", {}).get(line_device) if st_obj is not None else None
                if dev_plan is not None:
                    ids = [x for x in dev_plan.device_ids if x]
                    locs = list(dict.fromkeys(x for x in dev_plan.locations if x))
                    if ids:
                        entry["device_id"] = ", ".join(ids)
                    if locs:
                        entry["location"] = ", ".join(locs)
            if line_link_id is not None:
                entry["link_id"] = line_link_id
            if line_station is not None and line_field in {"guards", "device", "station"}:
                entry["station"] = line_station
            entries.append(entry)
            native_line += 1
        # native_source joins each file with one additional newline.
        native_line += 1
    return {"schema": "af-source-map/1", "spec_hash": ws.spec_hash(), "entries": entries}
