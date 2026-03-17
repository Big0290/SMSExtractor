"""
photos.py – Extract photo metadata and resolve image paths from iOS backup.

iOS stores photo metadata in Photos.sqlite; actual images are in Media/DCIM or
similar paths. Schema varies by iOS version.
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
class PhotoRecord:
    """A single photo record with metadata."""
    asset_id: str
    filename: str
    created: Optional[datetime]
    width: int
    height: int
    relative_path: str  # Path in backup for Manifest lookup


def _find_photos_db(handle: BackupHandle) -> Optional[Path]:
    """Locate Photos.sqlite in backup."""
    conn = handle.manifest_conn
    paths_to_try = [
        ("Media/PhotoData/Photos.sqlite", "MediaDomain"),
        ("PhotoData/Photos.sqlite", "MediaDomain"),
        ("Media/PhotoData/Photos.sqlite", "CameraRollDomain"),
        ("Library/Media/PhotoData/Photos.sqlite", "MediaDomain"),
    ]
    rel_path, domain, file_id = None, None, None
    for rp, dom in paths_to_try:
        row = conn.execute(
            "SELECT fileID FROM Files WHERE relativePath = ? AND domain = ?",
            (rp, dom),
        ).fetchone()
        if row:
            rel_path, domain, file_id = rp, dom, row[0]
            break
    if not file_id:
        row = conn.execute(
            "SELECT relativePath, fileID FROM Files WHERE relativePath LIKE ?",
            ("%Photos.sqlite",),
        ).fetchone()
        if row:
            rel_path, domain, file_id = row[0], "MediaDomain", row[1]
    if not file_id:
        return None

    if handle.is_encrypted and handle.encrypted_backup and rel_path:
        data = extract_file_lenient(handle.encrypted_backup, rel_path, domain or "MediaDomain")
        if data is None:
            data = extract_file_lenient(handle.encrypted_backup, rel_path, "%")
        if data:
            with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
                tf.write(data)
            return Path(tf.name)
    else:
        p = handle.backup_dir / file_id[:2] / file_id
        if p.exists():
            return p
    return None


def _ts_to_datetime(ts: Optional[float]) -> Optional[datetime]:
    """Convert Apple/WebKit timestamp to datetime."""
    if ts is None or ts == 0:
        return None
    if ts > 1e12:
        ts = ts / 1e9
    try:
        return APPLE_EPOCH + __import__("datetime").timedelta(seconds=ts)
    except (ValueError, OSError):
        return None


def _list_photo_files_from_manifest(handle: BackupHandle) -> list[tuple[str, str]]:
    """List photo files from Manifest (relativePath, fileID) for Media/DCIM, etc."""
    conn = handle.manifest_conn
    rows = conn.execute("""
        SELECT relativePath, fileID FROM Files
        WHERE (relativePath LIKE '%DCIM%' OR relativePath LIKE '%PhotoData%')
        AND (relativePath LIKE '%.jpg' OR relativePath LIKE '%.jpeg'
             OR relativePath LIKE '%.png' OR relativePath LIKE '%.heic'
             OR relativePath LIKE '%.HEIC' OR relativePath LIKE '%.mov'
             OR relativePath LIKE '%.mp4' OR relativePath LIKE '%.JPG'
             OR relativePath LIKE '%.PNG')
    """).fetchall()
    return [(r[0], r[1]) for r in rows] if rows else []


def extract_photos(handle: BackupHandle) -> list[PhotoRecord]:
    """Extract photo metadata from backup.
    Falls back to Manifest file listing if Photos.sqlite not found."""
    records: list[PhotoRecord] = []

    # Try Photos.sqlite first
    db_path = _find_photos_db(handle)
    if db_path:
        try:
            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            tables = [
                r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            ]

            # ZASSET table (common in iOS Photos)
            if "ZASSET" in tables:
                cols = [
                    c[1] for c in conn.execute(
                        "PRAGMA table_info(ZASSET)"
                    ).fetchall()
                ]
                select_cols = ["Z_PK"]
                for c in [
                    "ZFILENAME", "ZORIGINALFILENAME", "ZCREATEtimestamp",
                    "ZDATECREATED", "ZADDEDDATE",
                ]:
                    if c in cols:
                        select_cols.append(c)
                for c in ["ZPIXELWIDTH", "ZPIXELHEIGHT", "ZWIDTH", "ZHEIGHT"]:
                    if c in cols and c not in select_cols:
                        select_cols.append(c)
                        break
                for c in ["ZPIXELHEIGHT", "ZHEIGHT"]:
                    if c in cols and c not in select_cols:
                        select_cols.append(c)
                        break

                query = f"SELECT {', '.join(select_cols)} FROM ZASSET LIMIT 5000"
                for r in conn.execute(query).fetchall():
                    row = dict(r)
                    asset_id = str(row.get("Z_PK", ""))
                    filename = row.get("ZFILENAME") or row.get("ZORIGINALFILENAME") or ""
                    ts = (
                        row.get("ZCREATEtimestamp")
                        or row.get("ZDATECREATED")
                        or row.get("ZADDEDDATE")
                    )
                    w = row.get("ZPIXELWIDTH") or row.get("ZWIDTH") or 0
                    h = row.get("ZPIXELHEIGHT") or row.get("ZHEIGHT") or 0
                    records.append(PhotoRecord(
                        asset_id=asset_id,
                        filename=filename or f"asset_{asset_id}",
                        created=_ts_to_datetime(ts),
                        width=int(w) if w else 0,
                        height=int(h) if h else 0,
                        relative_path="",  # Photos.sqlite doesn't directly expose backup path
                    ))
            conn.close()
        except OSError:
            pass
        finally:
            if db_path and str(db_path).startswith("/tmp"):
                db_path.unlink(missing_ok=True)

    # Fallback: list files from Manifest (Media/DCIM, etc.)
    if not records:
        for rel_path, file_id in _list_photo_files_from_manifest(handle):
            p = handle.backup_dir / file_id[:2] / file_id
            if p.exists():
                name = Path(rel_path).name
                records.append(PhotoRecord(
                    asset_id=file_id[:16],
                    filename=name,
                    created=None,
                    width=0,
                    height=0,
                    relative_path=rel_path,  # For resolve_photo_path
                ))

    return records


def resolve_photo_path(handle: BackupHandle, record: PhotoRecord) -> Optional[Path]:
    """Resolve a photo record to its file path in the backup."""
    if not record.relative_path:
        return None
    if handle.is_encrypted and handle.encrypted_backup:
        for domain in ("MediaDomain", "CameraRollDomain", "%"):
            data = extract_file_lenient(handle.encrypted_backup, record.relative_path, domain)
            if data:
                suffix = Path(record.filename).suffix or ".jpg"
                with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tf:
                    tf.write(data)
                return Path(tf.name)
    else:
        row = handle.manifest_conn.execute(
            "SELECT fileID FROM Files WHERE relativePath = ?", (record.relative_path,)
        ).fetchone()
        if row:
            p = handle.backup_dir / row[0][:2] / row[0]
            if p.exists():
                return p
    return None
