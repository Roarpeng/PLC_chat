"""Standard CODESYS V3.5 L1 Automation Framework target backend.

Exports a vendor-neutral validated AF workspace as:
- PLCopen TC6 XML 2.01 (generated/codesys/project.xml)
- Pure IEC 61131-3 ST files arranged by AF folders (00_Global, 01_CentralFunctions, 02_Units, 99_Library)
- Task configuration (codesys-tasks.json), alarms, signals, source-map.json, lint-report.json, manifest.json

Delivery level: L1 (offline importable package; native .projectarchive compilation requires
a local CODESYS V3.5 IDE or future L2 Scripting Engine bridge).
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from plc_engine.af.station import build as af_build
from plc_engine.af.station.spec import SpecError, Workspace
from plc_engine.ir import extract_af_ir

from ..projection import Execution
from .lint import RULES, lint_codesys
from .tc6_xml import emit_tc6_xml
from .transpile import (
    render_dut_st,
    render_gvl_st,
    render_pou_st,
    transpile_af_to_codesys,
)
from .verify import verify_core_st_with_ironplc, verify_tc6_cross_refs

CODESYS_ROOT = "generated/codesys"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _safe_folder(folder: str) -> str:
    return "/".join(part for part in folder.split("/") if part)


def _remap_source_map(
    raw_source_map: dict[str, Any],
    scl_to_st: dict[str, str],
    st_contents: dict[str, str],
) -> dict[str, Any]:
    """Remap AF SCL source-map entries onto emitted CODESYS .st files."""
    entries: list[dict[str, Any]] = []
    for item in raw_source_map.get("entries", []):
        scl_file = item.get("scl_file", "")
        st_file = scl_to_st.get(scl_file, "")
        if not st_file or st_file not in st_contents:
            continue
        st_lines = st_contents[st_file].splitlines()
        raw_line = item.get("scl_line", 1)
        # Try step label anchor first when present (most reliable after header strip).
        step_no = item.get("step")
        matched_line = 0
        if isinstance(step_no, int):
            step_pat = re.compile(rf"^\s*{step_no}:\s*$")
            for idx, line in enumerate(st_lines, 1):
                if step_pat.match(line):
                    matched_line = idx
                    break
        if matched_line == 0:
            matched_line = min(max(1, int(raw_line or 1)), max(1, len(st_lines)))
        entries.append(
            {
                **{k: v for k, v in item.items() if k not in ("native_line",)},
                "st_file": st_file,
                "st_line": matched_line,
            }
        )
    return {
        "schema": "opencontrol-source-map/1",
        "target": "codesys_v3.5",
        "delivery_level": "L1",
        "spec_hash": raw_source_map.get("spec_hash", ""),
        "entries": entries,
    }


def compile_workspace(ws: Workspace) -> dict[str, Any]:
    """Compile a validated AF workspace into a CODESYS V3.5 L1 delivery bundle."""
    siemens_bundle = af_build.compile_workspace(ws)
    scl_files = {
        path: content
        for path, content in siemens_bundle["files"].items()
        if path.endswith(".scl")
    }
    siemens_groups = json.loads(siemens_bundle["files"]["generated/block-groups.json"])
    raw_source_map = json.loads(siemens_bundle["files"]["generated/source-map.json"])
    manifest_in = siemens_bundle["manifest"]

    duts, gvls, pous = transpile_af_to_codesys(
        scl_files=scl_files,
        block_groups=siemens_groups,
        units=manifest_in.get("units", []),
        signals=ws.cell.signals,
    )

    files: dict[str, str] = {}
    block_groups: dict[str, str] = {}
    scl_to_st: dict[str, str] = {}

    for dut in sorted(duts, key=lambda d: d.name):
        folder = _safe_folder(dut.folder)
        path = f"{CODESYS_ROOT}/dut/{folder}/{dut.name}.st"
        files[path] = render_dut_st(dut)
        block_groups[dut.name] = folder

    for gvl in sorted(gvls, key=lambda g: g.name):
        folder = _safe_folder(gvl.folder)
        path = f"{CODESYS_ROOT}/gvl/{folder}/{gvl.name}.st"
        files[path] = render_gvl_st(gvl)
        block_groups[gvl.name] = folder

    for pou in sorted(pous, key=lambda p: p.name):
        folder = _safe_folder(pou.folder)
        path = f"{CODESYS_ROOT}/pou/{folder}/{pou.name}.st"
        files[path] = render_pou_st(pou)
        block_groups[pou.name] = folder
        if pou.source_scl_file:
            scl_to_st[pou.source_scl_file] = path

    tasks = {
        "schema": "opencontrol-codesys-tasks/1",
        "target": "codesys_v3.5",
        "delivery_level": "L1",
        "tasks": [
            {
                "name": "Task_Main",
                "type": "cyclic",
                "interval": "T#10ms",
                "priority": 10,
                "pou_instance": "PRG_AF_Main",
                "startup_pou": "PRG_AF_Startup",
            }
        ],
    }
    files[f"{CODESYS_ROOT}/codesys-tasks.json"] = json.dumps(tasks, ensure_ascii=False, indent=2) + "\n"
    files[f"{CODESYS_ROOT}/block-groups.json"] = json.dumps(block_groups, ensure_ascii=False, indent=2) + "\n"
    files[f"{CODESYS_ROOT}/alarms.csv"] = siemens_bundle["files"]["generated/alarms.csv"]
    files[f"{CODESYS_ROOT}/alarms.json"] = siemens_bundle["files"]["generated/alarms.json"]
    files[f"{CODESYS_ROOT}/signals.csv"] = siemens_bundle["files"]["generated/signals.csv"]

    project_xml = emit_tc6_xml(ws.cell.name, duts, gvls, pous)
    files[f"{CODESYS_ROOT}/project.xml"] = project_xml

    source_map = _remap_source_map(raw_source_map, scl_to_st, files)
    files[f"{CODESYS_ROOT}/source-map.json"] = json.dumps(source_map, ensure_ascii=False, indent=2) + "\n"

    violations = lint_codesys(files, block_groups, source_map)
    lint_report = {
        "target": "codesys_v3.5",
        "delivery_level": "L1",
        "rules_checked": sorted(RULES),
        "passed": len(violations) == 0,
        "violations": violations,
    }
    files[f"{CODESYS_ROOT}/lint-report.json"] = json.dumps(lint_report, ensure_ascii=False, indent=2) + "\n"

    if violations:
        raise SpecError(
            "生成的 CODESYS V3.5 工程不符合 AF 结构门禁: "
            + "; ".join(f"{v['rule']} {v['where']}: {v['message']}" for v in violations[:10]),
            code="codesys_af_structure",
        )

    ir = extract_af_ir(ws)
    tc6_deep = verify_tc6_cross_refs(project_xml)
    ironplc = verify_core_st_with_ironplc(files)
    if not tc6_deep["passed"]:
        raise SpecError(
            "CODESYS PLCopen TC6 引用完整性校验失败: " + "; ".join(tc6_deep["errors"][:8]),
            code="codesys_tc6_refs",
        )
    warnings = [
        "AF_ReadSysTime 当前为 L1 占位函数（返回 DT#1970-01-01-00:00:00），L2 实机前请绑定 SysTimeRtc.SysTimeRtcHighResGet 或 CAA DTUtil。",
        "本包为 L1 离线可导入包，尚未在本机 CODESYS V3.5 IDE 内执行原生编译。",
    ]
    if ironplc.get("checked") and not ironplc.get("passed"):
        warnings.append(f"IronPLC 子集编译提示：{ironplc.get('reason', '')}")

    file_hashes = {path: _sha256(content) for path, content in sorted(files.items())}
    manifest = {
        "schema": "opencontrol-manifest/1",
        "brand": "openControl",
        "target": "codesys_v3.5",
        "delivery_level": "L1",
        "ide_compiled": False,
        "import_hint": "在 CODESYS V3.5 中新建 Standard Project，使用 Project -> Import PLCopenXML 导入 generated/codesys/project.xml。",
        "spec_hash": ws.spec_hash(),
        "ir_hash": ir.ir_hash(),
        "cell": ws.cell.name,
        "af_version": ws.cell.af_version,
        "duts": [d.name for d in sorted(duts, key=lambda x: x.name)],
        "gvls": [g.name for g in sorted(gvls, key=lambda x: x.name)],
        "pous": [p.name for p in sorted(pous, key=lambda x: x.name)],
        "tasks": tasks["tasks"],
        "alarms": len(siemens_bundle["alarms"]),
        "lint_passed": True,
        "warnings": warnings,
        "verification": {
            "tc6_deep": tc6_deep,
            "ironplc": ironplc,
        },
        "files": file_hashes,
    }
    files[f"{CODESYS_ROOT}/manifest.json"] = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"

    return {
        "files": dict(sorted(files.items())),
        "manifest": manifest,
        "alarms": siemens_bundle["alarms"],
        "source_map": source_map,
        "lint_report": lint_report,
    }


def generate(model: Execution) -> dict[str, Any]:
    """Projection adapter matching plc_engine.targets.siemens.generate(model)."""
    return compile_workspace(Workspace.from_files(dict(model.files)))


def build_to_workspace(ws: Workspace) -> dict[str, Any]:
    """Write CODESYS V3.5 L1 artifacts into <workspace>/generated/codesys."""
    result = compile_workspace(ws)
    target_dir = ws.root / CODESYS_ROOT
    target_dir.mkdir(parents=True, exist_ok=True)
    for rel_path, content in result["files"].items():
        out_path = ws.root / rel_path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(content, encoding="utf-8", newline="\n")
    return result["manifest"]
