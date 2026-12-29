"""CODESYS V3.5 Automation Framework structural lint (CDS-01 ~ CDS-10)."""
from __future__ import annotations

import re
from typing import Any
from xml.etree import ElementTree as ET

from .tc6_xml import TC6_NS

RULES: dict[str, str] = {
    "CDS-01": "零西门子方言残留（S7_Optimized_Access / TON_TIME / B#16# / RD_SYS_T / T_DIFF / DTL / DATA_BLOCK / .%X）",
    "CDS-02": "零 # 局部变量前缀与双引号块名泄漏",
    "CDS-03": "ST 语法块结构配对平衡（IF/CASE/FOR/WHILE/FUNCTION_BLOCK/PROGRAM/FUNCTION/STRUCT/TYPE）",
    "CDS-04": "物理地址 %I/%Q 仅允许出现在 GVL_IO、PRG_IoRead 与 PRG_IoWrite 中（AF-11 等价）",
    "CDS-05": "AF 分层目录齐全（00_Global / 01_CentralFunctions / 02_Units / 99_Library）",
    "CDS-06": "Task_Main / PRG_AF_Main / PRG_AF_Startup / PRG_IoRead / PRG_IoWrite 齐全且遵循首读尾写扫描契约",
    "CDS-07": "Sequence 块纯净：禁止引用 IoImage / GVL_IO / %I / %Q 或现场设备驱动实例（AF-02 等价）",
    "CDS-08": "安全边界隔离：标准程序禁止写入 DataFromSafety（AF-16 等价）",
    "CDS-09": "PLCopen TC6 XML 2.01 合法且包含 coordinateInfo / dataTypes / pous / configurations / ProjectStructure",
    "CDS-10": "source-map.json 指向有效生成的 .st 文件与合法行号",
}

_SIEMENS_LEAK_RE = re.compile(
    r"\b(S7_Optimized_Access|TON_TIME|TOF_TIME|TP_TIME|CTU_INT|RD_SYS_T|T_DIFF|DTL|DATA_BLOCK|ORGANIZATION_BLOCK|END_DATA_BLOCK|END_ORGANIZATION_BLOCK)\b"
    r"|B#16#|\.%X\d+\b"
)
_IO_ADDR_RE = re.compile(r"%[IQ][XBWD]?\d+(?:\.\d+)?", re.IGNORECASE)
_SAFETY_WRITE_RE = re.compile(r"\bDataFromSafety\.[A-Za-z0-9_.]+\s*:=")
_FIELD_DRIVER_RE = re.compile(
    r"\bFB_AF_(?:Actuator2Pos|Valve1Sol|Motor|ServoAxis|Dock|DigitalSensor|AnalogIn|ProcessDevice|ToolId|BatteryMon)\b"
)
_HASH_LOCAL_RE = re.compile(
    r"(?<!\bT)(?<!\bTIME)(?<!\bDT)(?<!\bDATE)(?<!\bTOD)(?<!\bWSTRING)(?<!\bSTRING)"
    r"(?<!\bBYTE)(?<!\bWORD)(?<!\bDWORD)(?<!\bLWORD)(?<!\bINT)(?<!\bDINT)(?<!\bLINT)"
    r"(?<!\bSINT)(?<!\bUSINT)(?<!\bUINT)(?<!\bUDINT)(?<!\bULINT)(?<!\bREAL)(?<!\bLREAL)"
    r"(?<!\bBOOL)(?<!\b16)(?<!\b8)(?<!\b2)#"
)
_QUOTED_BLOCK_RE = re.compile(r'"[A-Za-z_]\w*"')


def _strip_comments_and_strings(text: str) -> str:
    """Remove (* ... *) and // comments plus single/double-quoted literals for token-safe checks."""
    text = re.sub(r"\(\*.*?\*\)", " ", text, flags=re.DOTALL)
    out: list[str] = []
    for line in text.splitlines():
        i = 0
        in_single = False
        in_double = False
        cleaned: list[str] = []
        while i < len(line):
            ch = line[i]
            if ch == "'" and not in_double:
                in_single = not in_single
                cleaned.append(" ")
            elif ch == '"' and not in_single:
                in_double = not in_double
                cleaned.append(" ")
            elif ch == "/" and not in_single and not in_double and i + 1 < len(line) and line[i + 1] == "/":
                break
            elif in_single or in_double:
                cleaned.append(" ")
            else:
                cleaned.append(ch)
            i += 1
        out.append("".join(cleaned))
    return "\n".join(out)


def _strip_comments_keep_double_quotes(text: str) -> str:
    out: list[str] = []
    for line in text.splitlines():
        i = 0
        in_single = False
        cleaned: list[str] = []
        while i < len(line):
            ch = line[i]
            if ch == "'":
                in_single = not in_single
                cleaned.append(" ")
            elif ch == "/" and not in_single and i + 1 < len(line) and line[i + 1] == "/":
                break
            elif in_single:
                cleaned.append(" ")
            else:
                cleaned.append(ch)
            i += 1
        out.append("".join(cleaned))
    return "\n".join(out)


def _count_word(text: str, word: str) -> int:
    return len(re.findall(rf"\b{word}\b", text, re.IGNORECASE))


def lint_codesys(
    files: dict[str, str],
    block_groups: dict[str, str],
    source_map: dict[str, Any],
) -> list[dict[str, str]]:
    """Run CDS-01 ~ CDS-10 over generated CODESYS V3.5 L1 artifacts."""
    violations: list[dict[str, str]] = []

    def add(rule: str, where: str, message: str) -> None:
        violations.append({"rule": rule, "where": where, "message": message})

    st_files = {k: v for k, v in sorted(files.items()) if k.endswith(".st")}
    if not st_files:
        add("CDS-03", "generated/codesys", "未生成任何 .st 文件")

    for path, content in st_files.items():
        clean = _strip_comments_and_strings(content)
        no_comment = _strip_comments_keep_double_quotes(content)

        # CDS-01: Siemens dialect leaks
        leak = _SIEMENS_LEAK_RE.search(clean)
        if leak:
            add("CDS-01", path, f"残留西门子方言标记: {leak.group(0)}")

        # CDS-02: # prefixes and quoted block names (skip WSTRING#"..." literals)
        no_wstring = re.sub(r'WSTRING#"[^"]*"', " ", no_comment)
        if _HASH_LOCAL_RE.search(no_wstring):
            add("CDS-02", path, "残留西门子 # 局部变量前缀")
        if _QUOTED_BLOCK_RE.search(no_wstring):
            add("CDS-02", path, "残留西门子双引号块名引用")

        # CDS-03: Block balance
        pairs = [
            ("IF", "END_IF"),
            ("CASE", "END_CASE"),
            ("FOR", "END_FOR"),
            ("WHILE", "END_WHILE"),
            ("FUNCTION_BLOCK", "END_FUNCTION_BLOCK"),
            ("PROGRAM", "END_PROGRAM"),
            ("FUNCTION", "END_FUNCTION"),
            ("STRUCT", "END_STRUCT"),
            ("TYPE", "END_TYPE"),
        ]
        for opener, closer in pairs:
            if opener == "FUNCTION":
                # Exclude FUNCTION_BLOCK from FUNCTION count
                open_cnt = len(re.findall(r"\bFUNCTION\b(?!\s*_BLOCK)", clean, re.IGNORECASE))
                close_cnt = _count_word(clean, "END_FUNCTION")
            elif opener == "IF":
                # Exclude ELSIF from IF count
                open_cnt = len(re.findall(r"(?<!ELS)\bIF\b", clean, re.IGNORECASE))
                close_cnt = _count_word(clean, "END_IF")
            else:
                open_cnt = _count_word(clean, opener)
                close_cnt = _count_word(clean, closer)
            if open_cnt != close_cnt:
                add("CDS-03", path, f"{opener}/{closer} 不配对（{open_cnt} vs {close_cnt}）")

        # CDS-04: Physical IO isolation
        base = path.rsplit("/", 1)[-1]
        if base not in {"GVL_IO.st", "PRG_IoRead.st", "PRG_IoWrite.st"} and _IO_ADDR_RE.search(clean):
            add("CDS-04", path, "非 GVL_IO / PRG_IoRead / PRG_IoWrite 块禁止出现 %I/%Q 物理地址")

        # CDS-07: Sequence purity
        if base.endswith("_Sequence.st"):
            if re.search(r"\b(IoImage|GVL_IO)\b", clean) or _IO_ADDR_RE.search(clean):
                add("CDS-07", path, "Sequence 块禁止引用 IoImage、GVL_IO 或 %I/%Q")
            drv = _FIELD_DRIVER_RE.search(clean)
            if drv:
                add("CDS-07", path, f"Sequence 块禁止引用现场驱动块: {drv.group(0)}")

        # CDS-08: Safety write protection
        if _SAFETY_WRITE_RE.search(clean):
            add("CDS-08", path, "标准程序禁止写入 DataFromSafety")

    # CDS-05: AF folder groups
    folders = set(block_groups.values())
    for required in ("00_Global", "01_CentralFunctions", "99_Library"):
        if required not in folders:
            add("CDS-05", "block-groups.json", f"缺少 AF 标准目录: {required}")
    if not any(f == "02_Units" or f.startswith("02_Units/") for f in folders):
        add("CDS-05", "block-groups.json", "缺少 AF 标准目录: 02_Units/*")

    # CDS-06: Startup & Main scheduler + scan-boundary IO read/write
    startup_key = next((k for k in st_files if k.endswith("/PRG_AF_Startup.st")), "")
    main_key = next((k for k in st_files if k.endswith("/PRG_AF_Main.st")), "")
    io_read_key = next((k for k in st_files if k.endswith("/PRG_IoRead.st")), "")
    io_write_key = next((k for k in st_files if k.endswith("/PRG_IoWrite.st")), "")
    if not io_read_key:
        add("CDS-06", "PRG_IoRead.st", "缺少 PRG_IoRead")
    if not io_write_key:
        add("CDS-06", "PRG_IoWrite.st", "缺少 PRG_IoWrite")
    if not startup_key:
        add("CDS-06", "PRG_AF_Startup.st", "缺少 PRG_AF_Startup")
    else:
        startup_clean = _strip_comments_and_strings(st_files[startup_key])
        for name in sorted(block_groups):
            if name.endswith("_Init") and f"{name}()" not in startup_clean:
                add("CDS-06", startup_key, f"PRG_AF_Startup 未调用初始化程序 {name}()")
    if not main_key:
        add("CDS-06", "PRG_AF_Main.st", "缺少 PRG_AF_Main")
    else:
        main_clean = _strip_comments_and_strings(st_files[main_key])
        if "PRG_AF_Startup()" not in main_clean:
            add("CDS-06", main_key, "PRG_AF_Main 未调用 PRG_AF_Startup()")
        if "PRG_IoRead()" not in main_clean:
            add("CDS-06", main_key, "PRG_AF_Main 未在周期首调用 PRG_IoRead()")
        if "PRG_IoWrite()" not in main_clean:
            add("CDS-06", main_key, "PRG_AF_Main 未在周期尾调用 PRG_IoWrite()")
        if "PRG_IoRead()" in main_clean and "PRG_IoWrite()" in main_clean:
            read_pos = main_clean.index("PRG_IoRead()")
            write_pos = main_clean.index("PRG_IoWrite()")
            if read_pos >= write_pos:
                add("CDS-06", main_key, "PRG_IoRead() 必须早于 PRG_IoWrite() 执行")
            for call_m in re.finditer(
                r"\b(CentralFunctions_DB|[A-Za-z_]\w*_(?:CallUnit|CallEquipment)_DB)\s*\(\s*\)",
                main_clean,
            ):
                if call_m.start() < read_pos or call_m.start() > write_pos:
                    add(
                        "CDS-06",
                        main_key,
                        f"扫描周期顺序违例：{call_m.group(1)} 必须位于 PRG_IoRead() 与 PRG_IoWrite() 之间",
                    )

    # CDS-09: PLCopen TC6 XML validation
    xml_key = "generated/codesys/project.xml"
    xml_text = files.get(xml_key, "")
    if not xml_text:
        add("CDS-09", xml_key, "缺少 PLCopen TC6 XML 文件")
    else:
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError as exc:
            add("CDS-09", xml_key, f"XML 解析失败: {exc}")
        else:
            if root.tag != f"{{{TC6_NS}}}project":
                add("CDS-09", xml_key, f"根元素命名空间错误: {root.tag}")
            ns = {"tc6": TC6_NS}
            for xpath in (
                "tc6:contentHeader/tc6:coordinateInfo",
                "tc6:types/tc6:dataTypes",
                "tc6:types/tc6:pous",
                "tc6:instances/tc6:configurations/tc6:configuration/tc6:resource/tc6:task",
            ):
                if root.find(xpath, ns) is None:
                    add("CDS-09", xml_key, f"缺少必需 TC6 节点: {xpath}")
            if "projectstructure" not in xml_text:
                add("CDS-09", xml_key, "缺少 CODESYS projectstructure 目录结构")

    # CDS-10: source-map validity
    for entry in source_map.get("entries", []):
        st_path = entry.get("st_file", "")
        st_line = entry.get("st_line", 0)
        if st_path not in st_files:
            add("CDS-10", st_path or "source-map.json", "source-map 引用了不存在的 .st 文件")
            break
        line_count = len(st_files[st_path].splitlines())
        if not isinstance(st_line, int) or not (1 <= st_line <= max(1, line_count)):
            add("CDS-10", st_path, f"source-map 行号越界: {st_line} / {line_count}")
            break

    return violations
