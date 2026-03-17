"""
attachment_extractor.py – Extract all attachments to disk with manifest for forensic analysis.
"""

import csv
import hashlib
import shutil
from pathlib import Path

from backup_reader import BackupHandle
from message_parser import Message


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def extract_attachments(
    _handle: BackupHandle,
    messages: list[Message],
    output_dir: Path,
    _chat_identifier: str = "",
    quiet: bool = False,
) -> tuple[Path, Path]:
    """Extract all attachments to output_dir. Returns (output_dir, manifest_path)."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    manifest_rows = []
    extracted = 0

    for msg in messages:
        for att in msg.attachments:
            if not att.backup_path or not att.backup_path.exists():
                continue

            # Build output filename: original name + message GUID prefix for uniqueness
            base_name = (
                att.transfer_name or Path(att.filename or "").name
                or f"attachment_{att.attachment_id}"
            )
            safe_name = "".join(c if c.isalnum() or c in "._- " else "_" for c in base_name)
            if not safe_name:
                safe_name = f"attachment_{att.attachment_id}"

            out_path = output_dir / f"{msg.guid[:8]}_{safe_name}"
            if out_path.exists():
                stem = out_path.stem
                suffix = out_path.suffix
                n = 1
                while out_path.exists():
                    out_path = output_dir / f"{stem}_{n}{suffix}"
                    n += 1

            try:
                shutil.copy2(str(att.backup_path), str(out_path))
                sha = _file_sha256(out_path)
                manifest_rows.append({
                    "message_guid": msg.guid,
                    "attachment_id": att.attachment_id,
                    "filename": out_path.name,
                    "original_filename": att.transfer_name or att.filename,
                    "mime_type": att.mime_type,
                    "total_bytes": att.total_bytes,
                    "sha256": sha,
                })
                extracted += 1
                if not quiet:
                    print(f"  Extracted: {out_path.name}")
            except OSError as e:
                if not quiet:
                    print(f"  Error extracting {att.transfer_name}: {e}")

    manifest_path = output_dir / "attachment_manifest.csv"
    if manifest_rows:
        with open(manifest_path, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=[
                "message_guid", "attachment_id", "filename", "original_filename",
                "mime_type", "total_bytes", "sha256",
            ])
            writer.writeheader()
            writer.writerows(manifest_rows)

    return output_dir, manifest_path
