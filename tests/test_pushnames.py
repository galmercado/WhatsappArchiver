from __future__ import annotations

import sqlite3

import pytest

from waarchive.ingest import pushnames as P


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("  Dana " + chr(0x202E), "Dana"),
        (b"Bob", "Bob"),
        ("", None),
        (None, None),
        ("NULL", None),
        ("+1 555 010", None),
        ("+972" + chr(0x2219) * 7 + "60", None),
        ("Dan x", "Dan x"),
        ("x" * 200, None),
    ],
)
def test_clean_push_name(raw: object, clean: str | None) -> None:
    assert P.clean_push_name(raw) == clean


def _mem() -> sqlite3.Connection:
    return sqlite3.connect(":memory:")


def test_wa_contacts_wa_name_and_group_exclusion() -> None:
    wa, src = _mem(), _mem()
    wa.execute("CREATE TABLE wa_contacts(jid TEXT, wa_name TEXT)")
    wa.executemany(
        "INSERT INTO wa_contacts VALUES(?,?)",
        [("1@s.whatsapp.net", "Dana"), ("2@g.us", "Group"), ("3@s.whatsapp.net", None)],
    )
    found = P.find_push_names(src, wa, {})
    assert found.names == {"1@s.whatsapp.net": "Dana"}
    assert found.sources == {"wa_contacts.wa_name": 1}
    assert len(found) == 1


def test_lid_names_resolve_through_jid_map_and_first_source_wins() -> None:
    src = _mem()
    src.executescript(
        """
        CREATE TABLE jid(_id INTEGER PRIMARY KEY, raw_string TEXT);
        CREATE TABLE jid_map(lid_row_id INTEGER, jid_row_id INTEGER);
        CREATE TABLE lid_display_name(lid_row_id INTEGER, display_name TEXT);
        INSERT INTO jid VALUES (1,'999@lid'),(2,'15550100109@s.whatsapp.net');
        INSERT INTO jid_map VALUES (1,2);
        INSERT INTO lid_display_name VALUES (1,'Eve'),(2,'Other');
        """
    )
    jid_of = P.load_jid_map(src)
    assert jid_of[1] == "15550100109@s.whatsapp.net"
    found = P.find_push_names(src, None, jid_of)
    assert found.names["15550100109@s.whatsapp.net"] == "Eve"  # not overridden by the second row
    assert found.sources == {"lid_display_name.display_name": 1}


def test_display_name_is_ignored_in_saved_contact_tables_and_text_links_work() -> None:
    src = _mem()
    src.executescript(
        """
        CREATE TABLE contacts(jid TEXT, display_name TEXT);
        INSERT INTO contacts VALUES ('1@s.whatsapp.net','Saved');
        CREATE TABLE profile_names(user_jid TEXT, push_name TEXT);
        INSERT INTO profile_names VALUES ('2@s.whatsapp.net','Fran');
        """
    )
    assert P.find_push_names(src, None, {}).names == {"2@s.whatsapp.net": "Fran"}


def test_load_jid_map_without_jid_table_and_describe_candidates() -> None:
    src = _mem()
    assert P.load_jid_map(src) == {}
    src.executescript(
        "CREATE TABLE thing(nickname TEXT); INSERT INTO thing VALUES ('a'),(''),(NULL);"
        "CREATE TABLE empty(nick TEXT);"
    )
    assert P.describe_candidates(src, "x") == ["x:thing.nickname=1"]


def test_ident_refuses_odd_names() -> None:
    with pytest.raises(ValueError, match="identifier"):
        P._ident('a"b')


def test_describe_id_tables_lists_shapes_not_values() -> None:
    src = _mem()
    src.executescript(
        "CREATE TABLE jid_map(lid_row_id INTEGER, jid_row_id INTEGER); INSERT INTO jid_map VALUES (1,2);CREATE TABLE other(a);"
    )
    assert P.describe_id_tables(src) == ["  jid_map(lid_row_id, jid_row_id) rows=1"]


def test_lookup_number_follows_the_lid_link_and_rejects_short_input() -> None:
    src = _mem()
    src.executescript(
        """
        CREATE TABLE jid(_id INTEGER PRIMARY KEY, raw_string TEXT);
        CREATE TABLE jid_map(lid_row_id INTEGER, jid_row_id INTEGER);
        CREATE TABLE lid_display_name(lid_row_id INTEGER, display_name TEXT, username TEXT);
        INSERT INTO jid VALUES (1,'999@lid'),(2,'972500000001@s.whatsapp.net');
        INSERT INTO jid_map VALUES (1,2);
        INSERT INTO lid_display_name VALUES (1,'Eve',NULL);
        """
    )
    text = "\n".join(P.lookup_number(src, "+972 500000001"))
    assert "999@lid" in text and "display_name='Eve'" in text
    assert "no name stored" in "\n".join(P.lookup_number(src, "972500000099"))
    assert "country code" in P.lookup_number(src, "12")[0]


def test_find_text_reports_columns_for_text_and_binary_without_values() -> None:
    src = _mem()
    src.executescript("CREATE TABLE t(a TEXT, b BLOB); CREATE TABLE u(c TEXT);")
    src.execute("INSERT INTO t VALUES ('hello Dana', NULL)")
    src.execute("INSERT INTO t VALUES (NULL, ?)", (b"\x00\x01Dana\x02",))
    assert P.find_text(src, "x", "Dana") == ["  x:t.a=1", "  x:t.b=1"]
    assert P.find_text(src, "x", "ab") == [] and P.find_text(src, "x", "nope") == []
