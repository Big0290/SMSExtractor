"""
notes.py – Extract Notes app content from iOS backup.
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
class NoteRecord:
    """A single note."""
    title: str
    body: str
    created: Optional[datetime]
    modified: Optional[datetime]


def _find_notes_db(handle: BackupHandle) -> Optional[Path]:
    """Locate notes.sqlite in backup."""
    conn = handle.manifest_conn
    row = conn.execute(
        "SELECT fileID FROM Files WHERE relativePath LIKE ? AND domain = ?",
        ("%notes.sqlite", "HomeDomain"),
    ).fetchone()
    if not row:
        return None
    if handle.is_encrypted and handle.encrypted_backup:
        data = extract_file_lenient(
            handle.encrypted_backup, "Library/Notes/notes.sqlite", "HomeDomain"
        )
        if data:
            with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
                tf.write(data)
            return Path(tf.name)
    p = handle.backup_dir / row[0][:2] / row[0]
    return p if p.exists() else None


def extract_notes(handle: BackupHandle) -> list[NoteRecord]:
    """Extract notes from backup."""
    records = []
    db_path = _find_notes_db(handle)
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

        if "ZICCLOUDSYNCINGOBJECT" in tables:
            rows = conn.execute("""
                SELECT ZTITLE1, ZSNIPPET, ZCREATIONDATE1, ZMODIFICATIONDATE1
                FROM ZICCLOUDSYNCINGOBJECT
                WHERE ZTITLE1 IS NOT NULL
                ORDER BY ZCREATIONDATE1
            """).fetchall()
            for r in rows:
                def _ts(t):
                    if t is None or t == 0:
                        return None
                    if t > 1e12:
                        t = t / 1e9
                    return APPLE_EPOCH + __import__("datetime").timedelta(seconds=t)

                records.append(NoteRecord(
                    title=r["ZTITLE1"] or "",
                    body=r["ZSNIPPET"] or "",
                    created=_ts(r["ZCREATIONDATE1"]),
                    modified=_ts(r["ZMODIFICATIONDATE1"]),
                ))

        conn.close()
    except OSError:
        pass
    finally:
        if db_path and str(db_path).startswith("/tmp"):
            db_path.unlink(missing_ok=True)

    return records
