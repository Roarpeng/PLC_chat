"""Map deterministic SCL lines back to the authored station and cell YAML."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml
from yaml.nodes import MappingNode, ScalarNode, SequenceNode

from .spec import Workspace

_STEP_LABEL = re.compile(r"^(\d+):$")
_LINKS_REF_RE = re.compile(r'"DB_AF_Links"\.([A-Za-z_]\w*)')
_HOST_STS_RE = re.compile(r'"DB_Host"\.Sts\.([A-Za-z_]\w*)')
_HOST_PAR_RE = re.compile(r'"DB_Host"\.Par\.([A-Za-z_]\w*)')
_STATION_DATA_RE = re.compile(r'"(?:DB_([A-Za-z_]\w*)_Data|FC_([A-Za-z_]\w*)_IO|DB_AF_OPC_Diag\.([A-Za-z_]\w*))"')
_STATION_DIAG_RE = re.compile(r'"DB_AF_OPC_Diag"\.([A-Za-z_]\w*)')
_DEV_CALL_RE = re.compile(r"#stat_([A-Za-z_]\w*)(?:\[[^\]]+\])?\(")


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
        if isinstance(document, MappingNode):
            sid = next(
                (
                    value.value
                    for key, value in document.value
                    if isinstance(key, ScalarNode) and key.value == "station" and isinstance(value, ScalarNode)
                ),
                None,
            )
            if sid in ws.stations:
                station_files[sid] = rel
                station_meta[sid] = _station_meta(text)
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
        sid = next(
            (candidate for candidate in sorted(ws.stations, key=len, reverse=True) if f"_{candidate}_" in Path(name).stem),
            None,
        )
        yaml_file = (
            station_files[sid]
            if sid
            else ("af-driver-registry.yaml" if "/01_lib_" in name or name.endswith("00_UDT.scl") else "cell.yaml")
        )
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

            if sid and name.endswith(f"10_FB_{sid}_Auto.scl"):
                if stripped == "// ===== 2. 设备调用 =====":
                    section = "devices"
                    current_device = None
                elif stripped == "// ===== 3. 步序引擎 =====":
                    section = "engine"
                    current_device = None
                elif stripped == "// ===== 4. 报警与请求编号 =====":
                    section = "alarm"
                    in_guards = False
                elif stripped == "// ===== 5. 输出 =====":
                    section = "output"
                    in_guards = False

                if section == "devices":
                    m_dev = _DEV_CALL_RE.search(stripped)
                    if m_dev and m_dev.group(1) in devices_loc:
                        current_device = m_dev.group(1)
                    if current_device and current_device in devices_loc:
                        line_device = current_device
                        line_field = "device"
                        line_yaml_line = devices_loc[current_device]
                elif section == "engine":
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
                    if stripped.startswith("#o_s_"):
                        line_field = "tool"
                        line_yaml_line = smeta.get("tool_line", 1)
                    elif stripped.startswith("#o_x_"):
                        host_field = stripped[5:].split(" ", 1)[0]
                        line_yaml_file = "cell.yaml"
                        line_yaml_line = cell_meta["host_status"].get(host_field, cell_meta["host_line"])
                        line_field = "host"
                    elif stripped.startswith("#o_port_"):
                        port_name = stripped[8:].split(" ", 1)[0]
                        if port_name in ports_loc:
                            line_field = "port"
                            line_yaml_line = ports_loc[port_name]
                elif section == "":
                    # Interface declaration lines before body
                    for dev_name, dev_line in devices_loc.items():
                        if re.search(rf"\b(?:i|o)_{re.escape(dev_name)}_|stat_(?:cmd)?{re.escape(dev_name)}\b", stripped):
                            line_field = "device"
                            line_device = dev_name
                            line_yaml_line = dev_line
                            break
            elif name.endswith("30_FB_AF_Main.scl") or name.endswith("40_DB_AF_Links.scl") or name.endswith("40_DB_Host.scl"):
                m_link = _LINKS_REF_RE.search(stripped)
                m_sts = _HOST_STS_RE.search(stripped)
                m_par = _HOST_PAR_RE.search(stripped)
                m_diag = _STATION_DIAG_RE.search(stripped)
                if m_link:
                    token = m_link.group(1)
                    lid = link_by_port_token.get(token, "")
                    line_yaml_file = "cell.yaml"
                    line_yaml_line = cell_meta["links"].get(lid, cell_meta["links_line"])
                    line_field = "links"
                    line_link_id = lid or None
                elif m_sts:
                    hfield = m_sts.group(1)
                    line_yaml_file = "cell.yaml"
                    line_yaml_line = cell_meta["host_status"].get(hfield, cell_meta["host_line"])
                    line_field = "host"
                elif m_par:
                    pname = m_par.group(1)
                    line_yaml_file = "cell.yaml"
                    line_yaml_line = cell_meta["params"].get(pname, 1)
                    line_field = "params"
                elif '"DB_Host".' in stripped or stripped.startswith(("#o_bFault", "#o_iStep")):
                    line_yaml_file = "cell.yaml"
                    line_yaml_line = cell_meta["host_line"]
                    line_field = "host"
                elif m_diag:
                    target_sid = m_diag.group(1)
                    if target_sid in station_files:
                        line_yaml_file = station_files[target_sid]
                        line_station = target_sid
                        line_yaml_line = 1
                        line_field = "station"
                else:
                    m_st = _STATION_DATA_RE.search(stripped)
                    if m_st:
                        target_sid = next((g for g in m_st.groups() if g), None)
                        if target_sid and target_sid in station_files:
                            line_yaml_file = station_files[target_sid]
                            line_station = target_sid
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
            if line_link_id is not None:
                entry["link_id"] = line_link_id
            if line_station is not None and line_field in {"guards", "device", "station"}:
                entry["station"] = line_station
            entries.append(entry)
            native_line += 1
        # native_source joins each file with one additional newline.
        native_line += 1
    return {"schema": "af-source-map/1", "spec_hash": ws.spec_hash(), "entries": entries}
