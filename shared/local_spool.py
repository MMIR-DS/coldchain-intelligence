"""Local filesystem spool when the database is unavailable for retry enqueue.

Hardening:
- Atomic write: temp file + fsync + os.replace
- Requeue: write replacement first, then delete old
- next_attempt encoded in filename (sortable) so scans skip future items early
- redrive_failed() resets failed/ items for a clean retry
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from shared.logging_utils import setup_logger

logger = setup_logger("spool")


class SpoolCapacityError(OSError):
    """Raised when active spool files would exceed MAX_SPOOL_FILES."""



MAX_SPOOL_ATTEMPTS = 12
MAX_SPOOL_AGE_S = 86400  # 24h — edge outages can exceed 1h
MAX_SPOOL_FILES = 10000
BASE_BACKOFF_S = 15


def _backoff_seconds(attempts: int) -> int:
    return min(600, BASE_BACKOFF_S * (2 ** max(0, attempts - 1)))


def _now_factory_default() -> float:
    return time.time()


class LocalSpool:
    def __init__(
        self,
        directory: str,
        *,
        now_fn: Optional[Callable[[], float]] = None,
    ) -> None:
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "failed").mkdir(parents=True, exist_ok=True)
        self._now = now_fn or _now_factory_default

    def active_count(self) -> int:
        return sum(
            1
            for p in self.dir.iterdir()
            if p.is_file() and p.suffix == ".json" and not p.name.startswith(".")
        )

    def write(
        self,
        payload: Dict[str, Any],
        *,
        topic: str = "",
        error: str = "",
        attempts: int = 0,
        next_attempt_at: Optional[float] = None,
        created_at: Optional[float] = None,
    ) -> Path:
        if self.active_count() >= MAX_SPOOL_FILES:
            logger.error(
                "spool hard capacity reached count>=%s — refusing write",
                MAX_SPOOL_FILES,
            )
            raise SpoolCapacityError(
                f"spool capacity exceeded (limit={MAX_SPOOL_FILES})"
            )
        now = self._now()
        nxt = next_attempt_at if next_attempt_at is not None else now
        created = created_at if created_at is not None else now
        # Filename: due_<epoch_ms>_<ns>_<pid>.json — sorted by due time
        epoch_ms = int(nxt * 1000)
        name = f"due_{epoch_ms:015d}_{time.time_ns()}_{os.getpid()}.json"
        final = self.dir / name
        tmp = self.dir / f".{name}.tmp"
        body = json.dumps(
            {
                "topic": topic,
                "error": error,
                "attempts": attempts,
                "payload": payload,
                "created_at": created,
                "next_attempt_at": nxt,
            },
            default=str,
        )
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, final)
        return final

    def list_files(self, limit: int = 50) -> List[Path]:
        files = sorted(
            p for p in self.dir.glob("due_*.json") if not p.name.startswith(".")
        )
        # also accept legacy *.json without due_ prefix
        legacy = sorted(
            p
            for p in self.dir.glob("*.json")
            if not p.name.startswith(".") and not p.name.startswith("due_")
        )
        return (files + legacy)[:limit]

    def list_due_files(self, limit: int = 50) -> List[Path]:
        """Due-first scan: filenames sorted by due time; stop at first future due_."""
        now = self._now()
        now_ms = int(now * 1000)
        due: List[Path] = []
        # Sorted due_* names encode next attempt
        for p in sorted(
            x for x in self.dir.glob("due_*.json") if not x.name.startswith(".")
        ):
            try:
                # due_XXXXXXXXXXXXXXX_...
                ms = int(p.name.split("_")[1])
            except (IndexError, ValueError) as parse_exc:
                logger.warning(
                    "Spool filename parse failed for %s (%s); treating as due",
                    p.name,
                    parse_exc,
                )
                ms = 0
            if ms > now_ms:
                break  # rest are future
            due.append(p)
            if len(due) >= limit:
                return due
        # Legacy files without due_ prefix: inspect content
        for p in sorted(
            x
            for x in self.dir.glob("*.json")
            if not x.name.startswith(".") and not x.name.startswith("due_")
        ):
            item = self.read(p)
            if item is None:
                continue
            if self.is_expired(item) or self.due(item):
                due.append(p)
            if len(due) >= limit:
                break
        return due

    def read(self, path: Path) -> Optional[Dict[str, Any]]:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Spool read failed %s: %s — marking poison", path, exc)
            self._poison(path, reason=str(exc))
            return None

    def due(self, item: Dict[str, Any]) -> bool:
        nxt = float(item.get("next_attempt_at") or 0)
        return self._now() >= nxt

    def is_expired(self, item: Dict[str, Any]) -> bool:
        created = float(item.get("created_at") or self._now())
        return (self._now() - created) > MAX_SPOOL_AGE_S

    def remove(self, path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except Exception as exc:
            logger.warning("Spool remove failed %s: %s", path, exc)

    def requeue_or_fail(self, path: Path, item: Dict[str, Any], error: str) -> None:
        attempts = int(item.get("attempts", 0)) + 1
        if attempts >= MAX_SPOOL_ATTEMPTS or self.is_expired(item):
            self._poison_payload(item, attempts=attempts, error=error)
            self.remove(path)
            return
        delay = _backoff_seconds(attempts)
        nxt = self._now() + delay
        # Preserve original created_at so max-age measures true dwell time
        original_created = float(item.get("created_at") or self._now())
        self.write(
            item.get("payload") or {},
            topic=item.get("topic") or "",
            error=error,
            attempts=attempts,
            next_attempt_at=nxt,
            created_at=original_created,
        )
        self.remove(path)

    def redrive_failed(self, *, dry_run: bool = False) -> int:
        """Reset failed/ items so process_retries can pick them up again."""
        failed_dir = self.dir / "failed"
        count = 0
        for path in sorted(failed_dir.glob("*.json")):
            item = self.read(path)
            if item is None:
                continue
            count += 1
            if dry_run:
                continue
            now = self._now()
            self.write(
                item.get("payload") or {},
                topic=item.get("topic") or "",
                error=f"redriven:{item.get('error', '')}",
                attempts=0,
                next_attempt_at=now,
            )
            # write() stamps created_at=now, so max-age clock starts fresh after redrive
            self.remove(path)
        return count

    def _poison(self, path: Path, reason: str = "") -> None:
        dest = self.dir / "failed" / path.name
        try:
            os.replace(path, dest)
        except Exception:
            try:
                path.unlink(missing_ok=True)
            except Exception:
                pass
        logger.error("Spool poison file moved to %s (%s)", dest, reason)

    def _poison_payload(self, item: Dict[str, Any], *, attempts: int, error: str) -> None:
        name = f"failed_{int(self._now() * 1000)}_{time.time_ns()}.json"
        dest = self.dir / "failed" / name
        tmp = self.dir / "failed" / f".{name}.tmp"
        item = dict(item)
        item["attempts"] = attempts
        item["error"] = error
        item["failed_at"] = self._now()
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(item, default=str))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dest)
        logger.error(
            "Spool item permanently failed after %s attempts: %s", attempts, error
        )

    def failed_count(self) -> int:
        return len(list((self.dir / "failed").glob("*.json")))
