"""End-to-end live regression tests for P4 Design Brief Consultant (4 core scenarios + MCP 6 tools check)."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from adapters.mcp import mcp_server
from core.database import init_db
from core.server import app


def _verify_mcp_tools() -> list[str]:
    """Verify mcp_server exposes all 6 tools and contains zero print() calls that could pollute stdout."""
    mcp_source = Path(mcp_server.__file__).read_text(encoding="utf-8")
    assert "print(" not in mcp_source, "mcp_server.py must not contain print() statements!"

    expected_tools = {
        "list_design_presets",
        "consult_design_brief",
        "create_design_task",
        "get_design_status",
        "reply_design_task",
        "download_design_asset",
    }
    for tool_name in expected_tools:
        fn = getattr(mcp_server, tool_name, None)
        assert callable(fn), f"Missing MCP tool function: {tool_name}"
    return sorted(expected_tools)


def run_all_tests() -> None:
    asyncio.run(init_db())
    mcp_tools = _verify_mcp_tools()
    print(f"[0/4] MCP 6 Tools Verified: {mcp_tools}")

    with TestClient(app) as client:
        presets_resp = client.get("/presets")
        assert presets_resp.status_code == 200
        valid_presets = {p["id"] for p in presets_resp.json()["presets"]}
        yaml_presets_count = len(list((ROOT_DIR / "presets").glob("*.yaml")))
        assert len(valid_presets) == yaml_presets_count and len(valid_presets) >= 20, (
            f"Expected {yaml_presets_count} (>= 20) presets, got {len(valid_presets)}"
        )

        # Scenario 1: Beginner vague request triggers A/B/C multiple-choice clarification
        s1_resp = client.post(
            "/consult",
            json={"message": "帮我做张图，宣传我新上的手工低糖曲奇", "session_id": "", "files": []},
        )
        assert s1_resp.status_code == 200, s1_resp.text
        s1 = s1_resp.json()
        assert s1["status"] == "need_clarification", f"Expected need_clarification, got {s1}"
        assert s1["session_id"].startswith("consult_")
        assert "A" in s1["reply_message"] and "B" in s1["reply_message"]
        print(f"[1/4] Scenario 1 (Vague -> A/B/C choice) PASSED: session_id={s1['session_id']}")

        # Scenario 2: Turn 2 option reply translates into a ready pro Brief + valid preset
        s2_resp = client.post(
            "/consult",
            json={
                "message": "1A，2A，文字写‘减糖 40% 的下午茶救星’，没有图你帮我配",
                "session_id": s1["session_id"],
                "files": [],
            },
        )
        assert s2_resp.status_code == 200, s2_resp.text
        s2 = s2_resp.json()
        assert s2["status"] == "ready", f"Expected ready on turn 2, got {s2}"
        assert s2["recommended_preset"] in valid_presets, f"Invalid preset: {s2['recommended_preset']}"
        assert len(s2["refined_prompt"]) >= 40
        assert "减糖 40%" in s2["refined_prompt"] or "下午茶救星" in s2["refined_prompt"]
        print(
            f"[2/4] Scenario 2 (Turn 2 -> Pro Brief) PASSED: preset={s2['recommended_preset']}, "
            f"brief_len={len(s2['refined_prompt'])}"
        )

        # Scenario 3: Expert detailed prompt bypasses clarification on Turn 1
        expert_msg = (
            "请做一张 900×1200 的小红书封面海报，采用瑞士国际主义网格设计风格，"
            "克莱因蓝（#002FA7）搭配暖米白（#F5F3EE）底色，"
            "主标题写“2026 独立开发者 AI 工具栈”，副标题写“从零搭建自动化一人公司”。"
        )
        s3_resp = client.post(
            "/consult",
            json={"message": expert_msg, "session_id": "", "files": []},
        )
        assert s3_resp.status_code == 200, s3_resp.text
        s3 = s3_resp.json()
        assert s3["status"] == "ready", f"Expected expert prompt to be immediately ready, got {s3}"
        assert s3["turn"] == 1
        assert s3["recommended_preset"] in valid_presets
        assert len(s3["refined_prompt"]) >= 40
        print(
            f"[3/4] Scenario 3 (Expert zero-interruption -> ready on Turn 1) PASSED: "
            f"preset={s3['recommended_preset']}"
        )

        # Scenario 4: Delegation fallback ("随便，你帮我定") immediately resolves to ready
        s4_init = client.post(
            "/consult",
            json={"message": "帮我搞一张咖啡店新品海盐拿铁的宣传图", "session_id": "", "files": []},
        ).json()
        s4_resp = client.post(
            "/consult",
            json={"message": "随便，你帮我定", "session_id": s4_init["session_id"], "files": []},
        )
        assert s4_resp.status_code == 200, s4_resp.text
        s4 = s4_resp.json()
        assert s4["status"] == "ready", f"Expected delegation to resolve to ready, got {s4}"
        assert s4["recommended_preset"] in valid_presets
        assert len(s4["refined_prompt"]) >= 40
        print(
            f"[4/4] Scenario 4 (Delegation '随便，你帮我定' -> ready) PASSED: "
            f"preset={s4['recommended_preset']}"
        )

        print(
            json.dumps(
                {
                    "mcp_tools": mcp_tools,
                    "scenario_1_clarification": {
                        "session_id": s1["session_id"],
                        "status": s1["status"],
                        "reply_preview": s1["reply_message"][:180],
                    },
                    "scenario_2_turn2_ready": {
                        "status": s2["status"],
                        "recommended_preset": s2["recommended_preset"],
                        "refined_prompt": s2["refined_prompt"],
                    },
                    "scenario_3_expert_ready": {
                        "status": s3["status"],
                        "turn": s3["turn"],
                        "recommended_preset": s3["recommended_preset"],
                        "refined_prompt": s3["refined_prompt"],
                    },
                    "scenario_4_delegation_ready": {
                        "status": s4["status"],
                        "recommended_preset": s4["recommended_preset"],
                        "refined_prompt": s4["refined_prompt"],
                    },
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    run_all_tests()
