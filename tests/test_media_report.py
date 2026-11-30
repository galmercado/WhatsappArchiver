from __future__ import annotations

import logging
from pathlib import Path

import pytest

from conftest import FAST_KDF, PASSPHRASE
from fakes import SERIAL, FakeADBRunner, ScriptedUI
from fixtures import generate_mock_whatsapp as gen
from waarchive.ingest import contacts as C
from waarchive.ingest import enrich_cli
from waarchive.ingest.archive import SQLCipherProvider
from waarchive.ingest.device import ADBClient
from waarchive.ingest.pipeline import IngestConfig, Pipeline
from waarchive.media_vault import path_shape, unsafe_reason


@pytest.mark.parametrize(
    "rel,reason",
    [
        ("", "empty path"), ("a/../b", "'..' part"), ("/etc/passwd", "absolute path"), ("a\\b", "backslash"),
        ("a\x00b", "NUL byte"), ("a//b", "empty part (double or trailing slash)"), ("a/b/", "empty part (double or trailing slash)"),
        ("x" * 2000, "path too long"), ("fine/path.jpg", "other"),
    ],
)  # fmt: skip
def test_unsafe_reason_categories(rel: str, reason: str) -> None:
    assert unsafe_reason(rel) == reason


def test_path_shape_reveals_structure_but_never_names_or_digits() -> None:
    shape = path_shape("Media/WhatsApp Images/IMG-20240901-WA0042.jpg")
    assert shape == "aaaaa/aaaaaaaa aaaaaa/aaa-99999999-aa9999.aaa"
    assert not any(c.isdigit() and c != "9" for c in shape) and "IMG" not in shape
    assert path_shape("דנה/сообщение.png") == "aaa/aaaaaaaaa.aaa"  # any script is masked
    assert len(path_shape("a/" * 500)) == 90


def run_pipeline(tmp_path: Path, device_fs: dict[str, bytes], runner_kwargs: dict | None = None):  # type: ignore[no-untyped-def,type-arg]
    ui = ScriptedUI(answers=["1"], secrets=[gen.ROOT_KEY_HEX])
    cfg = IngestConfig(out_dir=tmp_path / "out", kdf_overrides=FAST_KDF)
    runner = FakeADBRunner(fs=device_fs, **(runner_kwargs or {}))
    res = Pipeline(ADBClient(runner), ui, SQLCipherProvider(), cfg).run(
        bytearray(PASSPHRASE.encode())
    )
    return res, ui


def test_unusual_media_paths_are_counted_by_reason_not_logged_one_by_one(
    tmp_path: Path, device_fs: dict[str, bytes], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        res, ui = run_pipeline(tmp_path, device_fs)
    assert not [
        r for r in caplog.records if "unsafe path" in r.getMessage()
    ]  # no log lines interrupting the progress bar
    s = res.stats
    assert s.media_stored == 3 and s.media_unsafe == 2
    assert s.unsafe_reasons == {"'..' part": 1, "absolute path": 1}
    text = "\n".join(ui.said)
    assert "Media: 3 stored" in text and "2 skipped for unusual file paths" in text
    assert (
        "path shape for 'absolute path': " in text
        and "etc" not in text.split("path shape for 'absolute path': ")[1].split("\n")[0]
    )
    assert "Securely deleting the temporary decrypted copies" in text


def test_pipeline_reports_how_many_one_to_one_chats_show_a_name(
    tmp_path: Path, device_fs: dict[str, bytes]
) -> None:
    book = "Row: 0 contact_id=21, display_name=Alice Phone, data1=+1 555 0100 101\n"
    fs = {
        k: v for k, v in device_fs.items() if "wa.db" not in k
    }  # no contacts backup -> everyone starts as a bare number
    _res, ui = run_pipeline(tmp_path, fs, {"phonebook": book})
    assert any(
        s.startswith("Chats: 2 one-to-one (1 show a contact name) and 1 groups") for s in ui.said
    )


def test_archive_check_explains_names_and_anonymous_ids(
    tmp_path: Path, device_fs: dict[str, bytes]
) -> None:
    from waarchive.ingest import existing

    res, _ = run_pipeline(tmp_path, device_fs)
    lines = existing.summarize(res.archive.parent, PASSPHRASE.encode()).lines(res.archive.parent)
    text = "\n".join(lines)
    assert "one-to-one (" in text and "show a contact name" in text and "groups" in text
    assert "anonymous WhatsApp ids" not in text  # only shown when there are @lid people


# ----------------------------------------------------------------------- contact photo diagnostics
TABLE = (
    "Row: 0 _id=11, photo_id=77, photo_uri=content://com.android.contacts/contacts/11/photo\n"
    "Row: 1 _id=12, photo_id=NULL, photo_uri=NULL\n"
    "Row: 2 _id=13, photo_id=78, photo_uri=NULL\n"
)


def test_photo_diagnostic_counts_contacts_with_photos_and_reports_what_reading_returns() -> None:
    out: list[str] = []
    runner = FakeADBRunner(
        contacts_table=TABLE, photos={11: gen.tiny_png(), 13: b"Error while accessing provider\n"}
    )
    C.diagnose_photos(runner, SERIAL, out.append)
    text = "\n".join(out)
    assert "3 contacts, 2 of them have a saved photo" in text
    assert "contact 11 display_photo: exit=0" in text and "image/png" in text
    assert (
        "contact 13 display_photo: exit=0" in text
        and "not an image" in text
        and "Error while accessing provider" in text
    )
    assert gen.tiny_png().hex()[:40] not in text  # no image bytes are printed


def test_photo_diagnostic_when_no_contact_has_a_photo_or_phone_refuses() -> None:
    out: list[str] = []
    C.diagnose_photos(
        FakeADBRunner(contacts_table="Row: 0 _id=1, photo_id=NULL, photo_uri=NULL\n"),
        SERIAL,
        out.append,
    )
    assert "none of your contacts has a photo" in out[-1]
    out2: list[str] = []
    C.diagnose_photos(FakeADBRunner(contacts_table=None), SERIAL, out2.append)
    assert "refused the contacts query" in out2[0]
    with pytest.raises(Exception, match="serial"):
        C.diagnose_photos(FakeADBRunner(contacts_table=TABLE), "x; reboot", out.append)


def test_enrich_cli_diagnose_photos_needs_no_archive_or_passphrase(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runner = FakeADBRunner(contacts_table=TABLE, photos={11: gen.tiny_png()})
    monkeypatch.setattr(enrich_cli, "SubprocessADBRunner", lambda _p=None: runner)
    ui = ScriptedUI()  # no secrets queued: asking for a passphrase would raise
    assert enrich_cli.main(["--archive", str(tmp_path / "none"), "--diagnose-photos"], ui=ui) == 0
    assert any("have a saved photo" in s for s in ui.said)
    monkeypatch.setattr(
        enrich_cli, "SubprocessADBRunner", lambda _p=None: FakeADBRunner(devices=[])
    )
    ui2 = ScriptedUI()
    assert (
        enrich_cli.main(["--diagnose-photos"], ui=ui2) == 3 and "Phone not available" in ui2.said[0]
    )
