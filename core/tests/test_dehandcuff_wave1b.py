"""Focused regression tests for Commit 2 (ProgressGuard, redact_secrets, web tools)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from tstd.autonomy.classifier import DecisionClass, DecisionClassifier, DecisionRequest
from tstd.config import ModelConfig, Preset, SearchConfig, TierConfig
from tstd.logging import redact_secrets, register_secret_value
from tstd.loop import session_boundary
from tstd.progress_guard import IDENTICAL_ROUNDS, MODEL_CALL_BUDGET, TOOL_WINDOW, ProgressGuard
from tstd.session import Session
from tstd.tools import web_search as search_mod


def test_progress_guard_respects_skip_all_and_plan_mode_while_catching_loops() -> None:
    guard = ProgressGuard()
    for i in range(MODEL_CALL_BUDGET + 20):
        guard.note_model_call()
        guard.note_tools([("fs_read", f'{{"path":"f{i}.py"}}', False)])
    assert guard.before_model_call(skip_all=True) == "proceed"
    assert guard.before_model_call(plan_mode=True) == "proceed"
    assert guard.before_model_call() == "proceed"

    # Parallel batches count as one round, not len(calls).
    batched = ProgressGuard()
    batched.note_tools([("fs_read", f'{{"path":"p{i}.py"}}', False) for i in range(TOOL_WINDOW)])
    assert batched.tools_since_progress == 1
    assert batched.before_model_call() == "proceed"

    # Identical call loops still pause even under skip_all or plan_mode.
    stuck = ProgressGuard()
    for _ in range(IDENTICAL_ROUNDS):
        stuck.note_tools([("shell", '{"command":"ls"}', False)])
    assert stuck.before_model_call(skip_all=True) == "pause"
    assert stuck.before_model_call(plan_mode=True) == "pause"


@pytest.mark.parametrize(
    "benign",
    [
        "MAX_TOKENS = 4096",
        'SSL_PRIVATE_KEY_PATH = "/etc/ssl/key.pem"',
        'CSRF_TOKEN_HEADER = "X-CSRF-Token"',
        'DEFAULT_TOKENIZER_MODEL = "cl100k_base"',
        "PASSWORD_MIN_LENGTH = 12",
        "sk-layout-container-primary",
        "task-runner-integration-v2beta",
        "flask-sqlalchemy-v3dev",
        "kiosk-display-mode-1080p",
        "ssh://git@github.com/org/repo.git",
        "postgres://postgres@localhost:5432/app",
        "Authorization: Bearer YOUR_API_KEY_HERE",
        "Authorization: Bearer example-token-name",
    ],
)
def test_redact_secrets_leaves_benign_code_identifiers_and_urls_alone(benign: str) -> None:
    assert redact_secrets(benign) == benign


def test_register_secret_value_does_not_poison_ordinary_words() -> None:
    register_secret_value("Authorization: Bearer z9x8c7v6b5n4m3")
    register_secret_value("production environment secretval12345")
    assert redact_secrets("Authorization header in production environment") == (
        "Authorization header in production environment"
    )
    assert redact_secrets("leak z9x8c7v6b5n4m3 here") == "leak [REDACTED] here"


def test_interactive_web_search_and_fetch_classify_as_class_b_not_c(tmp_path: Path) -> None:
    tier = TierConfig(
        slug="m",
        base_url="http://127.0.0.1:8000/v1",
        input_price=0,
        output_price=0,
        cache_read_price=0,
        context_window=32768,
        max_output_tokens=8192,
    )
    sess = Session(str(tmp_path))
    sess.config = ModelConfig(
        presets={"p": Preset(brain=tier, worker=tier, validator=tier)},
        active_preset="p",
        search=SearchConfig(base_url="https://search.example/search"),
    )
    clf = DecisionClassifier(session_boundary(sess))

    search_dec = clf.classify(
        DecisionRequest(
            tool_name="web_search",
            hosts=frozenset({"search.example"}),
            side_effect_class="ask",
        )
    )
    fetch_dec = clf.classify(
        DecisionRequest(
            tool_name="web_fetch",
            hosts=frozenset({"docs.python.org"}),
            side_effect_class="ask",
        )
    )
    assert search_dec.decision_class is DecisionClass.B
    assert fetch_dec.decision_class is DecisionClass.B

    # Autonomy runs keep strict Class C network boundary enforcement.
    sess.autonomy = True
    auto_clf = DecisionClassifier(session_boundary(sess))
    assert (
        auto_clf.classify(
            DecisionRequest(
                tool_name="web_fetch",
                hosts=frozenset({"docs.python.org"}),
                side_effect_class="ask",
            )
        ).decision_class
        is DecisionClass.C
    )


async def test_web_fetch_extracts_html_body_past_large_head_scripts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    big_script = "<script>" + ("var x = 1;\n" * 10_000) + "</script>"
    html = (
        f"<html><head>{big_script}</head>"
        "<body><main><p>ACTUAL ARTICLE BODY</p></main></body></html>"
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=html, headers={"content-type": "text/html"})

    transport = httpx.MockTransport(handler)
    real_client = httpx.AsyncClient

    def make_client(**kwargs: object) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return real_client(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(search_mod, "_endpoint", lambda: ("", 5.0, 8, 4_000))
    monkeypatch.setattr(search_mod.httpx, "AsyncClient", make_client)
    out = await search_mod.web_fetch(None, "http://127.0.0.1:3000/article")
    assert "ACTUAL ARTICLE BODY" in out
    assert "var x = 1" not in out
