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
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from agents.plc.tia.openness_cli import openness_cli
from plc_engine.targets import compile_workspace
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


def write_obs(compiled: dict, output: Path) -> list[Path]:
    """Write every OB of the compile result as its own XML file, in the order of the manifest."""
    folder = output / "ob"
    folder.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for ob in compiled["manifest"]["obs"]:
        path = folder / f"{ob['name']}.xml"
        path.write_text(compiled["files"][ob["file"]], encoding="utf-8")
        paths.append(path)
    if any(";" in str(path) for path in paths):
        # 命令行用分号分隔多个 OB 文件
        raise ValueError(f"输出目录的路径里不能有分号：{folder}")
    return paths


def _stage_failure(result: dict) -> str:
    """Message of the first failed native stage. ``organize`` has no overall error; it records failures per block."""
    failed = next((stage for stage in result.get("stages", []) if not stage.get("ok")), {})
    failed_result = failed.get("result") or {}
    failure = failed_result.get("error") or {}
    if not failure and failed_result.get("moved"):
        failure = {"message": "; ".join(
            f"{item['block']} → {item['group']}: {item.get('error')}"
            for item in failed_result["moved"] if not item.get("ok")
        )}
    return f"{failed.get('stage', '原生构建')}阶段失败：{failure.get('message') or result.get('error') or failure}"


#: TIA V19 拒绝创建“工程目录 + 工程名”超过这么多字符的工程（2026-12-05 实测，Projects.Create 的原话）。
TIA_PROJECT_PATH_LIMIT = 143


def build(workspace: Path, output: Path, name: str, timeout_s: int = 900) -> dict:
    output = output.resolve()
    project_dir = output / name
    if len(str(project_dir)) > TIA_PROJECT_PATH_LIMIT:
        # 到博途里才会被 Projects.Create 拒绝，错误还埋在嵌套结果里；这里先报清楚。
        raise ValueError(
            f"TIA 工程路径超过 {TIA_PROJECT_PATH_LIMIT} 个字符（{len(str(project_dir))}）：{project_dir}；请换更短的输出目录"
        )
    if project_dir.exists():
        raise FileExistsError(f"目标工程已存在，请换一个名称或目录：{project_dir}")
    ws = Workspace(workspace)
    compiled = compile_workspace(ws)
    profile = ws.effective_profile()

    output.mkdir(parents=True, exist_ok=True)
    source = output / f"{name}.scl"
    source.write_bytes(native_source_bytes(compiled["files"]))
    obs = write_obs(compiled, output)
    expected_obs = {ob["name"]: ob["number"] for ob in compiled["manifest"]["obs"]}
    tag_table_path: Path | None = None
    tag_rel = compiled["manifest"].get("af", {}).get("tag_table")
    if tag_rel and tag_rel in compiled["files"]:
        tag_table_path = output / "PLC_IO.xml"
        tag_table_path.write_text(compiled["files"][tag_rel], encoding="utf-8")
    group_map_path = output / "block-groups.json"
    group_map_path.write_text(compiled["files"]["generated/block-groups.json"], encoding="utf-8")

    receipt: dict = {
        "scope": "Automation Framework V3.0 (Unit / EM / CM, [uu][ee][t])",
        "cell": ws.cell.name,
        "tia_version": profile["tia_version"],
        "cpu": profile["cpu_type_id"],
        "spec_hash": ws.spec_hash(),
        "io_binding": compiled["manifest"]["io_binding"],
        "runtime": "not_executed",
        "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "ob_sha256": {path.stem: hashlib.sha256(path.read_bytes()).hexdigest() for path in obs},
        "expected_types": list(compiled["manifest"]["types"]),
        "expected_obs": expected_obs,
        "ok": False,
    }
    before = _tia_portal_pids()
    try:
        cli_args = [
            "build-offline-project", "--dir", str(output), "--name", name,
            "--type-id", profile["cpu_type_id"], "--scl", str(source), "--ob", ";".join(str(path) for path in obs),
            "--group-map", str(group_map_path),
            "--archive-dir", str(output / "archive"),
        ]
        if tag_table_path is not None:
            cli_args += ["--tag-table", str(tag_table_path)]
        result = openness_cli(*cli_args, timeout_s=timeout_s)
        receipt["native"] = result
        receipt["ok"] = bool(result.get("ok"))
        stages = {stage["stage"]: stage.get("result") or {} for stage in result.get("stages", [])}
        compile_stage = stages.get("compile", {})
        receipt["compile"] = {key: compile_stage.get(key) for key in
                              ("state", "errorCount", "warningCount", "messages")}
        # 列块命令只列 OB、FB、FC、DB，不列 PLC 数据类型，所以数据类型不进这份清单
        program_blocks = sorted(set(compiled["manifest"]["blocks"]) - set(compiled["manifest"]["types"]) | set(expected_obs))
        receipt["expected_program_blocks"] = program_blocks
        if not receipt["ok"]:
            receipt["error"] = _stage_failure(result)
        else:
            listing = stages.get("blocks", {})
            actual = sorted(block["name"] for block in listing.get("blocks", []))
            receipt["missing_blocks"] = sorted(set(program_blocks) - set(actual))
            numbers = {block["name"]: block.get("number") for block in listing.get("blocks", [])}
            receipt["ob_numbers"] = {name: numbers.get(name) for name in expected_obs}
            receipt["wrong_ob_numbers"] = {
                name: {"expected": number, "actual": numbers.get(name)}
                for name, number in expected_obs.items() if name in numbers and numbers[name] != number
            }
        if receipt.get("missing_blocks"):
            receipt["ok"] = False
            receipt["error"] = f"重开工程缺少预期的块：{receipt['missing_blocks']}"
        elif receipt.get("wrong_ob_numbers"):
            receipt["ok"] = False
            receipt["error"] = f"重开工程的 OB 编号和 Automation Framework 的规则不一致：{receipt['wrong_ob_numbers']}"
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
    profile = ws.effective_profile()
    source = output / f"{name}.scl"
    source.write_text(native_source(compiled["files"]), encoding="utf-8-sig")
    obs = write_obs(compiled, output)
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
        for ob in obs:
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
