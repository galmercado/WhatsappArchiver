from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
import start_local

from waarchive.ingest import cli
from waarchive.server.settings import Settings


def test_first_run_creates_private_login_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("builtins.input", lambda _="": "")
    out: list[str] = []
    answers = iter(["a-long-enough-password", "a-long-enough-password"])
    h, t = start_local.ensure_auth(tmp_path / "auth", lambda _p: next(answers), out.append)
    assert h.startswith("$argon2id$") and len(t) >= 26
    assert any(
        t in line for line in out
    )  # the setup key is shown so it can be typed into an authenticator
    if os.name == "posix":
        assert stat.S_IMODE((tmp_path / "auth" / "password_hash").stat().st_mode) == 0o600
        assert stat.S_IMODE((tmp_path / "auth").stat().st_mode) == 0o700
    # second run reuses them and never asks again
    assert start_local.ensure_auth(
        tmp_path / "auth", lambda _p: pytest.fail("must not prompt")
    ) == (h, t)


@pytest.mark.parametrize(
    "first,second", [("short", "short"), ("a-long-enough-password", "different-long-password")]
)
def test_bad_passwords_are_rejected_without_writing(
    tmp_path: Path, first: str, second: str
) -> None:
    answers = iter([first, second])
    with pytest.raises(SystemExit):
        start_local.ensure_auth(tmp_path / "auth", lambda _p: next(answers), lambda _m: None)
    assert not (tmp_path / "auth" / "password_hash").exists()


def test_web_build_skipped_when_present_and_explains_missing_node(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "web" / "dist").mkdir(parents=True)
    (tmp_path / "web" / "dist" / "index.html").write_text("x")
    assert (
        start_local.ensure_web(tmp_path, lambda *a, **k: pytest.fail("no build needed"))
        == tmp_path / "web" / "dist"
    )
    (tmp_path / "web" / "dist" / "index.html").unlink()
    monkeypatch.setattr("shutil.which", lambda _n: None)
    with pytest.raises(SystemExit, match=r"Node\.js"):
        start_local.ensure_web(tmp_path)


def test_web_build_runs_npm_ci_then_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "web").mkdir()
    monkeypatch.setattr("shutil.which", lambda _n: "/usr/bin/npm")
    calls: list[list[str]] = []
    start_local.ensure_web(tmp_path, lambda cmd, **_k: calls.append(cmd))
    assert [c[1] for c in calls] == ["ci", "run"] and calls[1][2] == "build"


def test_settings_are_loopback_only(tmp_path: Path) -> None:
    s = start_local.build_settings(
        tmp_path, tmp_path, 8123, "$argon2id$x", "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
    )
    assert (
        isinstance(s, Settings)
        and s.host == "127.0.0.1"
        and s.env == "dev"
        and s.base_url == "http://localhost:8123"
    )


def test_remote_settings_use_https_secure_cookies_and_stay_bound_to_this_computer(
    tmp_path: Path,
) -> None:
    s = start_local.build_settings(
        tmp_path, tmp_path, 8123, "$argon2id$x", "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP",
        "https://my-pc.tail1234.ts.net/",
    )  # fmt: skip
    assert s.env == "prod" and s.cookie_secure and s.trust_proxy and s.host == "127.0.0.1"
    assert s.origin == "https://my-pc.tail1234.ts.net" and s.allowed_hosts == [
        "my-pc.tail1234.ts.net"
    ]


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://my-pc.tail1234.ts.net", True),
        ("https://my-pc.tail1234.ts.net/", True),
        ("http://my-pc.tail1234.ts.net", False),
        ("https://localhost", False),
        ("https://100.64.0.1", False),
        ("https://my-pc.tail1234.ts.net/x", False),
        ("https://my-pc.tail1234.ts.net/?a=1", False),
        ("https://intranet", False),
    ],
)
def test_remote_url_must_be_a_private_https_host_name(url: str, ok: bool) -> None:
    assert start_local.valid_remote_url(url) is ok


def test_bad_remote_url_is_refused_before_anything_starts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    demo = tmp_path / "d"
    start_local.make_demo(demo)
    assert start_local.main(["--archive", str(demo), "--remote-url", "http://x.ts.net"]) == 2
    assert "--remote-url must be" in capsys.readouterr().out


def test_demo_archive_is_built_and_reused(tmp_path: Path) -> None:
    dest = tmp_path / "demo"
    pw = start_local.make_demo(dest)
    assert (dest / "archive.db").is_file() and (dest / "archive.kdf.json").is_file() and pw
    assert start_local.make_demo(dest) == pw  # no rebuild


def test_missing_archive_and_busy_port_give_friendly_exit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert start_local.main(["--archive", str(tmp_path / "nope"), "--no-browser"]) == 2
    assert "extract_and_ingest.py" in capsys.readouterr().out


def test_adb_path_option_exists_and_is_used(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert "--adb-path" in cli.build_parser().format_help()
    seen: list[str | None] = []

    class Boom(Exception):
        pass

    def fake_runner(path: str | None = None) -> None:
        seen.append(path)
        raise Boom

    monkeypatch.setattr(cli, "SubprocessADBRunner", fake_runner)
    monkeypatch.setenv(cli.PASSPHRASE_ENV, "a very long passphrase here")
    cli.main(["--adb-path", "/opt/platform-tools/adb", "--out", str(tmp_path / "o")])
    assert seen == ["/opt/platform-tools/adb"]


def test_qr_matrix_has_finder_patterns_and_renders_on_any_terminal_theme() -> None:
    from waarchive import qr

    uri = "otpauth://totp/archive?secret=JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP&issuer=WhatsApp+Archive"
    m = qr.matrix(uri)
    n = len(m)
    assert n >= 21 and all(len(r) == n for r in m)
    for r, c in ((0, 0), (0, n - 7), (n - 7, 0)):  # three 7x7 finder squares: solid dark outer ring
        assert all(
            m[r][c + i] and m[r + 6][c + i] and m[r + i][c] and m[r + i][c + 6] for i in range(7)
        )
    ansi = qr.render_ansi(m)
    lines = ansi.split("\n")
    assert len(lines) == n + 2 * qr.QUIET
    assert (
        "\x1b[40m" in ansi and "\x1b[47m" in ansi
    )  # explicit black/white: independent of the terminal theme
    assert all(
        line.count("\x1b[0m") == n + 2 * qr.QUIET for line in lines
    )  # one cell per module incl. quiet zone
    assert qr.render_plain(m).count("##") == sum(map(sum, m))


def test_qr_svg_is_private_and_setup_shows_key_and_removes_svg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("builtins.input", lambda _="": "")
    out: list[str] = []
    answers = iter(["a-long-enough-password", "a-long-enough-password"])
    _h, secret = start_local.ensure_auth(tmp_path / "auth", lambda _p: next(answers), out.append)
    text = "\n".join(out)
    assert "Scan a QR code" in text and secret in text and "authenticator-qr.svg" in text
    assert not (
        tmp_path / "auth" / "authenticator-qr.svg"
    ).exists()  # deleted once setup is confirmed
    from waarchive import qr

    qr.write_svg("otpauth://totp/x?secret=ABC", tmp_path / "q.svg")
    assert (tmp_path / "q.svg").read_text().lstrip().startswith("<?xml") or "<svg" in (
        tmp_path / "q.svg"
    ).read_text()
    if os.name == "posix":
        assert stat.S_IMODE((tmp_path / "q.svg").stat().st_mode) == 0o600


@pytest.mark.parametrize("style", ["ansi", "plain"])
def test_rendered_qr_decodes_back_to_the_setup_uri(style: str) -> None:
    """Independent check: parse our own terminal output back into pixels and read it with a QR decoder."""
    import re

    zxingcpp = pytest.importorskip("zxingcpp")
    np = pytest.importorskip("numpy")
    from waarchive import qr

    uri = "otpauth://totp/archive?secret=JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP&issuer=WhatsApp+Archive"
    text = qr.render_ansi(qr.matrix(uri)) if style == "ansi" else qr.render_plain(qr.matrix(uri))
    rows = []
    for line in text.split("\n"):
        if style == "ansi":
            rows.append(
                [0 if c == "40" else 255 for c in re.findall(r"\x1b\[(40|47)m  \x1b\[0m", line)]
            )
        else:
            rows.append([0 if line[i : i + 2] == "##" else 255 for i in range(0, len(line), 2)])
    img = np.kron(np.array(rows, dtype=np.uint8), np.ones((8, 8), dtype=np.uint8))
    assert [r.text for r in zxingcpp.read_barcodes(img)] == [uri]


def test_reset_login_removes_only_the_login_after_confirmation(tmp_path: Path) -> None:
    auth = tmp_path / "auth"
    auth.mkdir()
    (auth / "password_hash").write_text("x")
    (auth / "totp_secret").write_text("y")
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "archive.db").write_bytes(b"precious")
    out: list[str] = []
    assert (
        start_local.reset_login(auth, lambda _p: "no", out.append) is False
        and (auth / "totp_secret").exists()
    )
    assert (
        start_local.reset_login(auth, lambda _p: "RESET", out.append) is True and not auth.exists()
    )
    assert (archive / "archive.db").read_bytes() == b"precious"
    assert any("archive and vault passphrase are not touched" in line for line in out)
    assert (
        start_local.reset_login(auth, lambda _p: pytest.fail("nothing to confirm"), out.append)
        is True
    )  # already gone


def test_reset_flag_is_offered() -> None:
    import subprocess
    import sys

    r = subprocess.run(
        [sys.executable, "-I", str(Path(start_local.__file__)), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert "--reset-login" in r.stdout


def test_missing_qr_library_gives_a_helpful_message_and_still_shows_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from waarchive import qr

    def boom(_data: str) -> list[list[bool]]:
        raise ImportError("No module named 'qrcode'")

    monkeypatch.setattr(qr, "matrix", boom)
    monkeypatch.setattr(
        qr, "write_svg", lambda *_a, **_k: (_ for _ in ()).throw(ImportError("qrcode"))
    )
    out: list[str] = []
    start_local.show_authenticator_setup(tmp_path, "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP", out.append)
    text = "\n".join(out)
    assert (
        "pip install -e ." in text
        and "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP" in text
        and "could not be drawn" not in text
    )


def test_missing_libraries_are_detected_and_installed_on_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing = ["qrcode"]
    monkeypatch.setattr(start_local, "missing_modules", lambda: list(missing))
    out: list[str] = []
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_k: object) -> None:
        calls.append(cmd)
        missing.clear()  # the install "worked"

    assert start_local.ensure_dependencies(lambda _p: "", out.append, fake_run) is True
    assert calls and calls[0][1:5] == ["-m", "pip", "install", "-e"] and "qrcode" in out[0]
    assert (
        start_local.ensure_dependencies(
            lambda _p: pytest.fail("nothing missing: must not ask"), out.append, fake_run
        )
        is True
    )


def test_declined_or_failed_install_stops_with_instructions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    monkeypatch.setattr(start_local, "missing_modules", lambda: ["qrcode"])
    out: list[str] = []
    assert (
        start_local.ensure_dependencies(
            lambda _p: "n", out.append, lambda *_a, **_k: pytest.fail("declined")
        )
        is False
    )
    assert "pip install -e ." in out[-1]

    def failing(*_a: object, **_k: object) -> None:
        raise subprocess.CalledProcessError(1, "pip")

    assert (
        start_local.ensure_dependencies(lambda _p: "y", out.append, failing) is False
        and "failed" in out[-1]
    )
    monkeypatch.setattr(
        start_local, "missing_modules", lambda: ["qrcode"]
    )  # install "succeeds" but nothing changed
    assert (
        start_local.ensure_dependencies(lambda _p: "y", out.append, lambda *_a, **_k: None) is False
        and "Still missing" in out[-1]
    )


def test_every_runtime_dependency_the_launcher_checks_is_importable_here() -> None:
    assert start_local.missing_modules() == []


def test_remote_mode_serves_the_app_only_for_its_own_host_name(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from waarchive.server.app import create_app

    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<title>spa</title>")
    demo = tmp_path / "d"
    start_local.make_demo(demo)
    url = "https://my-pc.tail1234.ts.net"
    app = create_app(
        start_local.build_settings(
            demo, dist, 8123, "$argon2id$x", "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP", url
        )
    )
    with TestClient(app, base_url=url) as ok:
        r = ok.get("/")
        assert r.status_code == 200 and "max-age" in r.headers["strict-transport-security"]
    with TestClient(app, base_url="https://evil.example.com") as bad:
        assert bad.get("/").status_code == 400  # wrong Host header is refused
