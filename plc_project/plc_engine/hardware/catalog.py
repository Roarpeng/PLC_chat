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
        "max_axes": 8,
        "min_cycle_ms": 2,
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
        "max_axes": 24,
        "min_cycle_ms": 1,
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
        "max_axes": 32,
        "min_cycle_ms": 1,
        "supports_safety_f_cpu": False,
        "order_number": "IEC 61131-3 V3.5 SP16+",
    },
)

CATALOG_BY_ID: dict[str, dict[str, Any]] = {item["model_id"]: item for item in CONTROLLER_CATALOG}


def list_controllers() -> list[dict[str, Any]]:
    return [dict(item) for item in CONTROLLER_CATALOG]


def get_controller(model_id: str) -> dict[str, Any] | None:
    item = CATALOG_BY_ID.get(model_id)
    return dict(item) if item else None
