"""`enrich_contacts.py`: add contact names and pictures to an EXISTING archive (no need to copy the phone again)."""

from __future__ import annotations

import argparse
import logging
import os
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

from ..keys import KeyError_, derive_master, read_params, subkey
from ..logsafe import configure_logging
from ..media_vault import MediaVault
from ..secure_fs import secure_tempdir, zeroize
from .adb import ADBError, SubprocessADBRunner
from .archive import DBConnection, SQLCipherProvider, WrongKeyError
from .cli import PASSPHRASE_ENV
from .contacts import (
    apply_push_names,
    collect_phonebook,
    diagnose_photos,
    enrich_archive,
    explain_mismatch,
)
from .crypt import DecryptError, decrypt_backup, parse_hex_key
from .device import ADBClient, DeviceError
from .diagnose import _pull_backups
from .normalize import open_source_ro
from .pushnames import (
    describe_candidates,
    describe_id_tables,
    find_push_names,
    find_text,
    load_jid_map,
    lookup_number,
)
from .ui import UI, TerminalUI


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="enrich_contacts.py",
        description="Add contact names and profile pictures to an existing archive, using your phone's address book, "
        "a contacts export (.vcf) and/or a folder of pictures.",
    )
    p.add_argument(
        "--archive", type=Path, default=Path("archive"), help="archive folder (default: ./archive)"
    )
    p.add_argument("--serial", help="ADB device serial (if several devices are attached)")
    p.add_argument("--adb-path", type=Path, help="full path to the adb program")
    p.add_argument("--vcf", type=Path, help="contacts export (.vcf) with names and photos")
    p.add_argument(
        "--avatars",
        type=Path,
        help="folder of pictures named by phone number, e.g. 972501234567.jpg",
    )
    p.add_argument(
        "--no-phonebook", action="store_true", help="do not read the phone's address book"
    )
    p.add_argument(
        "--diagnose-photos",
        action="store_true",
        help="only report whether the phone lets us read contact photos",
    )
    p.add_argument(
        "--push-names",
        action="store_true",
        help="read the names people chose for themselves (the ~Name next to unsaved numbers) from the phone's "
        "backup files; asks for your 64-digit key and copies only two small files",
    )
    p.add_argument(
        "--lookup",
        metavar="NUMBER",
        help="with --push-names: also trace one phone number (with country code) through the backup",
    )
    p.add_argument(
        "--find",
        metavar="TEXT",
        help="with --push-names: report where this text (a name or number you know) appears in the backup",
    )
    p.add_argument("--package", default="com.whatsapp")
    p.add_argument("--verbose", action="store_true")
    return p


def _read_push_names(args: argparse.Namespace, ui: UI) -> tuple[dict[str, str], list[str], bool]:
    """Copy and decrypt the small backups, then look for push names. Returns (names, notes, searched)."""
    raw = ui.ask_secret("64-digit end-to-end encrypted backup key (input hidden): ")
    try:
        keys = [parse_hex_key(raw.decode("utf-8", "replace"))]
    except DecryptError as exc:
        return {}, [f"That is not a valid key: {exc}"], False
    finally:
        zeroize(raw)
    notes: list[str] = []
    try:
        adb = ADBClient(SubprocessADBRunner(str(args.adb_path) if args.adb_path else None))
        serial = adb.require_device(args.serial).serial
        with secure_tempdir(prefix="waarchive-push-") as tmp:
            files = _pull_backups(adb, serial, args.package, tmp, ui.say)
            conns: dict[str, sqlite3.Connection] = {}
            try:
                for f in files:
                    out = tmp / (f.name + ".db")
                    try:
                        decrypt_backup(
                            f, out, keys, on_progress=lambda d, t: ui.progress("Decrypting", d, t)
                        )
                    except DecryptError:
                        notes.append(f"Could not decrypt {f.name.removeprefix('pulled_')}.")
                        continue
                    finally:
                        ui.progress_end()
                    kind = "wa" if f.name.startswith("pulled_wa") else "msgstore"
                    conns[kind] = open_source_ro(out)
                if "msgstore" not in conns:
                    return {}, [*notes, "The message backup could not be read."], False
                src, wa = conns["msgstore"], conns.get("wa")
                found = find_push_names(src, wa, load_jid_map(src))
                if args.find:
                    notes.append(f"Where '{args.find}' appears in the backup (table.column=rows):")
                    hits = find_text(src, "msgstore", args.find)
                    hits += find_text(wa, "wa", args.find) if wa is not None else []
                    notes += hits or ["  nowhere"]
                if args.lookup:
                    notes.append(f"Trace of {args.lookup}:")
                    notes += lookup_number(src, args.lookup)
                notes.append("Tables that can link anonymous ids to phone numbers:")
                notes += describe_id_tables(src) or ["  (none)"]
                if found.names:
                    notes.append(
                        "Sources: " + ", ".join(f"{k} ({v})" for k, v in found.sources.items())
                    )
                else:
                    notes.append(
                        "No self-chosen names were found. Places that hold name-like data:"
                    )
                    notes += describe_candidates(src, "msgstore") or [
                        "  (none in the messages file)"
                    ]
                    if wa is not None:
                        notes += describe_candidates(wa, "wa") or ["  (none in the contacts file)"]
                return found.names, notes, True
            finally:
                for c in conns.values():
                    c.close()
    finally:
        for k in keys:
            zeroize(k)


def _diagnose_photos(args: argparse.Namespace, ui: UI) -> int:
    try:
        phone = ADBClient(SubprocessADBRunner(str(args.adb_path) if args.adb_path else None))
        device = phone.require_device(args.serial).serial
    except (ADBError, DeviceError) as exc:
        ui.say(f"Phone not available: {exc}")
        return 3
    diagnose_photos(phone.runner, device, ui.say)
    return 0


def _store_push_names(args: argparse.Namespace, ui: UI, db: DBConnection) -> int:
    names, notes, searched = _read_push_names(args, ui)
    for line in notes:
        ui.say(line)
    if not names:
        if searched:
            apply_push_names(
                db, {}
            )  # nothing real in the backup: clear any placeholders stored earlier
            ui.say("Cleared any placeholder names stored earlier.")
        return 3
    n = apply_push_names(db, names)
    ui.say(f"Done: {n} contacts now show the name they chose for themselves.")
    if n == 0:
        for line in explain_mismatch(db, names):
            ui.say(line)
    return 0


def main(argv: Sequence[str] | None = None, *, ui: UI | None = None) -> int:  # noqa: PLR0911
    args = build_parser().parse_args(argv)
    configure_logging(args.verbose)
    log = logging.getLogger("waarchive")
    ui = ui or TerminalUI()
    if args.diagnose_photos:
        return _diagnose_photos(args, ui)
    arch: Path = args.archive
    if not (arch / "archive.db").is_file() or not (arch / "archive.kdf.json").is_file():
        ui.say(f"No archive found in '{arch}'. Run extract_and_ingest.py first.")
        return 2

    env_pass = os.environ.get(PASSPHRASE_ENV)
    passphrase = (
        bytearray(env_pass.encode())
        if env_pass
        else ui.ask_secret("Vault passphrase of this archive (input hidden): ")
    )
    master: bytearray | None = None
    db = None
    try:
        master = derive_master(passphrase, read_params(arch / "archive.kdf.json"))
        vault = MediaVault(arch / "media", subkey(master, "media"), subkey(master, "media-name"))
        db = SQLCipherProvider().open(arch / "archive.db", subkey(master, "db"), read_only=False)
        adb: ADBClient | None = None
        serial: str | None = None
        if args.push_names:
            return _store_push_names(args, ui, db)
        if not args.no_phonebook:
            try:
                adb = ADBClient(SubprocessADBRunner(str(args.adb_path) if args.adb_path else None))
                serial = adb.require_device(args.serial).serial
            except (ADBError, DeviceError) as exc:
                ui.say(f"Phone not available ({exc}); using only --vcf / --avatars if given.")
                adb = serial = None
        index, fetch = collect_phonebook(
            adb,
            serial,
            vcf=args.vcf,
            avatars=args.avatars,
            use_phone=not args.no_phonebook,
            say=ui.say,
        )
        if not index.size:
            enrich_archive(
                db, vault, index
            )  # still refreshes the chat ordering (ignores blank notices)
            ui.say(
                "No contact source was readable, so no names or pictures were added. The chat order was refreshed."
            )
            return 3
        stats = enrich_archive(
            db,
            vault,
            index,
            fetch_photo=fetch,
            progress=lambda label, d, t: ui.progress(label, d, t, "items"),
        )
        ui.progress_end()
        ui.say(
            f"Done: added {stats.named} names and {stats.photos} pictures ({stats.unmatched} of {stats.contacts} numbers not matched)."
        )
        return 0
    except (WrongKeyError, KeyError_):
        ui.say("That passphrase did not unlock this archive.")
        return 2
    except Exception:
        log.error("unexpected failure", exc_info=args.verbose)
        return 5
    finally:
        if db is not None:
            db.close()
        zeroize(master)
        zeroize(passphrase)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
