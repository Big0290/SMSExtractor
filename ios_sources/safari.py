"""
safari.py – Extract Safari browsing history from iOS backup.
"""

import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from backup_reader import BackupHandle, extract_file_lenient

# WebKit timestamp: seconds since 2001-01-01
WEBKIT_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)


@dataclass
class SafariVisit:
    """A Safari history visit."""
    url: str
    title: str
    visit_time: Optional[datetime]
    visit_count: int


def _find_safari_db(handle: BackupHandle) -> Optional[Path]:
    """Locate Safari History.db in backup."""
    conn = handle.manifest_conn
    row = conn.execute(
        "SELECT fileID FROM Files WHERE relativePath LIKE ? AND domain = ?",
        ("%Safari%History%", "HomeDomain"),
    ).fetchone()
    if not row:
        row = conn.execute(
            "SELECT fileID FROM Files WHERE relativePath = ? AND domain = ?",
            ("Library/Safari/History.db", "HomeDomain"),
        ).fetchone()
    if not row:
        return None
    if handle.is_encrypted and handle.encrypted_backup:
        data = extract_file_lenient(
            handle.encrypted_backup, "Library/Safari/History.db", "HomeDomain"
        )
        if data:
            with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
                tf.write(data)
            return Path(tf.name)
    p = handle.backup_dir / row[0][:2] / row[0]
    return p if p.exists() else None


def extract_safari_history(handle: BackupHandle) -> list[SafariVisit]:
    """Extract Safari history from backup."""
    records = []
    db_path = _find_safari_db(handle)
    if not db_path:
        return records

    try:
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        tables = [
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        ]

        if "history_items" in tables:
            cols = {
                c[1] for c in conn.execute(
                    "PRAGMA table_info(history_items)"
                ).fetchall()
            }
            # Schema varies by iOS version: some have url+title+visit_time in
            # history_items; others use history_visits for title/visit_time.
            if "title" in cols and "visit_time" in cols:
                query = """
                    SELECT url, title, visit_time FROM history_items
                    ORDER BY visit_time DESC LIMIT 10000
                """
            elif "history_visits" in tables:
                query = """
                    SELECT hi.url, hv.title, hv.visit_time
                    FROM history_items hi
                    JOIN history_visits hv ON hv.history_item = hi.id
                    ORDER BY hv.visit_time DESC LIMIT 10000
                """
            else:
                query = """
                    SELECT url, NULL AS title, NULL AS visit_time
                    FROM history_items LIMIT 10000
                """
            rows = conn.execute(query).fetchall()
            for r in rows:
                ts = r["visit_time"]
                dt = None
                if ts is not None:
                    try:
                        dt = datetime.fromtimestamp(
                            ts + 978307200, tz=timezone.utc
                        )
                    except (ValueError, OSError):
                        pass
                records.append(SafariVisit(
                    url=r["url"] or "",
                    title=r["title"] or "",
                    visit_time=dt,
                    visit_count=1,
                ))
        elif "CFURLCacheEntry" in tables:
            rows = conn.execute(
                "SELECT request_key, time_stamp FROM CFURLCacheEntry LIMIT 5000"
            ).fetchall()
            for r in rows:
                url = r["request_key"] or ""
                if "://" in url:
                    records.append(SafariVisit(url=url, title="", visit_time=None, visit_count=1))

        conn.close()
    except OSError:
        pass
    finally:
        if db_path and str(db_path).startswith("/tmp"):
            db_path.unlink(missing_ok=True)

    return records
