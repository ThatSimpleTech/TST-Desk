"""Saved logins for TST Desk's browser (TD-5472).

Imported from a password manager's CSV export. Each login is its own
keychain item; ``{data_dir}/browser-logins.json`` is the index (site,
address, username, keychain account) and holds no password. A password
leaves the keychain only to be typed into a page by the host, and never
reaches a log, the audit log, a tool's arguments or result, or the model.
"""

from __future__ import annotations

import asyncio
import base64
import csv
import hashlib
import io
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .. import keychain
from ..late_model import BaseModel
from ..logging import get_logger
from .sites import site_of_url

log = get_logger("tstd.browser")

LOGINS_FILE = "browser-logins.json"
ACCOUNT_PREFIX = "browser-login:"
# The macOS keychain helper reads one line of at most 4095 bytes, which
# also carries the account, service and label (keychain_macos).
MAX_SECRET_CHARS = 3600
# Header names the common exports use (Chrome, Apple Passwords, Firefox,
# Bitwarden, 1Password), matched case-insensitively.
_URL_COLUMNS = ("url", "login_uri", "website")
_USER_COLUMNS = ("username", "login_username")
_PASSWORD_COLUMNS = ("password", "login_password")


class SavedLogin(BaseModel):
    """One login as the index keeps it: no password."""

    site: str
    url: str
    username: str
    account: str


class _Secret(BaseModel):
    url: str
    username: str
    password: str


@dataclass(frozen=True)
class ImportResult:
    imported: int
    skipped: int


class LoginError(Exception):
    """A plain-English reason an import or removal did not happen. Never a password."""


def account_for(site: str, username: str) -> str:
    """The keychain account: the site plus a hash, so a username is not in the name."""
    digest = hashlib.sha256(username.encode("utf-8")).hexdigest()[:16]
    return f"{ACCOUNT_PREFIX}{site}:{digest}"


def _column(header: list[str], names: tuple[str, ...]) -> str | None:
    by_lower = {name.strip().lower(): name for name in header}
    return next((by_lower[n] for n in names if n in by_lower), None)


def parse_export(text: str) -> tuple[list[_Secret], int]:
    """The logins in a CSV export, and how many rows were skipped.

    A row without an address or password is skipped, and so is one whose
    address is not a web address (an app's entry), since it has no site.

    Raises:
        LoginError: The file has no address or password column.
    """
    reader = csv.DictReader(io.StringIO(text))
    header = list(reader.fieldnames or [])
    url_col = _column(header, _URL_COLUMNS)
    pass_col = _column(header, _PASSWORD_COLUMNS)
    user_col = _column(header, _USER_COLUMNS)
    if url_col is None or pass_col is None:
        raise LoginError(
            "This file has no address or password column. Export the passwords as CSV "
            "from Chrome, Apple Passwords, Firefox, Bitwarden or 1Password."
        )
    found: list[_Secret] = []
    skipped = 0
    for row in reader:
        url = (row.get(url_col) or "").strip()
        password = row.get(pass_col) or ""
        username = (row.get(user_col) or "").strip() if user_col else ""
        if not url or not password or site_of_url(url) is None:
            skipped += 1
            continue
        found.append(_Secret(url=url, username=username, password=password))
    return found, skipped


def _encode(secret: _Secret) -> str:
    # The keychain helper takes printable ASCII on one line only.
    return base64.b64encode(secret.model_dump_json().encode("utf-8")).decode("ascii")


class LoginStore:
    """The saved logins: the index on disk, the passwords in the keychain."""

    def __init__(self, data_dir: Path) -> None:
        self.path = data_dir / LOGINS_FILE
        self._logins: list[SavedLogin] | None = None
        self._lock = asyncio.Lock()

    async def logins(self) -> list[SavedLogin]:
        if self._logins is None:
            self._logins = await asyncio.to_thread(_read_index, self.path)
        return list(self._logins)

    async def sites(self) -> set[str]:
        return {login.site for login in await self.logins()}

    async def for_site(self, site: str) -> list[SavedLogin]:
        return [login for login in await self.logins() if login.site == site]

    async def import_csv(self, path: Path) -> ImportResult:
        """Save every login in the export at *path*. The file itself is left alone.

        Raises:
            LoginError: The file cannot be read or is not an export.
            keychain.KeychainError: The keychain refused a login.
        """
        try:
            text = await asyncio.to_thread(path.read_text, encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise LoginError(f"The file could not be read: {type(exc).__name__}.") from exc
        found, skipped = parse_export(text)
        async with self._lock:
            logins = {(item.site, item.username): item for item in await self.logins()}
            imported = 0
            for secret in found:
                site = site_of_url(secret.url) or ""
                encoded = _encode(secret)
                if len(encoded) > MAX_SECRET_CHARS:
                    skipped += 1
                    continue
                account = account_for(site, secret.username)
                await keychain.store_browser_login(account, encoded)
                logins[(site, secret.username)] = SavedLogin(
                    site=site, url=secret.url, username=secret.username, account=account
                )
                imported += 1
            await self._save(list(logins.values()))
        return ImportResult(imported=imported, skipped=skipped)

    async def remove(self, site: str, username: str) -> None:
        """Forget one login: its keychain item and its index row.

        Raises:
            LoginError: There is no such saved login.
        """
        async with self._lock:
            logins = await self.logins()
            gone = [x for x in logins if x.site == site and x.username == username]
            if not gone:
                who = username or "(no username)"
                raise LoginError(f"There is no saved login for {who} on {site}.")
            for login in gone:
                try:
                    await keychain.delete_browser_login(login.account)
                except keychain.KeychainNotFound:
                    log.info("saved login's keychain item was already gone")
            await self._save([x for x in logins if x not in gone])

    async def password(self, login: SavedLogin) -> str:
        """The password, read from the keychain to be typed. Never log it.

        Raises:
            keychain.KeychainError: The item is missing or unreadable.
        """
        raw = await keychain.get_browser_login(login.account)
        try:
            return _Secret.model_validate_json(base64.b64decode(raw)).password
        except (ValueError, ValidationError) as exc:
            # The message names the account only, never the value read.
            raise keychain.KeychainError(f"saved login {login.account} is unreadable") from exc

    async def _save(self, logins: list[SavedLogin]) -> None:
        logins.sort(key=lambda x: (x.site, x.username))
        await asyncio.to_thread(_write_index, self.path, logins)
        self._logins = logins


def _read_index(path: Path) -> list[SavedLogin]:
    try:
        raw: Any = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        log.warning("browser-logins.json not read: %s", type(exc).__name__)
        return []
    rows = raw.get("logins") if isinstance(raw, dict) else None
    out: list[SavedLogin] = []
    for row in rows if isinstance(rows, list) else []:
        try:
            out.append(SavedLogin.model_validate(row))
        except ValidationError:
            continue
    return out


def _write_index(path: Path, logins: list[SavedLogin]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    body = {"logins": [login.model_dump() for login in logins]}
    # Usernames are personal, so only the owner reads the index.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(body, indent=2) + "\n")
    os.replace(tmp, path)
