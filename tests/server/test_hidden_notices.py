"""Chats that hold only blank WhatsApp system notices are not conversations: hide them (and the blank notices)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from archive_factory import FAST_KDF, PASSPHRASE
from fixtures import generate_mock_whatsapp as gen
from server_support import Env
from waarchive.ingest import contacts as C
from waarchive.ingest import existing
from waarchive.ingest.archive import SQLCipherProvider
from waarchive.ingest.normalize import Normalizer, open_source_ro
from waarchive.keys import KdfParams, derive_master, subkey
from waarchive.visibility import VISIBLE_MESSAGE_SQL


@pytest.mark.parametrize(
    "mtype,kind,text,visible",
    [
        ("system", None, None, False), ("system", "other", None, False), ("system", "other", "", False),
        ("system", "added", None, True), ("system", "removed", None, True), ("system", "group_created", "Fun", True),
        ("system", None, "Messages are now encrypted", True), ("text", None, None, True), ("image", None, "", True),
        ("deleted", None, None, True), ("other", None, None, True),
    ],
)  # fmt: skip
def test_visibility_rule(mtype: str, kind: str | None, text: str | None, visible: bool) -> None:
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE message(type TEXT, system_kind TEXT, text TEXT)")
    con.execute("INSERT INTO message VALUES(?,?,?)", (mtype, kind, text))
    assert (
        bool(
            con.execute(f"SELECT COUNT(*) FROM message m WHERE {VISIBLE_MESSAGE_SQL}").fetchone()[0]
        )
        is visible
    )


def test_chat_with_only_blank_notices_is_not_listed_but_real_chats_are(ready: Env) -> None:
    ids = [c["id"] for c in ready.client.get("/api/chats").json()["items"]]
    assert ids == [2, 1] and gen.BLANK_ONLY_CHAT not in ids
    assert gen.BLANK_ONLY_CHAT not in [
        c["id"] for c in ready.client.get("/api/chats", params={"archived": "true"}).json()["items"]
    ]


def test_sidebar_search_cannot_reach_a_hidden_chat(ready: Env) -> None:
    assert ready.client.get("/api/chats", params={"q": "15550100555"}).json()["items"] == []


def test_blank_notices_never_bump_ordering_or_the_preview(ready: Env) -> None:
    """The blank notice in chat 1 is the newest item of all; chat 1 must still sort after chat 2 and preview real text."""
    items = {c["id"]: c for c in ready.client.get("/api/chats").json()["items"]}
    assert [c["id"] for c in ready.client.get("/api/chats").json()["items"]] == [2, 1]
    assert (
        items[1]["last_message"]["type"] != "system"
        and items[1]["last_message_ts"] < 1_700_002_000_000
    )


def test_blank_notices_are_absent_from_every_message_view(ready: Env) -> None:
    allids: list[int] = []
    page = ready.client.get("/api/chats/1/messages", params={"limit": 100}).json()
    allids += [m["id"] for m in page["items"]]
    assert 41 not in allids and not page["has_more_after"]
    assert ready.client.get(f"/api/chats/{gen.BLANK_ONLY_CHAT}/messages").json()["items"] == []
    after = ready.client.get(
        "/api/chats/1/messages",
        params={"after": page["items"][-3]["id"] and page["cursor_after"], "limit": 5},
    ).json()
    assert 41 not in [m["id"] for m in after["items"]]
    around = ready.client.get("/api/chats/1/messages", params={"around": 17, "limit": 50}).json()
    assert 41 not in [m["id"] for m in around["items"]]


def test_real_group_events_are_still_shown(ready: Env) -> None:
    kinds = [
        m["system_kind"]
        for m in ready.client.get("/api/chats/2/messages").json()["items"]
        if m["type"] == "system"
    ]
    assert kinds == ["added"]


def test_a_hidden_chat_is_not_reachable_through_search_or_listing_but_direct_detail_still_resolves(
    ready: Env,
) -> None:
    assert ready.client.get("/api/search", params={"q": "notice"}).json()["items"] == []
    assert (
        ready.client.get(f"/api/chats/{gen.BLANK_ONLY_CHAT}").status_code == 200
    )  # only the list hides it


def test_archive_check_reports_how_many_chats_are_hidden(tmp_path: Path) -> None:
    from archive_factory import make_archive

    arch = make_archive(tmp_path)
    s = existing.summarize(arch, PASSPHRASE.encode())
    assert s.hidden_chats == 1 and s.chats == 4 and s.one_to_one == 2 and s.groups == 1
    assert any(
        "1 more chats hold only blank WhatsApp system notices and are hidden" in ln
        for ln in s.lines(arch)
    )


def _archive(tmp_path: Path):  # type: ignore[no-untyped-def]
    paths = gen.generate_all(tmp_path / "m")
    gen.add_blank_notices(paths["msgstore_plain"])
    master = derive_master(PASSPHRASE.encode(), KdfParams.fresh(**FAST_KDF))
    db = SQLCipherProvider().create(tmp_path / "a.db", subkey(master, "db"))
    Normalizer(open_source_ro(paths["msgstore_plain"]), db).run()
    return db


def test_import_ordering_ignores_blank_notices_and_enrich_repairs_old_archives(
    tmp_path: Path,
) -> None:
    db = _archive(tmp_path)
    ts = lambda cid: db.execute("SELECT last_message_ts FROM chat WHERE id=?", (cid,)).fetchone()[0]
    assert ts(1) == 1_700_000_960_000  # last REAL message, not the later blank notice
    assert ts(gen.BLANK_ONLY_CHAT) is None
    db.execute(
        "UPDATE chat SET last_message_ts = 1700002000000 WHERE id = 1"
    )  # an archive built before the fix
    C.enrich_archive(db, None, C.PhonebookIndex([]))
    assert ts(1) == 1_700_000_960_000
