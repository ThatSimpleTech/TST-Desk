"""How much text Ollama really holds, and asking it for more (TD-5518).

Ollama loads a model with a window it picks from the graphics card: 4,096
tokens below 24 GiB of video memory, whatever the model could hold. The
OpenAI-compatible API neither says so nor has a setting for it, and a longer
request loses its start, the app's own instructions first, without an error.
Ollama's own API on the same port says what a loaded model holds
(``/api/ps``) and what the model could hold (``/api/show``). A larger window
for the OpenAI-compatible API takes a model of its own with ``num_ctx`` set
(``/api/create``): a second name for the same weights, so the person's own
model stays as it was.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Any

from .config import TierConfig, is_loopback_url
from .late import httpx
from .model_setup import LIST_TIMEOUT, LOOPBACK_CONTEXT_WINDOW, default_max_output
from .net import direct_transport
from .protocol import TestedWindow, WindowFix

ENOUGH = 32_000
"""Below this the app's own text and a few files do not fit together."""

_RAISE = f"OLLAMA_CONTEXT_LENGTH={LOOPBACK_CONTEXT_WINDOW}"


@dataclass(frozen=True)
class Settled:
    """The model name to use, and the window it holds."""

    slug: str
    window: TestedWindow


class OllamaServer:
    """Ollama's own API beside the ``/v1`` address a model entry has.

    Every question is answered with None by a server that is not Ollama, or
    by one that did not answer: the caller then keeps what it assumed.
    """

    def __init__(self, base_url: str, api_key: str | None, load_timeout: float) -> None:
        self.base_url = base_url
        self._load_timeout = load_timeout
        self._root = base_url.rstrip("/").removesuffix("/v1")
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    async def held(self, model: str) -> int | None:
        """The window *model* is loaded with now, or None."""
        listed = await self._ask("GET", "/api/ps")
        rows = listed.get("models") if listed is not None else None
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and _full(row.get("name")) == _full(model):
                return _count(row.get("context_length"))
        return None

    async def show(self, model: str) -> dict[str, Any] | None:
        """What Ollama says about *model*, or None when it does not have it."""
        return await self._ask("POST", "/api/show", {"model": model})

    async def copy(self, model: str, name: str, window: int) -> bool:
        """Make *name*: the weights of *model*, opened with *window* tokens."""
        asked = {"model": name, "from": model, "parameters": {"num_ctx": window}, "stream": False}
        made = await self._ask("POST", "/api/create", asked)
        return made is not None and made.get("status") == "success"

    async def load(self, name: str) -> bool:
        """Load *name* into memory without asking it anything.

        That can take a while, so it waits as long as a request to a model.
        """
        asked = {"model": name, "stream": False}
        return await self._ask("POST", "/api/generate", asked, wait=self._load_timeout) is not None

    async def drop(self, name: str) -> None:
        """Take *name* away again; the weights it shares stay."""
        await self._ask("DELETE", "/api/delete", {"model": name})

    async def _ask(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        wait: float = LIST_TIMEOUT,
    ) -> dict[str, Any] | None:
        try:
            async with httpx.AsyncClient(
                timeout=wait, transport=direct_transport(self.base_url)
            ) as client:
                reply = await client.request(
                    method, f"{self._root}{path}", json=body, headers=self._headers
                )
            data = reply.json() if reply.is_success and reply.content else {}
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            return None
        return data if reply.is_success and isinstance(data, dict) else None


async def settle_window(server: OllamaServer, slug: str, *, may_change: bool) -> Settled | None:
    """Ask what *slug* holds, and for more when that is too little.

    Call it right after *slug* answered: only a loaded model has a window. A
    larger copy is used only when Ollama loads it and then says it holds
    more; one that does not help is taken away again, unless it was there
    before, when another entry may be using it. None when this is not Ollama.
    With *may_change* off nothing is made, only looked at.
    """
    held = await server.held(slug)
    if held is None:
        return None
    if held >= ENOUGH:
        return Settled(slug, TestedWindow(tokens=held))
    most = _most(await server.show(slug))
    goal = min(LOOPBACK_CONTEXT_WINDOW, most or LOOPBACK_CONTEXT_WINDOW)
    use, note = slug, ""
    if may_change and goal > held:
        name = _larger_name(slug, goal)
        was_there = await server.show(name) is not None
        if was_there or await server.copy(slug, name, goal):
            got = await server.held(name) if await server.load(name) else None
            if got is not None and got > held:
                note = (
                    f"Ollama gave this model {_short(held)} of memory, so TST Desk made a "
                    f"copy that holds {_short(got)} and uses that: {name}. "
                    "Your own model is unchanged."
                )
                use, held = name, got
            elif not was_there:
                await server.drop(name)
    if held >= ENOUGH:
        return Settled(use, TestedWindow(tokens=held, note=note))
    itself = most is not None and most < ENOUGH
    return Settled(
        use,
        TestedWindow(
            tokens=held,
            note=note,
            warning=_too_small(held, itself=itself),
            fixes=[WindowFix(text="Go back and choose another model that holds 32k or more.")]
            if itself
            else _fixes(server.base_url),
        ),
    )


def tier_changes(tier: TierConfig, settled: Settled) -> dict[str, float | int | str]:
    """What a role that runs the settled model has to change in config.yaml.

    The reply's room follows the window when it was the app's own choice for
    the old window, or when it no longer leaves room for the conversation.
    """
    window = settled.window.tokens
    reply = tier.max_output_tokens
    if reply == default_max_output(tier.context_window) or reply * 2 >= window:
        reply = default_max_output(window)
    wanted: dict[str, float | int | str] = {
        "slug": settled.slug,
        "context_window": window,
        "max_output_tokens": reply,
    }
    now = {
        "slug": tier.slug,
        "context_window": tier.context_window,
        "max_output_tokens": tier.max_output_tokens,
    }
    return {key: value for key, value in wanted.items() if value != now[key]}


def _too_small(held: int, *, itself: bool) -> str:
    if itself:
        return f"This model holds only {_short(held)}; TST Desk needs about 32k."
    return (
        f"Ollama is giving this model {_short(held)} of memory; TST Desk needs about 32k. "
        "Here is how to raise it:"
    )


def _fixes(base_url: str) -> list[WindowFix]:
    """How to raise Ollama's own default, for the computer it runs on.

    That is this computer for a loopback address; for another one every way
    is listed, since nothing here says which system it runs.
    """
    system = sys.platform if is_loopback_url(base_url) else ""
    app = WindowFix(
        text="In the Ollama app, open Settings and move the context length slider to 32k or more."
    )
    windows = WindowFix(
        text="Or set this in Windows under your account's environment variables, "
        "then quit Ollama and start it again:",
        command=_RAISE,
    )
    service = [
        WindowFix(
            text="If Ollama runs as a service on Linux, open its settings:",
            command="sudo systemctl edit ollama.service",
        ),
        WindowFix(text="Add these lines and save:", command=f'[Service]\nEnvironment="{_RAISE}"'),
        WindowFix(
            text="Then restart it:",
            command="sudo systemctl daemon-reload && sudo systemctl restart ollama",
        ),
    ]
    terminal = WindowFix(
        text="If you start Ollama from a terminal, stop it and start it with:",
        command=f"{_RAISE} ollama serve",
    )
    if system == "win32":
        return [app, windows]
    if system == "darwin":
        return [app, terminal]
    if system.startswith("linux"):
        return [*service, terminal]
    return [app, *service, terminal]


def _full(name: object) -> str:
    """An Ollama model name with the tag it means when none is written."""
    plain = str(name).strip().casefold()
    return plain if ":" in plain.rsplit("/", 1)[-1] else f"{plain}:latest"


def _larger_name(slug: str, window: int) -> str:
    """A name that says whose it is and what it holds, after the model's own."""
    tagged = ":" in slug.rsplit("/", 1)[-1]
    return f"{slug}{'-' if tagged else ':'}tst-desk-{_short(window)}"


def _most(shown: dict[str, Any] | None) -> int | None:
    """The longest text the model itself was made for: ``<family>.context_length``."""
    info = shown.get("model_info") if shown is not None else None
    if not isinstance(info, dict):
        return None
    return _count(info.get(f"{info.get('general.architecture')}.context_length"))


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _short(tokens: int) -> str:
    """4096 as ``4k``; a window that is not a round one is rounded down."""
    return f"{tokens // (1024 if tokens % 1024 == 0 else 1000)}k"
