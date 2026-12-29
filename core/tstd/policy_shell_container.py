"""The program that ``docker exec web curl x`` starts in a container, without a shell (TD-5608).

It stands behind the tool's own options and the name of the container, the image or the pod.
Which word that is hangs on which options take the next word as their value (``-e A=b``) and
which take none (``-it``), so this module knows the options of the five commands it reads.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class _Options:
    """Those of one command. Named are the long ones that take no value: they are the few, and
    a new one is more often of the other kind."""

    short_value: str
    long_flag: frozenset[str]


_DOCKER = _Options(
    short_value="cHl",
    long_flag=frozenset({"debug", "help", "tls", "tlsverify", "version"})
    | {"noout", "remote", "syslog", "trace", "transient-store"},  # podman's
)
_RUN = _Options(
    short_value="acehlmpuvw",
    long_flag=frozenset({"detach", "disable-content-trust", "help", "init", "interactive"})
    | {"no-healthcheck", "oom-kill-disable", "privileged", "publish-all", "quiet", "read-only"}
    | {"rm", "sig-proxy", "tty", "use-api-socket"}
    | {"env-host", "http-proxy", "no-hostname", "no-hosts", "passwd", "read-only-tmpfs"}
    | {"replace", "rmi", "rootfs", "tls-verify", "unsetenv-all"},  # podman's, from env-host on
)
_EXEC = _Options(
    short_value="euw",
    long_flag=frozenset({"detach", "help", "interactive", "privileged", "tty"})
    | {"latest", "no-session"},  # podman's
)
#: kubectl takes its general options behind ``exec`` as well.
_KUBECTL = _Options(
    short_value="cfnsv",
    long_flag=frozenset({"help", "quiet", "stdin", "tty", "disable-compression"})
    | {"insecure-skip-tls-verify", "match-server-version", "warnings-as-errors"},
)


def started_in_container(name: str, args: Sequence[str]) -> list[str]:
    """The program that *name* (``docker``, ``podman``, ``kubectl``) starts in a container and
    its words, or an empty list when none is named: the image's own program is not in the line.
    """
    runs = _kubectl(args) if name == "kubectl" else _docker(args)
    return [] if runs[:1] and runs[0].startswith("-") else runs


def _docker(args: Sequence[str]) -> list[str]:
    left, _ = _behind(args, _DOCKER)
    if left[:1] == ["container"]:
        left = left[1:]
    if left[:1] == ["exec"]:
        left, given = _behind(left[1:], _EXEC)
        # podman finds the container by these, and no name follows.
        return left if given.keys() & {"l", "latest", "cidfile"} else left[1:]
    if left[:1] == ["run"]:
        left, given = _behind(left[1:], _RUN)
        entrypoint = given.get("entrypoint")
        return [entrypoint, *left[1:]] if entrypoint else left[1:]
    return []


def _kubectl(args: Sequence[str]) -> list[str]:
    left, _ = _behind(args, _KUBECTL)
    if left[:1] != ["exec"]:
        return []
    left, given = _behind(left[1:], _KUBECTL)
    if "--" in given:  # the pod came from `-f`
        return left
    return _behind(left[1:], _KUBECTL)[0]


def _behind(words: Sequence[str], options: _Options) -> tuple[list[str], dict[str, str]]:
    """The words behind the options that *words* begin with, and those options with their
    values. ``--`` ends them, and is named among them."""
    given: dict[str, str] = {}
    at = 0
    while at < len(words) and words[at].startswith("-") and words[at] != "-":
        word, following = words[at], words[at + 1] if at + 1 < len(words) else ""
        at += 1
        if word == "--":
            given[word] = ""
            break
        if word.startswith("--"):
            name, sign, value = word[2:].partition("=")
            takes_next = not sign and name not in options.long_flag
            given[name] = following if takes_next else value
        else:
            letters = word[1:]
            valued = next((n for n, x in enumerate(letters) if x in options.short_value), None)
            flags = letters if valued is None else letters[:valued]
            given |= dict.fromkeys(flags, "")
            takes_next = valued == len(letters) - 1
        at += takes_next
    return list(words[at:]), given
