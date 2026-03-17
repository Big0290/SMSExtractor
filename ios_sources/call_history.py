"""
call_history.py – Extract call history from iOS backup for timeline correlation.
"""

import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from backup_reader import BackupHandle, extract_file_lenient

APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)


@dataclass
class CallRecord:
    """A single call record."""
    address: str
    date: datetime
    duration: float
    call_type: str  # "incoming", "outgoing", "missed"


def _find_call_history_db(handle: BackupHandle) -> Optional[Path]:
    """Locate CallHistory.storedata or CallHistory.db in backup."""
    conn = handle.manifest_conn
    paths = [
        "Library/CallHistoryDB/CallHistory.storedata",
        "Library/CallHistoryDB/CallHistory.db",
    ]
    for rel_path in paths:
        row = conn.execute(
            "SELECT fileID FROM Files WHERE relativePath = ? AND domain = ?",
            (rel_path, "HomeDomain"),
        ).fetchone()
        if row:
            file_id = row[0]
            if handle.is_encrypted and handle.encrypted_backup:
                data = extract_file_lenient(handle.encrypted_backup, rel_path, "HomeDomain")
                if data:
                    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
                        tf.write(data)
                    return Path(tf.name)
            else:
                p = handle.backup_dir / file_id[:2] / file_id
                if p.exists():
                    return p
    return None


def extract_call_history(handle: BackupHandle) -> list[CallRecord]:
    """Extract call history from backup. Returns list of CallRecord."""
    records = []
    db_path = _find_call_history_db(handle)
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

        # ZCALLRECORD table (Core Data)
        if "ZCALLRECORD" in tables:
            rows = conn.execute("""
                SELECT ZADDRESS, ZDATE, ZDURATION, ZORIGINATED
                FROM ZCALLRECORD
                ORDER BY ZDATE
            """).fetchall()
            for r in rows:
                ts = r["ZDATE"] or 0
                if ts > 1e12:
                    ts = ts / 1e9
                dt = APPLE_EPOCH + __import__("datetime").timedelta(seconds=ts)
                origin = r["ZORIGINATED"]
                call_type = "outgoing" if origin else "incoming"
                records.append(CallRecord(
                    address=r["ZADDRESS"] or "",
                    date=dt,
                    duration=float(r["ZDURATION"] or 0),
                    call_type=call_type,
                ))

        conn.close()
    except OSError:
        pass
    finally:
        if db_path and str(db_path).startswith("/tmp"):
            db_path.unlink(missing_ok=True)

    return records
