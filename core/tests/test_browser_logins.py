"""Saved logins for the browser (TD-5472): import, keychain items, index, removal.

The keychain is an in-memory stand-in; the test checks what is stored
there and that the index on disk never holds a password.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from tests.browser_host import MemoryKeychain
from tstd.browser.logins import LoginError, LoginStore, account_for, parse_export

SECRET = "hunter2-correct-horse"


@pytest.fixture
def memory_keychain(monkeypatch: pytest.MonkeyPatch) -> MemoryKeychain:
    return MemoryKeychain().install(monkeypatch)


EXPORTS = {
    "chrome": "name,url,username,password,note\n"
    f"Google,https://accounts.google.com/,me@x.com,{SECRET},\n",
    "apple": "Title,URL,Username,Password,Notes,OTPAuth\n"
    f"google.com,https://accounts.google.com/,me@x.com,{SECRET},,\n",
    "firefox": '"url","username","password","httpRealm","formActionOrigin","guid"\n'
    f'"https://accounts.google.com","me@x.com","{SECRET}",,"",""\n',
    "bitwarden": "folder,favorite,type,name,notes,fields,reprompt,login_uri,login_username,"
    "login_password,login_totp\n"
    f",,login,Google,,,0,https://accounts.google.com/,me@x.com,{SECRET},\n",
    "1password": "Title,Website,Username,Password,OTPAuth,Favorite,Archived,Tags,Notes\n"
    f"Google,https://accounts.google.com/,me@x.com,{SECRET},,false,false,,\n",
}


@pytest.mark.parametrize("source", sorted(EXPORTS))
def test_each_export_format_is_read_by_its_headers(source: str) -> None:
    found, skipped = parse_export(EXPORTS[source])
    assert skipped == 0
    assert [(s.url.rstrip("/"), s.username, s.password) for s in found] == [
        ("https://accounts.google.com", "me@x.com", SECRET)
    ]


def test_rows_without_an_address_or_password_and_app_entries_are_skipped() -> None:
    text = (
        "url,username,password\n"
        "https://a.test/,u,p\n"
        ",u,p\n"
        "https://b.test/,u,\n"
        "android://hash@com.example.app/,u,p\n"
    )
    found, skipped = parse_export(text)
    assert [s.url for s in found] == ["https://a.test/"]
    assert skipped == 3


def test_a_file_that_is_not_an_export_says_so() -> None:
    with pytest.raises(LoginError):
        parse_export("title,notes\nx,y\n")


async def test_import_keeps_passwords_in_the_keychain_only(
    tmp_path: Path, memory_keychain: MemoryKeychain
) -> None:
    export = tmp_path / "passwords.csv"
    export.write_text(EXPORTS["chrome"] + "Mail,https://mail.google.com/,two@x.com,pw2,\n")
    store = LoginStore(tmp_path / "data")
    result = await store.import_csv(export)
    assert (result.imported, result.skipped) == (2, 0)
    # One keychain item per login, named by site and a hash of the username.
    account = account_for("google.com", "me@x.com")
    assert account in memory_keychain.items and "me@x.com" not in account
    decoded = json.loads(base64.b64decode(memory_keychain.items[account]))
    assert decoded == {
        "url": "https://accounts.google.com/",
        "username": "me@x.com",
        "password": SECRET,
    }
    # The index names the logins and never a password.
    index = (tmp_path / "data" / "browser-logins.json").read_text()
    assert SECRET not in index and "pw2" not in index
    assert (tmp_path / "data" / "browser-logins.json").stat().st_mode & 0o777 == 0o600
    again = LoginStore(tmp_path / "data")
    assert [(x.site, x.username) for x in await again.logins()] == [
        ("google.com", "me@x.com"),
        ("google.com", "two@x.com"),
    ]
    assert await again.password((await again.for_site("google.com"))[0]) == SECRET
    # The export file is left where it was: deleting it is the person's choice.
    assert export.exists()


async def test_a_second_import_replaces_the_same_login(
    tmp_path: Path, memory_keychain: MemoryKeychain
) -> None:
    export = tmp_path / "p.csv"
    store = LoginStore(tmp_path)
    export.write_text("url,username,password\nhttps://a.test/,u,old\n")
    await store.import_csv(export)
    export.write_text("url,username,password\nhttps://a.test/login,u,new\n")
    await store.import_csv(export)
    [login] = await store.logins()
    assert await store.password(login) == "new"
    assert len(memory_keychain.items) == 1


async def test_remove_forgets_the_item_and_the_row(
    tmp_path: Path, memory_keychain: MemoryKeychain
) -> None:
    export = tmp_path / "p.csv"
    export.write_text("url,username,password\nhttps://a.test/,u,p\nhttps://b.test/,v,q\n")
    store = LoginStore(tmp_path)
    await store.import_csv(export)
    await store.remove("a.test", "u")
    assert [x.site for x in await store.logins()] == ["b.test"]
    assert list(memory_keychain.items) == [account_for("b.test", "v")]
    with pytest.raises(LoginError):
        await store.remove("a.test", "u")


async def test_an_unreadable_file_is_a_plain_error(tmp_path: Path) -> None:
    with pytest.raises(LoginError) as err:
        await LoginStore(tmp_path).import_csv(tmp_path / "missing.csv")
    assert "could not be read" in str(err.value)
