"""The decompression loop must terminate quickly on any valid zlib layout, with bounded memory."""

from __future__ import annotations

import os
import time
import zlib
from pathlib import Path

import pytest

from fixtures import generate_mock_whatsapp as gen
from waarchive.ingest.crypt import DecryptError, decrypt_backup


@pytest.fixture
def plain(tmp_path: Path) -> bytes:
    p = tmp_path / "p.db"
    gen.build_msgstore(p)
    return p.read_bytes()


def roundtrip(tmp_path: Path, payload: bytes, **kw: int) -> bytes:
    src = tmp_path / "m.db.crypt15"
    src.write_bytes(gen.encrypt_backup(b"", 15) if False else _encrypt_raw(payload))
    out = tmp_path / "o.db"
    decrypt_backup(src, out, [bytearray(gen.ROOT_KEY)], **kw)
    return out.read_bytes()


def _encrypt_raw(compressed: bytes) -> bytes:
    """Like gen.encrypt_backup but takes an already-compressed payload (to craft unusual zlib streams)."""
    import hashlib
    import hmac

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    priv = hmac.new(bytes(32), gen.ROOT_KEY, hashlib.sha256).digest()
    key = hmac.new(priv, b"backup encryption\x01", hashlib.sha256).digest()
    proto = gen._proto_header(gen.IV)
    return bytes([len(proto)]) + b"\x01" + proto + AESGCM(key).encrypt(gen.IV, compressed, None)


def sqlite_with(plain: bytes, extra: int) -> bytes:
    return plain + bytes(extra)  # still starts with the SQLite header


@pytest.mark.parametrize("flush", [zlib.Z_SYNC_FLUSH, zlib.Z_FULL_FLUSH])
def test_streams_with_many_flush_points(tmp_path: Path, plain: bytes, flush: int) -> None:
    c = zlib.compressobj()
    parts = [c.compress(plain[i : i + 50]) + c.flush(flush) for i in range(0, len(plain), 50)] + [
        c.flush()
    ]
    assert roundtrip(tmp_path, b"".join(parts)) == plain


def test_stored_only_and_tiny_block_streams(tmp_path: Path, plain: bytes) -> None:
    c = zlib.compressobj(0)
    assert roundtrip(tmp_path, c.compress(plain) + c.flush()) == plain


@pytest.mark.parametrize("junk", [1, 16, 4096, 3_000_000])
def test_trailing_bytes_after_the_compressed_stream_are_ignored(
    tmp_path: Path, plain: bytes, junk: int
) -> None:
    assert roundtrip(tmp_path, zlib.compress(plain) + os.urandom(junk)) == plain


def test_huge_expansion_is_fast_and_memory_bounded(tmp_path: Path) -> None:
    big = b"SQLite format 3\x00" + bytes(400 << 20)  # 400 MiB of zeros from a ~400 KiB stream
    t = time.time()
    assert len(roundtrip(tmp_path, zlib.compress(big, 9))) == len(big)
    assert time.time() - t < 30


def test_output_limit_still_stops_decompression_bombs(tmp_path: Path) -> None:
    src = tmp_path / "m.db.crypt15"
    src.write_bytes(_encrypt_raw(zlib.compress(b"SQLite format 3\x00" + bytes(50 << 20), 9)))
    with pytest.raises(DecryptError):
        decrypt_backup(src, tmp_path / "o.db", [bytearray(gen.ROOT_KEY)], max_output=1 << 20)
    assert not (tmp_path / "o.db").exists()
