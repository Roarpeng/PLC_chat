import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CLI = str(Path(__file__).resolve().parents[2] / ".venv" / "Scripts" / "opencontrol-cli.exe")
PID = "prj-7e93e90f072f"

SCENARIOS = [
    ("replay_1_tool1_ok", "1号工具正常取用-测试OK-自动还回闭环"),
    ("replay_2_tool2_ok", "2号工具正常取用-测试OK-自动还回闭环"),
    ("replay_3_hold_resume_ok", "作业中途Hold暂停-Resume断点续作-OK还回"),
    ("replay_4_overcurrent_ng_autoreturn", "作业中途42A过流NG-立即松扳机-自动归还1号工具"),
    ("replay_5_hardware_fault_hold", "ToolID识别不符硬件故障-原地999安全停机保持"),
]


def run_one(fname: str, label: str) -> dict:
    proc = subprocess.run(
        [
            CLI,
            "--json",
            "--mode",
            "http",
            "verify",
            "replay",
            PID,
            "--scans",
            f"@{ROOT / f'{fname}.json'}",
            "--scenario-name",
            label,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    res = json.loads(proc.stdout)
    assert res["ok"] is True, res
    data = res["data"]
    (ROOT / f"out_{fname}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


def main() -> None:
    for fname, label in SCENARIOS:
        data = run_one(fname, label)
        r = data.get("replay", data)
        trace = r.get("trace", [])
        final = r.get("final", {})
        viols = r.get("handshake_violations", [])
        hs = trace[-1].get("handshakes", {}) if trace else {}
        host_sts = trace[-1].get("host", {}).get("status", {}) if trace else {}
        steps = {sid: st.get("step") for sid, st in sorted(final.items())}
        states = {sid: st.get("state") for sid, st in sorted(final.items())}
        saw_pause = any(
            (sc.get("stations", {}).get("ST03", {}).get("step") == 45)
            for sc in trace
        )
        print(
            f"[{fname}] scans={len(trace)} viols={len(viols)} steps={steps} states={states} "
            f"ResultCode={host_sts.get('OrderResultCode')} HandTool={host_sts.get('ToolInHand')} "
            f"Rest1Pres={host_sts.get('Rest1Present')} Rest1ID={host_sts.get('Rest1ToolId')} "
            f"Rest2Pres={host_sts.get('Rest2Present')} Rest2ID={host_sts.get('Rest2ToolId')} "
            f"Fault={host_sts.get('FaultActive')} saw_pause={saw_pause} hs_tx={{k: v.get('transactions') for k, v in hs.items()}}"
        )


if __name__ == "__main__":
    main()
