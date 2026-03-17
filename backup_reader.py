"""
backup_reader.py – Locate and read iOS backup databases and attachment files.

Supports both encrypted and unencrypted backups.
"""

import hashlib
import os
import plistlib
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

try:
    from iphone_backup_decrypt import EncryptedBackup, RelativePath
    from iphone_backup_decrypt import google_iphone_dataprotection
    from iphone_backup_decrypt import utils as ibd_utils
except ImportError:
    EncryptedBackup = None  # type: ignore[misc, assignment]
    RelativePath = None  # type: ignore[misc, assignment]
    google_iphone_dataprotection = None  # type: ignore[misc, assignment]
    ibd_utils = None  # type: ignore[misc, assignment]

# Default backup location (macOS). Override with IOS_BACKUP_ROOT env var.
# Windows: %APPDATA%\Apple Computer\MobileSync\Backup
def _default_backup_root() -> Path:
    root = os.environ.get("IOS_BACKUP_ROOT")
    if root:
        return Path(root)
    # macOS default
    return Path.home() / "Library" / "Application Support" / "MobileSync" / "Backup"


DEFAULT_BACKUP_ROOT = _default_backup_root()


@dataclass
class DeviceInfo:
    """Metadata read from Info.plist."""
    device_name: str = ""
    phone_number: str = ""
    ios_version: str = ""
    product_type: str = ""
    serial_number: str = ""
    udid: str = ""
    backup_date: str = ""
    last_backup_date: str = ""


@dataclass
class BackupHandle:
    """An opened backup with resolved paths."""
    backup_dir: Path
    device_info: DeviceInfo
    sms_db_path: Path  # temp copy of sms.db (decrypted if needed)
    sms_db_sha256: str
    manifest_conn: sqlite3.Connection
    manifest_db_sha256: str = ""  # SHA-256 of Manifest.db for chain of custody
    is_encrypted: bool = False
    _encrypted_backup: object = None  # EncryptedBackup instance when encrypted
    _tmpdir: str = ""

    @property
    def encrypted_backup(self) -> object:
        """EncryptedBackup instance when backup is encrypted; None otherwise."""
        return self._encrypted_backup

    def resolve_attachment_path(self, relative_path: str) -> Optional[Path]:
        """Resolve an attachment's original iOS path to its file in the backup.

        For unencrypted backups: looks up the hashed path via Manifest.db.
        For encrypted backups: decrypts the file to a temp location.

        `relative_path` comes from the `attachment.filename` column and looks like:
            ~/Library/SMS/Attachments/ab/cd/GUID/IMG_1234.jpeg
        """
        # Normalize path: iOS may use ~/Library/... or Library/...
        cleaned = relative_path.replace("~/", "").lstrip("/")

        if self.is_encrypted and self._encrypted_backup is not None:
            return self._resolve_encrypted_attachment(cleaned)
        else:
            return self._resolve_unencrypted_attachment(cleaned)

    def _resolve_unencrypted_attachment(self, cleaned: str) -> Optional[Path]:
        def _lookup(path: str) -> Optional[tuple]:
            row = self.manifest_conn.execute(
                "SELECT fileID FROM Files WHERE relativePath = ? AND domain = ?",
                (path, "MediaDomain"),
            ).fetchone()
            if row is None:
                row = self.manifest_conn.execute(
                    "SELECT fileID FROM Files WHERE relativePath = ?",
                    (path,),
                ).fetchone()
            return row

        row = _lookup(cleaned)
        if row is None and not cleaned.startswith("Library/"):
            row = _lookup(f"Library/{cleaned}")
        if row is None:
            return None
        file_hash = row[0]
        hashed_path = self.backup_dir / file_hash[:2] / file_hash
        return hashed_path if hashed_path.exists() else None

    def _resolve_encrypted_attachment(self, cleaned: str) -> Optional[Path]:
        # We intentionally skip eb.extract_file_as_bytes() here because the
        # library's internal manifest DB connection is NOT thread-safe and
        # Streamlit re-runs on different threads.  Our own lenient extractor
        # opens a fresh, thread-safe connection each time.
        def _try_extract(path: str) -> Optional[bytes]:
            data = _extract_file_lenient(self._encrypted_backup, path, "MediaDomain")
            if data is None:
                data = _extract_file_lenient(self._encrypted_backup, path, "%")
            return data

        data = _try_extract(cleaned)
        if data is None and not cleaned.startswith("Library/"):
            data = _try_extract(f"Library/{cleaned}")
        if data is None:
            return None

        # Write decrypted attachment to temp dir
        safe_name = Path(cleaned).name or "attachment"
        out_path = Path(self._tmpdir) / "attachments" / safe_name
        # Handle duplicate names by appending a counter
        if out_path.exists():
            stem = out_path.stem
            suffix = out_path.suffix
            counter = 1
            while out_path.exists():
                out_path = out_path.parent / f"{stem}_{counter}{suffix}"
                counter += 1
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(data)
        return out_path

    def close(self) -> None:
        """Close the manifest connection and clean up temporary files."""
        self.manifest_conn.close()
        if self._tmpdir:
            shutil.rmtree(self._tmpdir, ignore_errors=True)


def is_backup_encrypted(backup_dir: Path) -> bool:
    """Check if a backup is encrypted by reading Manifest.plist."""
    manifest_plist = backup_dir / "Manifest.plist"
    if manifest_plist.exists():
        with open(manifest_plist, "rb") as f:
            plist = plistlib.load(f)
        return plist.get("IsEncrypted", False)
    return False


def list_backups(backup_root: Optional[Path] = None) -> list[Path]:
    """Return a list of backup directories found under the root."""
    root = backup_root or DEFAULT_BACKUP_ROOT
    if not root.exists():
        return []
    return sorted(
        [p for p in root.iterdir() if p.is_dir() and (p / "Manifest.db").exists()],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _verify_sqlite_integrity(db_path: Path) -> None:
    """Run PRAGMA integrity_check and raise if the database is corrupted."""
    conn = sqlite3.connect(str(db_path))
    try:
        result = conn.execute("PRAGMA integrity_check").fetchone()
        if result is None or result[0].lower() != "ok":
            msg = result[0] if result else "unknown"
            raise ValueError(f"sms.db integrity check failed: {msg}")
    finally:
        conn.close()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_device_info(backup_dir: Path) -> DeviceInfo:
    info = DeviceInfo()
    info_plist = backup_dir / "Info.plist"
    if info_plist.exists():
        with open(info_plist, "rb") as f:
            plist = plistlib.load(f)
        info.device_name = plist.get("Device Name", "")
        info.phone_number = plist.get("Phone Number", "")
        info.ios_version = plist.get("Product Version", "")
        info.product_type = plist.get("Product Type", "")
        info.serial_number = plist.get("Serial Number", "")
        info.udid = plist.get("Unique Identifier", "") or backup_dir.name
        info.backup_date = str(plist.get("Last Backup Date", ""))
        info.last_backup_date = info.backup_date
    else:
        info.udid = backup_dir.name
    status_plist = backup_dir / "Status.plist"
    if status_plist.exists():
        with open(status_plist, "rb") as f:
            status = plistlib.load(f)
        if not info.backup_date:
            info.backup_date = str(status.get("Date", ""))
    return info


def _find_sms_db_hash(manifest_conn: sqlite3.Connection) -> Optional[str]:
    """Find the SHA1 fileID for sms.db in Manifest.db."""
    row = manifest_conn.execute(
        "SELECT fileID FROM Files WHERE relativePath = ? AND domain = ?",
        ("Library/SMS/sms.db", "HomeDomain"),
    ).fetchone()
    if row:
        return row[0]
    row = manifest_conn.execute(
        "SELECT fileID FROM Files WHERE relativePath LIKE '%/sms.db' AND domain = 'HomeDomain'"
    ).fetchone()
    return row[0] if row else None


def open_backup(backup_dir: Path, passphrase: Optional[str] = None) -> BackupHandle:
    """Open a backup and return a BackupHandle with resolved paths.

    For encrypted backups, a passphrase is required.
    The sms.db is copied/decrypted to a temp directory so we never modify the original.
    """
    backup_dir = Path(backup_dir)
    manifest_path = backup_dir / "Manifest.db"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Manifest.db not found in {backup_dir}")

    encrypted = is_backup_encrypted(backup_dir)
    tmpdir = tempfile.mkdtemp(prefix="smsextractor_")

    if encrypted:
        return _open_encrypted_backup(backup_dir, passphrase, tmpdir)
    else:
        return _open_unencrypted_backup(backup_dir, tmpdir)


def _extract_file_lenient(eb, relative_path: str, domain: str) -> Optional[bytes]:
    """Decrypt a file without enforcing the strict file-size check.

    The upstream library raises AssertionError when the decrypted size doesn't
    exactly match the manifest's recorded size.  This is common for SQLite DBs
    whose WAL was merged during the backup.      We replicate the decryption logic
    but return the data even if the sizes differ.
    """
    if ibd_utils is None or google_iphone_dataprotection is None:
        return None

    # Look up the file in the decrypted manifest.
    # We open our own connection with check_same_thread=False instead of using
    # eb.manifest_db_cursor(), which holds an internal connection that is not
    # safe to use across Streamlit's threads.
    # iphone_backup_decrypt.EncryptedBackup uses internal attributes; no public API.
    try:
        manifest_path = eb._temp_decrypted_manifest_db_path  # pylint: disable=protected-access
    except AttributeError:
        # Manifest hasn't been decrypted yet – force it
        eb._decrypt_manifest_db_file()  # pylint: disable=protected-access
        manifest_path = eb._temp_decrypted_manifest_db_path  # pylint: disable=protected-access

    conn = sqlite3.connect(manifest_path, check_same_thread=False)
    try:
        query = "SELECT fileID, file FROM Files WHERE relativePath = ? AND domain LIKE ?"
        result = conn.execute(query, (relative_path, f"%{domain}%")).fetchone()
    finally:
        conn.close()
    if result is None:
        return None

    file_id, file_bplist = result
    file_plist = ibd_utils.FilePlist(file_bplist)
    if file_plist.encryption_key is None:
        return None

    eb._read_and_unlock_keybag()  # pylint: disable=protected-access
    inner_key = eb._keybag.unwrapKeyForClass(  # pylint: disable=protected-access
        file_plist.protection_class, file_plist.encryption_key
    )

    filename_in_backup = os.path.join(  # pylint: disable=protected-access
        eb._backup_directory, file_id[:2], file_id
    )
    with open(filename_in_backup, "rb") as fh:
        encrypted_data = fh.read()

    decrypted_data = google_iphone_dataprotection.AESdecryptCBC(encrypted_data, inner_key)
    file_bytes = google_iphone_dataprotection.removePadding(decrypted_data)

    # Truncate to expected size if decrypted is larger, or accept if smaller
    expected = file_plist.filesize
    if len(file_bytes) > expected:
        file_bytes = file_bytes[:expected]

    return file_bytes


def extract_file_lenient(eb, relative_path: str, domain: str) -> Optional[bytes]:
    """Decrypt a file from an encrypted backup (public API for ios_sources, contacts, etc.)."""
    return _extract_file_lenient(eb, relative_path, domain)


def _open_encrypted_backup(
    backup_dir: Path, passphrase: Optional[str], tmpdir: str
) -> BackupHandle:
    """Open an encrypted backup using iphone-backup-decrypt."""
    if not passphrase:
        raise ValueError(
            "This backup is encrypted. Please provide the backup password.\n"
            "(This is the password you set in Finder/iTunes when enabling encrypted backups.)"
        )

    if EncryptedBackup is None or RelativePath is None:
        raise ImportError(
            "The 'iphone-backup-decrypt' package is required for encrypted backups.\n"
            "Install it with: pip install iphone-backup-decrypt"
        )

    eb = EncryptedBackup(backup_directory=str(backup_dir), passphrase=passphrase)

    # Decrypt sms.db to temp dir
    tmp_sms = Path(tmpdir) / "sms.db"
    try:
        sms_bytes = eb.extract_file_as_bytes(
            RelativePath.TEXT_MESSAGES, domain_like="HomeDomain"
        )
    except (AssertionError, Exception) as e:  # pylint: disable=broad-except
        # The library does a strict file-size check that fails when SQLite WAL
        # journals are merged during backup (common with sms.db).  Fall back to
        # lenient extraction that skips the size assertion.
        if "Expected file size" in str(e):
            sms_bytes = _extract_file_lenient(eb, RelativePath.TEXT_MESSAGES, "HomeDomain")
            if sms_bytes is None:
                shutil.rmtree(tmpdir, ignore_errors=True)
                raise FileNotFoundError(f"Could not decrypt sms.db: {e}") from e
        else:
            shutil.rmtree(tmpdir, ignore_errors=True)
            raise FileNotFoundError(f"Could not decrypt sms.db: {e}") from e

    tmp_sms.write_bytes(sms_bytes)
    _verify_sqlite_integrity(tmp_sms)
    db_hash = _sha256_bytes(sms_bytes)

    # Get a connection to the decrypted manifest DB for attachment lookups
    # Ensure the manifest is decrypted first, then connect to the temp copy
    # iphone_backup_decrypt.EncryptedBackup uses internal attributes; no public API.
    eb._decrypt_manifest_db_file()  # pylint: disable=protected-access
    manifest_conn = sqlite3.connect(  # pylint: disable=protected-access
        eb._temp_decrypted_manifest_db_path, check_same_thread=False
    )
    manifest_conn.row_factory = sqlite3.Row
    manifest_db_hash = _sha256(  # pylint: disable=protected-access
        Path(eb._temp_decrypted_manifest_db_path)
    )

    device_info = _read_device_info(backup_dir)

    return BackupHandle(
        backup_dir=backup_dir,
        device_info=device_info,
        sms_db_path=tmp_sms,
        sms_db_sha256=db_hash,
        manifest_conn=manifest_conn,
        manifest_db_sha256=manifest_db_hash,
        is_encrypted=True,
        _encrypted_backup=eb,
        _tmpdir=tmpdir,
    )


def _open_unencrypted_backup(backup_dir: Path, tmpdir: str) -> BackupHandle:
    """Open an unencrypted backup by reading Manifest.db directly."""
    manifest_path = backup_dir / "Manifest.db"
    manifest_conn = sqlite3.connect(str(manifest_path), check_same_thread=False)
    manifest_conn.row_factory = sqlite3.Row

    file_hash = _find_sms_db_hash(manifest_conn)
    if not file_hash:
        manifest_conn.close()
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise FileNotFoundError("Could not locate sms.db in backup Manifest.db")

    sms_backup_path = backup_dir / file_hash[:2] / file_hash
    if not sms_backup_path.exists():
        manifest_conn.close()
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise FileNotFoundError(f"sms.db backup file not found at {sms_backup_path}")

    tmp_sms = Path(tmpdir) / "sms.db"
    shutil.copy2(str(sms_backup_path), str(tmp_sms))
    _verify_sqlite_integrity(tmp_sms)
    db_hash = _sha256(sms_backup_path)
    manifest_db_hash = _sha256(manifest_path)

    device_info = _read_device_info(backup_dir)

    return BackupHandle(
        backup_dir=backup_dir,
        device_info=device_info,
        sms_db_path=tmp_sms,
        sms_db_sha256=db_hash,
        manifest_conn=manifest_conn,
        manifest_db_sha256=manifest_db_hash,
        is_encrypted=False,
        _tmpdir=tmpdir,
    )
