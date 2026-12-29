"""CODESYS V3.5 Scripting Engine entrypoint to build and archive an L2 .projectarchive.

Run headlessly via:
    CODESYS.exe --noUI --profile="<profile>" --runscript=build_projectarchive.py
"""
from __future__ import print_function

import json
import os
import sys

TC6_XML = r"""__TC6_XML__"""
PROJECT_PATH = r"""__PROJECT_PATH__"""
ARCHIVE_PATH = r"""__ARCHIVE_PATH__"""
RECEIPT_PATH = r"""__RECEIPT_PATH__"""
DEVICE_NAME = r"""__DEVICE_NAME__"""


def _write_receipt(payload):
    out_dir = os.path.dirname(RECEIPT_PATH)
    if out_dir and not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    with open(RECEIPT_PATH, "w") as f:
        json.dump(payload, f, indent=2)


def main():
    tc6_xml = os.environ.get("OPENCONTROL_TC6_XML", TC6_XML)
    project_path = os.environ.get("OPENCONTROL_PROJECT_PATH", PROJECT_PATH)
    archive_path = os.environ.get("OPENCONTROL_ARCHIVE_PATH", ARCHIVE_PATH)
    messages = []
    errors = []
    warnings = []

    try:
        proj_dir = os.path.dirname(project_path)
        if proj_dir and not os.path.isdir(proj_dir):
            os.makedirs(proj_dir)
        proj = projects.create(project_path, True)  # noqa: F821
        proj.import_xml(tc6_xml)
        app = proj.active_application
        if app is not None:
            app.build()

        try:
            for msg in system.get_messages():  # noqa: F821
                text = str(msg)
                messages.append(text)
                low = text.lower()
                if "error" in low or "fatal" in low:
                    errors.append(text)
                elif "warning" in low:
                    warnings.append(text)
        except Exception:
            pass

        ok = len(errors) == 0
        if ok:
            arch_dir = os.path.dirname(archive_path)
            if arch_dir and not os.path.isdir(arch_dir):
                os.makedirs(arch_dir)
            proj.save_archive(archive_path)
        proj.close()
        _write_receipt(
            {
                "ok": bool(ok and os.path.isfile(archive_path)),
                "delivery_level": "L2" if (ok and os.path.isfile(archive_path)) else "L1",
                "ide_compiled": bool(ok),
                "error_count": len(errors),
                "warning_count": len(warnings),
                "archive_path": archive_path,
                "project_path": project_path,
                "device_name": DEVICE_NAME,
                "messages": messages,
                "errors": errors,
                "warnings": warnings,
            }
        )
        return 0 if ok else 2
    except Exception as exc:
        _write_receipt(
            {
                "ok": False,
                "delivery_level": "L1",
                "ide_compiled": False,
                "error_count": 1,
                "warning_count": len(warnings),
                "archive_path": archive_path,
                "project_path": project_path,
                "device_name": DEVICE_NAME,
                "messages": messages,
                "errors": [str(exc)],
                "warnings": warnings,
            }
        )
        return 3


if __name__ == "__main__":
    sys.exit(main())
