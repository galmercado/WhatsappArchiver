from __future__ import annotations

from pathlib import Path

import pytest

from archive_factory import FAST_KDF, PASSPHRASE, make_archive
from fixtures import generate_mock_whatsapp as gen
from waarchive.ingest.archive import SQLCipherProvider
from waarchive.ingest.contacts import apply_push_names
from waarchive.keys import derive_master, read_params, subkey
from waarchive.server import queries as Q

assert FAST_KDF


@pytest.fixture
def db(tmp_path: Path):  # type: ignore[no-untyped-def]
    out = make_archive(tmp_path)
    master = derive_master(PASSPHRASE.encode(), read_params(out / "archive.kdf.json"))
    conn = SQLCipherProvider().open(out / "archive.db", subkey(master, "db"), read_only=False)
    yield conn
    conn.close()


def _carol_speaks(db) -> int:  # type: ignore[no-untyped-def]
    db.execute("UPDATE message SET sender_jid = ?, from_me = 0 WHERE id = 20", (gen.CAROL,))
    db.commit()
    return 2


def test_group_sender_and_system_target_carry_push_names_only_without_saved_names(db) -> None:  # type: ignore[no-untyped-def]
    chat = _carol_speaks(db)
    apply_push_names(db, {gen.CAROL: "carol-wa", gen.ALICE: "alice-nick"})
    items = {
        m.id: m
        for m in Q.list_messages(db, chat, before=None, after=None, around=None, limit=200).items
    }
    assert items[20].sender_name == "+15550100103" and items[20].sender_push_name == "carol-wa"
    assert items[21].sender_push_name is None  # Bob has a saved name and no push name
    mine = [m for m in items.values() if m.from_me]
    assert all(m.sender_push_name is None for m in mine)
    system = next(m for m in items.values() if m.system_target_name == "+15550100103")
    assert system.system_target_push_name == "carol-wa"


def test_one_to_one_chat_and_participants_show_push_name_for_unsaved_contacts(db) -> None:  # type: ignore[no-untyped-def]
    db.execute("UPDATE contact SET display_name = NULL WHERE jid = ?", (gen.ALICE,))
    db.commit()
    apply_push_names(db, {gen.ALICE: "ally", gen.BOB: "bobby"})
    chats = {c.id: c for c in Q.list_chats(db, q=None, cursor=None, limit=50, archived=False).items}
    assert chats[1].push_name == "ally"
    assert chats[2].push_name is None  # groups never have one
    detail = Q.get_chat(db, 2)
    assert detail is not None
    by_jid = {p.jid: p for p in detail.participants}
    assert by_jid[gen.ALICE].push_name == "ally"
    assert by_jid[gen.BOB].push_name is None  # Bob has a saved name, which always wins


def test_archives_without_the_push_name_column_still_read(db) -> None:  # type: ignore[no-untyped-def]
    db.execute("ALTER TABLE contact DROP COLUMN push_name")
    db.commit()
    page = Q.list_messages(db, 2, before=None, after=None, around=None, limit=50)
    assert page.items and all(m.sender_push_name is None for m in page.items)
    assert Q.get_chat(db, 2) is not None
    assert Q.list_chats(db, q=None, cursor=None, limit=5, archived=False).items
