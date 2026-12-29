"""Built-in physical PLC controller catalog for openControl Hardware Profiles."""
from __future__ import annotations

from typing import Any

CONTROLLER_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "model_id": "siemens_s7_1511",
        "vendor": "Siemens",
        "display_name": "S7-1511-1 PN",
        "target_family": "siemens",
        "delivery_level": "L2",
        "fieldbus": "PROFINET",
        "address_syntax": "siemens_iec",
        "max_di": 256,
        "max_do": 256,
        "max_ai": 64,
        "max_ao": 64,
        "max_axes": 8,
        "min_cycle_ms": 2,
        "work_memory_kb": 150,
        "supports_safety_f_cpu": False,
        "order_number": "6ES7 511-1AK01-0AB0",
    },
    {
        "model_id": "siemens_s7_1515f",
        "vendor": "Siemens",
        "display_name": "S7-1515F-2 PN (F-CPU)",
        "target_family": "siemens",
        "delivery_level": "L2",
        "fieldbus": "PROFINET / PROFIsafe",
        "address_syntax": "siemens_iec",
        "max_di": 512,
        "max_do": 512,
        "max_ai": 128,
        "max_ao": 128,
        "max_axes": 24,
        "min_cycle_ms": 1,
        "work_memory_kb": 500,
        "supports_safety_f_cpu": True,
        "order_number": "6ES7 515-2FM02-0AB0",
    },
    {
        "model_id": "codesys_v35_generic",
        "vendor": "CODESYS",
        "display_name": "Standard CODESYS V3.5 Runtime",
        "target_family": "codesys",
        "delivery_level": "L1",
        "fieldbus": "EtherCAT / PROFINET / Modbus TCP",
        "address_syntax": "codesys_iec",
        "max_di": 1024,
        "max_do": 1024,
        "max_ai": 256,
        "max_ao": 256,
        "max_axes": 32,
        "min_cycle_ms": 1,
        "work_memory_kb": 4096,
        "supports_safety_f_cpu": False,
        "order_number": "IEC 61131-3 V3.5 SP16+",
    },
    {
        "model_id": "inovance_ac800",
        "vendor": "Inovance",
        "display_name": "Inovance AC800 / AM600 (InoProShop)",
        "target_family": "inovance",
        "delivery_level": "L1",
        "fieldbus": "EtherCAT / CANopen / Modbus TCP",
        "address_syntax": "codesys_iec",
        "max_di": 1024,
        "max_do": 1024,
        "max_ai": 256,
        "max_ao": 256,
        "max_axes": 64,
        "min_cycle_ms": 1,
        "work_memory_kb": 4096,
        "supports_safety_f_cpu": False,
        "order_number": "AC810-0816TN",
    },
    {
        "model_id": "beckhoff_cx5140",
        "vendor": "Beckhoff",
        "display_name": "Beckhoff CX5140 (TwinCAT 3)",
        "target_family": "twincat3",
        "delivery_level": "L1",
        "fieldbus": "EtherCAT / TwinSAFE",
        "address_syntax": "twincat_iec",
        "max_di": 2048,
        "max_do": 2048,
        "max_ai": 512,
        "max_ao": 512,
        "max_axes": 64,
        "min_cycle_ms": 1,
        "work_memory_kb": 8192,
        "supports_safety_f_cpu": True,
        "order_number": "CX5140-0155",
    },
)

CATALOG_BY_ID: dict[str, dict[str, Any]] = {item["model_id"]: item for item in CONTROLLER_CATALOG}


def list_controllers() -> list[dict[str, Any]]:
    return [dict(item) for item in CONTROLLER_CATALOG]


def get_controller(model_id: str) -> dict[str, Any] | None:
    item = CATALOG_BY_ID.get(model_id)
    return dict(item) if item else None
