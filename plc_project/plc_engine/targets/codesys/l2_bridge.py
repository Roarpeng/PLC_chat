"""CODESYS V3.5 Scripting Engine L2 native compilation & .projectarchive bridge."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from plc_engine.af.station.spec import SpecError

_SCRIPT_TEMPLATE_PATH = (
    Path(__file__).resolve().parents[3]
    / "industrial"
    / "codesys_script_cli"
    / "build_projectarchive.py"
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _env_codesys_allowlist() -> list[Path]:
    paths: list[Path] = []
    for env_name in ("CODESYS_CLI_EXE", "OPENCONTROL_CODESYS_EXE"):
        raw = os.getenv(env_name, "").strip()
        if not raw:
            continue
        for item in raw.split(";"):
            cleaned = item.strip()
            if cleaned:
                paths.append(Path(cleaned))
    return paths


def _standard_codesys_installs() -> list[Path]:
    candidates: list[Path] = []
    pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    for folder in sorted(pf.glob("CODESYS 3.5*"), reverse=True):
        candidates.append(folder / "CODESYS" / "Common" / "CODESYS.exe")
    pf86 = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    for folder in sorted(pf86.glob("CODESYS 3.5*"), reverse=True):
        candidates.append(folder / "CODESYS" / "Common" / "CODESYS.exe")
    return candidates


def _norm_path_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def validate_codesys_exe(explicit_exe: str | None) -> Path | None:
    """Reject arbitrary client-supplied codesys_exe; allow only server-detected or allowlisted paths."""
    if not explicit_exe or not explicit_exe.strip():
        return None
    requested = Path(explicit_exe.strip())
    approved = {_norm_path_key(p) for p in (*_env_codesys_allowlist(), *_standard_codesys_installs())}
    if _norm_path_key(requested) not in approved:
        raise SpecError(
            f"不允许的 codesys_exe 路径 {explicit_exe!r}：仅允许服务端检测路径或 CODESYS_CLI_EXE 白名单路径",
            code="unapproved_codesys_exe",
        )
    return requested


def detect_codesys_cli(explicit_exe: str | None = None) -> dict[str, Any]:
    """Detect local CODESYS.exe CLI availability without fabricating installation status."""
    candidates: list[tuple[Path, str]] = []
    if explicit_exe and explicit_exe.strip():
        candidates.append((Path(explicit_exe.strip()), "explicit"))
    for path in _env_codesys_allowlist():
        candidates.append((path, "env"))
    for path in _standard_codesys_installs():
        candidates.append((path, "standard_install"))

    for path, source in candidates:
        if path.is_file():
            return {
                "available": True,
                "executable": str(path),
                "source": source,
                "reason": "",
            }
    return {
        "available": False,
        "executable": "",
        "source": "",
        "reason": "未在本机检测到 CODESYS V3.5 (CODESYS.exe)，可先导出 L1 PLCopenXML 并生成打包脚本",
    }


def _safe_raw_path(path: Path) -> str:
    text = str(path)
    if '"""' in text or "\n" in text or "\r" in text or text.endswith("\\"):
        raise SpecError(f"非法的脚本路径字符: {text!r}", code="invalid_script_path")
    return text


def render_codesys_script(
    tc6_xml_path: Path,
    project_path: Path,
    archive_path: Path,
    receipt_path: Path,
    *,
    device_name: str = "CODESYS Control Win V3 x64",
) -> str:
    """Render build_projectarchive.py with validated paths and JSON-escaped DEVICE_NAME."""
    rendered = (
        _SCRIPT_TEMPLATE_PATH.read_text(encoding="utf-8")
        .replace("__TC6_XML__", _safe_raw_path(tc6_xml_path))
        .replace("__PROJECT_PATH__", _safe_raw_path(project_path))
        .replace("__ARCHIVE_PATH__", _safe_raw_path(archive_path))
        .replace("__RECEIPT_PATH__", _safe_raw_path(receipt_path))
    )
    escaped_device = json.dumps(device_name)
    raw_device = 'r"""__DEVICE_NAME__"""'
    if raw_device in rendered:
        rendered = rendered.replace(raw_device, escaped_device)
    else:
        rendered = rendered.replace("__DEVICE_NAME__", escaped_device)
    return rendered


def run_codesys_l2_compile(
    ws: Any,
    output_dir: Path,
    *,
    binding: Any = None,
    codesys_exe: str | None = None,
    profile: str = "",
    timeout_s: int = 300,
    runner: Any = subprocess.run,
) -> dict[str, Any]:
    """Generate L1 bundle and invoke CODESYS Scripting Engine for L2 .projectarchive output."""
    from plc_engine.targets import codesys

    out_root = Path(output_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    bundle = codesys.compile_workspace(ws, binding=binding)
    for rel_path, content in bundle["files"].items():
        dest = out_root / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8", newline="\n")

    tc6_xml_path = out_root / "generated" / "codesys" / "project.xml"
    l2_dir = out_root / "l2"
    l2_dir.mkdir(parents=True, exist_ok=True)
    safe_cell = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in ws.cell.name) or "openControl"
    project_path = l2_dir / f"{safe_cell}.project"
    archive_path = l2_dir / f"{safe_cell}.projectarchive"
    receipt_path = l2_dir / "receipt.json"
    script_path = l2_dir / "build_projectarchive.py"

    device_name = "CODESYS Control Win V3 x64"
    if binding is not None and getattr(binding, "display_name", ""):
        device_name = str(binding.display_name)
    script_path.write_text(
        render_codesys_script(
            tc6_xml_path,
            project_path,
            archive_path,
            receipt_path,
            device_name=device_name,
        ),
        encoding="utf-8",
        newline="\n",
    )

    probe = detect_codesys_cli(codesys_exe)
    if not probe["available"]:
        return {
            "ok": False,
            "delivery_level": "L1",
            "ide_compiled": False,
            "code": "codesys_cli_unavailable",
            "reason": probe["reason"],
            "script_path": str(script_path),
            "tc6_xml_path": str(tc6_xml_path),
            "l1_manifest": bundle["manifest"],
        }

    cmd = [probe["executable"], "--noUI"]
    if profile.strip():
        cmd.append(f"--profile={profile.strip()}")
    cmd.append(f"--runscript={script_path}")

    proc = runner(cmd, capture_output=True, text=True, timeout=timeout_s, check=False)
    receipt: dict[str, Any] = {}
    if receipt_path.is_file():
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))

    error_count = int(receipt.get("error_count", 0 if proc.returncode == 0 else 1))
    warning_count = int(receipt.get("warning_count", 0))
    ok = bool(proc.returncode == 0 and error_count == 0 and archive_path.is_file())
    return {
        "ok": ok,
        "delivery_level": "L2" if ok else "L1",
        "ide_compiled": ok,
        "code": "ok" if ok else "codesys_l2_compile_failed",
        "reason": "" if ok else ("; ".join(receipt.get("errors") or []) or proc.stderr or "CODESYS CLI 编译未生成 .projectarchive"),
        "executable": probe["executable"],
        "script_path": str(script_path),
        "project_path": str(project_path) if project_path.is_file() else "",
        "archive_path": str(archive_path) if archive_path.is_file() else "",
        "archive_sha256": _sha256_file(archive_path) if archive_path.is_file() else "",
        "error_count": error_count,
        "warning_count": warning_count,
        "messages": receipt.get("messages") or [],
        "l1_manifest": bundle["manifest"],
    }
