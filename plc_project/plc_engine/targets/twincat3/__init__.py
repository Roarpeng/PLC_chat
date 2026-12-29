"""Beckhoff TwinCAT 3 L1 Automation Framework target backend.

Compiles a vendor-neutral validated AF workspace directly from AfProjectIR -> ST AST
(zero calls to the Siemens emitter) as native Beckhoff XML files (.TcDUT, .TcGVL,
.TcPOU, .TcTTO, .plcproj) under generated/twincat3/.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
import xml.etree.ElementTree as ET
from typing import Any
from xml.sax.saxutils import escape

from plc_engine.af.station.spec import SpecError, Workspace
from plc_engine.ir import extract_af_ir
from plc_engine.targets.codesys.emitter import emit_codesys_from_ir
from plc_engine.targets.codesys.lint import RULES, lint_codesys
from plc_engine.targets.codesys.tc6_xml import emit_tc6_xml
from plc_engine.targets.codesys.transpile import (
    StructuredDut,
    StructuredGvl,
    StructuredPou,
    VarDecl,
    render_dut_st,
    render_gvl_st,
    render_pou_st,
)
from plc_engine.targets.codesys.verify import verify_full_st_bundle
from plc_engine.targets.projection import Execution

TWINCAT_ROOT = "generated/twincat3"
_TC3_IO_AT_RE = re.compile(r"\bAT\s+%([IQ])[XBWD]?\d+(?:\.\d+)?\b", re.IGNORECASE)
_DURATION_RE = re.compile(r"^T#(\d+)(us|ms|s)$", re.IGNORECASE)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _tc3_guid(kind: str, name: str) -> str:
    return "{" + str(uuid.uuid5(uuid.NAMESPACE_URL, f"opencontrol:twincat3:{kind}:{name}")) + "}"


def _safe_folder(folder: str) -> str:
    return "/".join(part for part in folder.split("/") if part)


def _interval_to_100ns_ticks(interval: str) -> int:
    m = _DURATION_RE.fullmatch((interval or "T#10ms").strip())
    if not m:
        return 100000
    val = int(m.group(1))
    unit = m.group(2).lower()
    factor = 10 if unit == "us" else 10000 if unit == "ms" else 10000000
    return val * factor


def _format_var_decl(v: VarDecl) -> str:
    addr_part = f" AT {v.address}" if v.address else ""
    if v.address and _TC3_IO_AT_RE.fullmatch(f"AT {v.address}"):
        direction = v.address[1].upper()
        addr_part = f" AT %{direction}*"
    init_part = f" := {v.initial}" if v.initial is not None else ""
    base = f"    {v.name}{addr_part} : {v.data_type}{init_part};"
    extra_comment = f"mapped {v.address}" if v.address else ""
    if v.comment and extra_comment:
        return f"{base} // {v.comment} ({extra_comment})"
    if v.comment or extra_comment:
        return f"{base} // {v.comment or extra_comment}"
    return base


def _tc_dut_xml(dut: StructuredDut) -> str:
    decl_lines = [f"TYPE {dut.name} :", "STRUCT"]
    decl_lines.extend(_format_var_decl(f) for f in dut.fields)
    decl_lines.extend(["END_STRUCT", "END_TYPE", ""])
    decl = "\n".join(decl_lines)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<TcPlcObject Version="1.1.0.1" ProductVersion="3.1.4024.0">\n'
        f'  <DUT Name="{escape(dut.name)}" Id="{_tc3_guid("dut", dut.name)}">\n'
        f"    <Declaration><![CDATA[{decl}]]></Declaration>\n"
        "  </DUT>\n"
        "</TcPlcObject>\n"
    )


def _tc_gvl_xml(gvl: StructuredGvl) -> str:
    decl_lines: list[str] = []
    if gvl.qualified_only:
        decl_lines.append("{attribute 'qualified_only'}")
    decl_lines.append("VAR_GLOBAL")
    decl_lines.extend(_format_var_decl(v) for v in gvl.variables)
    decl_lines.append("END_VAR")
    decl = "\n".join(decl_lines) + "\n"
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<TcPlcObject Version="1.1.0.1" ProductVersion="3.1.4024.0">\n'
        f'  <GVL Name="{escape(gvl.name)}" Id="{_tc3_guid("gvl", gvl.name)}">\n'
        f"    <Declaration><![CDATA[{decl}]]></Declaration>\n"
        "  </GVL>\n"
        "</TcPlcObject>\n"
    )


def _tc_pou_xml(pou: StructuredPou) -> str:
    kw_map = {"program": "PROGRAM", "functionBlock": "FUNCTION_BLOCK", "function": "FUNCTION"}
    kw = kw_map.get(pou.pou_type, "FUNCTION_BLOCK")
    header = f"{kw} {pou.name} : {pou.return_type}" if (pou.pou_type == "function" and pou.return_type) else f"{kw} {pou.name}"
    decl_lines = [header]
    for sec_name, vars_list in pou.sections:
        decl_lines.append(sec_name)
        decl_lines.extend(_format_var_decl(v) for v in vars_list)
        decl_lines.append("END_VAR")
    decl = "\n".join(decl_lines) + "\n"
    body = "\n".join(pou.body) + "\n"
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<TcPlcObject Version="1.1.0.1" ProductVersion="3.1.4024.0">\n'
        f'  <POU Name="{escape(pou.name)}" Id="{_tc3_guid("pou", pou.name)}" SpecialFunc="None">\n'
        f"    <Declaration><![CDATA[{decl}]]></Declaration>\n"
        "    <Implementation>\n"
        f"      <ST><![CDATA[{body}]]></ST>\n"
        "    </Implementation>\n"
        "  </POU>\n"
        "</TcPlcObject>\n"
    )


def _tc_task_xml(task: dict[str, Any]) -> str:
    tname = str(task.get("name") or "Task_Main")
    prio = int(task.get("priority") if task.get("priority") is not None else 10)
    ticks = _interval_to_100ns_ticks(str(task.get("interval") or "T#10ms"))
    pou_inst = str(task.get("pou_instance") or "PRG_AF_Main")
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<TcPlcObject Version="1.1.0.1" ProductVersion="3.1.4024.0">\n'
        f'  <Task Name="{escape(tname)}" Id="{_tc3_guid("task", tname)}" Priority="{prio}" CycleTime="{ticks}">\n'
        f'    <PouCall Name="{escape(pou_inst)}" />\n'
        "  </Task>\n"
        "</TcPlcObject>\n"
    )


def _plcproj_xml(project_name: str, includes: list[str]) -> str:
    compile_items = "\n".join(f'    <Compile Include="{escape(rel)}" />' for rel in sorted(includes))
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<Project DefaultTargets="Build" xmlns="http://schemas.microsoft.com/developer/msbuild/2003">\n'
        "  <PropertyGroup>\n"
        f"    <Name>{escape(project_name)}</Name>\n"
        f"    <ProjectGuid>{_tc3_guid('project', project_name)}</ProjectGuid>\n"
        "    <PlcProjectOptions>Tc3_Module</PlcProjectOptions>\n"
        "  </PropertyGroup>\n"
        "  <ItemGroup>\n"
        f"{compile_items}\n"
        "  </ItemGroup>\n"
        "</Project>\n"
    )


def compile_workspace(ws: Workspace, *, binding: Any | None = None) -> dict[str, Any]:
    """Compile a validated AF workspace into a Beckhoff TwinCAT 3 L1 bundle via native IR -> ST AST."""
    active_binding = binding if binding is not None else getattr(ws, "active_binding", None)
    ir = extract_af_ir(ws)
    emitted = emit_codesys_from_ir(ws, ir, binding=active_binding)

    duts = emitted["duts"]
    gvls = emitted["gvls"]
    pous = emitted["pous"]

    files: dict[str, str] = {}
    check_files: dict[str, str] = {}
    block_groups: dict[str, str] = {}
    plcproj_includes: list[str] = []

    for dut in sorted(duts, key=lambda d: d.name):
        folder = _safe_folder(dut.folder)
        rel = f"DUTs/{folder}/{dut.name}.TcDUT"
        files[f"{TWINCAT_ROOT}/{rel}"] = _tc_dut_xml(dut)
        check_files[f"generated/codesys/dut/{folder}/{dut.name}.st"] = render_dut_st(dut)
        block_groups[dut.name] = folder
        plcproj_includes.append(rel)

    for gvl in sorted(gvls, key=lambda g: g.name):
        folder = _safe_folder(gvl.folder)
        rel = f"GVLs/{folder}/{gvl.name}.TcGVL"
        files[f"{TWINCAT_ROOT}/{rel}"] = _tc_gvl_xml(gvl)
        check_files[f"generated/codesys/gvl/{folder}/{gvl.name}.st"] = render_gvl_st(gvl)
        block_groups[gvl.name] = folder
        plcproj_includes.append(rel)

    for pou in sorted(pous, key=lambda p: p.name):
        folder = _safe_folder(pou.folder)
        rel = f"POUs/{folder}/{pou.name}.TcPOU"
        files[f"{TWINCAT_ROOT}/{rel}"] = _tc_pou_xml(pou)
        check_files[f"generated/codesys/pou/{folder}/{pou.name}.st"] = render_pou_st(pou)
        block_groups[pou.name] = folder
        plcproj_includes.append(rel)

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
    for task in task_list:
        tname = str(task.get("name") or "Task_Main")
        rel = f"Tasks/{tname}.TcTTO"
        files[f"{TWINCAT_ROOT}/{rel}"] = _tc_task_xml(task)
        plcproj_includes.append(rel)

    safe_cell = re.sub(r"[^A-Za-z0-9_-]+", "_", ws.cell.name).strip("_") or "openControl"
    files[f"{TWINCAT_ROOT}/{safe_cell}.plcproj"] = _plcproj_xml(safe_cell, plcproj_includes)
    files[f"{TWINCAT_ROOT}/alarms.csv"] = emitted["alarms_csv"]
    files[f"{TWINCAT_ROOT}/alarms.json"] = emitted["alarms_json"]
    files[f"{TWINCAT_ROOT}/signals.csv"] = emitted["signals_csv"]

    cds_source_map = emitted["build_source_map"](check_files)
    source_map = {
        **cds_source_map,
        "entries": [
            {
                **entry,
                "st_file": str(entry.get("st_file", "")).replace("generated/codesys/pou/", f"{TWINCAT_ROOT}/POUs/", 1).replace(".st", ".TcPOU"),
            }
            for entry in cds_source_map.get("entries", [])
        ],
    }
    files[f"{TWINCAT_ROOT}/source-map.json"] = json.dumps(source_map, ensure_ascii=False, indent=2) + "\n"

    # Run static checks against the underlying ST & structure
    check_files["generated/codesys/project.xml"] = emit_tc6_xml(ws.cell.name, duts, gvls, pous, tasks=task_list)
    check_files["generated/codesys/codesys-tasks.json"] = json.dumps({"tasks": task_list}, ensure_ascii=False)
    check_files["generated/codesys/block-groups.json"] = json.dumps(block_groups, ensure_ascii=False)
    violations = lint_codesys(check_files, block_groups, cds_source_map)
    lint_report = {
        "target": "beckhoff_twincat3",
        "vendor": "Beckhoff",
        "delivery_level": "L1",
        "rules_checked": sorted(RULES),
        "passed": len(violations) == 0,
        "violations": violations,
    }
    files[f"{TWINCAT_ROOT}/lint-report.json"] = json.dumps(lint_report, ensure_ascii=False, indent=2) + "\n"
    if violations:
        raise SpecError(
            "生成的 Beckhoff TwinCAT 3 工程不符合 AF 结构门禁: "
            + "; ".join(f"{v['rule']} {v['where']}: {v['message']}" for v in violations[:10]),
            code="twincat3_af_structure",
        )

    full_st = verify_full_st_bundle(check_files)
    if not full_st["passed"]:
        raise SpecError(
            "TwinCAT 3 全量 ST 静态校验失败: " + "; ".join(full_st["errors"][:8]),
            code="twincat3_st_static",
        )

    # Validate XML well-formedness across every emitted .TcDUT/.TcGVL/.TcPOU/.TcTTO/.plcproj
    xml_checked = 0
    for rel_path, content in files.items():
        if rel_path.endswith((".TcDUT", ".TcGVL", ".TcPOU", ".TcTTO", ".plcproj")):
            ET.fromstring(content)
            xml_checked += 1

    file_hashes = {path: _sha256(content) for path, content in sorted(files.items())}
    manifest = {
        "schema": "opencontrol-manifest/1",
        "brand": "openControl",
        "target": "beckhoff_twincat3",
        "vendor": "Beckhoff",
        "delivery_level": "L1",
        "emitter": "native_ir_st_ast",
        **({"binding_id": active_binding.binding_id} if active_binding is not None else {}),
        "ide_compiled": False,
        "import_hint": f"在 Beckhoff TwinCAT 3 (TcXaeShell) 中通过 Add Existing Item 导入 generated/twincat3/{safe_cell}.plcproj，并将 AT %I*/%Q* 链接到 EtherCAT PDO。",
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
            "xml_well_formed_count": xml_checked,
            "full_st_static": full_st,
        },
        "files": file_hashes,
    }
    files[f"{TWINCAT_ROOT}/manifest.json"] = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    return {
        "files": dict(sorted(files.items())),
        "manifest": manifest,
        "alarms": emitted["alarms"],
        "source_map": source_map,
        "lint_report": lint_report,
    }


def generate(model: Execution) -> dict[str, Any]:
    return compile_workspace(Workspace.from_files(dict(model.files)))
