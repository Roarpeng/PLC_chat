"""Immutable blueprint proposal engine, graph diff, three-way rebase, and apply flow."""
from __future__ import annotations

import json
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any

import yaml

from gateway.app.services.plc import patch_dsl, semantic_diff, station_review
from plc_engine.af.station.spec import SpecError, Workspace


def _bp():
    from gateway.app.services.plc import blueprint_projects as bp

    return bp


def _parsed_cell_and_stations(files: dict[str, str]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Station docs keyed by the station ids the engine knows.

    工位类型（带 instances 的文件）不是工站：它的每个实例都记一份，步序的变化算在每个实例名下。
    """
    cell = yaml.safe_load(files["cell.yaml"]) if "cell.yaml" in files else {}
    stations: dict[str, dict[str, Any]] = {}
    for name, content in files.items():
        if name.startswith("stations/") and name.endswith(".yaml"):
            data = yaml.safe_load(content)
            if isinstance(data, dict) and data.get("station"):
                instances = [item for item in (data.get("instances") or []) if isinstance(item, dict) and item.get("id")]
                if instances:
                    for item in instances:
                        stations[str(item["id"])] = {**data, "instance":item}
                else:
                    stations[str(data["station"])] = data
    return cell if isinstance(cell, dict) else {}, stations


def _station_path(files: dict[str, str], station_id: str) -> str:
    """A station's YAML file. Instances of a station type all live in their type's file."""
    for name, content in files.items():
        if not (name.startswith("stations/") and name.endswith(".yaml")):
            continue
        try:
            doc = yaml.safe_load(content)
        except yaml.YAMLError:
            continue
        if not isinstance(doc, dict):
            continue
        if doc.get("station") == station_id or any(
            isinstance(item, dict) and item.get("id") == station_id for item in (doc.get("instances") or [])
        ):
            return name
    raise SpecError(f"工站 {station_id} 不存在")


def _compute_graph_diff(
    old_files: dict[str, str],
    new_files: dict[str, str],
    preview_result: dict[str, Any],
) -> dict[str, Any]:
    old_cell, old_stations = _bp()._parsed_cell_and_stations(old_files)
    new_cell, new_stations = _bp()._parsed_cell_and_stations(new_files)

    added_stations = sorted(set(new_stations) - set(old_stations))
    removed_stations = sorted(set(old_stations) - set(new_stations))
    added_steps: list[dict[str, Any]] = []
    removed_steps: list[dict[str, Any]] = []
    modified_steps: list[dict[str, Any]] = []
    touched_stations: set[str] = set(added_stations) | set(removed_stations)
    # The common abort changes every EM, including non-participants.
    if old_cell.get("coordination") != new_cell.get("coordination"):
        touched_stations.update(old_stations)
        touched_stations.update(new_stations)

    for sid in sorted(set(old_stations) & set(new_stations)):
        old_steps = {s["step"]: s for s in (old_stations[sid].get("steps") or []) if isinstance(s, dict)}
        new_steps = {s["step"]: s for s in (new_stations[sid].get("steps") or []) if isinstance(s, dict)}
        for sno in sorted(set(new_steps) - set(old_steps)):
            touched_stations.add(sid)
            added_steps.append({"station": sid, "step": sno, "name": new_steps[sno].get("name", "")})
        for sno in sorted(set(old_steps) - set(new_steps)):
            touched_stations.add(sid)
            removed_steps.append({"station": sid, "step": sno, "name": old_steps[sno].get("name", "")})
        for sno in sorted(set(old_steps) & set(new_steps)):
            o_s, n_s = old_steps[sno], new_steps[sno]
            for field in sorted(set(o_s) | set(n_s)):
                if o_s.get(field) != n_s.get(field):
                    touched_stations.add(sid)
                    modified_steps.append({
                        "station": sid,
                        "step": sno,
                        "field": field,
                        "before": o_s.get(field),
                        "after": n_s.get(field),
                    })
        # 设备的增删改也算：工位类型的设备写在共用文件里，这份文件的每个实例都被触及
        if any(
            (old_stations[sid].get(part) or {}) != (new_stations[sid].get(part) or {})
            for part in ("ports", "devices", "instance")
        ) or (old_stations[sid].get("guards") or []) != (new_stations[sid].get("guards") or []):
            touched_stations.add(sid)

    old_links = old_cell.get("links") or {}
    new_links = new_cell.get("links") or {}
    added_links: list[dict[str, Any]] = []
    removed_links: list[dict[str, Any]] = []
    modified_links: list[dict[str, Any]] = []

    for lid in sorted(set(new_links) - set(old_links)):
        lk = new_links[lid]
        added_links.append({"id": lid, **lk})
        for ep in (lk.get("source", ""), lk.get("target", "")):
            touched_stations.add(ep.split(".")[0])
    for lid in sorted(set(old_links) - set(new_links)):
        lk = old_links[lid]
        removed_links.append({"id": lid, **lk})
        for ep in (lk.get("source", ""), lk.get("target", "")):
            touched_stations.add(ep.split(".")[0])
    for lid in sorted(set(old_links) & set(new_links)):
        if old_links[lid] != new_links[lid]:
            modified_links.append({"id": lid, "before": old_links[lid], "after": new_links[lid]})
            for lk in (old_links[lid], new_links[lid]):
                for ep in (lk.get("source", ""), lk.get("target", "")):
                    touched_stations.add(ep.split(".")[0])

    touched_stations = {s for s in touched_stations if s in new_stations or s in old_stations}
    diff_text = _bp()._diff(old_files, new_files)
    touched_refs: set[str] = set()
    for line in diff_text.splitlines():
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---")):
            touched_refs.update(_bp()._EXT_REF_RE.findall(line))

    diff_dict = {
        "added_stations": added_stations,
        "removed_stations": removed_stations,
        "added_steps": added_steps,
        "removed_steps": removed_steps,
        "modified_steps": modified_steps,
        "added_links": added_links,
        "removed_links": removed_links,
        "modified_links": modified_links,
        "touched_stations": sorted(touched_stations),
        "touched_external_refs": sorted(touched_refs),
        "validation": {"ok": True, "diagnostics": []},
        "spec_hash": preview_result.get("spec_hash", ""),
    }
    risk = semantic_diff.classify_graph_diff(old_files, new_files, diff_dict)
    return {
        **diff_dict,
        "risk_level": risk["risk_level"],
        "requires_second_confirmation": risk["requires_second_confirmation"],
        "risk_reasons": risk["reasons"],
        "risk_assessment": risk,
    }


def port_check(
    project_id: str,
    source: str,
    target: str | None = None,
    role: str | None = None,
    relation: str | None = None,
) -> dict[str, Any]:
    root = _bp()._root(project_id)
    files = _bp()._files(root)
    if not files:
        raise SpecError("项目尚无可执行工站规格")
    with tempfile.TemporaryDirectory(prefix="af-port-check-") as scratch:
        ws = Workspace(_bp().station_workspace._snapshot(files, Path(scratch)))
        return station_review.port_check(ws, source, target, role, relation)


def _candidate(project_id: str, files: dict[str, str], operation: dict[str, Any]) -> dict[str, Any]:
    kind = operation.get("kind", "step")
    if kind in {"clarify", "close_review", "cancel_plan"}:
        return files
    if kind == "import_files":
        return operation["files"]
    if kind == "restore":
        return _bp().version(project_id, operation["spec_hash"])["files"]
    if kind=="coordinate":
        from .coordination import bind
        return bind(files,operation.get("policy"),str(operation.get("source") or ""))
    if kind == "capture_quality":
        from .quality import upgrade_sampling
        return upgrade_sampling(files)
    if kind == "pin_methods":
        pins = _bp().library.lock(_bp()._root(project_id))
        if pins != operation.get("expected"):
            raise SpecError("可用方法已变化，请刷新后重新核对")
        cell = yaml.safe_load(files["cell.yaml"])
        cell["method_lock"] = pins
        return {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
    if kind == "simple_transfer":
        if files:
            raise SpecError("仅空项目可以使用双站起步流程")
        from .blueprint_docs import get_facts
        from .blueprint_synthesizer import default_registry_text

        facts = get_facts(project_id)
        if facts.get("io_entries") or facts.get("host_comm"):
            raise SpecError("已有接口资料，请用工艺分析核对")
        return _bp().blueprint_nl.simple_transfer(
            _bp()._read(_bp()._root(project_id) / "meta.json")["name"],
            operation["prompt"],
            default_registry_text(),
        )
    if kind == "create_stations":
        from gateway.app.services.plc import blueprint_docs, blueprint_synthesizer

        registry = blueprint_synthesizer.default_registry_text()
        meta = _bp()._read(_bp()._root(project_id) / "meta.json")
        facts = blueprint_docs.get_facts(project_id)
        return _bp().blueprint_nl.build_multi_station_craft(
            meta["name"], operation.get("prompt", ""), registry, operation, facts=facts
        )
    if kind == "add_device":
        from gateway.app.services.plc import blueprint_synthesizer

        return blueprint_synthesizer.add_device_to_workspace(
            files,
            station_id=str(operation["station"]),
            prompt=str(operation.get("prompt") or ""),
            driver_override=str(operation.get("driver") or ""),
            label_override=str(operation.get("label") or ""),
            device_id=str(operation.get("device_id") or ""),
            location=str(operation.get("location") or ""),
        )
    if kind == "monitor_endpoint":
        endpoint = str(operation.get("endpoint", "")).strip()
        from urllib.parse import urlsplit

        if endpoint and (
            not re.fullmatch(r"opc\.tcp://[\w.\-\[\]:]+(?:/[\w./-]*)?", endpoint)
            or not urlsplit(endpoint).hostname
            or not urlsplit(endpoint).port
        ):
            raise SpecError("请填写不含凭证的 OPC UA 地址和端口")
        cell = yaml.safe_load(files["cell.yaml"])
        profile = cell.setdefault("profile", {})
        if "cpu" in operation or "cpu_type_id" in operation:
            raw_cpu = operation.get("cpu_type_id") if "cpu_type_id" in operation else operation.get("cpu")
            cpu = str(raw_cpu or "").strip()
            if cpu:
                if not re.fullmatch(r"OrderNumber:[A-Za-z0-9 ._-]+/V[0-9.]+", cpu):
                    raise SpecError("CPU 型号需包括完整订货号和固件版本")
                profile["cpu_type_id"] = cpu
                profile.setdefault("tia_version", "V19")
            else:
                profile.pop("cpu_type_id", None)
        if "delivery_address" in operation:
            from .delivery_check import check_address
            dest=str(operation["delivery_address"]).strip()
            if dest: profile["delivery_address"]=check_address(dest)
            else: profile.pop("delivery_address",None)
        if endpoint:
            profile["monitor_endpoint"] = endpoint
        elif "endpoint" in operation:
            profile.pop("monitor_endpoint", None)
        return {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
    if kind == "reserve_position":
        from .blueprint_positions import reserve_position

        return reserve_position(files, str(operation.get("station", "")), str(operation.get("location", "")).strip())
    if kind == "activate_position":
        from .blueprint_positions import activate_position

        return activate_position(files, str(operation.get("station", "")))
    if kind == "delete_position":
        from .blueprint_positions import delete_position

        return delete_position(files, str(operation.get("station", "")))
    if kind == "instantiate_flow_node":
        from gateway.app.services.plc import flow_template_service

        meta = _bp()._read(_bp()._root(project_id) / "meta.json", {})
        return flow_template_service.instantiate_flow_node(
            files,
            str(meta.get("name") or project_id),
            operation,
        )
    if kind == "tune_flow_node":
        from gateway.app.services.plc import flow_template_service

        payload = dict(operation)
        if operation.get("hooks") is not None:
            payload["hooks"] = operation["hooks"]
        return flow_template_service.tune_flow_node(files, payload)
    if kind == "detach_flow_node":
        from gateway.app.services.plc import flow_template_service

        return flow_template_service.detach_flow_node(files, operation)
    if kind == "update_device":
        from gateway.app.services.plc import blueprint_synthesizer

        return blueprint_synthesizer.update_device_metadata(
            files,
            station_id=str(operation["station"]),
            device_name=str(operation["device"]),
            device_id=operation.get("device_id"),
            location=operation.get("location"),
            label=operation.get("label"),
        )
    if kind == "delete_device":
        from gateway.app.services.plc import blueprint_synthesizer

        return blueprint_synthesizer.delete_device_from_workspace(
            files,
            station_id=str(operation["station"]),
            device_key=str(operation.get("device") or operation.get("device_key") or ""),
        )
    if kind == "step":
        from gateway.app.services.plc import flow_template_service

        path = _bp()._station_path(files, operation["station"])
        flow_template_service.assert_step_mutation_allowed(
            yaml.safe_load(files[path]),
            int(operation["step"]),
            kind="step",
            changes=operation.get("changes"),
        )
        result = _bp().station_workspace.propose(
            files,
            operation["station"],
            int(operation["step"]),
            operation.get("prompt", ""),
            operation.get("changes"),
        )
        if result["kind"] != "proposal":
            raise SpecError(result["message"])
        return result["files"]
    if kind == "edit_step":
        from gateway.app.services.plc import flow_template_service

        station_id = operation["station"]
        path = _bp()._station_path(files, station_id)
        changes = operation.get("changes") or {}
        flow_template_service.assert_step_mutation_allowed(
            yaml.safe_load(files[path]),
            int(operation["step"]),
            kind="edit_step",
            changes=changes,
        )
        updated_files = dict(files)
        if "guards" in operation:
            data = yaml.safe_load(updated_files[path])
            data["guards"] = operation["guards"]
            updated_files[path] = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
        if changes:
            with tempfile.TemporaryDirectory(prefix="af-edit-step-") as scratch:
                ws = Workspace(_bp().station_workspace._snapshot(updated_files, Path(scratch)))
                res = station_review.patch_step_extended(
                    ws, updated_files, station_id, int(operation["step"]), changes
                )
                return res["files"]
        return updated_files
    if kind == "insert_step":
        from gateway.app.services.plc import flow_template_service

        station_id = operation["station"]
        path = _bp()._station_path(files, station_id)
        data = yaml.safe_load(files[path])
        new_step = operation.get("new_step")
        if not isinstance(new_step, dict) or type(new_step.get("step")) is not int:
            raise SpecError("新增步骤需要有效步号")
        if any(step["step"] == new_step["step"] for step in data["steps"]):
            raise SpecError(f"{station_id}: 步号 {new_step['step']} 已存在")
        after_step = operation.get("after_step")
        if after_step is not None:
            flow_template_service.assert_step_mutation_allowed(
                data, int(after_step), kind="edit_step", changes={"next": new_step["step"]}
            )
            prior = next((step for step in data["steps"] if step["step"] == int(after_step)), None)
            if prior is None or prior.get("next") is None:
                raise SpecError(f"{path}: 插入位置需要明确的顺序出口")
        # 按文本插入并接上顺序出口，工站文件里的注释原样保留
        return {
            **files,
            path: station_review.insert_step_text(
                files[path], int(after_step) if after_step is not None else None, new_step
            ),
        }
    if kind == "delete_step":
        from gateway.app.services.plc import flow_template_service

        station_id = operation["station"]
        step_no = int(operation["step"])
        path = _bp()._station_path(files, station_id)
        data = yaml.safe_load(files[path])
        flow_template_service.assert_step_mutation_allowed(data, step_no, kind="delete_step")
        initial_step = data.get("initial_step", 0)
        fault_step = data.get("fault_step", 999)
        if step_no == initial_step or step_no == fault_step:
            raise SpecError(f"{station_id}: 步骤 {step_no} 是初始或故障步骤，不能删除")
        if step_no in (data.get("sequences") or {}).values():
            raise SpecError(f"{station_id}: 步骤 {step_no} 是子流程入口，不能删除")
        target = next((s for s in data["steps"] if s["step"] == step_no), None)
        if target is None:
            raise SpecError(f"{station_id}: 步骤 {step_no} 不存在")
        bridge = bool(operation.get("bridge_next", True)) and target.get("next") is not None
        return {
            **files,
            path: station_review.delete_step_text(
                files[path], step_no, bridge_next=target.get("next"), bridge=bridge
            ),
        }
    if kind == "set_step_exits":
        from gateway.app.services.plc import flow_template_service

        station_id = operation["station"]
        path = _bp()._station_path(files, station_id)
        data = yaml.safe_load(files[path])
        edits = operation.get("edits")
        if not isinstance(edits, list) or not edits:
            raise SpecError("批量改顺序出口至少需要一项")
        for item in edits:
            if isinstance(item, dict) and item.get("step") is not None:
                nxt = item.get("next")
                flow_template_service.assert_step_mutation_allowed(
                    data,
                    int(item["step"]),
                    kind="edit_step",
                    changes={"next": int(nxt) if nxt is not None else 0},
                )
        return station_review.patch_step_exits(files, station_id, edits)
    if kind == "reorder_steps":
        from gateway.app.services.plc import flow_template_service

        station_id = operation["station"]
        order = operation.get("order") or []
        path = _bp()._station_path(files, station_id)
        data = yaml.safe_load(files[path])
        by_no = {s["step"]: s for s in data["steps"]}
        if set(order) != set(by_no):
            raise SpecError(f"{station_id}: 重排步骤列表必须包含全部现有步号")
        original_order = [s["step"] for s in data["steps"]]
        if list(order) != original_order:
            for idx, sno in enumerate(order):
                if idx >= len(original_order) or original_order[idx] != sno:
                    flow_template_service.assert_step_mutation_allowed(
                        data, int(sno), kind="edit_step", changes={"next": int(sno)}
                    )
        data["steps"] = [by_no[sno] for sno in order]
        return {**files, path: yaml.safe_dump(data, allow_unicode=True, sort_keys=False)}
    if kind == "link":
        cell = yaml.safe_load(files["cell.yaml"])
        link_id = str(operation["id"])
        cell.setdefault("links", {})[link_id] = {
            "source": operation["source"],
            "target": operation["target"],
            "relation": operation.get("relation") or "工件交接",
            "role": operation.get("role") or "data",
        }
        return {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
    if kind == "unlink":
        cell = yaml.safe_load(files["cell.yaml"])
        link_id = str(operation["id"])
        links = cell.get("links") or {}
        if link_id not in links:
            raise SpecError(f"关系 {link_id} 不存在")
        links.pop(link_id)
        return {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
    if kind == "update_link":
        cell = yaml.safe_load(files["cell.yaml"])
        link_id = str(operation["id"])
        links = cell.get("links") or {}
        if link_id not in links:
            raise SpecError(f"关系 {link_id} 不存在")
        for key in ("source", "target", "relation", "role"):
            if key in operation and operation[key] is not None:
                links[link_id][key] = operation[key]
        return {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
    if kind == "upsert_port":
        station_id = operation["station"]
        path = _bp()._station_path(files, station_id)
        data = yaml.safe_load(files[path])
        port_name = str(operation["name"])
        data.setdefault("ports", {})[port_name] = {
            "direction": operation["direction"],
            "type": operation.get("type") or "Bool",
            "label": operation.get("label") or "",
        }
        return {**files, path: yaml.safe_dump(data, allow_unicode=True, sort_keys=False)}
    if kind == "delete_port":
        station_id = operation["station"]
        path = _bp()._station_path(files, station_id)
        data = yaml.safe_load(files[path])
        port_name = str(operation["name"])
        ports = data.get("ports") or {}
        if port_name not in ports:
            raise SpecError(f"{station_id}: 端口 {port_name} 不存在")
        ports.pop(port_name)
        return {**files, path: yaml.safe_dump(data, allow_unicode=True, sort_keys=False)}
    if kind == "upsert_handshake":
        cell = yaml.safe_load(files["cell.yaml"])
        hs_id = str(operation["id"])
        cell.setdefault("handshakes", {})[hs_id] = {
            "relation": operation["relation"],
            "request": operation["request"],
            "ack": operation["ack"],
            "request_hold": operation.get("request_hold") or "until_ack",
            "request_reset": operation.get("request_reset") or "after_ack",
            "ack_reset": operation.get("ack_reset") or "after_request_low",
            "next_accept": operation.get("next_accept") or "after_ack_low",
        }
        return {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
    if kind == "delete_handshake":
        cell = yaml.safe_load(files["cell.yaml"])
        hs_id = str(operation["id"])
        handshakes = cell.get("handshakes") or {}
        if hs_id not in handshakes:
            raise SpecError(f"握手 {hs_id} 不存在")
        handshakes.pop(hs_id)
        return {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
    if kind == "upsert_guard":
        station_id = str(operation["station"])
        path = _bp()._station_path(files, station_id)
        data = yaml.safe_load(files[path])
        guards = list(data.get("guards") or [])
        if isinstance(operation.get("guard"), dict):
            guard_doc = dict(operation["guard"])
        else:
            guard_doc = {
                k: operation[k]
                for k in ("if", "do", "alarm", "goto", "call", "return")
                if k in operation and operation[k] is not None
            }
        if not str(guard_doc.get("if") or "").strip():
            raise SpecError("常驻监视必须包含条件表达式 if")
        idx_raw = operation.get("index")
        if idx_raw is not None:
            idx = int(idx_raw)
            if idx < 0 or idx >= len(guards):
                raise SpecError(f"{station_id}: 常驻监视索引 {idx} 超出范围")
            guards[idx] = guard_doc
        else:
            match_if = str(operation.get("match_if") or guard_doc["if"])
            existing_idx = next(
                (i for i, g in enumerate(guards) if isinstance(g, dict) and g.get("if") == match_if),
                None,
            )
            if existing_idx is not None:
                guards[existing_idx] = guard_doc
            else:
                guards.append(guard_doc)
        data["guards"] = guards
        updated_files = {**files, path: yaml.safe_dump(data, allow_unicode=True, sort_keys=False)}
        alarm_cfg = guard_doc.get("alarm")
        if isinstance(alarm_cfg, dict):
            comp_name = str(alarm_cfg.get("component") or "").strip()
            prob_name = str(alarm_cfg.get("problem") or "").strip()
            cell = yaml.safe_load(updated_files["cell.yaml"])
            cell_changed = False
            if comp_name:
                components = cell.setdefault("components", {})
                if comp_name not in components:
                    st_ref: str | int = (
                        "self"
                        if data.get("instances")
                        else (int(data["number"]) if data.get("number") is not None else 1)
                    )
                    used_nums = {
                        int(c.get("number") or 0)
                        for c in components.values()
                        if isinstance(c, dict)
                        and (c.get("station") == st_ref or st_ref == "self" or c.get("station") == "self")
                    }
                    components[comp_name] = {
                        "station": st_ref,
                        "number": max(used_nums, default=0) + 1,
                    }
                    cell_changed = True
            if prob_name:
                problems = cell.setdefault("problems", {})
                if prob_name not in problems:
                    used_probs = {int(v) for v in problems.values() if isinstance(v, (int, float))}
                    problems[prob_name] = max(used_probs, default=0) + 1
                    cell_changed = True
            if cell_changed:
                updated_files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)
        return updated_files
    if kind == "delete_guard":
        station_id = str(operation["station"])
        path = _bp()._station_path(files, station_id)
        data = yaml.safe_load(files[path])
        guards = list(data.get("guards") or [])
        idx_raw = operation.get("index")
        if idx_raw is not None:
            idx = int(idx_raw)
            if idx < 0 or idx >= len(guards):
                raise SpecError(f"{station_id}: 常驻监视索引 {idx} 超出范围")
            guards.pop(idx)
        else:
            match_if = str(operation.get("if") or operation.get("match_if") or "").strip()
            existing_idx = next(
                (i for i, g in enumerate(guards) if isinstance(g, dict) and g.get("if") == match_if),
                None,
            )
            if existing_idx is None:
                raise SpecError(f"{station_id}: 未找到常驻监视 {match_if}")
            guards.pop(existing_idx)
        data["guards"] = guards
        return {**files, path: yaml.safe_dump(data, allow_unicode=True, sort_keys=False)}
    if kind == "upsert_var":
        from plc_engine.af.station.spec import SCL_TYPES, check_identifier

        station_id = str(operation["station"])
        var_name = str(operation.get("name") or "").strip()
        var_type = str(operation.get("type") or "Bool").strip()
        check_identifier(var_name, f"{station_id} 变量 {var_name}", station=station_id)
        if var_type not in SCL_TYPES:
            raise SpecError(f"{station_id}: 变量类型 {var_type} 不支持（仅支持 {sorted(SCL_TYPES)}）")
        path = _bp()._station_path(files, station_id)
        data = yaml.safe_load(files[path])
        data.setdefault("vars", {})[var_name] = var_type
        return {**files, path: yaml.safe_dump(data, allow_unicode=True, sort_keys=False)}
    if kind == "delete_var":
        station_id = str(operation["station"])
        var_name = str(operation.get("name") or "").strip()
        path = _bp()._station_path(files, station_id)
        data = yaml.safe_load(files[path])
        vars_map = data.get("vars") or {}
        if var_name not in vars_map:
            raise SpecError(f"{station_id}: 变量 {var_name} 不存在")
        vars_map.pop(var_name)
        return {**files, path: yaml.safe_dump(data, allow_unicode=True, sort_keys=False)}
    if kind == "set_station_meta":
        updated_files = dict(files)
        cell = yaml.safe_load(updated_files["cell.yaml"])
        meta_payload = operation.get("meta") if isinstance(operation.get("meta"), dict) else operation
        if "cpu" in meta_payload or "cpu_type_id" in meta_payload or "tia_version" in meta_payload:
            profile = cell.setdefault("profile", {})
            if "cpu" in meta_payload or "cpu_type_id" in meta_payload:
                raw_cpu = meta_payload.get("cpu_type_id") if "cpu_type_id" in meta_payload else meta_payload.get("cpu")
                cpu = str(raw_cpu or "").strip()
                if cpu:
                    if not re.fullmatch(r"OrderNumber:[A-Za-z0-9 ._-]+/V[0-9.]+", cpu):
                        raise SpecError("CPU 型号需包括完整订货号和固件版本")
                    profile["cpu_type_id"] = cpu
                    profile.setdefault("tia_version", "V19")
                else:
                    profile.pop("cpu_type_id", None)
            if "tia_version" in meta_payload:
                tv = str(meta_payload.get("tia_version") or "").strip()
                if tv:
                    profile["tia_version"] = tv
                else:
                    profile.pop("tia_version", None)
        station_id = str(operation.get("station") or "").strip()
        if station_id:
            path = _bp()._station_path(updated_files, station_id)
            data = yaml.safe_load(updated_files[path])
            instances = data.get("instances") or []
            inst = next((i for i in instances if isinstance(i, dict) and i.get("id") == station_id), None)
            str_fields = ("name", "region", "unit", "task_var", "request_var", "location")
            int_fields = ("em_index", "initial_step", "fault_step", "stop_step", "reset_step", "start_step", "hold_step", "suspend_step", "complete_step")
            bool_fields = ("shared", "unlinked_allowed", "reserved")
            if inst is not None:
                for key in ("name", "location"):
                    if key in meta_payload:
                        val = meta_payload[key]
                        if val in (None, ""):
                            inst.pop(key, None)
                        else:
                            inst[key] = str(val).strip()
                            if key == "name" and inst.get("number") is not None:
                                cell.setdefault("stations", {})[int(inst["number"])] = inst[key]
                if "em_index" in meta_payload:
                    if meta_payload["em_index"] is None:
                        inst.pop("em_index", None)
                    else:
                        inst["em_index"] = int(meta_payload["em_index"])
                if "reserved" in meta_payload and meta_payload["reserved"] is not None:
                    inst["reserved"] = bool(meta_payload["reserved"])
                for key in ("region", "unit", "task_var", "request_var"):
                    if key in meta_payload:
                        val = meta_payload[key]
                        if val in (None, ""):
                            data.pop(key, None)
                        else:
                            data[key] = str(val).strip()
                for key in ("initial_step", "fault_step", "stop_step", "reset_step", "start_step", "hold_step", "suspend_step", "complete_step"):
                    if key in meta_payload:
                        if meta_payload[key] is None:
                            data.pop(key, None)
                        else:
                            data[key] = int(meta_payload[key])
                for key in ("shared", "unlinked_allowed"):
                    if key in meta_payload and meta_payload[key] is not None:
                        data[key] = bool(meta_payload[key])
            else:
                for key in str_fields:
                    if key in meta_payload:
                        val = meta_payload[key]
                        if val in (None, ""):
                            data.pop(key, None)
                        else:
                            data[key] = str(val).strip()
                            if key == "name" and data.get("number") is not None:
                                cell.setdefault("stations", {})[int(data["number"])] = data[key]
                for key in int_fields:
                    if key in meta_payload:
                        if meta_payload[key] is None:
                            data.pop(key, None)
                        else:
                            data[key] = int(meta_payload[key])
                for key in bool_fields:
                    if key in meta_payload and meta_payload[key] is not None:
                        data[key] = bool(meta_payload[key])
            updated_files[path] = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
        updated_files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)
        return updated_files
    if kind == "bind_io":
        cell = yaml.safe_load(files["cell.yaml"])
        sig_name = str(operation["signal"])
        signals = cell.setdefault("signals", {})
        if sig_name in signals:
            for key in ("dir", "type", "station", "component", "label", "owner_station", "address", "tag_name", "source_file", "source_row"):
                if key in operation and operation[key] is not None:
                    signals[sig_name][key] = operation[key]
        else:
            signals[sig_name] = {
                "dir": operation.get("dir") or "I",
                "type": operation.get("type") or "Bool",
                "station": int(operation["station"]),
                "component": str(operation["component"]),
                "label": operation.get("label") or "",
                **({"owner_station": operation["owner_station"]} if operation.get("owner_station") else {}),
                **({"address": operation["address"]} if operation.get("address") else {}),
                **({"tag_name": operation["tag_name"]} if operation.get("tag_name") else {}),
                **({"source_file": operation["source_file"]} if operation.get("source_file") else {}),
                **({"source_row": operation["source_row"]} if operation.get("source_row") is not None else {}),
            }
        updated = {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
        dev_bind = operation.get("device_bind")
        if isinstance(dev_bind, dict) and dev_bind.get("station") and dev_bind.get("device") and dev_bind.get("pin"):
            bind_station = str(dev_bind["station"])
            device = str(dev_bind["device"])
            pin = str(dev_bind["pin"])
            st_path = _bp()._station_path(updated, bind_station)
            st_data = yaml.safe_load(updated[st_path])
            if device not in (st_data.get("devices") or {}):
                raise SpecError(f"设备 {bind_station}.{device} 不存在")
            inst_doc = next(
                (item for item in (st_data.get("instances") or []) if isinstance(item, dict) and item.get("id") == bind_station),
                None,
            )
            if inst_doc is not None:
                # 实例工站的接线写在该实例自己的 io 里，同类型的其它实例不受影响；没写过的引脚沿用类型里的接线
                base = (st_data["devices"][device] or {}).get("io", {})
                own = [dict(item) for item in base] if isinstance(base, list) else dict(base)
                io: Any = inst_doc.setdefault("io", {}).setdefault(device, own)
            else:
                io = st_data["devices"][device].setdefault("io", {})
            if isinstance(io, list):
                try:
                    idx = int(dev_bind.get("index", 0))
                except (TypeError, ValueError) as exc:
                    raise SpecError("设备引脚索引必须是整数", code="invalid_patch") from exc
                if idx < 0 or idx >= len(io):
                    raise SpecError(
                        f"设备 {bind_station}.{device} 的引脚索引 {idx} 超出范围（共 {len(io)} 组）",
                        code="index_out_of_range",
                    )
                io[idx][pin] = sig_name
            else:
                io[pin] = sig_name
            updated[st_path] = yaml.safe_dump(st_data, allow_unicode=True, sort_keys=False)
        return updated
    if kind == "batch":
        ops = operation.get("operations")
        if not isinstance(ops, list) or not ops:
            raise SpecError("批量操作必须包含至少一项子操作")
        working = dict(files)
        for sub_op in ops:
            working = _bp()._candidate(project_id, working, sub_op)
        return working
    raise SpecError(f"不支持的提案操作：{kind}")


def propose(
    project_id: str,
    conversation_id: str,
    base_hash: str,
    operation: dict[str, Any],
) -> dict[str, Any]:
    with _bp()._project_lock(project_id):
        root = _bp()._root(project_id)
        conv = _bp().conversation(project_id, conversation_id)
        current = _bp()._read(root / "head.json", {}).get("spec_hash", "")
        if base_hash != current:
            raise SpecError(f"草稿基准已过期：当前版本 {current}")
        files = _bp()._files(root)
        meta = _bp()._read(root / "meta.json", {})
        sidecar_path = root / "conversations" / f"{conversation_id}.json"

        patch_dsl.validate_proposal_payload(operation)
        op_kind = str(operation.get("kind") or "")
        if op_kind == "review_scope" or (op_kind == "nl" and files and "工具" in str(operation.get("prompt"))):
            from .tool_expansion import review_expansion

            previous = conv.get("capacity_review") or {}
            text = str(operation.get("prompt") or "").strip()
            choice = ""
            if op_kind == "review_scope":
                if (previous.get("review") or {}).get("base_hash") != current:
                    raise SpecError("项目版本已更新，请重新核对扩展需求。")
                choice = str(operation.get("choice") or "")
                if choice not in {"position", "tool"}:
                    raise SpecError("请选择扩展范围。")
                text = previous["understood_summary"]
            review = review_expansion(Workspace.from_files(files), text, current, choice)
            if review:
                detail = _bp()._read(sidecar_path, {})
                detail.pop("pending_plan", None)
                detail.pop("pending_intent", None)
                detail["capacity_review"] = review
                _bp()._write(sidecar_path, detail)
                answer = {"position": "只增加存放位置", "tool": "同时新增工具"}.get(choice, text)
                _bp()._append_message(project_id, conversation_id, "user", answer)
                _bp()._append_message(project_id, conversation_id, "assistant", review["questions"][0], extra=review)
                return review
            if op_kind == "review_scope":
                raise SpecError("找不到原核对条件，请重新提交需求。")

        if op_kind == "close_review":
            detail = _bp()._read(sidecar_path, {})
            detail.pop("capacity_review", None)
            _bp()._write(sidecar_path, detail)
            return {"kind": "cancelled", "message": "核对记录已保留在当前对话中，工程未改动。"}

        if op_kind == "cancel_plan":
            detail = _bp()._read(sidecar_path, {"scope": conv.get("scope", "project"), "status": "open", "drafts": []})
            detail.pop("pending_plan", None)
            detail.pop("pending_intent", None)
            _bp()._write(sidecar_path, detail)
            _bp()._append_message(project_id, conversation_id, "assistant", "已取消待确认的修改计划，请补充或重新描述需求。")
            return {"kind": "cancelled", "message": "已取消待确认的修改计划。"}

        if op_kind == "confirm_plan":
            pending_plan = conv.get("pending_plan")
            if not isinstance(pending_plan, dict) or not pending_plan.get("operations"):
                raise SpecError("当前对话没有待确认的变更计划或计划已失效")
            if pending_plan.get("base_hash") != current:
                raise SpecError(f"待确认计划的基准版本已过期（当前版本 {current}），请重新描述需求生成计划")
            plan_id = str(operation.get("plan_id") or "")
            if plan_id and plan_id != str(pending_plan.get("plan_id") or ""):
                raise SpecError("待确认计划编号不匹配，请重新发起修改")
            detail = _bp()._read(sidecar_path, {"scope": conv.get("scope", "project"), "status": "open", "drafts": []})
            detail.pop("pending_plan", None)
            detail.pop("pending_intent", None)
            _bp()._write(sidecar_path, detail)
            ops = list(pending_plan["operations"])
            resolved = {
                "status": "resolved",
                "operation": (
                    ops[0]
                    if len(ops) == 1
                    else {"kind": "batch", "operations": ops, "prompt": str(pending_plan.get("prompt") or "")}
                ),
                "llm_status": _bp().blueprint_nl.llm_status(),
            }
        elif op_kind in {
            "delete_device",
            "activate_position",
            "delete_position",
            "upsert_guard",
            "delete_guard",
            "upsert_var",
            "delete_var",
            "set_station_meta",
        }:
            resolved = {
                "status": "resolved",
                "operation": operation,
                "llm_status": _bp().blueprint_nl.llm_status(),
            }
        else:
            ws_obj: Workspace | None = None
            if files:
                with tempfile.TemporaryDirectory(prefix="af-propose-ws-") as scratch:
                    ws_obj = Workspace(_bp().station_workspace._snapshot(files, Path(scratch)))

            resolved = _bp().blueprint_nl.resolve_nl_intent(
                ws_obj,
                files,
                meta.get("name", ""),
                operation,
                scope=conv.get("scope", "project"),
                history=list(conv.get("messages") or [])[-8:],
                pending_intent=conv.get("pending_intent"),
            )

        if resolved["status"] == "llm_required":
            return {
                "kind": "llm_required",
                "message": resolved["message"],
                "llm_status": resolved.get("llm_status"),
            }

        if resolved["status"] == "confirm_plan":
            prompt_text = str(operation.get("prompt") or operation.get("kind") or "请求")
            plan_id = uuid.uuid4().hex[:12]
            plan_record = {
                "plan_id": plan_id,
                "base_hash": base_hash,
                "prompt": prompt_text,
                "understood_summary": resolved["understood_summary"],
                "operations": resolved["operations"],
                "impact_level": resolved.get("impact_level", "high"),
                "impact_reasons": resolved.get("impact_reasons", []),
                "affected_stations": resolved.get("affected_stations", []),
                "message": resolved["message"],
            }
            detail = _bp()._read(sidecar_path, {"scope": conv.get("scope", "project"), "status": "open", "drafts": []})
            detail["pending_plan"] = plan_record
            detail.pop("pending_intent", None)
            _bp()._write(sidecar_path, detail)
            _bp()._append_message(project_id, conversation_id, "user", prompt_text)
            _bp()._append_message(
                project_id,
                conversation_id,
                "assistant",
                f"【待确认执行计划】{resolved['understood_summary']}（{resolved['message']}）",
                extra={"kind": "confirm_plan", **plan_record, "llm_status": resolved.get("llm_status")},
            )
            return {"kind": "confirm_plan", **plan_record, "llm_status": resolved.get("llm_status")}

        if resolved["status"] == "clarify":
            prompt_text = str(operation.get("prompt") or operation.get("kind") or "请求")
            if resolved.get("pending_intent") is not None:
                detail = _bp()._read(sidecar_path, {"scope": conv.get("scope", "project"), "status": "open", "drafts": []})
                detail["pending_intent"] = resolved["pending_intent"]
                _bp()._write(sidecar_path, detail)
            clarify_payload = {
                "kind": "clarify",
                "message": resolved["message"],
                "understood_summary": resolved.get("understood_summary", ""),
                "questions": resolved.get("questions", []),
                "ambiguities": resolved.get("ambiguities", []),
                "missing_slots": resolved.get("missing_slots", []),
                "unmapped_clauses": resolved.get("unmapped_clauses", []),
                "candidates": resolved.get("candidates", []),
                "unresolved": resolved.get("unresolved", []),
                "llm_status": resolved.get("llm_status"),
            }
            _bp()._append_message(project_id, conversation_id, "user", prompt_text)
            _bp()._append_message(
                project_id,
                conversation_id,
                "assistant",
                resolved["message"],
                extra={
                    "kind": "clarify",
                    "understood_summary": clarify_payload["understood_summary"],
                    "questions": clarify_payload["questions"],
                    "unmapped_clauses": clarify_payload["unmapped_clauses"],
                    "candidates": clarify_payload["candidates"],
                    "unresolved": clarify_payload["unresolved"],
                    "llm_status": clarify_payload["llm_status"],
                },
            )
            return clarify_payload

        # 已进入确定提案阶段：清空挂起的澄清/待确认状态
        detail_clear = _bp()._read(sidecar_path, {"scope": conv.get("scope", "project"), "status": "open", "drafts": []})
        if "pending_plan" in detail_clear or "pending_intent" in detail_clear:
            detail_clear.pop("pending_plan", None)
            detail_clear.pop("pending_intent", None)
            _bp()._write(sidecar_path, detail_clear)

        effective_op = resolved["operation"]
        candidate = _bp()._candidate(project_id, files, effective_op)
        preview = _bp()._preview(candidate)
        if preview is None:
            raise SpecError("候选规格为空")
        graph_diff = _bp()._compute_graph_diff(files, candidate, preview)
        proposal_id = uuid.uuid4().hex
        record = {
            "proposal_id": proposal_id,
            "project_id": project_id,
            "conversation_id": conversation_id,
            "base_hash": base_hash,
            "candidate_hash": preview["spec_hash"],
            "operation": effective_op,
            "files": candidate,
            "diff": _bp()._diff(files, candidate),
            "graph_diff": graph_diff,
            "risk_level": graph_diff.get("risk_level", semantic_diff.RISK_PROCESS_LOGIC),
            "requires_second_confirmation": bool(graph_diff.get("requires_second_confirmation", False)),
            "partial": resolved["status"] == "partial",
            "unresolved": resolved.get("unresolved", []),
            "llm_status": resolved.get("llm_status"),
            "created_at": _bp().station_workspace._now(),
            "state": "draft",
        }
        _bp()._write(root / "proposals" / f"{proposal_id}.json", record)
        sidecar = root / "conversations" / f"{conversation_id}.json"
        detail = _bp()._read(sidecar, {"scope": "project", "status": "open", "drafts": []})
        detail.setdefault("drafts", []).append(proposal_id)
        _bp()._write(sidecar, detail)
        _bp()._append_message(
            project_id,
            conversation_id,
            "user",
            str(operation.get("prompt", effective_op.get("kind", "step"))),
        )
        _bp()._append_message(
            project_id,
            conversation_id,
            "assistant",
            "部分确定变更已生成草案，尚有未决项待确认" if record["partial"] else "候选变更已生成，等待审查应用",
            proposal_id,
            extra={
                "kind": "proposal",
                "graph_diff": graph_diff,
                **({"unresolved": record["unresolved"]} if record["unresolved"] else {}),
            },
        )
        return {**record, "preview": preview}


def proposal(project_id: str, conversation_id: str, proposal_id: str) -> dict[str, Any]:
    root = _bp()._root(project_id)
    if not _bp()._ID.fullmatch(proposal_id):
        raise SpecError("提案不存在")
    record = _bp()._read(root / "proposals" / f"{proposal_id}.json")
    if not record or record.get("conversation_id") != conversation_id or record.get("project_id") != project_id:
        raise SpecError("提案不属于该项目或对话")
    return record


def proposals(project_id: str, conversation_id: str) -> list[dict[str, Any]]:
    root = _bp()._root(project_id)
    _bp().conversation(project_id, conversation_id)
    items: list[dict[str, Any]] = []
    for path in (root / "proposals").glob("*.json"):
        rec = _bp()._read(path)
        if rec and rec.get("conversation_id") == conversation_id and rec.get("project_id") == project_id:
            items.append({k: v for k, v in rec.items() if k != "files"})
    items.sort(key=lambda item: item.get("created_at", ""), reverse=True)
    return items


def discard_proposal(project_id: str, conversation_id: str, proposal_id: str) -> dict[str, Any]:
    with _bp()._project_lock(project_id):
        root = _bp()._root(project_id)
        record = _bp().proposal(project_id, conversation_id, proposal_id)
        if record["state"] == "applied":
            raise SpecError("已应用的提案不能关闭或丢弃")
        record["state"] = "discarded"
        record["discarded_at"] = _bp().station_workspace._now()
        _bp()._write(root / "proposals" / f"{proposal_id}.json", record)
        sidecar_path = root / "conversations" / f"{conversation_id}.json"
        sidecar = _bp()._read(sidecar_path, {"scope": "project", "status": "open", "drafts": []})
        sidecar["drafts"] = [pid for pid in (sidecar.get("drafts") or []) if pid != proposal_id]
        _bp()._write(sidecar_path, sidecar)
        return {"proposal_id": proposal_id, "state": "discarded"}


def _compute_conflict_details(
    base_files: dict[str, str],
    current_files: dict[str, str],
    proposal_files: dict[str, str],
) -> list[dict[str, Any]]:
    """Identify field/step/link-level overlaps and differences between current and _bp().proposal."""
    b_cell, b_st = _bp()._parsed_cell_and_stations(base_files)
    c_cell, c_st = _bp()._parsed_cell_and_stations(current_files)
    p_cell, p_st = _bp()._parsed_cell_and_stations(proposal_files)
    details: list[dict[str, Any]] = []

    for sid in sorted(set(b_st) | set(c_st) | set(p_st)):
        bs = {s["step"]: s for s in ((b_st.get(sid) or {}).get("steps") or [])}
        cs = {s["step"]: s for s in ((c_st.get(sid) or {}).get("steps") or [])}
        ps = {s["step"]: s for s in ((p_st.get(sid) or {}).get("steps") or [])}
        for sno in sorted(set(bs) | set(cs) | set(ps)):
            b_step, c_step, p_step = bs.get(sno) or {}, cs.get(sno) or {}, ps.get(sno) or {}
            for field in sorted(set(b_step) | set(c_step) | set(p_step)):
                bv, cv, pv = b_step.get(field), c_step.get(field), p_step.get(field)
                if cv != bv and pv != bv:
                    details.append({
                        "kind": "step",
                        "station": sid,
                        "step": sno,
                        "field": field,
                        "collision": cv != pv,
                        "base_value": bv,
                        "current_value": cv,
                        "proposal_value": pv,
                    })

    bl, cl, pl = b_cell.get("links") or {}, c_cell.get("links") or {}, p_cell.get("links") or {}
    for lid in sorted(set(bl) | set(cl) | set(pl)):
        bv, cv, pv = bl.get(lid), cl.get(lid), pl.get(lid)
        if cv != bv and pv != bv:
            details.append({
                "kind": "link",
                "link_id": lid,
                "collision": cv != pv,
                "base_value": bv,
                "current_value": cv,
                "proposal_value": pv,
            })
    return details


def apply(
    project_id: str,
    conversation_id: str,
    proposal_id: str,
    *,
    confirm_safety: bool = False,
    safety_ack_reason: str = "",
    confirmed_by: str = "",
) -> dict[str, Any]:
    with _bp()._project_lock(project_id):
        root = _bp()._root(project_id)
        record = _bp().proposal(project_id, conversation_id, proposal_id)
        current = _bp()._read(root / "head.json", {}).get("spec_hash", "")
        if record["state"] == "applied":
            return {"state": "applied", "spec_hash": record["candidate_hash"], "idempotent": True}
        if record["state"] in {"discarded", "superseded"}:
            raise SpecError("该提案已关闭或已被重算版本替代，请使用最新草案")
        if current != record["base_hash"]:
            before = _bp().version(project_id, record["base_hash"])["files"] if record["base_hash"] else {}
            current_files = _bp()._files(root)
            return {
                "state": "conflict",
                "base_hash": record["base_hash"],
                "current_hash": current,
                "current_diff": _bp()._diff(before, current_files),
                "proposal_diff": record.get("diff") or _bp()._diff(before, record["files"]),
                "conflict_details": _bp()._compute_conflict_details(before, current_files, record["files"]),
                "proposal_id": proposal_id,
            }
        graph_diff = record.get("graph_diff") or {}
        risk_assessment = graph_diff.get("risk_assessment") or {}
        raw_risk_level = (
            risk_assessment.get("risk_level")
            or graph_diff.get("risk_level")
            or record.get("risk_level")
        )
        if not raw_risk_level:
            before_files = _bp().version(project_id, record["base_hash"])["files"] if record.get("base_hash") else {}
            preview_for_risk = _bp()._preview(record["files"]) or {}
            graph_diff = _bp()._compute_graph_diff(before_files, record["files"], preview_for_risk)
            risk_assessment = graph_diff.get("risk_assessment") or {}
            risk_level = str(risk_assessment.get("risk_level") or semantic_diff.RISK_PROCESS_LOGIC)
        else:
            risk_level = str(raw_risk_level)
        safety_ticket: dict[str, Any] | None = None
        if risk_level == semantic_diff.RISK_SAFETY_CRITICAL:
            if not confirm_safety:
                reasons = risk_assessment.get("reasons") or graph_diff.get("risk_reasons") or []
                raise SpecError(
                    "该变更属于 SAFETY_CRITICAL 安全关键变更，需人工显式二次确认（confirm_safety=true）后方可应用。",
                    code="safety_confirmation_required",
                    diagnostics=[
                        {
                            "code": "safety_confirmation_required",
                            "message": str(r.get("message") or "安全关键变更需二次确认"),
                        }
                        for r in reasons
                    ]
                    or [{"code": "safety_confirmation_required", "message": "安全关键变更需二次确认"}],
                )
            safety_ticket = semantic_diff.build_safety_audit_ticket(
                project_id,
                proposal_id,
                str(record.get("base_hash") or ""),
                str(record.get("candidate_hash") or ""),
                risk_assessment or {"reasons": graph_diff.get("risk_reasons") or []},
                confirmed_by=confirmed_by,
                reason=safety_ack_reason,
            )
        preview = _bp()._preview(record["files"])
        if preview is None or preview["spec_hash"] != record["candidate_hash"]:
            raise SpecError("提案内容与预检指纹不一致")
        _bp()._version(root, record["files"], str(record["operation"].get("prompt") or "蓝图变更"), current)
        _bp()._write(root / "current.json", record["files"])
        _bp()._write(root / "head.json", {"spec_hash": record["candidate_hash"]})
        if safety_ticket is not None:
            audit_path = root / "audit" / "safety_confirmations.jsonl"
            audit_path.parent.mkdir(parents=True, exist_ok=True)
            with audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(safety_ticket, ensure_ascii=False) + "\n")
            record["safety_audit_ticket"] = safety_ticket
        if record["operation"].get("kind")=="simple_transfer":
            from .blueprint_evidence import remember
            remember(root,record["candidate_hash"],[{"role":"user","content":record["operation"]["prompt"]}])
        meta = _bp()._read(root / "meta.json", {})
        meta["object_states"] = _bp()._build_object_states(
            record["files"], str(meta.get("source") or "blank"), meta.get("imported_objects") or [], preview
        )
        _bp()._write(root / "meta.json", meta)
        _bp()._touch_project_store(project_id)
        record["state"] = "applied"
        record["applied_at"] = _bp().station_workspace._now()
        _bp()._write(root / "proposals" / f"{proposal_id}.json", record)
        sidecar_path = root / "conversations" / f"{conversation_id}.json"
        sidecar = _bp()._read(sidecar_path, {"scope": "project", "status": "open", "drafts": []})
        sidecar["drafts"] = [pid for pid in (sidecar.get("drafts") or []) if pid != proposal_id]
        _bp()._write(sidecar_path, sidecar)
        _bp()._append_message(
            project_id,
            conversation_id,
            "assistant",
            f"已应用到版本 {record['candidate_hash'][:12]}",
            proposal_id,
        )
        result: dict[str, Any] = {
            "state": "applied",
            "spec_hash": record["candidate_hash"],
            "idempotent": False,
            "risk_level": risk_level,
        }
        if safety_ticket is not None:
            result["safety_audit_ticket"] = safety_ticket
        return result


def _three_way_import_merge(
    base_files: dict[str, str],
    current_files: dict[str, str],
    proposal_files: dict[str, str],
) -> dict[str, str]:
    merged = dict(current_files)
    conflicts: list[str] = []
    for fname in sorted(set(base_files) | set(current_files) | set(proposal_files)):
        b = base_files.get(fname)
        c = current_files.get(fname)
        p = proposal_files.get(fname)
        if p == b:
            continue
        if c == b:
            if p is None:
                merged.pop(fname, None)
            else:
                merged[fname] = p
        elif c != p:
            conflicts.append(fname)
    if conflicts:
        raise SpecError(
            f"三方导入合并存在两方冲突文件：{', '.join(conflicts)}",
            code="merge_conflict",
            diagnostics=[
                {"code": "merge_conflict", "file": fname, "message": f"文件 {fname} 存在两方并发修改冲突"}
                for fname in conflicts
            ],
        )
    return merged


def rebase(project_id: str, conversation_id: str, proposal_id: str) -> dict[str, Any]:
    with _bp()._project_lock(project_id):
        root = _bp()._root(project_id)
        old = _bp().proposal(project_id, conversation_id, proposal_id)
        if old["state"] == "applied":
            raise SpecError("已应用的提案不能重算")
        if old["state"] in {"discarded", "superseded"}:
            raise SpecError("该提案已关闭或已被替代")
        base_hash = old["base_hash"]
        base_files = _bp().version(project_id, base_hash)["files"] if base_hash else {}
        current = _bp().read_project(project_id)
        current_hash = current["spec_hash"]
        current_files = current["files"]

        collisions = _bp()._compute_conflict_details(base_files, current_files, old["files"])
        op = old["operation"]
        if op.get("kind") == "import_files":
            candidate = _bp()._three_way_import_merge(base_files, current_files, op["files"])
            rebased_op = {**op, "files": candidate}
        else:
            rebased_op = op
            candidate = _bp()._candidate(project_id, current_files, rebased_op)

        preview = _bp()._preview(candidate)
        if preview is None:
            raise SpecError("重算后的候选规格为空")

        new_diff = _bp()._diff(current_files, candidate)
        graph_diff = _bp()._compute_graph_diff(current_files, candidate, preview)
        new_proposal_id = uuid.uuid4().hex
        rebased_from = {
            "proposal_id": proposal_id,
            "base_hash": base_hash,
            "current_hash": current_hash,
            "previous_diff": old.get("diff", ""),
            "new_diff": new_diff,
            "collisions": collisions,
        }
        new_record = {
            "proposal_id": new_proposal_id,
            "project_id": project_id,
            "conversation_id": conversation_id,
            "base_hash": current_hash,
            "candidate_hash": preview["spec_hash"],
            "operation": rebased_op,
            "files": candidate,
            "diff": new_diff,
            "graph_diff": graph_diff,
            "risk_level": graph_diff.get("risk_level", semantic_diff.RISK_PROCESS_LOGIC),
            "requires_second_confirmation": bool(graph_diff.get("requires_second_confirmation", False)),
            "rebased_from": rebased_from,
            "created_at": _bp().station_workspace._now(),
            "state": "draft",
        }
        _bp()._write(root / "proposals" / f"{new_proposal_id}.json", new_record)
        old["state"] = "superseded"
        old["superseded_by"] = new_proposal_id
        _bp()._write(root / "proposals" / f"{proposal_id}.json", old)

        sidecar_path = root / "conversations" / f"{conversation_id}.json"
        detail = _bp()._read(sidecar_path, {"scope": "project", "status": "open", "drafts": []})
        detail["drafts"] = [pid for pid in (detail.get("drafts") or []) if pid != proposal_id] + [new_proposal_id]
        _bp()._write(sidecar_path, detail)
        _bp()._append_message(
            project_id,
            conversation_id,
            "assistant",
            f"已基于最新版本 {current_hash[:12]} 重算草案，请核对差异后确认应用",
            new_proposal_id,
            extra={"kind": "proposal", "graph_diff": graph_diff, "rebased_from": rebased_from},
        )
        return {**new_record, "preview": preview}
