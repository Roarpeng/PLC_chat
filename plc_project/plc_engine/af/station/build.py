"""Build entry: check a workspace, emit SCL, and write everything with a block hash manifest.

用法：``python -m plc_engine.af.station <工作区目录> [--check]``
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import sys
from pathlib import Path
from typing import Any

from . import emit, graph, lint
from .source_map import build_source_map
from .spec import SpecError, Workspace

REACTION_LABEL = {"none": "步序处理", "abort": "中止", "stop": "停止", "hold": "保持"}


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _csv(header: list[str], rows: list[list[Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    # 带 BOM，中文版 Excel 直接打开不乱码
    return "\ufeff" + buffer.getvalue()


def compile_workspace(ws: Workspace) -> dict[str, Any]:
    for station in ws.stations.values():
        graph.check_graph(station)
    result = emit.compile_workspace(ws)
    files = dict(sorted(result.files.items()))
    files["generated/block-groups.json"] = json.dumps(result.block_groups, ensure_ascii=False, indent=2) + "\n"
    violations = lint.lint(
        files,
        result.blocks,
        result.units,
        result.obs,
        result.drivers,
        block_groups=result.block_groups,
    )
    if violations:
        # 走到这里说明发射器自己出了错，不是蓝图的问题。宁可不出产物，也不交付结构不对的工程
        raise SpecError(
            "生成的工程不符合 Automation Framework 结构: "
            + "; ".join(f"{item['rule']} {item['where']}: {item['message']}" for item in violations),
            code="af_structure",
        )

    devices_list: list[dict[str, Any]] = []
    for unit in result.units:
        for dev in unit.get("devices") or []:
            for inst in dev.get("instances") or []:
                devices_list.append({
                    "device_id": inst.get("device_id") or "",
                    "location": inst.get("location") or "",
                    "station": unit["station"],
                    "station_number": unit.get("station_number"),
                    "station_name": unit.get("station_name") or unit["station"],
                    "station_type": unit.get("station_type") or "",
                    "em": unit["em"],
                    "device": dev["device"],
                    "index": inst.get("index"),
                    "driver": dev["driver"],
                    "block": dev["block"],
                    "label": dev["label"],
                    "component": dev.get("component") or "",
                })
    device_index = {item["device_id"]: item for item in devices_list if item["device_id"]}

    alarms: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for item in result.alarms:
        key = tuple(item[name] for name in ("where", "component", "problem", "station"))
        if key not in seen:
            seen.add(key)
            alarms.append(dict(item, id=f"A{len(alarms) + 1:02d}"))
    has_device_meta = any(item["device_id"] or item["location"] for item in devices_list) or any(
        st.role == "process" for st in ws.stations.values()
    )
    alarms_for_file = alarms if has_device_meta else [
        {k: a[k] for k in ("where", "component", "component_no", "problem", "problem_no", "station", "reaction", "station_id", "id") if k in a}
        for a in alarms
    ]
    files["generated/alarms.csv"] = _csv(
        ["报警", "工位", "执行元件", "元件号", "问题", "问题号", "触发位置", "Unit 反应"],
        [[a["id"], a["station"], a["component"], a["component_no"], a["problem"], a["problem_no"], a["where"],
          REACTION_LABEL[a["reaction"]]]
         for a in alarms],
    )
    files["generated/alarms.json"] = json.dumps(alarms_for_file, ensure_ascii=False, indent=2) + "\n"

    names = ws.cell.stations
    files["generated/signals.csv"] = _csv(
        ["信号", "方向", "类型", "工位", "执行元件", "说明", "地址"],
        [[name, sg.dir, sg.type, names.get(sg.station, sg.station), sg.component, sg.label, sg.address]
         for name, sg in ws.cell.signals.items()],
    )
    nodes = ws.classify_nodes()
    links_meta: dict[str, Any] = {}
    for lid, link in ws.cell.links.items():
        src_sid, src_port = link.source.split(".")
        tgt_sid, tgt_port = link.target.split(".")
        src_spec = ws.stations[src_sid].ports[src_port]
        tgt_spec = ws.stations[tgt_sid].ports[tgt_port]
        links_meta[lid] = {
            "id": link.id or lid,
            "source": link.source,
            "target": link.target,
            "source_id": src_spec.id or link.source,
            "target_id": tgt_spec.id or link.target,
            "source_station": src_sid,
            "source_port": src_port,
            "target_station": tgt_sid,
            "target_port": tgt_port,
            "relation": link.relation,
            "role": link.role,
            "type": src_spec.type,
        }

    cells_payload: dict[str, Any] = {
        "stations": {str(k): v for k, v in sorted(ws.cell.stations.items())},
        "executable_stations": nodes["executable_stations"],
        "interfaces": nodes["interfaces"],
        "ports": {sid: info["ports"] for sid, info in nodes["executable_stations"].items()},
        "links": links_meta,
        "handshakes": {hid: hs.model_dump() for hid, hs in ws.cell.handshakes.items()},
        "host": ws.cell.host.model_dump(),
        "region": {
            "cell": ws.cell.regions,
            "stations": {sid: st.region for sid, st in sorted(ws.stations.items())},
        },
        "components": {k: {"station": v.station, "number": v.number} for k, v in ws.cell.components.items()},
        "problems": ws.cell.problems,
        "params": {k: {"type": p.type, "default": p.default, "label": p.label} for k, p in ws.cell.params.items()},
    }
    if has_device_meta:
        cells_payload["devices"] = devices_list
    if ws.coordination:
        from .coordination import describe
        cells_payload["coordination"] = describe(ws)
    files["generated/cells.json"] = json.dumps(cells_payload, ensure_ascii=False, indent=2) + "\n"
    files["generated/source-map.json"] = json.dumps(
        build_source_map(ws, files), ensure_ascii=False, indent=2,
    ) + "\n"

    combined_scl = "\n".join(text.rstrip("\n") + "\n" for name, text in sorted(files.items()) if "/scl/" in name)
    io_binding = "pending" if any(not sg.address.strip() for sg in ws.cell.signals.values()) else "bound"
    manifest = {
        "schema": "af-manifest/1",
        **({"coordination": cells_payload["coordination"]} if ws.coordination else {}),
        "cell": ws.cell.name,
        "spec_hash": ws.spec_hash(),
        "source_sha256": _sha256(combined_scl),
        "io_binding": io_binding,
        "blocks": result.blocks,
        # blocks 里既有程序块也有 PLC 数据类型。博途的块清单不列数据类型，核对时要用 types 把它们去掉
        "types": result.types,
        "obs": result.obs,
        "af": {
            "structure": "Automation Framework V3.0 (Unit / EM / CM, [uu][ee][t])，自举实现，不依赖西门子官方库",
            "ob_rule": "[uu][ee][t]",
            "units": result.units,
            "block_groups": result.block_groups,
            "tag_table": result.tag_table_file,
            "rules": lint.RULES,
            "violations": violations,
        },
        "files": {name: _sha256(text) for name, text in sorted(files.items())},
    }
    files["generated/manifest.json"] = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    return {"files": files, "manifest": manifest, "alarms": alarms, "devices": devices_list, "device_index": device_index}


def build(root: Path, out: Path | None = None) -> dict[str, Any]:
    """Compile and write. ``out`` defaults to the workspace itself, under ``generated/``."""
    ws = Workspace(root)
    compiled = compile_workspace(ws)
    target = (Path(out) if out is not None else Path(root)).resolve()
    _prune_stale(target / "generated", {target / name for name in compiled["files"]})
    for name, text in compiled["files"].items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    return compiled["manifest"]


def _prune_stale(generated: Path, produced: set[Path]) -> None:
    """Remove files under ``generated/`` that this build no longer produces.

    A renamed block would otherwise leave its old source next to the new one. Tool state in
    hidden directories (``.mimosa`` and the like) is not ours to touch.
    """
    if not generated.is_dir():
        return
    generated = generated.resolve()
    for path in generated.rglob("*"):
        if not path.is_file() or path in produced:
            continue
        # 只看 generated 以内的部分：调用方给的可能是相对路径，开头的“..”不是隐藏目录
        if any(part.startswith(".") for part in path.relative_to(generated).parts):
            continue
        path.unlink()


def _write_bundle(target_root: Path, files: dict[str, str], *, prune_generated: bool = False) -> None:
    target = target_root.resolve()
    if prune_generated:
        _prune_stale(target / "generated", {target / name for name in files})
    for name, text in files.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="plc_engine.af.station", description="工站工作区确定性编译器")
    parser.add_argument("workspace", type=Path, help="工作区目录，含 af-driver-registry.yaml、cell.yaml、stations/")
    parser.add_argument("--check", action="store_true", help="只校验和编译，不写文件")
    parser.add_argument("--binding", default=None, help="指定 bindings/<binding_id>.yaml 进行确定性编译")
    parser.add_argument("--target", default=None, help="显式指定目标后端（siemens | codesys）")
    parser.add_argument("--all-bindings", action="store_true", help="对工作区所有 bindings/*.yaml 分别编译")
    parser.add_argument("--out", type=Path, default=None, help="可选输出根目录（默认写入工作区目录）")
    options = parser.parse_args(argv)
    if options.all_bindings and (options.binding is not None or options.target is not None):
        print("参数冲突: --all-bindings 不能与 --binding 或 --target 同时使用", file=sys.stderr)
        return 2
    try:
        ws = Workspace(options.workspace)
        if options.all_bindings:
            from plc_engine.targets import compile_all_bindings

            if not ws.bindings:
                raise SpecError("工作区缺少 bindings/*.yaml 绑定文件", code="missing_binding")
            all_compiled = compile_all_bindings(ws)
            if not options.check:
                out_base = (
                    Path(options.out)
                    if options.out is not None
                    else Path(options.workspace) / "generated" / "bindings"
                ).resolve()
                for bid, item in all_compiled.items():
                    _write_bundle(out_base / bid, item["bundle"]["files"])
            print(
                json.dumps(
                    {
                        "cell": ws.cell.name,
                        "spec_hash": ws.spec_hash(),
                        "bindings": {
                            bid: {
                                "target": item["target"],
                                "cell": item["bundle"]["manifest"]["cell"],
                                "spec_hash": item["bundle"]["manifest"]["spec_hash"],
                                "files": len(item["bundle"]["files"]),
                                "blocks": item["bundle"]["manifest"].get(
                                    "blocks",
                                    item["bundle"]["manifest"].get("pous", []),
                                ),
                            }
                            for bid, item in sorted(all_compiled.items())
                        },
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

        if options.binding is not None or options.target is not None:
            from plc_engine.targets import compile_af

            resolved_target, compiled = compile_af(
                ws,
                binding_id=options.binding,
                target=options.target,
            )
            if not options.check:
                out_root = Path(options.out) if options.out is not None else Path(options.workspace)
                _write_bundle(
                    out_root,
                    compiled["files"],
                    prune_generated=(resolved_target == "siemens" and options.binding is None),
                )
            manifest = compiled["manifest"]
            payload: dict[str, Any] = {
                "cell": manifest["cell"],
                "spec_hash": manifest["spec_hash"],
                "target": resolved_target,
                "blocks": manifest.get("blocks", manifest.get("pous", [])),
                "files": len(compiled["files"]),
            }
            if options.binding is not None:
                payload["binding_id"] = options.binding
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0

        if options.check:
            manifest = compile_workspace(ws)["manifest"]
        else:
            manifest = build(options.workspace, out=options.out)
    except SpecError as exc:
        print(f"规格错误: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({
        "cell": manifest["cell"], "spec_hash": manifest["spec_hash"],
        "blocks": manifest["blocks"], "files": len(manifest["files"]),
    }, ensure_ascii=False, indent=2))
    return 0
