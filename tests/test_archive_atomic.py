"""P0-3: shadow writes must be truly no-clobber and fail-closed."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from unittest import mock

import pytest

from live_compact.archive import ArchiveStore, sha256_hex


def _store(tmp_path: Path, session: str = "sess") -> ArchiveStore:
    return ArchiveStore(tmp_path / "arch", session, max_mb=16)


def _expected_payload(store: ArchiveStore, aid: str, text: str) -> bytes:
    return f"# hermes-live-compact session={store.session_key} id={aid}\n{text}".encode(
        "utf-8", errors="replace"
    )


def test_concurrent_exclusive_writes_exactly_one_wins(tmp_path):
    """Threads on *separate* store instances (no shared lock) race one path:
    exactly one _write_atomic returns True, the rest return False, the file
    holds the complete payload, and no temp files are left behind."""
    payload = ("line-%d\n" % 0) * 0 + "hello\n" * 2000
    data = payload.encode()
    barrier = threading.Barrier(8)
    results: list[bool] = []
    errors: list[BaseException] = []

    def worker_same(i: int) -> None:
        store = _store(tmp_path, "race")
        target = store.session_dir / "race.txt"
        try:
            barrier.wait(timeout=10)
            results.append(store._write_atomic(target, data))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker_same, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    assert not errors, errors
    assert results.count(True) == 1, results
    assert results.count(False) == 7, results
    final = _store(tmp_path, "race").session_dir / "race.txt"
    assert final.read_bytes() == data
    assert hashlib.sha256(final.read_bytes()).hexdigest() == hashlib.sha256(data).hexdigest()
    assert not list(final.parent.glob(".*.tmp")), "temp files leaked"


def test_concurrent_save_text_archive_identical_is_idempotent(tmp_path):
    store = _store(tmp_path)
    barrier = threading.Barrier(6)
    aids: list[str] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            barrier.wait(timeout=10)
            aids.append(store.save_text_archive("fold", "same body\n" * 50, archive_id="shared1"))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    assert not errors, errors
    assert aids == ["shared1"] * 6
    assert store.read_text_archive("fold", "shared1") == "same body\n" * 50
    meta = json.loads((store.session_dir / "fold-shared1.json").read_text(encoding="utf-8"))
    txt = (store.session_dir / "fold-shared1.txt").read_bytes()
    assert meta["sha256"] == hashlib.sha256(txt).hexdigest()
    assert txt == _expected_payload(store, "shared1", "same body\n" * 50)


def test_second_exclusive_write_different_content_rejected(tmp_path):
    store = _store(tmp_path)
    path = store.session_dir / "once.txt"
    assert store._write_atomic(path, b"first") is True
    assert store._write_atomic(path, b"second") is False
    assert path.read_bytes() == b"first"
    assert not list(store.session_dir.glob(".*.tmp"))


def test_save_text_archive_collision_different_content_raises(tmp_path):
    store = _store(tmp_path)
    assert store.save_text_archive("fold", "original", archive_id="dup1") == "dup1"
    with pytest.raises(RuntimeError):
        store.save_text_archive("fold", "tampered", archive_id="dup1")
    assert store.read_text_archive("fold", "dup1") == "original"
    # Identical re-save is idempotent and returns the existing id.
    assert store.save_text_archive("fold", "original", archive_id="dup1") == "dup1"


def test_save_tool_raw_collision_rules(tmp_path):
    store = _store(tmp_path)
    first = store.save_tool_raw("tc_1", "line1\nhello\n")
    assert store.read_tool_raw("tc_1") == "line1\nhello\n"
    with pytest.raises(RuntimeError):
        store.save_tool_raw("tc_1", "EVIL TAMPERED CONTENT")
    assert store.read_tool_raw("tc_1") == "line1\nhello\n"
    # Identical re-save returns the same digest.
    again = store.save_tool_raw("tc_1", "line1\nhello\n")
    assert again["sha256"] == first["sha256"] and again["bytes"] == first["bytes"]


def test_save_text_archive_raises_on_publish_failure(tmp_path):
    """Fail-closed: a publish error must propagate, not return a bogus id."""
    store = _store(tmp_path)
    with mock.patch.object(os, "link", side_effect=OSError("simulated link failure")):
        with pytest.raises(OSError):
            store.save_text_archive("cut", "body", archive_id="fail1")
    assert not (store.session_dir / "cut-fail1.txt").exists()
    assert not (store.session_dir / "cut-fail1.json").exists()
    assert not list(store.session_dir.glob(".*.tmp")), "temp files leaked on failure"


def test_save_text_archive_raises_on_write_failure(tmp_path):
    store = _store(tmp_path)
    with mock.patch("builtins.open", side_effect=OSError("simulated open failure")):
        with pytest.raises(OSError):
            store.save_text_archive("fold", "body", archive_id="fail2")
        with pytest.raises(OSError):
            store.save_tool_raw("tc_fail", "body")
    assert not (store.session_dir / "fold-fail2.txt").exists()


def test_non_exclusive_writes_still_replace(tmp_path):
    store = _store(tmp_path)
    path = store.session_dir / "state.json"
    assert store._write_atomic(path, '{"v": 1}', exclusive=False) is True
    assert store._write_atomic(path, '{"v": 2}', exclusive=False) is True
    assert path.read_text(encoding="utf-8") == '{"v": 2}'
    store.save_state({"v": 3})
    assert store.load_state() == {"v": 3}


def test_sha256_helper_unchanged(tmp_path):
    assert sha256_hex("abc") == hashlib.sha256(b"abc").hexdigest()
