"""Inovance InoProShop (AM600 / AC800) L1 Automation Framework target backend.

Compiles a vendor-neutral validated AF workspace directly from AfProjectIR -> ST AST
(zero calls to the Siemens emitter) as an InoProShop importable PLCopen TC6 XML 2.01
and pure IEC 61131-3 ST bundle under generated/inovance/.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from plc_engine.af.station.spec import SpecError, Workspace
from plc_engine.ir import extract_af_ir
from plc_engine.targets.codesys.emitter import emit_codesys_from_ir
from plc_engine.targets.codesys.lint import RULES, lint_codesys
from plc_engine.targets.codesys.tc6_xml import emit_tc6_xml
from plc_engine.targets.codesys.transpile import render_dut_st, render_gvl_st, render_pou_st
from plc_engine.targets.codesys.verify import verify_full_st_bundle, verify_tc6_cross_refs
from plc_engine.targets.projection import Execution

INOVANCE_ROOT = "generated/inovance"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _safe_folder(folder: str) -> str:
    return "/".join(part for part in folder.split("/") if part)


def compile_workspace(ws: Workspace, *, binding: Any | None = None) -> dict[str, Any]:
    """Compile a validated AF workspace into an Inovance InoProShop L1 bundle via native IR -> ST AST."""
    active_binding = binding if binding is not None else getattr(ws, "active_binding", None)
    ir = extract_af_ir(ws)
    emitted = emit_codesys_from_ir(ws, ir, binding=active_binding)

    duts = emitted["duts"]
    gvls = emitted["gvls"]
    pous = emitted["pous"]

    files: dict[str, str] = {}
    check_files: dict[str, str] = {}
    block_groups: dict[str, str] = {}

    for dut in sorted(duts, key=lambda d: d.name):
        folder = _safe_folder(dut.folder)
        text = render_dut_st(dut)
        files[f"{INOVANCE_ROOT}/dut/{folder}/{dut.name}.st"] = text
        check_files[f"generated/codesys/dut/{folder}/{dut.name}.st"] = text
        block_groups[dut.name] = folder

    for gvl in sorted(gvls, key=lambda g: g.name):
        folder = _safe_folder(gvl.folder)
        text = render_gvl_st(gvl)
        files[f"{INOVANCE_ROOT}/gvl/{folder}/{gvl.name}.st"] = text
        check_files[f"generated/codesys/gvl/{folder}/{gvl.name}.st"] = text
        block_groups[gvl.name] = folder

    for pou in sorted(pous, key=lambda p: p.name):
        folder = _safe_folder(pou.folder)
        text = render_pou_st(pou)
        files[f"{INOVANCE_ROOT}/pou/{folder}/{pou.name}.st"] = text
        check_files[f"generated/codesys/pou/{folder}/{pou.name}.st"] = text
        block_groups[pou.name] = folder

    task_list = emitted.get("tasks") or [
        {
            "name": "Task_Main",
            "type": "cyclic",
            "interval": "T#10ms",
            "priority": 10,
            "pou_instance": "PRG_AF_Main",
            "startup_pou": "PRG_AF_Startup",
        }
    ]
    tasks = {
        "schema": "opencontrol-inovance-tasks/1",
        "target": "inovance_inoproshop",
        "vendor": "Inovance",
        "delivery_level": "L1",
        "tasks": task_list,
    }
    inoproshop_cfg = {
        "schema": "opencontrol-inoproshop-config/1",
        "vendor": "Inovance",
        "controller_family": getattr(active_binding, "controller_model_id", "inovance_ac800") or "inovance_ac800",
        "fieldbus": "EtherCAT",
        "sys_time_binding": "L2 InoProShop 建议将 AF_ReadSysTime 绑定到 SysTimeRtc.SysTimeRtcHighResGet",
        "tasks": task_list,
    }

    files[f"{INOVANCE_ROOT}/codesys-tasks.json"] = json.dumps(tasks, ensure_ascii=False, indent=2) + "\n"
    files[f"{INOVANCE_ROOT}/inoproshop-config.json"] = json.dumps(inoproshop_cfg, ensure_ascii=False, indent=2) + "\n"
    files[f"{INOVANCE_ROOT}/block-groups.json"] = json.dumps(block_groups, ensure_ascii=False, indent=2) + "\n"
    files[f"{INOVANCE_ROOT}/alarms.csv"] = emitted["alarms_csv"]
    files[f"{INOVANCE_ROOT}/alarms.json"] = emitted["alarms_json"]
    files[f"{INOVANCE_ROOT}/signals.csv"] = emitted["signals_csv"]

    project_xml = emit_tc6_xml(ws.cell.name, duts, gvls, pous, tasks=task_list)
    files[f"{INOVANCE_ROOT}/project.xml"] = project_xml
    check_files["generated/codesys/project.xml"] = project_xml

    cds_source_map = emitted["build_source_map"](check_files)
    source_map = {
        **cds_source_map,
        "entries": [
            {
                **entry,
                "st_file": str(entry.get("st_file", "")).replace("generated/codesys/", f"{INOVANCE_ROOT}/", 1),
            }
            for entry in cds_source_map.get("entries", [])
        ],
    }
    files[f"{INOVANCE_ROOT}/source-map.json"] = json.dumps(source_map, ensure_ascii=False, indent=2) + "\n"

    check_files["generated/codesys/codesys-tasks.json"] = files[f"{INOVANCE_ROOT}/codesys-tasks.json"]
    check_files["generated/codesys/block-groups.json"] = files[f"{INOVANCE_ROOT}/block-groups.json"]
    violations = lint_codesys(check_files, block_groups, cds_source_map)
    lint_report = {
        "target": "inovance_inoproshop",
        "vendor": "Inovance",
        "delivery_level": "L1",
        "rules_checked": sorted(RULES),
        "passed": len(violations) == 0,
        "violations": violations,
    }
    files[f"{INOVANCE_ROOT}/lint-report.json"] = json.dumps(lint_report, ensure_ascii=False, indent=2) + "\n"
    if violations:
        raise SpecError(
            "生成的汇川 InoProShop 工程不符合 AF 结构门禁: "
            + "; ".join(f"{v['rule']} {v['where']}: {v['message']}" for v in violations[:10]),
            code="inovance_af_structure",
        )

    tc6_deep = verify_tc6_cross_refs(project_xml)
    if not tc6_deep["passed"]:
        raise SpecError(
            "汇川 PLCopen TC6 引用完整性校验失败: " + "; ".join(tc6_deep["errors"][:8]),
            code="inovance_tc6_refs",
        )
    full_st = verify_full_st_bundle(check_files)
    if not full_st["passed"]:
        raise SpecError(
            "汇川全量 ST 静态校验失败: " + "; ".join(full_st["errors"][:8]),
            code="inovance_st_static",
        )

    file_hashes = {path: _sha256(content) for path, content in sorted(files.items())}
    manifest = {
        "schema": "opencontrol-manifest/1",
        "brand": "openControl",
        "target": "inovance_inoproshop",
        "vendor": "Inovance",
        "delivery_level": "L1",
        "emitter": "native_ir_st_ast",
        **({"binding_id": active_binding.binding_id} if active_binding is not None else {}),
        "ide_compiled": False,
        "import_hint": "在汇川 InoProShop 中新建 AC800/AM600 工程，通过 PLCopen XML 导入 generated/inovance/project.xml。",
        "spec_hash": ws.spec_hash(),
        "ir_hash": ir.ir_hash(),
        "cell": ws.cell.name,
        "af_version": ws.cell.af_version,
        "duts": [d.name for d in sorted(duts, key=lambda x: x.name)],
        "gvls": [g.name for g in sorted(gvls, key=lambda x: x.name)],
        "pous": [p.name for p in sorted(pous, key=lambda x: x.name)],
        "tasks": task_list,
        "alarms": len(emitted["alarms"]),
        "lint_passed": True,
        "verification": {
            "tc6_deep": tc6_deep,
            "full_st_static": full_st,
        },
        "files": file_hashes,
    }
    files[f"{INOVANCE_ROOT}/manifest.json"] = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    return {
        "files": dict(sorted(files.items())),
        "manifest": manifest,
        "alarms": emitted["alarms"],
        "source_map": source_map,
        "lint_report": lint_report,
    }


def generate(model: Execution) -> dict[str, Any]:
    return compile_workspace(Workspace.from_files(dict(model.files)))
