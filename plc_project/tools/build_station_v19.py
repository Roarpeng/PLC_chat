"""Compile a station workspace and build it into a new, offline TIA V19 project through the Openness CLI.

Creates a fresh project every run and refuses to overwrite an existing one. Every native stage
is recorded in the receipt; ``ok`` is true only when TIA reports zero errors and the reopened
project contains every generated block.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from agents.plc.tia.openness_cli import openness_cli
from gateway.app.services.plc.tia_delivery import _render_ob_xml
from plc_engine.af.station.build import compile_workspace
from plc_engine.af.station.emit import UDT_BLOCKS
from plc_engine.af.station.spec import Workspace


def _tia_portal_pids() -> set[int]:
    listing = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq Siemens.Automation.Portal.exe", "/FO", "CSV", "/NH"],
        capture_output=True, text=True, errors="replace", check=False,
    ).stdout
    pids: set[int] = set()
    for line in listing.splitlines():
        parts = line.split('","')
        if len(parts) > 1 and parts[1].isdigit():
            pids.add(int(parts[1]))
    return pids


def _stop_orphans(before: set[int]) -> list[int]:
    """End TIA instances that appeared since ``before`` and outlived the bridge that launched them.

    Instances the user had open before the build started are never touched. A TIA that is shutting
    down normally gets a moment to finish on its own first.
    """
    def leftover() -> set[int]:
        return _tia_portal_pids() - before

    for _ in range(20):
        if not leftover():
            return []
        time.sleep(1)
    stopped = sorted(leftover())
    for pid in stopped:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, check=False)
    return stopped


def native_source(files: dict[str, str]) -> str:
    """All generated SCL as one external source. File name prefixes carry the dependency order."""
    return "\n".join(text.rstrip("\n") + "\n" for name, text in sorted(files.items()) if "/scl/" in name)


def native_source_bytes(files: dict[str, str]) -> bytes:
    """Use the same BOM and platform newline bytes for previews and native receipts."""
    return native_source(files).replace("\n", os.linesep).encode("utf-8-sig")


def ob1_xml(title: str, tia_version: str) -> str:
    xml = _render_ob_xml(
        ob_name="Main", ob_number=1, secondary_type="ProgramCycle",
        call_db="FB_AF_Main_DB", title=title, tia_version=tia_version,
    )
    # 新建工程只带 en-US 一种语言，其它语言项导入时会出问题
    return re.sub(
        r"<MultilingualTextItem\b[^>]*>.*?</MultilingualTextItem>",
        lambda match: match.group() if "<Culture>en-US</Culture>" in match.group() else "",
        xml, flags=re.DOTALL,
    )


def build(workspace: Path, output: Path, name: str, timeout_s: int = 900) -> dict:
    output = output.resolve()
    project_dir = output / name
    if project_dir.exists():
        raise FileExistsError(f"目标工程已存在，请换一个名称或目录：{project_dir}")
    ws = Workspace(workspace)
    compiled = compile_workspace(ws)
    profile = ws.cell.profile

    output.mkdir(parents=True, exist_ok=True)
    source = output / f"{name}.scl"
    source.write_bytes(native_source_bytes(compiled["files"]))
    ob = output / "OB1.xml"
    ob.write_text(ob1_xml(ws.cell.title or ws.cell.name, profile["tia_version"]), encoding="utf-8")

    receipt: dict = {
        "scope": "AF three-layer station program, symbolic IO (no addresses bound)",
        "cell": ws.cell.name,
        "tia_version": profile["tia_version"],
        "cpu": profile["cpu_type_id"],
        "spec_hash": ws.spec_hash(),
        "io_binding": "pending",
        "runtime": "not_executed",
        "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "ob_sha256": hashlib.sha256(ob.read_bytes()).hexdigest(),
        "expected_types": list(UDT_BLOCKS),
        "ok": False,
    }
    before = _tia_portal_pids()
    try:
        result = openness_cli(
            "build-offline-project", "--dir", str(output), "--name", name,
            "--type-id", profile["cpu_type_id"], "--scl", str(source), "--ob", str(ob),
            "--archive-dir", str(output / "archive"), timeout_s=timeout_s,
        )
        receipt["native"] = result
        receipt["ok"] = bool(result.get("ok"))
        stages = {stage["stage"]: stage.get("result") or {} for stage in result.get("stages", [])}
        compile_stage = stages.get("compile", {})
        receipt["compile"] = {key: compile_stage.get(key) for key in
                              ("state", "errorCount", "warningCount", "messages")}
        # 列块命令只列 OB、FB、FC、DB，不列 PLC 数据类型，所以数据类型不进这份清单
        program_blocks = sorted(set(compiled["manifest"]["blocks"]) - set(UDT_BLOCKS) | {"Main"})
        receipt["expected_program_blocks"] = program_blocks
        if not receipt["ok"]:
            failed = next((stage for stage in result.get("stages", []) if not stage.get("ok")), {})
            failure = (failed.get("result") or {}).get("error") or {}
            receipt["error"] = f"{failed.get('stage', '原生构建')}阶段失败：{failure.get('message') or result.get('error') or failure}"
        else:
            listing = stages.get("blocks", {})
            actual = sorted(block["name"] for block in listing.get("blocks", []))
            receipt["missing_blocks"] = sorted(set(program_blocks) - set(actual))
        if receipt.get("missing_blocks"):
            receipt["ok"] = False
            receipt["error"] = f"重开工程缺少预期的块：{receipt['missing_blocks']}"
        archive = output / "archive" / f"{name}.zap19"
        if receipt["ok"] and archive.is_file():
            receipt["project"] = str(project_dir / f"{name}.ap19")
            receipt["archive"] = str(archive)
            receipt["archive_sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
        elif receipt["ok"]:
            receipt["ok"] = False
            receipt["error"] = "原生各阶段都成功，但找不到归档文件"
        if receipt["ok"]:
            # 数据类型不出现在块清单里。重开后再编译一次，0 错才能证明它们确实随归档保存了
            again = openness_cli("compile-plc", "--project", receipt["project"], timeout_s=timeout_s)
            after = again.get("compile") or {}
            receipt["compile_after_reopen"] = {key: after.get(key) for key in
                                               ("state", "errorCount", "warningCount", "messages")}
            if after.get("errorCount") != 0:
                receipt["ok"] = False
                receipt["error"] = f"重开后再次编译有错误，PLC 数据类型可能没有随归档保存：{receipt['compile_after_reopen']}"
    except Exception as exc:  # noqa: BLE001  - Openness 的任何失败都要落进回执，而不是只留在终端
        receipt["error"] = f"{type(exc).__name__}: {exc}"
    receipt["tia_instances_stopped"] = _stop_orphans(before)
    (output / "native-receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    return receipt


def _stop_session(session: Any, project: str) -> None:
    """Close the project and end the resident serve process so no TIA instance is left holding it."""
    # 关工程是尽力而为：失败也要接着停进程，所以任何异常都吞掉
    closed = False
    try:
        closed = bool(session._post("/close", {"project": project}, timeout_s=120.0).get("ok"))
    except Exception:  # noqa: BLE001
        closed = False
    proc = getattr(session, "_session_proc", None)
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except Exception:  # noqa: BLE001  - 收尾路径，停不掉就强杀
            proc.kill()
    if not closed:
        print("warn: /close 没有确认成功，工程可能没有正常保存关闭", file=sys.stderr)


def diagnose(workspace: Path, output: Path, name: str, timeout_s: int = 900) -> list[dict]:
    """Import the source through the resident session and return the structured compile errors.

    ``build-offline-project`` only reports error counts, and V19 does not let Openness compile a
    single block. ``/fast-writeback`` runs a full compile and flattens the compiler message tree
    into block, line and description. The project is created once and reused across iterations.
    """
    from gateway.app.services.plc import openness_session as session

    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    ws = Workspace(workspace)
    compiled = compile_workspace(ws)
    profile = ws.cell.profile
    source = output / f"{name}.scl"
    source.write_text(native_source(compiled["files"]), encoding="utf-8-sig")
    ob = output / "OB1.xml"
    ob.write_text(ob1_xml(ws.cell.title or ws.cell.name, profile["tia_version"]), encoding="utf-8")
    project = str(output / name / f"{name}.ap19")

    if not Path(project).exists():
        # 一次性命令会自己开关工程，必须赶在常驻会话启动之前做完
        created = openness_cli("create-project", "--dir", str(output), "--name", name, timeout_s=timeout_s)
        if not created.get("ok"):
            raise RuntimeError(f"create-project 失败: {created}")
        device = openness_cli(
            "create-device", "--project", project, "--type-id", profile["cpu_type_id"],
            "--name", "AcceptancePLC", timeout_s=timeout_s,
        )
        if not device.get("ok"):
            raise RuntimeError(f"create-device 失败: {device}")
        imported = openness_cli("import-xml", "--project", project, "--xml", str(ob), "--kind", "block", timeout_s=timeout_s)
        if not imported.get("ok"):
            raise RuntimeError(f"import-xml 失败: {imported}")

    before = _tia_portal_pids()
    try:
        if not session.ensure_session_running():
            raise RuntimeError("常驻 Openness 会话没有启动")
        opened = session.ensure_project_open(project)
        if not opened.get("ok"):
            raise RuntimeError(f"打开工程失败: {opened}")
        result = session.fast_writeback({
            "scl": str(source), "interfaceChanged": True, "hasUdtOrGlobalDbChange": True,
            "blockNames": compiled["manifest"]["blocks"],
        }, timeout_s=float(timeout_s))
        errors = result.get("errors") or []
        if errors:
            # 编译消息不带块名。对每个块单独做增量编译，把消息对应到块上
            errors = []
            for block in compiled["manifest"]["blocks"]:
                alone = session.fast_writeback({
                    "scl": str(source), "interfaceChanged": False, "hasUdtOrGlobalDbChange": False,
                    "blockNames": [block],
                }, timeout_s=float(timeout_s))
                errors += [dict(item, blockName=block) for item in alone.get("errors") or []]
    finally:
        _stop_session(session, project)
        _stop_orphans(before)

    picked = [{key: item.get(key) for key in ("blockName", "networkOrLine", "tiaDescription")} for item in errors]
    if not picked and not result.get("ok"):
        picked = [{"blockName": "", "networkOrLine": "",
                   "tiaDescription": json.dumps(result.get("error") or result, ensure_ascii=False)[:1200]}]
    return picked


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="输出目录，里面会新建与工程同名的子目录")
    parser.add_argument("--name", required=True, help="工程名，只用字母、数字、下划线")
    parser.add_argument("--timeout-s", type=int, default=900)
    parser.add_argument("--diagnose", action="store_true", help="逐块编译并打印每个块的消息，用于定位编译错误")
    options = parser.parse_args()
    if options.diagnose:
        failures = diagnose(options.workspace, options.output, options.name, options.timeout_s)
        print(json.dumps(failures, ensure_ascii=False, indent=2))
        raise SystemExit(0 if not failures else 1)
    outcome = build(options.workspace, options.output, options.name, options.timeout_s)
    print(json.dumps({key: outcome.get(key) for key in
                      ("ok", "compile", "compile_after_reopen", "missing_blocks", "project", "error")},
                     ensure_ascii=False, indent=2))
    raise SystemExit(0 if outcome["ok"] else 1)
