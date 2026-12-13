"""Siemens AF adapter. The legacy emitter remains the single generator of native assets."""

from .projection import Execution


def generate(model: Execution) -> dict:
    from plc_engine.af.station.build import compile_workspace
    from plc_engine.af.station.spec import Workspace

    return compile_workspace(Workspace.from_files(dict(model.files)))
