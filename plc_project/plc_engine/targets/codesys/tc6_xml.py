"""PLCopen TC6 XML 2.01 serializer for standard CODESYS V3.5 L1 import.

Emits valid tc6_0201 XML including:
- coordinateInfo (required by CODESYS V3.5 XML importer)
- dataTypes (AF UDTs and hoisted nested structs)
- pous (FUNCTION / FUNCTION_BLOCK / PROGRAM with split IEC interfaces & ST bodies)
- instances/configurations/resource with Task_Main -> PRG_AF_Main and globalVars
- CODESYS projectstructure addData preserving AF folders (00_Global, 01_CentralFunctions, 02_Units, 99_Library)
"""
from __future__ import annotations

from typing import Any
from xml.etree import ElementTree as ET

from .transpile import StructuredDut, StructuredGvl, StructuredPou, VarDecl

TC6_NS = "http://www.plcopen.org/xml/tc6_0201"
XHTML_NS = "http://www.w3.org/1999/xhtml"
CODESYS_STRUCT_NS = "http://www.3s-software.com/plcopenxml/projectstructure"

_SECTION_TAG = {
    "VAR_INPUT": "inputVars",
    "VAR_OUTPUT": "outputVars",
    "VAR_IN_OUT": "inOutVars",
    "VAR_TEMP": "tempVars",
    "VAR": "localVars",
    "VAR_GLOBAL": "globalVars",
}


def _type_element(parent: ET.Element, raw_type: str) -> None:
    """Attach a PLCopen TC6 <type> child for primitive, array, or derived IEC types."""
    type_el = ET.SubElement(parent, "type")
    t = raw_type.strip()
    upper = t.upper()

    if upper.startswith("ARRAY["):
        bracket_end = t.index("]")
        range_text = t[6:bracket_end].strip()
        lower, _, upper_bound = range_text.partition("..")
        base_type = t[t.upper().index(" OF ") + 4 :].strip()
        arr_el = ET.SubElement(type_el, "array")
        ET.SubElement(arr_el, "dimension", lower=lower.strip(), upper=upper_bound.strip())
        base_el = ET.SubElement(arr_el, "baseType")
        _inner_type_element(base_el, base_type)
        return

    _inner_type_element(type_el, t)


def _inner_type_element(container: ET.Element, raw_type: str) -> None:
    t = raw_type.strip()
    upper = t.upper()
    simple_primitives = {
        "BOOL", "BYTE", "WORD", "DWORD", "LWORD",
        "SINT", "USINT", "INT", "UINT", "DINT", "UDINT", "LINT", "ULINT",
        "REAL", "LREAL", "TIME", "DATE", "DT", "TOD",
    }
    if upper in simple_primitives:
        ET.SubElement(container, upper)
    elif upper == "STRING":
        ET.SubElement(container, "string")
    elif upper == "WSTRING":
        ET.SubElement(container, "wstring")
    else:
        ET.SubElement(container, "derived", name=t)


def _append_variable(parent: ET.Element, var: VarDecl) -> None:
    attrs: dict[str, str] = {"name": var.name}
    if var.address:
        attrs["address"] = var.address
    var_el = ET.SubElement(parent, "variable", attrs)
    _type_element(var_el, var.data_type)
    if var.initial:
        init_el = ET.SubElement(var_el, "initialValue")
        ET.SubElement(init_el, "simpleValue", value=var.initial)
    if var.comment:
        doc_el = ET.SubElement(var_el, "documentation")
        xhtml = ET.SubElement(doc_el, f"{{{XHTML_NS}}}xhtml")
        xhtml.text = var.comment


def _build_folder_tree(items: list[tuple[str, str]]) -> dict:
    """Build nested dict tree {folder: {__objects__: [...], subfolder: ...}}."""
    root: dict = {"__objects__": []}
    for obj_name, folder_path in items:
        node = root
        for part in [p for p in folder_path.split("/") if p]:
            node = node.setdefault(part, {"__objects__": []})
        node["__objects__"].append(obj_name)
    return root


def _emit_folder_xml(parent: ET.Element, tree: dict) -> None:
    for obj_name in sorted(tree.get("__objects__", [])):
        ET.SubElement(parent, "Object", Name=obj_name)
    for key in sorted(k for k in tree if k != "__objects__"):
        folder_el = ET.SubElement(parent, "Folder", Name=key)
        _emit_folder_xml(folder_el, tree[key])


def emit_tc6_xml(
    project_name: str,
    duts: list[StructuredDut],
    gvls: list[StructuredGvl],
    pous: list[StructuredPou],
    *,
    task_interval: str = "T#10ms",
    task_priority: int = 10,
    tasks: list[dict[str, Any]] | None = None,
) -> str:
    """Serialize DUTs, GVLs, POUs, Task_Main, and AF folder tree to PLCopen TC6 XML 2.01."""
    ET.register_namespace("", TC6_NS)
    ET.register_namespace("xhtml", XHTML_NS)

    creation = "2026-01-01T00:00:00"
    project = ET.Element(f"{{{TC6_NS}}}project")

    ET.SubElement(
        project,
        "fileHeader",
        companyName="openControl",
        productName="openControl",
        productVersion="1.0",
        creationDateTime=creation,
        contentDescription=f"Automation Framework project for standard CODESYS V3.5 (L1) - {project_name}",
    )

    content_header = ET.SubElement(
        project,
        "contentHeader",
        name=project_name,
        modificationDateTime=creation,
    )
    coord = ET.SubElement(content_header, "coordinateInfo")
    for lang in ("fbd", "ld", "sfc"):
        node = ET.SubElement(coord, lang)
        ET.SubElement(node, "scaling", x="1", y="1")

    types_el = ET.SubElement(project, "types")
    data_types_el = ET.SubElement(types_el, "dataTypes")
    for dut in sorted(duts, key=lambda d: d.name):
        dt_el = ET.SubElement(data_types_el, "dataType", name=dut.name)
        base_el = ET.SubElement(dt_el, "baseType")
        struct_el = ET.SubElement(base_el, "struct")
        for var in dut.fields:
            _append_variable(struct_el, var)

    pous_el = ET.SubElement(types_el, "pous")
    for pou in sorted(pous, key=lambda p: p.name):
        pou_el = ET.SubElement(pous_el, "pou", name=pou.name, pouType=pou.pou_type)
        iface = ET.SubElement(pou_el, "interface")
        if pou.pou_type == "function" and pou.return_type:
            ret_el = ET.SubElement(iface, "returnType")
            _inner_type_element(ret_el, pou.return_type)
        for sec_name, vars_list in pou.sections:
            tag = _SECTION_TAG.get(sec_name.upper(), "localVars")
            sec_el = ET.SubElement(iface, tag)
            for var in vars_list:
                _append_variable(sec_el, var)
        body_el = ET.SubElement(pou_el, "body")
        st_el = ET.SubElement(body_el, "ST")
        xhtml = ET.SubElement(st_el, f"{{{XHTML_NS}}}xhtml")
        xhtml.text = "\n".join(pou.body)

    instances_el = ET.SubElement(project, "instances")
    configs_el = ET.SubElement(instances_el, "configurations")
    config_el = ET.SubElement(configs_el, "configuration", name="PLC_Config")
    res_el = ET.SubElement(config_el, "resource", name="Application")
    task_specs = tasks or [
        {
            "name": "Task_Main",
            "interval": task_interval,
            "priority": task_priority,
            "pou_instance": "PRG_AF_Main",
        }
    ]
    for tspec in task_specs:
        tname = str(tspec.get("name") or "Task_Main")
        tinterval = str(tspec.get("interval") or task_interval)
        tprio = str(tspec.get("priority") if tspec.get("priority") is not None else task_priority)
        tpou = str(tspec.get("pou_instance") or "PRG_AF_Main")
        task_el = ET.SubElement(
            res_el,
            "task",
            name=tname,
            interval=tinterval,
            priority=tprio,
        )
        ET.SubElement(task_el, "pouInstance", name=tpou, typeName=tpou)

    for gvl in sorted(gvls, key=lambda g: g.name):
        gvl_el = ET.SubElement(res_el, "globalVars", name=gvl.name)
        for var in gvl.variables:
            _append_variable(gvl_el, var)
        if gvl.qualified_only:
            gvl_add = ET.SubElement(gvl_el, "addData")
            attr_data = ET.SubElement(
                gvl_add,
                "data",
                name="http://www.3s-software.com/plcopenxml/attributes",
                handleUnknown="implementation",
            )
            attrs_el = ET.SubElement(attr_data, "Attributes")
            ET.SubElement(attrs_el, "Attribute", Name="qualified_only", Value="")

    # CODESYS V3.5 project structure folder tree
    add_data = ET.SubElement(project, "addData")
    struct_data = ET.SubElement(
        add_data,
        "data",
        name=CODESYS_STRUCT_NS,
        handleUnknown="discard",
    )
    proj_struct = ET.SubElement(struct_data, "ProjectStructure")
    items: list[tuple[str, str]] = []
    for dut in duts:
        items.append((dut.name, dut.folder))
    for gvl in gvls:
        items.append((gvl.name, gvl.folder))
    for pou in pous:
        items.append((pou.name, pou.folder))
    _emit_folder_xml(proj_struct, _build_folder_tree(items))

    ET.indent(project, space="  ")
    xml_bytes = ET.tostring(project, encoding="utf-8", xml_declaration=True)
    return xml_bytes.decode("utf-8") + "\n"
