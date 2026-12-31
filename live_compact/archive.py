"""Content-addressed, atomic disk archive for Hermes Live Compact.

Design goals (deliberately simple and portable):
- Pure Python standard library only (Python 3.10+).
- Never overwrites an existing archive of the same key with different content.
- Exclusive writes publish via a temp file + ``os.link`` (no-clobber), so a
  second writer can never overwrite or truncate an existing archive;
  non-exclusive writes use temp + ``os.replace``. A crash mid-write can never
  produce a truncated archive that gets served as original.
- Bounded disk usage via best-effort oldest-first eviction of unprotected files.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

logger = logging.getLogger("hermes.context_engine.live_compact.archive")

_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_-]")


def sha256_hex(text: str | bytes) -> str:
    raw = text.encode("utf-8", errors="replace") if isinstance(text, str) else text
    return hashlib.sha256(raw).hexdigest()


def safe_segment(value: str, fallback: str = "default") -> str:
    cleaned = _SAFE_ID_RE.sub("", str(value or ""))[:96]
    return cleaned or fallback


def parse_target_selector(target: str) -> tuple[str, int | None, int | None]:
    """Split ``target#L10-L20`` (or ``#L10``) into ``(base_target, line_a, line_b)``."""
    m = re.search(r"#L(\d+)(?:-L(\d+))?$", target)
    if not m:
        return target, None, None
    a = max(1, int(m.group(1)))
    b = max(a, int(m.group(2))) if m.group(2) else a
    return target[: m.start()], a, b


class ArchiveStore:
    """Per-session content-addressed archive directory."""

    def __init__(self, root_dir: str | Path, session_key: str, max_mb: int = 256) -> None:
        self.root = Path(root_dir).expanduser()
        self.session_key = safe_segment(session_key)
        self.session_dir = self.root / self.session_key
        self.max_bytes = max(8, int(max_mb or 256)) * 1024 * 1024
        self._lock = threading.RLock()
        self._ensure_dir(self.session_dir)
        self._ensure_dir(self.session_dir / "ingress")

    @staticmethod
    def _ensure_dir(path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "posix":
                os.chmod(path, 0o700)
        except OSError:
            pass

    @staticmethod
    def _to_bytes(data: str | bytes) -> bytes:
        return data.encode("utf-8", errors="replace") if isinstance(data, str) else data

    def _write_temp_file(self, path: Path, data: str | bytes) -> Path:
        """Write ``data`` to a fresh temp file in ``path``'s directory and fsync it."""
        tmp = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        try:
            mode = "wb" if isinstance(data, bytes) else "w"
            kwargs: dict[str, Any] = {} if "b" in mode else {"encoding": "utf-8"}
            with open(tmp, mode, **kwargs) as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            try:
                if os.name == "posix":
                    os.chmod(tmp, 0o600)
            except OSError:
                pass
        except Exception:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            raise
        return tmp

    @staticmethod
    def _fsync_dir(path: Path) -> None:
        """Best-effort fsync of the parent directory so the publish survives a crash."""
        try:
            if os.name == "posix":
                fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        except OSError:
            pass

    @staticmethod
    def _existing_matches(path: Path, data: str | bytes) -> bool:
        try:
            return path.read_bytes() == ArchiveStore._to_bytes(data)
        except OSError:
            return False

    def _write_atomic(self, path: Path, data: str | bytes, *, exclusive: bool = True) -> bool:
        """Atomically publish ``data`` to ``path``.

        With ``exclusive=True`` the destination is published with a no-clobber
        primitive (``os.link`` of a fully-written, fsynced temp file, or an
        ``O_CREAT|O_EXCL`` direct write off-POSIX): an existing file is never
        overwritten, and a collision returns False after cleaning up the temp
        file. With ``exclusive=False`` the temp file is ``os.replace``d over any
        previous content. Returns True if this call published the file. Any
        other failure raises (fail-closed; callers must not report success).
        """
        with self._lock:
            self._ensure_dir(path.parent)
            if exclusive and os.name == "posix":
                tmp = self._write_temp_file(path, data)
                try:
                    try:
                        os.link(tmp, path)
                    except FileExistsError:
                        return False
                    self._fsync_dir(path)
                    return True
                finally:
                    try:
                        if tmp.exists():
                            tmp.unlink()
                    except OSError:
                        pass
            if exclusive:
                # Non-POSIX fallback: create the destination itself with O_EXCL
                # so a race can never overwrite an existing file.
                try:
                    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                except FileExistsError:
                    return False
                try:
                    view = memoryview(self._to_bytes(data))
                    while view:
                        view = view[os.write(fd, view):]
                    os.fsync(fd)
                    os.close(fd)
                    fd = -1
                    self._fsync_dir(path)
                    return True
                except Exception:
                    if fd >= 0:
                        try:
                            os.close(fd)
                        except OSError:
                            pass
                    try:
                        path.unlink()
                    except OSError:
                        pass
                    raise
            tmp = self._write_temp_file(path, data)
            try:
                os.replace(tmp, path)
                self._fsync_dir(path)
                return True
            except Exception:
                try:
                    if tmp.exists():
                        tmp.unlink()
                except OSError:
                    pass
                raise

    # ------------------------------------------------------------------
    # Raw tool capture (keyed by tool_call_id, write-once)
    # ------------------------------------------------------------------
    def save_tool_raw(self, tool_call_id: str, text: str, *, tool_name: str = "") -> dict[str, Any]:
        digest = sha256_hex(f"{self.session_key}\0{tool_call_id}")[:24]
        raw_path = self.session_dir / f"raw-{digest}.txt"
        meta_path = self.session_dir / f"raw-{digest}.json"
        payload = text.encode("utf-8", errors="replace")
        digest_hex = hashlib.sha256(payload).hexdigest()
        if not self._write_atomic(raw_path, payload):
            # Collision: only an identical re-save is idempotent; different
            # content for the same tool_call_id is a hard error (fail-closed).
            if not self._existing_matches(raw_path, payload):
                raise RuntimeError(
                    f"raw archive collision for tool_call_id={tool_call_id!r}: "
                    "existing file has different content"
                )
        meta = {
            "toolCallId": tool_call_id,
            "toolName": tool_name,
            "bytes": len(payload),
            "sha256": digest_hex,
        }
        if not self._write_atomic(meta_path, json.dumps(meta, ensure_ascii=False), exclusive=False):
            raise RuntimeError(f"failed to publish raw metadata for tool_call_id={tool_call_id!r}")
        return {"file": str(raw_path), "sha256": digest_hex, "bytes": len(payload)}

    def read_tool_raw(self, tool_call_id: str, expected_sha256: str | None = None) -> str | None:
        digest = sha256_hex(f"{self.session_key}\0{tool_call_id}")[:24]
        raw_path = self.session_dir / f"raw-{digest}.txt"
        meta_path = self.session_dir / f"raw-{digest}.json"
        try:
            raw = raw_path.read_bytes()
        except OSError:
            return None
        if len(raw) > self.max_bytes:
            return None
        digest_hex = hashlib.sha256(raw).hexdigest()
        check = expected_sha256
        if not check:
            try:
                check = json.loads(meta_path.read_text(encoding="utf-8")).get("sha256")
            except Exception:
                check = None
        if check and digest_hex != check:
            logger.warning("live-compact: raw archive hash mismatch for tool_call_id, refusing tampered text")
            return None
        return raw.decode("utf-8", errors="replace")

    # ------------------------------------------------------------------
    # General span archives: cut:<id>, fold:<id>, official:<id>
    # ------------------------------------------------------------------
    def save_text_archive(self, prefix: str, text: str, *, extra: dict[str, Any] | None = None, archive_id: str | None = None) -> str:
        if prefix not in ("cut", "fold", "official"):
            raise ValueError(f"unsupported archive prefix: {prefix}")
        aid = archive_id or uuid.uuid4().hex
        aid = safe_segment(aid, uuid.uuid4().hex)[:48]
        body = f"# hermes-live-compact session={self.session_key} id={aid}\n{text}"
        payload = body.encode("utf-8", errors="replace")
        base = self.session_dir / f"{prefix}-{aid}"
        txt_path = base.with_suffix(".txt")
        meta_path = base.with_suffix(".json")
        if not self._write_atomic(txt_path, payload):
            # Collision: an identical re-save is idempotent (and repairs the
            # metadata below); different content under the same id is a hard
            # error — never return an id whose archive does not hold this text.
            if not self._existing_matches(txt_path, payload):
                raise RuntimeError(
                    f"archive id collision for {prefix}:{aid}: "
                    "existing file has different content"
                )
        meta = {
            "id": aid,
            "prefix": prefix,
            "session": self.session_key,
            "bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
            "createdAt": time.time(),
            **(extra or {}),
        }
        if not self._write_atomic(meta_path, json.dumps(meta, ensure_ascii=False), exclusive=False):
            raise RuntimeError(f"failed to publish metadata for {prefix}:{aid}")
        self._enforce_capacity()
        return aid

    def read_text_archive(self, prefix: str, aid: str) -> str | None:
        aid = safe_segment(aid, "")
        if not aid:
            return None
        base = self.session_dir / f"{prefix}-{aid}"
        txt_path = base.with_suffix(".txt")
        meta_path = base.with_suffix(".json")
        try:
            raw = txt_path.read_bytes()
        except OSError:
            return None
        if len(raw) > self.max_bytes:
            return None
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if meta.get("sha256") and hashlib.sha256(raw).hexdigest() != meta["sha256"]:
                logger.warning("live-compact: %s:%s sha256 mismatch; refusing read", prefix, aid)
                return None
        except Exception:
            pass
        text = raw.decode("utf-8", errors="replace")
        # Strip our 1-line header so line numbers match original text lines (1-based)
        first_nl = text.find("\n")
        if text.startswith("# hermes-live-compact session=") and first_nl != -1:
            return text[first_nl + 1 :]
        return text

    def save_ingress_card(self, tool_call_id: str, card: dict[str, Any]) -> None:
        digest = sha256_hex(f"{self.session_key}\0{tool_call_id}")[:24]
        path = self.session_dir / "ingress" / f"{digest}.json"
        self._write_atomic(path, json.dumps(card, ensure_ascii=False), exclusive=False)

    def load_ingress_card(self, tool_call_id: str) -> dict[str, Any] | None:
        digest = sha256_hex(f"{self.session_key}\0{tool_call_id}")[:24]
        path = self.session_dir / "ingress" / f"{digest}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) and isinstance(data.get("content"), str) else None
        except Exception:
            return None

    def save_state(self, state: dict[str, Any]) -> None:
        path = self.session_dir / "state.json"
        self._write_atomic(path, json.dumps(state, ensure_ascii=False), exclusive=False)

    def load_state(self) -> dict[str, Any]:
        path = self.session_dir / "state.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def find_archives(self, prefix: str, limit: int = 200) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        try:
            files = sorted(self.session_dir.glob(f"{prefix}-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            return out
        for p in files[:limit]:
            try:
                out.append(json.loads(p.read_text(encoding="utf-8")))
            except Exception:
                continue
        return out

    # ------------------------------------------------------------------
    # Capacity eviction (best-effort, fail-open: never blocks request)
    # ------------------------------------------------------------------
    def _enforce_capacity(self) -> None:
        try:
            with self._lock:
                files: list[tuple[float, int, Path]] = []
                total = 0
                for p in self.session_dir.iterdir():
                    if p.name == "state.json" or p.name.startswith("."):
                        continue
                    if p.is_file():
                        try:
                            st = p.stat()
                            total += st.st_size
                            files.append((st.st_mtime, st.st_size, p))
                        except OSError:
                            continue
                if total <= self.max_bytes:
                    return
                # Evict oldest raw-* and cut-* pairs first; keep ingress/ and fold-* while possible.
                def prio(item: tuple[float, int, Path]) -> tuple[int, float]:
                    mt, _, p = item
                    rank = 0 if p.name.startswith("raw-") else (1 if p.name.startswith("cut-") else 2)
                    return (rank, mt)

                files.sort(key=prio)
                protected: set[str] = set()
                for _, _, p in files:
                    if total <= self.max_bytes * 0.85:
                        break
                    if p.name in protected or p.stem in protected:
                        continue
                    # Pair .txt/.json/.raw companions together
                    base = p.stem
                    companions = [p]
                    for ext in (".txt", ".json"):
                        sib = p.parent / f"{base}{ext}"
                        if sib.exists() and sib not in companions:
                            companions.append(sib)
                    ok = True
                    for c in companions:
                        try:
                            total -= c.stat().st_size
                        except OSError:
                            ok = False
                    if not ok:
                        for c in companions:
                            protected.add(c.name)
                        continue
                    for c in companions:
                        try:
                            c.unlink()
                        except OSError:
                            pass
        except Exception:
            logger.debug("live-compact: capacity check skipped", exc_info=True)


def paginate_text(
    text: str,
    *,
    offset: int = 1,
    limit: int = 120,
    query: str | None = None,
    line_a: int | None = None,
    line_b: int | None = None,
    column: int = 0,
    max_chars: int = 24000,
    max_tokens_est: int = 3900,
) -> dict[str, Any]:
    """Page through archived text by 1-based line numbers, with optional literal query filter."""
    lines = text.split("\n")
    total_lines = len(lines)
    limit_n = max(1, min(500, int(limit or 120)))
    if line_a is not None:
        scan_start = max(1, line_a)
        scan_end = min(total_lines, line_b if line_b is not None else line_a)
    else:
        scan_start = max(1, int(offset or 1))
        scan_end = total_lines

    q = (query or "").strip()
    start_col = max(0, int(column or 0))
    matched: list[dict[str, Any]] = []
    out_chars = 0
    page_full = False
    next_col_on_last: int | None = None
    next_offset_out: int | None = None
    last_returned_line = scan_start - 1

    # When `query` is given, match across the ENTIRE scan range [scan_start..scan_end]
    # (like dsh-live-compact) and paginate by matched items — never miss a match that
    # sits outside a fixed line window, and never loop on a page of non-matching lines.
    if q:
        for ln in range(scan_start, scan_end + 1):
            raw_line = lines[ln - 1]
            col_search = (start_col if ln == scan_start else 0)
            pos = raw_line.find(q, max(0, col_search))
            if pos == -1:
                continue
            # Show a readable context window around the hit, not only 12000 chars of prefix.
            seg_start = max(col_search if ln == scan_start else 0, pos - 120)
            seg_start = max(0, seg_start)
            segment = raw_line[seg_start:]
            piece = segment[:6000]
            est_tokens = len(piece) // 3 + 12
            cur_tokens = sum(len(item["text"]) // 3 + 12 for item in matched)
            if matched and (len(matched) >= limit_n or out_chars + len(piece) > max_chars or cur_tokens + est_tokens > max_tokens_est):
                page_full = True
                next_offset_out = ln
                break
            extra: dict[str, Any] = {"col": pos}
            if len(piece) < len(segment):
                piece = piece + f" ... [line truncated from col {seg_start}, total line len {len(raw_line)}]"
                next_col_on_last = seg_start + 6000
            matched.append({"line": ln, "text": piece, **extra})
            out_chars += len(piece)
            last_returned_line = ln
            if len(matched) >= limit_n:
                # Find whether another match exists strictly after this line.
                more = False
                for ln2 in range(ln + 1, scan_end + 1):
                    if q in lines[ln2 - 1]:
                        more = True
                        break
                if more:
                    page_full = True
                    next_offset_out = ln + 1
                break

    if not q:
        window_end = min(total_lines, (line_b if (line_a is not None and line_b is not None) else scan_end))
        if line_a is None and start_col == 0:
            window_end = min(total_lines, scan_start + limit_n - 1)
        for ln in range(scan_start, window_end + 1):
            raw_line = lines[ln - 1]
            offset_in_line = start_col if ln == scan_start else 0
            segment = raw_line[offset_in_line:]
            piece = segment[:12000]
            est_tokens = len(piece) // 3 + 12
            cur_tokens = sum(len(item["text"]) // 3 + 12 for item in matched)
            if matched and (out_chars + len(piece) > max_chars or cur_tokens + est_tokens > max_tokens_est):
                page_full = True
                break
            if len(piece) < len(segment):
                piece = piece + f" ... [line truncated from col {offset_in_line}, total line len {len(raw_line)}]"
                next_col_on_last = offset_in_line + 12000
            matched.append({"line": ln, "text": piece, **({"col": offset_in_line} if offset_in_line else {})})
            out_chars += len(piece)
            last_returned_line = ln
        end_inclusive = window_end
    else:
        end_inclusive = scan_end

    start = scan_start

    result: dict[str, Any] = {
        "totalLines": total_lines,
        "offset": start,
        "lines": matched,
    }
    if q:
        if next_offset_out is None and next_col_on_last is not None and last_returned_line is not None:
            # Resume same long line if more matches might appear beyond 6000 chars.
            remainder = lines[last_returned_line - 1][next_col_on_last:]
            if q in remainder:
                result["nextOffset"] = last_returned_line
                result["nextColumn"] = next_col_on_last
            elif last_returned_line < end_inclusive and q in "\n".join(lines[last_returned_line:]):
                result["nextOffset"] = last_returned_line + 1
            else:
                result["nextOffset"] = None
        else:
            result["nextOffset"] = next_offset_out
    elif next_col_on_last is not None:
        # The last returned line was cut mid-line: resume on the same line at column nextColumn.
        result["nextOffset"] = last_returned_line
        result["nextColumn"] = next_col_on_last
    elif last_returned_line < window_end and page_full:
        # Token budget hit between rows: resume at the next unread row.
        result["nextOffset"] = last_returned_line + 1
    elif last_returned_line >= window_end and last_returned_line < total_lines:
        # Read up to window end and more lines remain after it.
        result["nextOffset"] = last_returned_line + 1
    elif last_returned_line == start - 1 and start <= total_lines:
        result["nextOffset"] = min(total_lines, start + 1)
    else:
        result["nextOffset"] = None
    if q:
        result["query"] = q
        result["matchCount"] = len(matched)
        # If first lines were truncated away, include a nearby hit window hint.
        if not matched and total_lines > 0:
            for ln, raw_line in enumerate(lines, 1):
                pos = raw_line.find(q)
                if pos != -1:
                    lo = max(0, pos - 128)
                    hi = min(len(raw_line), pos + len(q) + 192)
                    result["hit"] = {"line": ln, "column": pos, "text": raw_line[lo:hi]}
                    break
            result["hint"] = "No match in this slice; use read with target#LA-LB or nextOffset / specific query."
    if result.get("nextOffset") is not None:
        # Copy-pasteable continuation: models routinely pass only offset and forget the
        # column, which restarts a long-line search at column 0 and loops forever.
        next_args: dict[str, Any] = {"offset": result["nextOffset"]}
        if result.get("nextColumn") is not None:
            next_args["column"] = result["nextColumn"]
        if q:
            next_args["query"] = q
        result["next_args"] = next_args
        hint = "Next page: pass ALL of next_args verbatim"
        if "column" in next_args:
            hint += f" (offset={next_args['offset']} AND column={next_args['column']})"
        result["hint"] = hint
    return result
