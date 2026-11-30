"""Replay the KUKA interview through the Greenfield HTTP API without approving a project."""

import argparse
import json
import logging
from contextlib import nullcontext
from unittest.mock import patch

from fastapi.testclient import TestClient

from gateway.app.main import app


DESCRIPTION = (
    "项目构成：1个kuka机器臂，3个工具休息工位，1个附件工位，1个电池更换工位，1个上位机。"
    "上位机下发作业信息，机器臂去拿去工具，去作业工位作业，作业过程中监控附件和电池状态。"
    "及时更换。完成作业后，换下一把工具继续作业。"
)
DECISIONS = (
    "电池在工具上，机器人带当前工具去换电；作业中同时请求时，到允许暂停点，先换电再换附件；"
    "上位机逐把下发工具任务，恢复点也由上位机指定。"
)
PREFIX = "/api/v1/plc/canvas/greenfield"


def replay(live_model: bool) -> list[dict]:
    binding = nullcontext() if live_model else patch(
        "gateway.app.services.plc.greenfield_chat.llm_settings", return_value=None
    )
    evidence = []
    with binding, TestClient(app) as client:
        start = client.get(f"{PREFIX}/state")
        start.raise_for_status()
        session_id = start.json()["data"]["session_id"]
        for message in (DESCRIPTION, DECISIONS):
            result = client.post(f"{PREFIX}/chat", json={"session_id": session_id, "message": message})
            if not result.is_success:
                evidence.append({"http": result.status_code, "error": result.json()})
                break
            data = result.json()["data"]
            state = data["state"]
            evidence.append({
                "http": result.status_code, "reply": data["reply"], "notes": state["notes"],
                "summary": state["summary"], "report": state["report"],
                "devices": state["ir"]["cms"], "steps": state["ir"]["steps"],
                "interlocks": state["ir"]["interlocks"],
            })
    return evidence


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-model", action="store_true", help="使用工程中配置的模型执行两轮对话")
    args = parser.parse_args()
    logging.disable(logging.INFO)
    print(json.dumps(replay(args.live_model), ensure_ascii=False, indent=2))
