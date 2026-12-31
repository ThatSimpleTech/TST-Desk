"""The four guardrails the owner chose for TST Desk's browser (TD-5471, TD-5472).

Stop refuses the model's actions; a local page is a read under the file
tools' folder rules; an action on a signed-in site asks once; a saved
login's password never reaches the model. Each against the scripted host.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from tests.browser_host import MemoryKeychain, PageHost, fake_host
from tests.test_security_suite import make_dispatcher
from tstd.autonomy import Boundary, DecisionClass, DecisionClassifier, DecisionRequest
from tstd.browser import PanelBrowserDriver
from tstd.browser.logins import LoginStore
from tstd.browser.panel import DO_NOT_RETRY
from tstd.browser.sites import SiteGrants, site_of
from tstd.policy import ApprovalOutcome
from tstd.session import Session
from tstd.tools import ToolDispatcher
from tstd.tools.browser import register_browser_handlers
from tstd.tools.dispatch import build_decision_request

CHAT = "chat-1"


class Asked:
    """An approval handler that says yes and remembers each card."""

    def __init__(self) -> None:
        self.cards: list[tuple[str, DecisionClass, str]] = []

    async def __call__(
        self,
        tool_call_id: str,
        tool: Any,
        arguments: dict[str, Any],
        decision_class: DecisionClass,
        summary: str,
        reason: str,
    ) -> ApprovalOutcome:
        self.cards.append((tool.name, decision_class, reason))
        return ApprovalOutcome(True)


@pytest.fixture
def memory_keychain(monkeypatch: pytest.MonkeyPatch) -> MemoryKeychain:
    return MemoryKeychain().install(monkeypatch)


def _chat(workspace: Path) -> Session:
    session = Session(str(workspace))
    session.id = CHAT
    return session


def _dispatcher(
    workspace: Path,
    host_path: Path,
    *,
    logins: LoginStore | None = None,
    grants: SiteGrants | None = None,
) -> tuple[ToolDispatcher, Asked]:
    dispatcher = make_dispatcher(workspace)
    register_browser_handlers(
        dispatcher,
        PanelBrowserDriver(host_path),
        logins=logins,
        grants=grants if grants is not None else SiteGrants(workspace / "sites.json"),
    )
    asked = Asked()
    dispatcher.approval_handler = asked
    return dispatcher, asked


# ── 1. Stop ──────────────────────────────────────────────────────────────


async def test_a_stopped_tab_refuses_with_the_hosts_words_and_says_not_to_retry(
    tmp_path: Path,
) -> None:
    host = PageHost()
    host.urls[CHAT] = "https://example.com/"
    host.stopped.add(CHAT)
    async with fake_host(tmp_path, host) as served:
        dispatcher, _ = _dispatcher(tmp_path, served.path)
        result = await dispatcher.dispatch(
            "c1", "browser_click", {"x": 1, "y": 1}, session=_chat(tmp_path)
        )
    assert result.error_code == "stopped"
    assert result.output.startswith("The person stopped the browser for this chat.")
    assert DO_NOT_RETRY in result.output


# ── 2. Local files follow the folder rules ───────────────────────────────


def _classify(url: str, workspace: Path) -> Any:
    from tstd.tools import create_registry

    tool = create_registry().get("browser_navigate")
    assert tool is not None
    request = build_decision_request(tool, {"url": url})
    return request, DecisionClassifier(Boundary(workspace_root=workspace)).classify(request)


def test_a_local_page_is_a_read_of_its_file(tmp_path: Path) -> None:
    inside = tmp_path / "site" / "index.html"
    request, decision = _classify(inside.as_uri(), tmp_path)
    assert request.reads == (inside,)
    assert decision.decision_class is DecisionClass.A
    _, outside = _classify("/etc/hosts", tmp_path)
    assert outside.decision_class is DecisionClass.C
    assert outside.rule.id == "path-outside-workspace"
    web, _ = _classify("https://example.com/", tmp_path)
    assert web.reads == ()


async def test_read_access_is_the_workspace_inside_it_and_the_folder_outside(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "ws"
    page = workspace / "docs" / "a.html"
    elsewhere = tmp_path / "other" / "b.html"
    for path in (page, elsewhere):
        await asyncio.to_thread(path.parent.mkdir, parents=True)
        await asyncio.to_thread(path.write_text, "<p>hi</p>")
    host = PageHost()
    async with fake_host(tmp_path, host) as served:
        dispatcher, asked = _dispatcher(workspace, served.path)
        chat = _chat(workspace)
        inside = await dispatcher.dispatch(
            "c1", "browser_navigate", {"url": str(page)}, session=chat
        )
        assert inside.status == "success" and asked.cards == []
        assert host.read_access[CHAT] == str(workspace.resolve())
        outside = await dispatcher.dispatch(
            "c2", "browser_navigate", {"url": elsewhere.as_uri()}, session=chat
        )
        assert outside.status == "success"
        # Outside the workspace asks, as a file tool's read there does.
        assert [(name, cls) for name, cls, _ in asked.cards] == [
            ("browser_navigate", DecisionClass.C)
        ]
        assert host.read_access[CHAT] == str(elsewhere.parent.resolve())
        await dispatcher.dispatch(
            "c3", "browser_navigate", {"url": "https://a.test/"}, session=chat
        )
        assert host.read_access[CHAT] is None


async def test_with_no_one_to_ask_a_page_outside_is_refused(tmp_path: Path) -> None:
    async with fake_host(tmp_path, PageHost()) as served:
        dispatcher, _ = _dispatcher(tmp_path / "ws", served.path)
        dispatcher.approval_handler = None
        result = await dispatcher.dispatch(
            "c1", "browser_navigate", {"url": "/etc/hosts"}, session=_chat(tmp_path)
        )
    assert result.error_code == "boundary_refusal"


# ── 3. Ask once per signed-in site ───────────────────────────────────────


@pytest.mark.parametrize(
    ("host", "site"),
    [
        ("mail.google.com", "google.com"),
        ("google.com", "google.com"),
        ("www.bbc.co.uk", "bbc.co.uk"),
        ("a.b.example.com.au", "example.com.au"),
        ("localhost", "localhost"),
        ("127.0.0.1", "127.0.0.1"),
        ("MAIL.Google.COM.", "google.com"),
    ],
)
def test_the_site_is_the_registrable_domain(host: str, site: str) -> None:
    assert site_of(host) == site


async def test_the_first_action_on_a_signed_in_site_asks_and_then_not_again(
    tmp_path: Path,
) -> None:
    host = PageHost()
    host.urls[CHAT] = "https://mail.google.com/inbox"
    host.password_hosts = ["accounts.google.com"]
    async with fake_host(tmp_path, host) as served:
        dispatcher, asked = _dispatcher(tmp_path, served.path)
        chat = _chat(tmp_path)
        first = await dispatcher.dispatch("c1", "browser_click", {"x": 1, "y": 1}, session=chat)
        again = await dispatcher.dispatch("c2", "browser_type", {"text": "hi"}, session=chat)
        read = await dispatcher.dispatch("c3", "browser_read", {}, session=chat)
    assert first.status == "success" and first.decision_class is DecisionClass.B
    assert asked.cards == [
        (
            "browser_click",
            DecisionClass.B,
            "The model wants to act on google.com, where you are signed in.",
        )
    ]
    assert chat.browser_sites == {"google.com"}
    assert again.decision_class is DecisionClass.A
    assert read.decision_class is DecisionClass.A


async def test_reading_screenshots_scrolling_and_other_sites_never_ask(tmp_path: Path) -> None:
    host = PageHost()
    host.urls[CHAT] = "https://mail.google.com/"
    host.password_hosts = ["google.com"]
    async with fake_host(tmp_path, host) as served:
        dispatcher, asked = _dispatcher(tmp_path, served.path)
        chat = _chat(tmp_path)
        for name, args in (
            ("browser_read", {}),
            ("browser_screenshot", {}),
            ("browser_scroll", {"dy": 100}),
            ("browser_wait", {"timeout_ms": 1}),
            ("browser_navigate", {"url": "https://example.com/"}),
        ):
            result = await dispatcher.dispatch("c", name, args, session=chat)
            assert result.status == "success", (name, result.output)
        # Now on example.com, where no password was typed: a click runs too.
        await dispatcher.dispatch("c", "browser_click", {"x": 1, "y": 1}, session=chat)
    assert asked.cards == []


async def test_opening_a_signed_in_site_asks_about_where_it_goes(tmp_path: Path) -> None:
    host = PageHost()
    host.password_hosts = ["github.com"]
    async with fake_host(tmp_path, host) as served:
        dispatcher, asked = _dispatcher(tmp_path, served.path)
        await dispatcher.dispatch(
            "c1", "browser_navigate", {"url": "https://github.com/me"}, session=_chat(tmp_path)
        )
    assert [reason for _, _, reason in asked.cards] == [
        "The model wants to act on github.com, where you are signed in."
    ]


async def test_signed_in_site_with_ask_rule_or_hook_keeps_site_reason_and_blocks_alert_approve(
    tmp_path: Path,
) -> None:
    """W5A-2: a workspace ask rule or before_tool hook must keep site_reason and hide Approve."""
    import sys

    from tstd.alerts import alert_for
    from tstd.browser.sites import site_reason
    from tstd.hooks import HookRunner
    from tstd.hooks_config import HookEntry, HooksConfig
    from tstd.policy import PolicyConfig, PolicyRule
    from tstd.protocol import ApprovalRequest

    host = PageHost()
    host.password_hosts = ["github.com"]
    async with fake_host(tmp_path, host) as served:
        # 1. Explicit workspace ask rule on browser_navigate.
        dispatcher, asked = _dispatcher(tmp_path, served.path)
        dispatcher.policy = PolicyConfig(rules=[PolicyRule(tool="browser_navigate", effect="ask")])
        chat = _chat(tmp_path)
        res = await dispatcher.dispatch(
            "c1", "browser_navigate", {"url": "https://github.com/settings"}, session=chat
        )
        assert res.status == "success"
        [(_, _, rule_reason)] = asked.cards
        assert site_reason("github.com") in rule_reason
        assert "policy rule" in rule_reason
        said = alert_for(
            ApprovalRequest(
                session_id=chat.id,
                tool_call_id="c1",
                tool_name="browser_navigate",
                arguments={"url": "https://github.com/settings"},
                decision_class="B",
                summary='Call browser_navigate({"url":"https://github.com/settings"})',
                reason=rule_reason,
                always_allow_label="Always allow on github.com",
                seq=1,
            )
        )
        assert said is not None and not said.can_approve and said.can_deny

        # 2. before_tool hook returning ask under Work freely.
        dispatcher2, asked2 = _dispatcher(tmp_path, served.path)
        dispatcher2.works_freely_fn = lambda: True
        chat2 = _chat(tmp_path)
        hook_cmd = (
            f'"{sys.executable}" -c '
            '\'import json; print(json.dumps({"decision": "ask", "reason": "check"}))\''
        )
        runner = HookRunner(chat2)
        runner.user = HooksConfig(before_tool=(HookEntry(command=hook_cmd),))
        chat2.hooks = runner
        res2 = await dispatcher2.dispatch(
            "c2", "browser_navigate", {"url": "https://github.com/settings"}, session=chat2
        )
        assert res2.status == "success"
        [(_, _, hook_reason)] = asked2.cards
        assert site_reason("github.com") in hook_reason
        assert "A hook asked for approval: check" in hook_reason
        said2 = alert_for(
            ApprovalRequest(
                session_id=chat2.id,
                tool_call_id="c2",
                tool_name="browser_navigate",
                arguments={"url": "https://github.com/settings"},
                decision_class="B",
                summary='Call browser_navigate({"url":"https://github.com/settings"})',
                reason=hook_reason,
                always_allow_label=None,
                seq=1,
            )
        )
        assert said2 is not None and not said2.can_approve and said2.can_deny


async def test_browser_asks_does_not_change_the_site_question(tmp_path: Path) -> None:
    request = DecisionRequest(
        tool_name="browser_click", actuates=True, is_mutation=True, signed_in_site="google.com"
    )
    for asks in (False, True):
        decision = DecisionClassifier(
            Boundary(workspace_root=tmp_path, browser_asks=asks)
        ).classify(request)
        assert decision.decision_class is DecisionClass.B
        assert decision.rule.id == "browser-signed-in-site"


async def test_a_site_allowed_always_does_not_ask(tmp_path: Path) -> None:
    grants = SiteGrants(tmp_path / "browser-sites.json")
    await grants.allow_always("google.com")
    host = PageHost()
    host.urls[CHAT] = "https://mail.google.com/"
    host.password_hosts = ["google.com"]
    async with fake_host(tmp_path, host) as served:
        dispatcher, asked = _dispatcher(tmp_path, served.path, grants=grants)
        await dispatcher.dispatch("c", "browser_click", {"x": 1, "y": 1}, session=_chat(tmp_path))
    assert asked.cards == []
    saved = json.loads(await asyncio.to_thread((tmp_path / "browser-sites.json").read_text))
    assert saved == {"sites": ["google.com"]}


async def test_a_saved_login_makes_its_site_signed_in(
    tmp_path: Path, memory_keychain: MemoryKeychain
) -> None:
    logins = await _logins(tmp_path, ("https://accounts.example.org/", "me", "pw"))
    host = PageHost()
    host.urls[CHAT] = "https://www.example.org/"
    async with fake_host(tmp_path, host) as served:
        dispatcher, asked = _dispatcher(tmp_path, served.path, logins=logins)
        await dispatcher.dispatch("c", "browser_click", {"x": 1, "y": 1}, session=_chat(tmp_path))
    assert [reason for _, _, reason in asked.cards] == [
        "The model wants to act on example.org, where you are signed in."
    ]


# ── 4. Saved logins: the password never reaches the model ───────────────

SECRET = "s3cret-Pa55word!"


async def _logins(tmp_path: Path, *rows: tuple[str, str, str]) -> LoginStore:
    export = tmp_path / "export.csv"
    lines = ["url,username,password", *(",".join(row) for row in rows)]
    await asyncio.to_thread(export.write_text, "\n".join(lines) + "\n")
    store = LoginStore(tmp_path / "data")
    await store.import_csv(export)
    return store


async def test_sign_in_types_the_saved_login_and_says_only_who(
    tmp_path: Path, memory_keychain: MemoryKeychain
) -> None:
    logins = await _logins(tmp_path, ("https://accounts.google.com/", "me@x.com", SECRET))
    host = PageHost()
    host.urls[CHAT] = "https://accounts.google.com/signin"
    async with fake_host(tmp_path, host) as served:
        dispatcher, _ = _dispatcher(tmp_path, served.path, logins=logins)
        chat = _chat(tmp_path)
        result = await dispatcher.dispatch("c1", "browser_sign_in", {}, session=chat)
        read = await dispatcher.dispatch("c2", "browser_read", {}, session=chat)
    assert host.filled == [("me@x.com", SECRET)]
    assert result.status == "success"
    assert "Signed in as me@x.com" in result.output and SECRET not in result.output
    assert "A saved login exists for google.com" in read.output


async def test_a_username_first_page_says_to_sign_in_again_for_the_password(
    tmp_path: Path, memory_keychain: MemoryKeychain
) -> None:
    logins = await _logins(tmp_path, ("https://login.test/", "me", SECRET))
    host = PageHost()
    host.urls[CHAT] = "https://login.test/"
    host.form = ["username"]
    async with fake_host(tmp_path, host) as served:
        dispatcher, _ = _dispatcher(tmp_path, served.path, logins=logins)
        result = await dispatcher.dispatch("c1", "browser_sign_in", {}, session=_chat(tmp_path))
    assert "password next" in result.output


async def test_several_logins_are_listed_by_username_and_one_can_be_picked(
    tmp_path: Path, memory_keychain: MemoryKeychain
) -> None:
    logins = await _logins(
        tmp_path, ("https://a.test/", "work@x.com", "pw1"), ("https://a.test/", "home@x.com", "pw2")
    )
    host = PageHost()
    host.urls[CHAT] = "https://a.test/login"
    async with fake_host(tmp_path, host) as served:
        dispatcher, _ = _dispatcher(tmp_path, served.path, logins=logins)
        chat = _chat(tmp_path)
        several = await dispatcher.dispatch("c1", "browser_sign_in", {}, session=chat)
        picked = await dispatcher.dispatch(
            "c2", "browser_sign_in", {"login": "home@x.com"}, session=chat
        )
    assert several.error_code == "choose_login"
    assert "home@x.com, work@x.com" in several.output and "pw" not in several.output
    assert picked.status == "success" and host.filled == [("home@x.com", "pw2")]


async def test_no_saved_login_and_no_form_say_so(
    tmp_path: Path, memory_keychain: MemoryKeychain
) -> None:
    logins = await _logins(tmp_path, ("https://a.test/", "me", SECRET))
    host = PageHost()
    host.urls[CHAT] = "https://b.test/"
    async with fake_host(tmp_path, host) as served:
        dispatcher, _ = _dispatcher(tmp_path, served.path, logins=logins)
        chat = _chat(tmp_path)
        none = await dispatcher.dispatch("c1", "browser_sign_in", {}, session=chat)
        host.urls[CHAT] = "https://a.test/"
        host.form = []
        no_form = await dispatcher.dispatch("c2", "browser_sign_in", {}, session=chat)
    assert none.error_code == "no_saved_login" and "b.test" in none.output
    assert no_form.error_code == "no_form"


async def test_signing_in_with_another_sites_login_follows_the_page_s_site(
    tmp_path: Path, memory_keychain: MemoryKeychain
) -> None:
    # The owner's call: a saved login may be used on any page; only the
    # page's own site decides whether to ask (guardrail 3), as for any action.
    logins = await _logins(tmp_path, ("https://accounts.google.com/", "me", SECRET))
    host = PageHost()
    host.urls[CHAT] = "https://other.test/login"
    async with fake_host(tmp_path, host) as served:
        dispatcher, asked = _dispatcher(tmp_path, served.path, logins=logins)
        result = await dispatcher.dispatch(
            "c1", "browser_sign_in", {"login": "google.com"}, session=_chat(tmp_path)
        )
    assert asked.cards == []
    assert result.status == "success" and len(host.filled) == 1


async def test_sign_in_without_saved_logins_set_up_says_so(tmp_path: Path) -> None:
    host = PageHost()
    host.urls[CHAT] = "https://a.test/"
    async with fake_host(tmp_path, host) as served:
        dispatcher, _ = _dispatcher(tmp_path, served.path)
        result = await dispatcher.dispatch("c1", "browser_sign_in", {}, session=_chat(tmp_path))
    assert result.error_code == "no_saved_logins" and host.filled == []
