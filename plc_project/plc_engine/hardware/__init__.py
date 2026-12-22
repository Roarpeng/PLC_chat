"""Hardware controller catalog and deterministic Hardware Fit Gate (H001~H007)."""
from .catalog import get_controller, list_controllers
from .fit_check import check_hardware_fit

__all__ = ["check_hardware_fit", "get_controller", "list_controllers"]
