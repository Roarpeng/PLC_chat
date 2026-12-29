"""CLI entrypoint for python -m plc_engine.af.station."""

from .build import main

if __name__ == "__main__":
    raise SystemExit(main())
