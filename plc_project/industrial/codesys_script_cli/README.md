# openControl CODESYS V3.5 L2 Scripting Bridge (`codesys_script_cli`)

Upgrades an openControl L1 export (`generated/codesys/project.xml` PLCopen TC6 XML 2.01) into a natively compiled CODESYS `.projectarchive` (**L2** delivery) on a Windows host with CODESYS V3.5 SP16+ installed.

## Prerequisites
- Windows host with CODESYS V3.5 installed (default probe path: `C:\Program Files\CODESYS 3.5.*\CODESYS\Common\CODESYS.exe`, or override via `OPENCONTROL_CODESYS_EXE`).

## Usage
```powershell
# Invoked automatically by plc_engine.targets.codesys.l2_bridge.run_codesys_l2_compile(...)
CODESYS.exe --noUI --profile="CODESYS V3.5 SP19" --runscript=build_projectarchive.py
```

When CODESYS V3.5 is not installed on the current host, `l2_bridge` honestly returns `delivery_level: "L1"` and `ide_compiled: false` (`codesys_cli_unavailable`) while still writing the rendered `build_projectarchive.py` script for offline execution on an engineering VM.
