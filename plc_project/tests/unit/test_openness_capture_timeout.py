"""Regression for descendants retaining the CLI output handles during authorization."""
import subprocess
import sys
import time

import pytest

from agents.plc.tia.openness_cli import _run_openness_command


def test_native_output_and_nonzero_exit_are_preserved(tmp_path):
    result = _run_openness_command([
        sys.executable, "-c", "import sys;print('receipt');print('diagnostic',file=sys.stderr);sys.exit(3)",
    ], str(tmp_path), 5)
    assert result.returncode == 3
    assert result.stdout.strip() == "receipt"
    assert result.stderr.strip() == "diagnostic"


def test_timeout_returns_when_descendant_retains_output_handle(tmp_path):
    code = (
        "import subprocess,sys,time;"
        "subprocess.Popen([sys.executable,'-c','import time;time.sleep(5)']);"
        "print('ready',flush=True);time.sleep(20)"
    )
    start = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired) as error:
        _run_openness_command([sys.executable, "-c", code], str(tmp_path), 0.5)
    assert time.monotonic() - start < 4
    assert "ready" in error.value.output
