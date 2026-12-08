"""Unit tests for the ``POST /tasks`` soft gate (P2).

The gate must never block a task; it only attaches an advisory ``warning``
string when the incoming prompt lacks both the style/palette signal and the
core-copy signal.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.brief_signals import (  # noqa: E402
    COPY_SIGNAL,
    STYLE_SIGNAL,
    annotate_task_response,
    build_task_warning,
    detect_brief_signals,
)


def test_vague_prompt_triggers_warning() -> None:
    warning = build_task_warning("帮我用design-studio做一张图片，我用作小红书笔记，主题：冬季养生")
    assert warning, "vague prompt must produce a warning"
    assert "consult_design_brief" in warning
    assert "风格/配色/品牌" in warning
    assert "主标题/核心文案" in warning


def test_complete_prompt_does_not_warn() -> None:
    prompt = (
        "做一张小红书竖版封面。主标题：冬天把身体养好；副标题：节气食补与作息调整；"
        "配色用米白底加陶土红，整体走温暖杂志风，字体用思源黑体。"
    )
    assert build_task_warning(prompt) == ""
    signals = detect_brief_signals(prompt)
    assert signals[STYLE_SIGNAL] is True
    assert signals[COPY_SIGNAL] is True


def test_only_style_missing_does_not_warn() -> None:
    """A single missing signal is not enough — the gate needs both."""
    prompt = "做一张海报，主标题写：让重复工作流自动跑起来，副标题：AI 智能体与工作台定制"
    assert build_task_warning(prompt) == ""


def test_only_copy_missing_does_not_warn() -> None:
    prompt = "做一张海报，整体走米白暖调的极简杂志风，质感克制，主色 #F8F4EB"
    assert build_task_warning(prompt) == ""


def test_brand_kit_satisfies_style_signal() -> None:
    signals = detect_brief_signals("帮我做张封面", brand_kit_id="ai_workbench_studio")
    assert signals[STYLE_SIGNAL] is True
    # Copy is still missing, so the gate must stay silent.
    assert build_task_warning("帮我做张封面", brand_kit_id="ai_workbench_studio") == ""


def test_attached_files_satisfy_style_signal() -> None:
    signals = detect_brief_signals("帮我做张封面", files=["outputs/ref.png"])
    assert signals[STYLE_SIGNAL] is True


def test_quoted_copy_counts_as_copy_signal() -> None:
    signals = detect_brief_signals("做张封面，标题写「冬季养生」")
    assert signals[COPY_SIGNAL] is True


def test_annotate_task_response_adds_warning_key() -> None:
    payload = annotate_task_response(
        {"task_id": "task_x", "status": "pending"},
        prompt="帮我做张图",
    )
    assert "warning" in payload
    assert payload["task_id"] == "task_x"
    assert payload["status"] == "pending"


def test_annotate_task_response_omits_warning_when_complete() -> None:
    payload = annotate_task_response(
        {"task_id": "task_x"},
        prompt="做张封面，主标题：冬季养生；副标题：节气食补；配色米白加陶土红，杂志风",
    )
    assert "warning" not in payload


def test_gate_never_blocks_creation() -> None:
    """The API contract: a vague request is still created normally."""
    from fastapi.testclient import TestClient

    from core.server import app

    with TestClient(app) as client:
        resp = client.post(
            "/tasks",
            json={
                "preset_id": "social_xhs_cover",
                "prompt": "帮我用design-studio做一张图片，我用作小红书笔记，主题：冬季养生",
            },
        )
    assert resp.status_code in (200, 201), resp.text
    body = resp.json()
    assert body.get("task_id", "").startswith("task_")
    assert body.get("status") in ("pending", "running", "done")
    assert "warning" in body
    assert "consult_design_brief" in body["warning"]


def test_gate_silent_for_complete_brief_over_api() -> None:
    from fastapi.testclient import TestClient

    from core.server import app

    with TestClient(app) as client:
        resp = client.post(
            "/tasks",
            json={
                "preset_id": "social_xhs_cover",
                "prompt": (
                    "做一张小红书竖版封面。主标题：冬天把身体养好；副标题：节气食补；"
                    "配色米白底加陶土红，走温暖杂志风，字体思源黑体。"
                ),
            },
        )
    assert resp.status_code in (200, 201), resp.text
    assert "warning" not in resp.json()


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"[PASS] {name}")
            except AssertionError as exc:
                failures += 1
                print(f"[FAIL] {name}: {exc}")
    print(f"\n{'ALL PASSED' if not failures else f'{failures} FAILED'}")
    raise SystemExit(1 if failures else 0)
