"""Names people chose for themselves ("push names", shown by WhatsApp as `~Dana` next to an unsaved number).

They are not in the phone's address book. Where WhatsApp keeps them depends on its version, so this looks in every
place we know of and in any table that has a clearly named name column plus a link to a JID, and reports which
sources it used. The viewer shows them only for people WITHOUT a saved contact name.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field

NAME_COLUMNS = ("push_name", "pushname", "wa_name", "notify_name", "profile_name", "display_name")
LINK_INT = ("jid_row_id", "lid_row_id", "user_jid_row_id", "contact_jid_row_id")
LINK_TEXT = ("jid", "user_jid")
# `display_name` is only a push name in tables that clearly are about anonymous ids / profiles (not saved contacts)
DISPLAY_NAME_TABLES = re.compile(r"lid|push|profile|notify|username", re.IGNORECASE)
MAX_NAME = 128
_BIDI_AND_MARKS = (0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A))
_CONTROL = re.compile("[\x00-\x1f\x7f" + "".join(chr(c) for c in _BIDI_AND_MARKS) + "]")
# WhatsApp stores a masked number ("+972∙∙∙∙∙∙∙60") when the person set no name; that is not a name
_MASKS = "".join(chr(c) for c in (0x2219, 0x2022, 0x00B7, 0x25CF, 0x2024)) + "*.x"
_IDENT = re.compile(r"[A-Za-z0-9_]+")


@dataclass
class PushNames:
    names: dict[str, str] = field(default_factory=dict)  # jid -> name
    sources: dict[str, int] = field(
        default_factory=dict
    )  # "table.column" -> how many names came from it

    def __len__(self) -> int:
        return len(self.names)


def clean_push_name(value: object) -> str | None:
    if value is None:
        return None
    text = value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
    text = _CONTROL.sub("", text).strip()
    if (
        not text
        or text.upper() == "NULL"
        or len(text) > MAX_NAME
        or re.fullmatch(r"[+\d\s()\-" + _MASKS + "]+", text)
    ):
        return None  # empty, absurd, or just a (possibly masked) phone number
    return text


def _ident(name: str) -> str:
    """Quote an identifier that came from sqlite_master; anything unusual is refused."""
    if not _IDENT.fullmatch(name):
        raise ValueError("unexpected identifier")
    return '"' + name + '"'


def _sql_pairs(table: str, link: str, col: str) -> str:
    head = "SELECT " + _ident(link) + ", " + _ident(col) + " FROM " + _ident(table)  # noqa: S608  # nosec B608
    return head + " WHERE " + _ident(col) + " IS NOT NULL"


def _sql_count_nonempty(table: str, col: str) -> str:
    head = "SELECT COUNT(*) FROM " + _ident(table) + " WHERE " + _ident(col)  # noqa: S608  # nosec B608
    return head + " IS NOT NULL AND " + _ident(col) + " != ''"


def _sql_instr(table: str, col: str) -> str:
    head = "SELECT COUNT(*) FROM " + _ident(table) + " WHERE instr(CAST(" + _ident(col)  # noqa: S608  # nosec B608
    return head + " AS BLOB), ?) > 0"


def _tables(conn: sqlite3.Connection) -> list[str]:
    return [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]


def _cols(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in conn.execute("PRAGMA table_info(" + _ident(table) + ")")]


def load_jid_map(src: sqlite3.Connection) -> dict[int, str]:
    """`jid` row id -> JID string; anonymous `@lid` ids are mapped back to their phone JID where WhatsApp says how."""
    jid_of: dict[int, str] = {}
    tables = _tables(src)
    if "jid" not in tables or "_id" not in _cols(src, "jid"):
        return jid_of
    cols = set(_cols(src, "jid"))
    sel = ", ".join(c if c in cols else "NULL" for c in ("raw_string", "user", "server"))
    for rid, raw, user, server in src.execute("SELECT _id, " + sel + " FROM jid"):  # noqa: S608  # nosec B608 - fixed names
        jid = (str(raw) if raw else None) or (f"{user}@{server}" if user and server else None)
        if rid is not None and jid:
            jid_of[int(rid)] = jid[:256]
    if "jid_map" in tables and {"lid_row_id", "jid_row_id"} <= set(_cols(src, "jid_map")):
        for lid_id, phone_id in src.execute("SELECT lid_row_id, jid_row_id FROM jid_map"):
            if lid_id in jid_of and phone_id in jid_of and jid_of[lid_id].endswith("@lid"):
                jid_of[lid_id] = jid_of[phone_id]
    return jid_of


def _candidates(conn: sqlite3.Connection) -> list[tuple[str, str, str, bool]]:
    """(table, name column, link column, link_is_int) for every table that could hold push names."""
    out: list[tuple[str, str, str, bool]] = []
    for table in _tables(conn):
        if not _IDENT.fullmatch(table) or table == "wa_contacts":
            continue
        cols = _cols(conn, table)
        names = [
            c
            for c in NAME_COLUMNS
            if c in cols and (c != "display_name" or DISPLAY_NAME_TABLES.search(table))
        ]
        link_int = next((c for c in LINK_INT if c in cols), None)
        link_txt = next((c for c in LINK_TEXT if c in cols), None)
        if names and (link_int or link_txt):
            out.append((table, names[0], link_int or link_txt or "", link_int is not None))
    return out


def find_push_names(
    src: sqlite3.Connection, wa: sqlite3.Connection | None, jid_of: dict[int, str]
) -> PushNames:
    """Collect self-chosen names from the contacts backup and the message database. First source wins."""
    found = PushNames()

    def add(jid: object, name: object, label: str) -> None:
        j, n = (str(jid) if jid else ""), clean_push_name(name)
        if n and "@" in j and not j.endswith("@g.us") and j not in found.names:
            found.names[j] = n
            found.sources[label] = found.sources.get(label, 0) + 1

    if (
        wa is not None
        and "wa_contacts" in _tables(wa)
        and {"jid", "wa_name"} <= set(_cols(wa, "wa_contacts"))
    ):
        for jid, name in wa.execute("SELECT jid, wa_name FROM wa_contacts"):
            add(jid, name, "wa_contacts.wa_name")
    for conn in [c for c in (wa, src) if c is not None]:
        for table, col, link, is_int in _candidates(conn):
            try:
                pairs = conn.execute(_sql_pairs(table, link, col)).fetchall()
            except sqlite3.Error:
                continue
            for ref, name in pairs:
                target = jid_of.get(ref) if is_int and isinstance(ref, int) else ref
                add(target, name, f"{table}.{col}")
    return found


def describe_candidates(conn: sqlite3.Connection, label: str) -> list[str]:
    """Where names MIGHT be: tables with name-like columns and how many non-empty values they hold (no values shown)."""
    out: list[str] = []
    for table in _tables(conn):
        if not _IDENT.fullmatch(table):
            continue
        for col in _cols(conn, table):
            if re.search(r"name|nick|push|notify|title", col, re.IGNORECASE):
                try:
                    n = conn.execute(_sql_count_nonempty(table, col)).fetchone()[0]
                except sqlite3.Error:
                    continue
                if n:
                    out.append(f"{label}:{table}.{col}={n}")
    return out


def describe_id_tables(conn: sqlite3.Connection) -> list[str]:
    """Tables that might map anonymous `@lid` ids to phone numbers: name, columns, row count (no values)."""
    out: list[str] = []
    for table in _tables(conn):
        if _IDENT.fullmatch(table) and re.search(
            r"lid|jid_map|alias|identity", table, re.IGNORECASE
        ):
            try:
                n = conn.execute("SELECT COUNT(*) FROM " + _ident(table)).fetchone()[0]  # noqa: S608  # nosec B608
            except sqlite3.Error:
                continue
            out.append(f"  {table}({', '.join(_cols(conn, table))}) rows={n}")
    return out


def lookup_number(src: sqlite3.Connection, digits: str) -> list[str]:
    """Trace one phone number through the id tables: which ids it has, how they link, and which names exist."""
    digits = re.sub(r"\D", "", digits)
    out: list[str] = []
    tables = _tables(src)
    if len(digits) < 7 or "jid" not in tables:
        return ["Give the number with its country code, e.g. 972501234567."]
    jid_of = {}
    for rid, raw in src.execute(
        "SELECT _id, raw_string FROM jid WHERE raw_string LIKE ?", (digits + "@%",)
    ):
        jid_of[rid] = raw
    out.append(f"  ids with this number: {sorted(jid_of.values()) or 'none'}")
    linked = set(jid_of)
    if "jid_map" in tables:
        for _ in range(2):
            for lid_id, pn_id in src.execute(
                "SELECT lid_row_id, jid_row_id FROM jid_map"
            ).fetchall():
                if lid_id in linked or pn_id in linked:
                    linked |= {lid_id, pn_id}
    names = {}
    for rid in linked:
        raw = src.execute("SELECT raw_string FROM jid WHERE _id = ?", (rid,)).fetchone()
        names[rid] = raw[0] if raw else None
    out.append(f"  linked ids (via jid_map): {sorted(v or '?' for v in names.values())}")
    if "lid_display_name" in tables:
        for rid in linked:
            row = src.execute(
                "SELECT display_name, username FROM lid_display_name WHERE lid_row_id = ?", (rid,)
            ).fetchone()
            if row:
                out.append(f"  name for {names[rid]}: display_name={row[0]!r} username={row[1]!r}")
    if not any(line.startswith("  name for") for line in out):
        out.append("  no name stored for any of these ids")
    return out


def find_text(conn: sqlite3.Connection, label: str, needle: str) -> list[str]:
    """Where does this text appear? `label:table.column=rows` for every column holding it (text or binary); no values shown."""
    out: list[str] = []
    raw = needle.encode("utf-8")
    if len(raw) < 3:
        return out
    for table in _tables(conn):
        if not _IDENT.fullmatch(table):
            continue
        for col in _cols(conn, table):
            if not _IDENT.fullmatch(col):
                continue
            sql = _sql_instr(table, col)
            try:
                n = conn.execute(sql, (raw,)).fetchone()[0]
            except sqlite3.Error:
                continue
            if n:
                out.append(f"  {label}:{table}.{col}={n}")
    return out
