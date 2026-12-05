#!/usr/bin/env python3
"""One-command local launcher (127.0.0.1 only).

    python start_local.py                 # open your archive (./archive by default)
    python start_local.py --demo          # try the app with fake, harmless data first

First run asks you to choose a login password and prints a key for your authenticator app.
Nothing leaves your computer.
"""

from __future__ import annotations

import argparse
import getpass
import os
import shutil
import socket
import subprocess  # nosec B404 - fixed argv lists only
import sys
import threading
import webbrowser
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

AUTH_DIR = ROOT / "local-auth"
MIN_PASSWORD = 14


def ensure_auth(
    auth_dir: Path,
    read_secret: Callable[[str], str] = getpass.getpass,
    say: Callable[[str], None] = print,
) -> tuple[str, str]:
    """Return (argon2 password hash, TOTP secret), creating them on first run."""
    import pyotp  # noqa: PLC0415
    from argon2 import PasswordHasher  # noqa: PLC0415

    hash_file, totp_file = auth_dir / "password_hash", auth_dir / "totp_secret"
    if hash_file.is_file() and totp_file.is_file():
        return hash_file.read_text().strip(), totp_file.read_text().strip()

    say("\nFirst-time setup: choose the password you will use to sign in to the app.")
    say(f"(At least {MIN_PASSWORD} characters. This is NOT your WhatsApp or Google password.)")
    password = read_secret("Choose a login password: ")
    if len(password) < MIN_PASSWORD:
        raise SystemExit(
            f"Password too short (needs at least {MIN_PASSWORD} characters). Run again."
        )
    if read_secret("Type it again: ") != password:
        raise SystemExit("The two passwords did not match. Run again.")

    secret = pyotp.random_base32()
    auth_dir.mkdir(mode=0o700, exist_ok=True)
    for path, value in ((hash_file, PasswordHasher().hash(password)), (totp_file, secret)):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(value)
    show_authenticator_setup(auth_dir, secret, say)
    input("Press Enter once the app shows a 6-digit code that changes every 30 seconds... ")
    (auth_dir / "authenticator-qr.svg").unlink(
        missing_ok=True
    )  # the QR contains the secret: do not keep it
    return hash_file.read_text().strip(), secret


def show_authenticator_setup(
    auth_dir: Path, secret: str, say: Callable[[str], None] = print
) -> None:
    """Show a QR code (terminal + SVG file) and the typed key for the authenticator app."""
    import pyotp  # noqa: PLC0415

    from waarchive import qr  # noqa: PLC0415

    uri = pyotp.TOTP(secret).provisioning_uri(name="archive", issuer_name="WhatsApp Archive")
    say(
        "\nNow add the login-code generator to your phone (Google Authenticator, Aegis, 2FAS, ...)."
    )
    say("In the app choose  Add account > Scan a QR code,  and scan this:\n")
    try:
        m = qr.matrix(uri)
        say(qr.render_ansi(m) if qr.ansi_ok() else qr.render_plain(m))
    except ImportError:
        say(
            "(No QR code: the 'qrcode' package is not installed in this Python environment. To get one, finish this setup,"
        )
        say(
            " then run  pip install -e .  followed by  python start_local.py --reset-login.  Or just use the key below.)"
        )
    except UnicodeEncodeError:
        say("(This terminal cannot display the QR code. Use the key below.)")
    svg = auth_dir / "authenticator-qr.svg"
    try:
        qr.write_svg(uri, svg)
        say(
            f"\nIf the QR above does not scan, open this file in your browser and scan it instead:\n  {svg}"
        )
    except (ImportError, OSError):
        pass
    say("\nNo camera? Choose 'Enter a setup key' and type this instead (time-based):")
    say(f"\n      {secret}\n")


REQUIRED_MODULES = (
    "qrcode",
    "pyotp",
    "argon2",
    "cryptography",
    "pydantic",
    "fastapi",
    "uvicorn",
    "httpx",
    "sqlcipher3",
)


def missing_modules() -> list[str]:
    import importlib.util  # noqa: PLC0415

    return [m for m in REQUIRED_MODULES if importlib.util.find_spec(m) is None]


def ensure_dependencies(
    ask: Callable[[str], str] = input,
    say: Callable[[str], None] = print,
    run: Callable[..., object] = subprocess.run,
) -> bool:
    """After `git pull` new libraries may be needed. Offer to install them (pip install -e .) instead of failing."""
    missing = missing_modules()
    if not missing:
        return True
    say(f"This update needs libraries that are not installed yet: {', '.join(missing)}.")
    if ask("Install them now? (this runs: pip install -e .)  [Y/n] ").strip().lower() in (
        "n",
        "no",
    ):
        say("Skipped. Run  pip install -e .  yourself, then start again.")
        return False
    try:
        run([sys.executable, "-m", "pip", "install", "-e", str(ROOT)], check=True)
    except (subprocess.CalledProcessError, OSError):
        say(
            "The installation failed. Run  pip install -e .  in this folder and read its error message."
        )
        return False
    import importlib  # noqa: PLC0415

    importlib.invalidate_caches()
    still = missing_modules()
    if still:
        say(
            f"Still missing after installing: {', '.join(still)}. Please run  pip install -e .  manually."
        )
        return False
    say("Libraries installed.\n")
    return True


def reset_login(
    auth_dir: Path, confirm: Callable[[str], str] = input, say: Callable[[str], None] = print
) -> bool:
    """Delete the saved login (password + authenticator key) so a new one is created. The archive is untouched."""
    if not auth_dir.exists():
        say("There is no saved login yet; a new one will be created now.")
        return True
    say(
        "This removes ONLY the login (password + authenticator key). Your archive and vault passphrase are not touched."
    )
    if confirm("Type RESET to continue: ").strip() != "RESET":
        say("Nothing changed.")
        return False
    shutil.rmtree(auth_dir)
    say(
        "Login removed. Remember to delete the old 'WhatsApp Archive' entry in your authenticator app."
    )
    return True


def ensure_web(root: Path, run: Callable[..., object] = subprocess.run) -> Path:
    """Return web/dist, building the interface once if needed (requires Node.js)."""
    dist = root / "web" / "dist"
    if (dist / "index.html").is_file():
        return dist
    npm = shutil.which("npm")
    if npm is None:
        raise SystemExit(
            "The web interface has not been built and Node.js is not installed.\n"
            "Install Node.js 22 from https://nodejs.org (LTS) and run this again."
        )
    print("Building the web interface (one time, takes about a minute)...")
    run([npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund"], cwd=root / "web", check=True)
    run([npm, "run", "build"], cwd=root / "web", check=True)
    return dist


def build_settings(archive: Path, dist: Path, port: int, password_hash: str, totp_secret: str, remote_url: str | None = None):  # type: ignore[no-untyped-def]
    from waarchive.server.settings import Settings  # noqa: PLC0415

    if remote_url:  # reached through Tailscale (HTTPS terminated by `tailscale serve`); still bound to this computer only
        return Settings(
            env="prod", archive_dir=archive, auth_mode="password_totp", base_url=remote_url.rstrip("/"),
            host="127.0.0.1", port=port, password_hash=password_hash, totp_secret=totp_secret, static_dir=dist,
            cookie_secure=True, trust_proxy=True,
        )  # fmt: skip
    return Settings(
        env="dev", archive_dir=archive, auth_mode="password_totp", base_url=f"http://localhost:{port}",
        host="127.0.0.1", port=port, password_hash=password_hash, totp_secret=totp_secret, static_dir=dist,
    )  # fmt: skip


def make_demo(dest: Path) -> str:
    """Create a small archive of synthetic (fake) chats so you can try the interface."""
    import tempfile  # noqa: PLC0415

    from archive_factory import PASSPHRASE, make_archive  # noqa: PLC0415

    if dest.exists():
        return PASSPHRASE
    with tempfile.TemporaryDirectory() as tmp:
        built = make_archive(Path(tmp))
        shutil.copytree(built, dest)
    return PASSPHRASE


def valid_remote_url(url: str) -> bool:
    """https only, a real host name (not localhost / an IP), no path."""
    from urllib.parse import urlsplit  # noqa: PLC0415

    u = urlsplit(url)
    host = u.hostname or ""
    return (
        u.scheme == "https"
        and u.path in ("", "/")
        and not u.query
        and "." in host
        and host not in ("localhost", "127.0.0.1")
        and not host.replace(".", "").isdigit()
    )


def port_free(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Start the archive viewer on this computer only.")
    ap.add_argument(
        "--archive",
        type=Path,
        default=ROOT / "archive",
        help="folder made by extract_and_ingest.py",
    )
    ap.add_argument(
        "--demo", action="store_true", help="use fake demo data instead of your archive"
    )
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument(
        "--remote-url",
        metavar="https://NAME.TAILNET.ts.net",
        help="read your archive from your phone away from home: the private https address that "
        "`tailscale serve` gives this computer (see Step 8 of the tutorial)",
    )
    ap.add_argument(
        "--reset-login",
        action="store_true",
        help="forgot the login password or lost the authenticator code: set up a new login",
    )
    args = ap.parse_args(argv)

    archive = ROOT / "demo-archive" if args.demo else args.archive
    vault_pass: str | None = None
    if args.demo:
        vault_pass = make_demo(archive)
    if not (archive / "archive.db").is_file() or not (archive / "archive.kdf.json").is_file():
        print(
            f"No archive found in '{archive}'.\nCreate one with extract_and_ingest.py (see the tutorial), or try: python start_local.py --demo"
        )
        return 2
    if args.remote_url and not valid_remote_url(args.remote_url):
        print(
            "--remote-url must be the https address Tailscale gave you, like https://my-pc.tail1234.ts.net "
            "(no path, not localhost)."
        )
        return 2
    if not port_free(args.port):
        print(
            f"Port {args.port} is already in use. Close the other program or pick another: --port 8001"
        )
        return 2

    if not ensure_dependencies():
        return 2
    if args.reset_login and not reset_login(AUTH_DIR):
        return 0
    password_hash, totp_secret = ensure_auth(AUTH_DIR)
    dist = ensure_web(ROOT)

    import uvicorn  # noqa: PLC0415

    from waarchive.logsafe import configure_logging  # noqa: PLC0415
    from waarchive.server.app import create_app  # noqa: PLC0415

    configure_logging(False)
    settings = build_settings(
        archive.resolve(), dist, args.port, password_hash, totp_secret, args.remote_url
    )
    url = settings.base_url
    if args.remote_url:
        print(
            f"\nReady for your phone at {url}\n"
            f"Make sure Tailscale forwards to this program: tailscale serve --bg {args.port}\n"
            "Keep this window open while you read; press Ctrl+C to stop (this also locks the archive)."
        )
        args.no_browser = True
    else:
        print(
            f"\nOpen {url} in your browser (it only works on this computer). Press Ctrl+C here to stop."
        )
    if vault_pass:
        print(f"DEMO vault passphrase (fake data): {vault_pass}")
    if not args.no_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(
        create_app(settings),
        host="127.0.0.1",
        port=args.port,
        access_log=False,
        server_header=False,
        log_level="warning",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
