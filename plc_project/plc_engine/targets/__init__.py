"""Read-only execution projections and offline targets."""

import os


def compile_af(ws):
    """Select explicitly. Never retry a failed target with another generator."""
    from plc_engine.af.station.spec import SpecError

    target = os.getenv("PLC_AF_TARGET", "siemens")
    if target == "legacy":
        from plc_engine.af.station.build import compile_workspace

        return target, compile_workspace(ws)
    if target in ("codesys", "codesys_v3", "codesys_v35"):
        from . import codesys, projection

        names = ["af-driver-registry.yaml", "cell.yaml", *ws.station_rel_paths()]
        files = {path: ws.read_bytes(path).decode("utf8") for path in names}
        model = projection.project(files)
        return "codesys", codesys.generate(model)
    if target != "siemens":
        raise SpecError(f"未支持的工程目标 {target}")
    from . import projection, siemens

    names = ["af-driver-registry.yaml", "cell.yaml", *ws.station_rel_paths()]
    files = {path: ws.read_bytes(path).decode("utf8") for path in names}
    model = projection.project(files)
    return target, siemens.generate(model)


def compile_workspace(ws):
    return compile_af(ws)[1]
