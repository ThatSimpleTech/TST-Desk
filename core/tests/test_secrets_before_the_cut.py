"""A secret is taken out before a text is cut (TD-5612).

A key is known by its whole shape. "Run `…https://ghp_…@github.com`" cut at 200 letters ended
in the first half of the key, which no longer looked like one: the card, the alert and the
mail showed it. Every key here is made up.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import tstd
from tstd.alert_text import message_for
from tstd.alerts import alert_for
from tstd.autonomy.dod import _JUDGED_HEAD, JUDGED_CHARS, judged_part
from tstd.clip_text import keep_end, keep_start, one_line
from tstd.goal_end import short_reason
from tstd.goal_steps import read_answer
from tstd.held_asks import HeldAsks
from tstd.logging import redact_structure
from tstd.notify.email import job_title
from tstd.plan_review import plan_review_text
from tstd.policy import _on
from tstd.protocol import HeldAsk, PlanReview, TurnComplete
from tstd.session_store import title_from_user_message
from tstd.shell_jobs import ShellJob
from tstd.stop_check import _DETAIL_HEAD, DETAIL_CHARS, clip_detail
from tstd.task_list import _fitted
from tstd.todo_loop import _fits
from tstd.turn_card import card_line, make_card
from tstd.turn_outcome import _checks, _first_line, _missing
from tstd.turn_place import _in_words
from tstd.turn_wait import AgentWait, _command
from tstd.work_checks import named_files, shown_command
from tstd.worker_jobs import WorkerJob

_LETTERS = "aB3dE6gH9jK2mN5pQ8rS1tU4vW7xY0zA3bC6dE9f"
_GITHUB = f"ghp_{_LETTERS[:36]}"
_OPENAI = f"sk-proj-{_LETTERS}T3BlbkFJ{_LETTERS[:20]}"
_ANTHROPIC = f"sk-ant-api03-{(_LETTERS * 2)[:80]}-AA"
_AWS = f"mAdE+up/{_LETTERS[:32]}"
_SLACK = f"xoxb-123456789012-1234567890123-{_LETTERS[:24]}"
_PASSWORD = "h7Made!Up2k9Word"
#: How a secret stands in a command: the command, and the secret in it.
KINDS = {
    "github": (f"git push https://{_GITHUB}@github.com/ann/shop.git main", _GITHUB),
    "openai": (f"python ask.py {_OPENAI}", _OPENAI),
    "anthropic": (f"python ask.py {_ANTHROPIC}", _ANTHROPIC),
    "aws": (f"AWS_SECRET_ACCESS_KEY={_AWS} aws s3 ls", _AWS),
    "slack": (f"slack-post {_SLACK} hello", _SLACK),
    "bearer": (
        f"curl -H 'Authorization: Bearer {_LETTERS[:32]}' https://api.example.com/v1",
        _LETTERS[:32],
    ),
    "address": (f"psql postgres://ann:{_PASSWORD}@db.example.com/shop", _PASSWORD),
    "flag": (f"mysql --password {_PASSWORD} shop", _PASSWORD),
    "variable": (f"API_KEY={_LETTERS[:24]} npm run deploy", _LETTERS[:24]),
}
#: More letters of a secret in one piece than this are too many.
_SEEN = 4


def seen(secret: str, text: str) -> int:
    """The most letters of *secret* that stand in *text* in one piece."""
    most = 0
    for at in range(len(secret)):
        while at + most < len(secret) and secret[at : at + most + 1] in text:
            most += 1
    return most


def ending(command: str) -> TurnComplete:
    """An ending that asks for *command*, as it goes into the chat and to every channel."""
    ask = HeldAsk(id="a", kind="call", tool_name="shell", summary=f"Run `{command}`")
    card = make_card("needs_you", [_need(command)], [], held=[ask])
    event = TurnComplete(
        session_id="s",
        tokens=0,
        cost=0,
        tier="worker",
        duration=0,
        outcome="needs_you",
        card=card,
        seq=1,
    )
    return TurnComplete.model_validate(redact_structure(event.model_dump()))


def _need(command: str) -> Any:
    ask = HeldAsk(id="a", kind="call", tool_name="shell", summary=f"Run `{command}`")
    return HeldAsks.need(SimpleNamespace(waiting=[ask, ask]))  # type: ignore[arg-type]


def _failing(item: str, detail: str) -> Any:
    check: Any = SimpleNamespace(outcome="failed", failing=[(item, detail)])
    todo: Any = SimpleNamespace(work=SimpleNamespace(failing=[]))
    return _checks(todo, check)[0]


def _command_of(text: str) -> ShellJob:
    return ShellJob(job_id="j", command=text, kill=None)  # type: ignore[arg-type]


def _job(text: str) -> Any:
    return _command_of(text).info()


def _waits(text: str) -> AgentWait:
    return AgentWait(tool_call_id="c", why="", job=_command_of(text), until=None)


def _printed(text: str) -> str:
    job = _command_of("npm run build")
    job.output.append(text)
    return job.output.last(20, 2000)


def _helper(text: str) -> Any:
    return WorkerJob(id="w-1", call_id="c", label=text, kind="worker", task=text).info()


#: What a person or another service gets, and how many letters of the text it holds.
SHOWN: dict[str, tuple[Callable[[str], str | None], int]] = {
    "the card": (lambda text: ending(text).card.line, 200),  # type: ignore[union-attr]
    "tst run": (lambda text: card_line(ending(text).model_dump()), 200),
    "a message to Slack, ntfy, Discord, Telegram or a mail": (
        lambda text: message_for(ending(text)),
        200,
    ),
    "the alert": (lambda text: alert_for(ending(text)).text, 200),  # type: ignore[union-attr]
    "the list of what is left": (lambda text: _need(text).text, 200),
    "a check": (shown_command, 200),
    "a done-check's item": (lambda text: _failing(text, "").text, 200),
    "the end of a check's output": (lambda text: _failing("x", text).reason, 500),
    "what a reply misses": (lambda text: _missing(text[:480]).text, 200),
    "a plan's first line": (_first_line, 500),
    "a plan in a notice": (
        lambda text: plan_review_text(
            PlanReview(session_id="s", tool_call_id="c", plan=text, seq=1)
        ),
        120,
    ),
    "a done-check's detail": (clip_detail, _DETAIL_HEAD),
    "the end of a done-check's detail": (clip_detail, DETAIL_CHARS - _DETAIL_HEAD - 3),
    "what the judge reads": (judged_part, _JUDGED_HEAD),
    "the end of what the judge reads": (judged_part, JUDGED_CHARS - _JUDGED_HEAD - 3),
    "the reason of an answer": (lambda text: read_answer(f"No: {text}", "goal"), 500),  # type: ignore[dict-item, return-value]
    "short steps": (lambda text: short_reason({"a": text}), 500),
    "a step on the list": (lambda text: _fitted("content", text), 200),
    "the app's own step": (_fits, 200),
    "a chat's title": (title_from_user_message, 60),
    "a mail's subject": (job_title, 60),
    "a background command": (lambda text: _job(text).command, 500),
    "a call that a restart cut": (lambda text: _in_words("shell", f'{{"command": "{text}"}}'), 120),
    "files": (lambda text: named_files([text], 200), 200),
    "a helper's label": (lambda text: _helper(text).label, 80),
    "a helper's task": (lambda text: _helper(text).task, 300),
    "a rule's match": (_on, 80),
    "a command that the chat waits for": (lambda text: _waits(text).shown().command, 200),
    "a command that ended": (lambda text: _command(_command_of(text), 80), 80),
    "the end of what a command printed": (_printed, 2000),
}


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("place", SHOWN)
def test_no_part_of_a_key_is_shown_wherever_the_cut_falls(place: str, kind: str) -> None:
    show, limit = SHOWN[place]
    command, secret = KINDS[kind]
    at = command.index(secret)
    # What makes the text too long; both ends of a detail are kept, and of a reply.
    more = " and so on" * (250 if re.search("detail|judge|printed", place) else 60)
    worst = (0, 0)
    for left in range(-3, len(secret) + 24, 3):  # about so many letters of it before the cut
        # The key stands where the beginning that is kept ends, and where the end begins.
        before, behind = max(0, limit - at - left), max(0, limit - len(command) + at + left)
        for text in (f"{_words(before)}{command}{more}", f"{more}{command}{_words(behind)}"):
            worst = max(worst, (seen(secret, str(show(text) or "")), left))
    assert worst[0] <= _SEEN, f"{worst[0]} letters of the key, {worst[1]} of them before the cut"


def _words(chars: int) -> str:
    return ("word " * (chars // 5 + 1))[:chars]


# ── No cut without it ────────────────────────────────────────────────────

#: What reads like a length that a text is cut to.
_LENGTH = re.compile(
    r"CHARS|LIMIT|_MAX|MAX_|CAP\b|_LEN|LENGTH|SHOWN|KEPT|KEEP|_HEAD"
    r"|limit|max_|room|budget|chars|width|half|tail|left|head"
)
#: The cuts that show nobody a secret, each with why. ``clip_text`` is for all the others.
FINE = {
    "no text, or a name made of plain letters": """
        attachment_extract.py:sniff_document attachment_office.py:_declares_dtd
        audit_queries.py:usage_rollup autonomy/charter.py:charter_slug
        autonomy/destructive.py:put_in autonomy/wakeup.py:_changed_paths
        autonomy/wakeup.py:_named browser/chrome_beside.py:keep browser/chrome_files.py:host_name
        browser/chrome_pipe.py:_write browser/page_read.py:element_from_box
        browser/page_read.py:parse_page_read browser/page_read.py:render_page_read
        call_ids.py:_own_id code_feed.py:read_feed config.py:allocate_credential_id
        prompt_images.py:cap_prompt_images session_persist.py:_parts_file
        config.py:slugify_credential_name config_yaml_edit.py:_replace_block_scalar
        context/manifest.py:_folders context_fit.py:_trim_steps file_rewind.py:_ls_tree
        file_rewind.py:plan_rewind goal_steps.py:_record grok_home.py:list_grok_sessions
        job_checks.py:last_lines job_checks.py:shown mcp_import.py:parse_import
        mcp_import.py:slug_id mcp_import_apply.py:_ready mcp_settings.py:_free_entry
        mcp_values.py:entry_for_name note_merge.py:_both notify/email_markdown.py:_table
        policy_shell_words.py:_expand_braces policy_shell_words.py:deny_readings
        read_aloud_engine.py:trim remote_devices.py:display_code
        remote_devices.py:sanitize_device_name sandbox/space_folders.py:project_folder
        scheduler/history.py:_write_capped
        screen/frames.py:png_size sent_files.py:_cut_utf8 session_index.py:match_expression
        shell_jobs.py:_prune task_list.py:_with_kept task_list.py:change_list
        task_list.py:merge_left_out tools/browser_check.py:_shown
        tools/delegate_background.py:_last_steps tools/lsp.py:_render_locations
        tools/results.py:truncate_output tools/search.py:file tools/search_skips.py:_names
        tools/tool_search.py:search_tools tools/tool_search.py:tool_search turn_fold.py:gather
        undo_plan.py:_id_of undo_room.py:key_of undo_view.py:_mark wires.py:call_id
        worker_jobs.py:_trim worktree_close.py:name_list
    """,
    "its secrets were taken out just before": """
        audit_conn.py:said audit_rows.py:_shown chat_history_rows.py:_cut
        connectors/google_models.py:scrub connectors/microsoft_models.py:scrub
        failure_wording.py:_one_line loop.py:_provider_failure loop.py:agent_loop
        notify/email.py:_public_error provider.py:_parse_error provider.py:_parse_stream_chunk
        provider.py:_send scheduler/grace.py:parse_grace scheduler/models.py:normalize_summary
        scheduler/templates.py:_public_id session_store.py:title_from_user_message
        tools/dispatch.py:_dispatch tools/web_page.py:shown_url
    """,
    "read, not shown": """
        goal_end.py:_not_made grok_loop.py:_is_leaked_tool_json logging.py:_line_end
        program_secrets.py:open_command quiet_reply.py:_is_label refusal_words.py:_in_prose
        reply_names.py:_places undo_steps.py:words_of
        tools/edit_hint.py:_candidates tools/edit_hint.py:_closest
    """,
    "for the model alone, which has the whole text too": """
        compaction.py:compact_on_request compaction_files.py:_read_notebook
        compaction_files.py:_read_text compaction_model.py:_cut context/manifest.py:_render_lines
        compaction_model.py:compact_manual compaction_model.py:transcript
        compaction_text.py:_truncate compaction_words.py:find_words
        context/workers.py:parse_worker context_clear.py:_target context_fit.py:_shorten_value
        context_fit.py:elide_tool_text mcp/deferral.py:_summary tools/tool_search.py:_one_line
        turn_fold.py:_cut
    """,
    "a program's or a parser's own words about itself": """
        mcp/jsonrpc.py:refuse_outside_refs provider.py:_stream_exchange
        sandbox/box_memory.py:hold sandbox/bwrap.py:probe sandbox/chat_box.py:_watch
    """,
    "what a page, a file or a command holds, in pieces that follow each other": """
        shell_jobs.py:append shell_jobs.py:ends shell_jobs.py:read
        tools/edit_hint.py:_shown tools/handlers.py:_read_pdf_file
        tools/shell_output.py:_keep tools/web_search.py:_read_body
        tools/web_search.py:web_search
    """,
    "the person's own: their hook gets the call as it is, their window the file": """
        hooks.py:after_tool session_lifecycle.py:folder_trust_local
    """,
    "the app's own question to a model, and what it answered": """
        daemon.py:_auto_refresh_cards daemon.py:_test_model daemon.py:ask
    """,
}
#: These need ``clip_text`` too, and do not have it yet.
OPEN: set[str] = set()


def _has_a_length(bound: ast.expr | None) -> bool:
    return bound is not None and any(
        (isinstance(part, ast.Constant) and isinstance(part.value, int) and part.value >= 20)
        or (isinstance(part, ast.Name) and _LENGTH.search(part.id) is not None)
        or (isinstance(part, ast.Attribute) and _LENGTH.search(part.attr) is not None)
        for part in ast.walk(bound)
    )


def _cuts(source: str) -> set[str]:
    """The functions of a file that cut something to a length by themselves."""
    found: set[str] = set()

    def look(node: ast.AST, function: str) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            function = node.name
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.ctx, ast.Load)
            and isinstance(node.slice, ast.Slice)
            and (_has_a_length(node.slice.upper) or _has_a_length(node.slice.lower))
        ):
            found.add(function)
        for child in ast.iter_child_nodes(node):
            look(child, function)

    look(ast.parse(source), "")
    return found


def test_no_text_is_cut_without_a_look_for_secrets() -> None:
    """Cut a text that somebody sees with ``clip_text``; another cut goes on the list above."""
    root = Path(tstd.__file__).parent
    cut = {
        f"{path.relative_to(root).as_posix()}:{function}"
        for path in root.rglob("*.py")
        if path.name != "clip_text.py" and not path.name.startswith("e2e_")
        for function in _cuts(path.read_text(encoding="utf-8"))
    }
    fine = {name for names in FINE.values() for name in names.split()}
    assert sorted(cut - fine - OPEN) == []
    assert sorted(fine - cut) == [], "no such cut any more: take it off the list"


def test_the_look_finds_a_cut() -> None:
    assert _cuts("def f(t):\n    return t[:200] + '...'") == {"f"}
    assert _cuts("def f(t):\n    return t[: _SHOWN_CHARS - 1]") == {"f"}
    assert _cuts("def f(t):\n    return t[-limit:]") == {"f"}
    assert _cuts("def f(t):\n    return t[:3] + t[i + 1:]") == set()


# ── The function itself ──────────────────────────────────────────────────


def test_what_has_no_secret_is_cut_as_before() -> None:
    assert keep_start("a few words", 11) == one_line("a  few\nwords", 11) == "a few words"
    assert keep_start("a few words", 7) == "a few\u2026"
    assert keep_start("a few words", 6, "") == "a few "
    assert keep_end("a few words", 5) == "words"
    assert keep_end("a few words", 6, "\u2026") == "\u2026words"


def test_a_password_on_the_next_line_of_a_command_goes_too() -> None:
    assert _PASSWORD not in one_line(f"mysql --password \\\n  {_PASSWORD} shop", 200)


def test_keep_end_does_not_strand_a_low_entropy_named_secret() -> None:
    from tstd.named_secrets import without_named_secrets

    secret = "madeuphorse"
    for cmd in (
        f"mysql --password {secret} ",
        f"API_KEY={secret} ",
        f'{{"password": "{secret}"}} ',
    ):
        text = cmd + "x" * 120
        for limit in range(115, len(text) + 1):
            clipped = keep_end(text, limit)
            assert len(clipped) <= limit
            assert secret not in without_named_secrets(clipped)


@pytest.mark.parametrize("cut", [keep_start, keep_end])
def test_a_very_long_text_is_not_read_to_its_other_end(cut: Callable[[str, int], str]) -> None:
    """A minified file is one line of megabytes; what is far from the cut does not count."""
    command, secret = KINDS["github"]
    long = f"{command} {'word ' * 100_000}{command}"
    assert seen(secret, cut(long, 60)) <= _SEEN
    # So much of what is near is a secret that the far end of it comes into view.
    keys = " ".join([f"ghp_{_LETTERS * 60}"] * 40)
    for left in range(0, 40, 7):
        text = f"{'x' * left} {keys}"
        assert re.search(r"B3dE|Y0zA", cut(text, 4000)) is None


def test_program_secrets_runs_in_linear_time_on_repetitive_inputs() -> None:
    """Adversarial repetitions of \\, ., -, mysql, and mariadb- stay O(N) (no ReDoS)."""
    import time

    from tstd.program_secrets import open_command, program_secret_spans

    cases = [
        ("quoted_backslashes", 'mysql -p"' + "\\" * 20_000 + 'x"'),
        ("raw_backslashes", "curl -u " + "\\" * 20_000 + "x"),
        ("dots", "mysql -p" + "." * 20_000 + ":x"),
        ("dashes", "mysql -p" + "-" * 20_000 + ":x"),
        ("mysql_repeat", "mysql" * 20_000 + "="),
        ("mariadb_repeat", "mariadb-" * 20_000 + "="),
        ("mariadb_prefixed", "x" + "mariadb" * 20_000),
        ("mysql_semicolon", "mysql; " * 10_000),
    ]
    for name, payload in cases:
        t0 = time.monotonic()
        program_secret_spans(payload)
        open_command(payload)
        elapsed = time.monotonic() - t0
        assert elapsed < 0.2, f"{name} took {elapsed:.3f}s (>= 0.2s)"
