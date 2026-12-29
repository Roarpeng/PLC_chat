"""TIA Portal V19 OB XML, Tag Table XML, and Block Group hierarchy builders."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any
from xml.sax.saxutils import escape

from .frame_blocks import _label
from .scope import (
    CENTRAL_DB,
    CENTRAL_FB,
    CENTRAL_INIT_FC,
    CENTRAL_OBS,
    MANAGER_BLOCK,
    em_ob_numbers,
    scl_type,
    unit_ob_numbers,
)
from .spec import Workspace

if TYPE_CHECKING:
    from .frame import UnitGroup


def tag_table_xml(ws: Workspace, tia_version: str) -> str | None:
    """SimaticML PLC Tag Table XML for all bound IO signals (deterministic, en-US comments)."""
    bound = [
        (name, signal)
        for name, signal in ws.cell.signals.items()
        if signal.address.strip()
    ]
    if not bound:
        return None
    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        "<Document>",
        f'  <Engineering version="{escape(tia_version)}" />',
        '  <SW.Tags.PlcTagTable ID="0" CompositionName="TagTables">',
        "    <AttributeList>",
        "      <Name>PLC_IO</Name>",
        "    </AttributeList>",
        "    <ObjectList>",
    ]
    next_id = 10
    for name, signal in bound:
        tag = signal.tag_name.strip() or name
        addr = signal.address.strip().upper()
        comment = _label(ws, name)
        lines += [
            f'      <SW.Tags.PlcTag ID="{next_id}" CompositionName="Tags">',
            "        <AttributeList>",
            f"          <DataTypeName>{escape(signal.data_type.strip() or scl_type(signal.type))}</DataTypeName>",
            f"          <LogicalAddress>{escape(addr)}</LogicalAddress>",
            f"          <Name>{escape(tag)}</Name>",
            "        </AttributeList>",
        ]
        if comment:
            lines += [
                "        <ObjectList>",
                _text_item(next_id + 1, "Comment", comment),
                "        </ObjectList>",
            ]
            next_id += 3
        else:
            next_id += 1
        lines.append("      </SW.Tags.PlcTag>")
    lines += [
        "    </ObjectList>",
        "  </SW.Tags.PlcTagTable>",
        "</Document>",
        "",
    ]
    return "\n".join(lines)


def ob_plan(unit_groups: list[UnitGroup]) -> list[dict[str, Any]]:
    """Every OB of the project with its AF V3.0 ``[uu][ee][t]`` number and target folder."""
    central = CENTRAL_OBS
    plan: list[dict[str, Any]] = [
        {"name": "Main", "number": central["Main"], "type": "ProgramCycle", "calls": CENTRAL_DB, "call_type": "FB", "owner": "CentralFunctions", "group": "01_CentralFunctions"},
        {"name": "Startup", "number": central["Startup"], "type": "Startup", "calls": CENTRAL_INIT_FC, "call_type": "FC", "owner": "CentralFunctions", "group": "01_CentralFunctions"},
    ]
    for ug in unit_groups:
        unit_startup, unit_main = unit_ob_numbers(ug.index)
        plan += [
            {"name": f"{ug.names.unit}_Startup", "number": unit_startup, "type": "Startup", "calls": ug.names.unit_init, "call_type": "FC", "owner": ug.names.unit, "group": ug.names.group_unit},
            {"name": f"{ug.names.unit}_Main", "number": unit_main, "type": "ProgramCycle", "calls": ug.names.call_unit_db, "call_type": "FB", "owner": ug.names.unit, "group": ug.names.group_unit},
        ]
        for em in ug.ems:
            em_startup, em_main = em_ob_numbers(ug.index, em.names.em_index)
            plan += [
                {"name": f"{em.names.em}_Startup", "number": em_startup, "type": "Startup", "calls": em.names.em_init, "call_type": "FC", "owner": em.names.em, "group": em.names.group_em},
                {"name": f"{em.names.em}_Main", "number": em_main, "type": "ProgramCycle", "calls": em.names.call_equipment_db, "call_type": "FB", "owner": em.names.em, "group": em.names.group_em},
            ]
    return plan


def block_group_map(
    unit_groups: list[UnitGroup],
    blocks: list[str],
    types: list[str],
    obs: list[dict[str, Any]],
    drivers: list[str],
) -> dict[str, str]:
    """Map every non-UDT program block and OB to its AF V3.0 project tree folder."""
    type_set = set(types)
    lib_blocks = {MANAGER_BLOCK, *drivers}
    groups: dict[str, str] = {}

    for block in blocks:
        if block in type_set:
            continue
        if block in lib_blocks:
            groups[block] = "99_Library"
        elif block in {CENTRAL_FB, CENTRAL_DB, CENTRAL_INIT_FC}:
            groups[block] = "01_CentralFunctions"
        else:
            groups[block] = "00_Global"

    for ug in unit_groups:
        un = ug.names
        for b in (un.unit_config, un.unit_alarms, un.ems_db, un.unit_init, un.call_unit, un.call_unit_db):
            if b in groups:
                groups[b] = un.group_unit
        for em in ug.ems:
            en = em.names
            for b in (
                en.control_nodes, en.em_config, en.hmi, en.em_alarms,
                en.collect_alarms, en.step_to_string, en.em_init,
                en.sequence, en.sequence_db, en.call_equipment, en.call_equipment_db,
            ):
                if b in groups:
                    groups[b] = en.group_em

    for ob in obs:
        groups[ob["name"]] = ob.get("group", "01_CentralFunctions")
    return groups


def _text_item(id_base: int, composition: str, text: str) -> str:
    # 新建工程只带 en-US 一种语言，其它语言项导入时会出问题
    return (
        f'      <MultilingualText ID="{id_base}" CompositionName="{composition}">\n'
        "        <ObjectList>\n"
        f'          <MultilingualTextItem ID="{id_base + 1}" CompositionName="Items">\n'
        "            <AttributeList>\n"
        "              <Culture>en-US</Culture>\n"
        f"              <Text>{escape(text)}</Text>\n"
        "            </AttributeList>\n"
        "          </MultilingualTextItem>\n"
        "        </ObjectList>\n"
        "      </MultilingualText>"
    )


def _call_network(target: str, block_type: str = "FB") -> str:
    if block_type == "FC":
        call_info = f'      <CallInfo Name="{escape(target)}" BlockType="FC" />\n'
    else:
        block = target.removesuffix("_DB")
        call_info = (
            f'      <CallInfo Name="{escape(block)}" BlockType="FB">\n'
            '        <Instance Scope="GlobalVariable" UId="22">\n'
            f'          <Component Name="{escape(target)}" />\n'
            "        </Instance>\n"
            "      </CallInfo>\n"
        )
    return (
        '<NetworkSource><FlgNet xmlns="http://www.siemens.com/automation/Openness/SW/NetworkSource/FlgNet/v5">\n'
        "  <Parts>\n"
        '    <Call UId="21">\n'
        f"{call_info}"
        "    </Call>\n"
        "  </Parts>\n"
        "  <Wires>\n"
        '    <Wire UId="23">\n'
        "      <Powerrail />\n"
        '      <NameCon UId="21" Name="en" />\n'
        "    </Wire>\n"
        "  </Wires>\n"
        "</FlgNet></NetworkSource>"
    )


def ob_xml(ob: dict[str, Any], tia_version: str) -> str:
    """A SimaticML document for one OB. No timestamp, so the same input gives the same bytes."""
    network = _call_network(ob["calls"], ob.get("call_type", "FB")) if ob["calls"] else "<NetworkSource />"
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<Document>\n"
        f'  <Engineering version="{escape(tia_version)}" />\n'
        '  <SW.Blocks.OB ID="0">\n'
        "    <AttributeList>\n"
        "      <AutoNumber>false</AutoNumber>\n"
        "      <HeaderAuthor />\n"
        "      <HeaderFamily />\n"
        "      <HeaderName />\n"
        "      <HeaderVersion>0.1</HeaderVersion>\n"
        '      <Interface><Sections xmlns="http://www.siemens.com/automation/Openness/SW/Interface/v5">\n'
        '  <Section Name="Temp" />\n'
        '  <Section Name="Constant" />\n'
        "</Sections></Interface>\n"
        "      <IsIECCheckEnabled>false</IsIECCheckEnabled>\n"
        "      <MemoryLayout>Optimized</MemoryLayout>\n"
        f"      <Name>{escape(ob['name'])}</Name>\n"
        "      <Namespace />\n"
        f"      <Number>{int(ob['number'])}</Number>\n"
        "      <ProgrammingLanguage>LAD</ProgrammingLanguage>\n"
        f"      <SecondaryType>{escape(ob['type'])}</SecondaryType>\n"
        "      <SetENOAutomatically>false</SetENOAutomatically>\n"
        "    </AttributeList>\n"
        "    <ObjectList>\n"
        f"{_text_item(1, 'Comment', '')}\n"
        '      <SW.Blocks.CompileUnit ID="5" CompositionName="CompileUnits">\n'
        "        <AttributeList>\n"
        f"          {network}\n"
        "          <ProgrammingLanguage>LAD</ProgrammingLanguage>\n"
        "        </AttributeList>\n"
        "        <ObjectList>\n"
        f"{_text_item(6, 'Comment', '')}\n"
        "        </ObjectList>\n"
        "      </SW.Blocks.CompileUnit>\n"
        f"{_text_item(10, 'Title', ob['owner'])}\n"
        "    </ObjectList>\n"
        "  </SW.Blocks.OB>\n"
        "</Document>\n"
    )
