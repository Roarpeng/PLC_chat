"""Hardware controller catalog, 1xN hardware bindings, and deterministic Hardware Fit Gate (H001~H007)."""
from .bindings import (
    BINDING_FILE_RE,
    BINDING_ID_RE,
    HardwareBindingSpec,
    OpcUaBindingSpec,
    SafetyChannelBindingSpec,
    TaskConfigSpec,
    binding_to_hardware_profile,
    dump_binding_yaml,
    load_binding_yaml,
    normalize_target,
    strip_hardware_from_cell_yaml,
)
from .catalog import get_controller, list_controllers
from .fit_check import check_hardware_fit

__all__ = [
    "BINDING_FILE_RE",
    "BINDING_ID_RE",
    "HardwareBindingSpec",
    "OpcUaBindingSpec",
    "SafetyChannelBindingSpec",
    "TaskConfigSpec",
    "binding_to_hardware_profile",
    "check_hardware_fit",
    "dump_binding_yaml",
    "get_controller",
    "list_controllers",
    "load_binding_yaml",
    "normalize_target",
    "strip_hardware_from_cell_yaml",
]
