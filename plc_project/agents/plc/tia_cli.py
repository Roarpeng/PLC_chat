"""Backward-compatible CLI shim re-exporting app and main from agents.plc.cli."""
from __future__ import annotations

from agents.plc.cli import app, main

__all__ = ["app", "main"]

if __name__ == "__main__":
    main()
