"""Deep verification for CODESYS V3.5 L1 bundles: TC6 cross-references + real IronPLC probe."""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from xml.etree import ElementTree as ET

from .tc6_xml import TC6_NS

_STD_IEC_FBS = frozenset({
    "TON", "TOF", "TP", "CTU", "CTD", "CTUD", "R_TRIG", "F_TRIG",
})
_IRONPLC_BIN = Path(__file__).resolve().parents[3] / ".devctl/ironplc-0.241.0/bin/ironplcc.exe"
_IRONPLC_SHA256 = "2dd5fde06e65e216fa5fb677c42b427ebc91a3cceb15b61c008b3e0ff35d599a"


def verify_tc6_cross_refs(xml_text: str) -> dict[str, Any]:
    """Verify uniqueness and referential integrity across DUTs, GVLs, POUs, tasks, and folders."""
    errors: list[str] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        return {"passed": False, "errors": [f"XML 解析失败: {exc}"]}

    ns = {"tc6": TC6_NS}
    duts = [el.attrib.get("name", "") for el in root.findall("tc6:types/tc6:dataTypes/tc6:dataType", ns)]
    pous_el = root.findall("tc6:types/tc6:pous/tc6:pou", ns)
    pous = [el.attrib.get("name", "") for el in pous_el]
    pou_types = {el.attrib.get("name", ""): el.attrib.get("pouType", "") for el in pous_el}
    gvls = [
        el.attrib.get("name", "")
        for el in root.findall(
            "tc6:instances/tc6:configurations/tc6:configuration/tc6:resource/tc6:globalVars",
            ns,
        )
    ]

    for label, names in (("dataType", duts), ("pou", pous), ("globalVars", gvls)):
        if len(names) != len(set(names)):
            errors.append(f"重复定义的 {label} 名称")

    known_types = set(duts) | set(pous) | _STD_IEC_FBS
    for derived in root.findall(".//tc6:derived", ns):
        ref = derived.attrib.get("name", "")
        if ref not in known_types:
            errors.append(f"悬空 derived 类型引用: {ref}")

    for inst in root.findall(
        "tc6:instances/tc6:configurations/tc6:configuration/tc6:resource/tc6:task/tc6:pouInstance",
        ns,
    ):
        tname = inst.attrib.get("typeName", "")
        if pou_types.get(tname) != "program":
            errors.append(f"任务引用了非 PROGRAM 类型的 POU: {tname}")

    all_objects = set(duts) | set(pous) | set(gvls)
    for elem in root.iter():
        local_tag = elem.tag.rsplit("}", 1)[-1]
        if local_tag == "Object":
            oname = elem.attrib.get("Name", "")
            if oname not in all_objects:
                errors.append(f"ProjectStructure 引用了不存在的对象: {oname}")

    return {
        "passed": len(errors) == 0,
        "dut_count": len(duts),
        "gvl_count": len(gvls),
        "pou_count": len(pous),
        "errors": errors,
    }


def verify_core_st_with_ironplc(files: dict[str, str]) -> dict[str, Any]:
    """Run real ironplcc.exe compilation on a pure IEC 61131-3 subset generated from the bundle."""
    if not _IRONPLC_BIN.is_file():
        return {"checked": False, "passed": False, "reason": "未检测到本机 ironplcc.exe，跳过第三方编译检查"}
    if hashlib.sha256(_IRONPLC_BIN.read_bytes()).hexdigest() != _IRONPLC_SHA256:
        return {"checked": False, "passed": False, "reason": "ironplcc.exe 哈希不匹配，拒绝执行"}

    # Actually compile real generated pure IEC 61131-3 helper POUs emitted in this bundle!
    helper_parts: list[str] = []
    for rel in sorted(files):
        if rel.endswith("/AF_ReadSysTime.st") or rel.endswith("/AF_DiffTime.st"):
            helper_parts.append(files[rel])
    if not helper_parts:
        return {"checked": False, "passed": False, "reason": "产物中未找到纯 IEC 61131-3 辅助函数"}
    ansi_re = __import__("re").compile(r"\x1b\[[0-9;]*m")
    # Convert // comments to IEC (* ... *) only in the temporary probe file so strict Ed.2 parsers pass.
    def _to_iec_comments(text: str) -> str:
        lines = []
        for ln in text.splitlines():
            if "//" in ln:
                code, _, cmt = ln.partition("//")
                lines.append(f"{code}(* {cmt.strip()} *)")
            else:
                lines.append(ln)
        return "\n".join(lines)

    harness = "\n".join([
        *[_to_iec_comments(part) for part in helper_parts],
        "PROGRAM OpenControlVerify",
        "VAR",
        "    dtNow : DT := DT#1970-01-01-00:00:00;",
        "    tDiff : TIME := T#0ms;",
        "END_VAR",
        "dtNow := AF_ReadSysTime();",
        "tDiff := AF_DiffTime(in1 := dtNow, in2 := dtNow);",
        "END_PROGRAM",
        "CONFIGURATION VerifyCfg",
        "RESOURCE VerifyRes ON PLC",
        "TASK Task_Main(INTERVAL := T#10ms, PRIORITY := 10);",
        "PROGRAM MainInst WITH Task_Main : OpenControlVerify;",
        "END_RESOURCE",
        "END_CONFIGURATION",
        "",
    ])
    with TemporaryDirectory(prefix="oc-iron-") as tmp:
        root = Path(tmp)
        src = root / "verify.st"
        out = root / "verify.iplc"
        src.write_text(harness, encoding="utf-8")
        try:
            proc = subprocess.run(
                [str(_IRONPLC_BIN), "compile", "-o", str(out), str(src)],
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=12,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {"checked": False, "passed": False, "reason": f"ironplcc 执行失败: {exc}"}
        if proc.returncode != 0:
            raw_msg = ansi_re.sub("", proc.stderr or proc.stdout or "编译失败")
            # Normalize temporary directory path so manifest.json stays byte-for-byte deterministic!
            raw_msg = raw_msg.replace(str(src), "verify.st").replace(f"\\\\?\\{src}", "verify.st")
            return {
                "checked": True,
                "passed": False,
                "version": "0.241.0",
                "scope": "Real generated AF_ReadSysTime.st + AF_DiffTime.st + Task_Main",
                "reason": raw_msg.strip()[:400],
            }
    return {
        "checked": True,
        "passed": True,
        "version": "0.241.0",
        "scope": "Real generated AF_ReadSysTime.st + AF_DiffTime.st + Task_Main",
        "reason": "",
    }
