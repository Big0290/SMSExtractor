"""
forensic_manifest.py – Extraction manifest for chain of custody and audit trail.
"""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from importlib import metadata as _importlib_metadata
    from importlib.metadata import PackageNotFoundError
except ImportError:
    _importlib_metadata = None  # type: ignore[misc, assignment]
    PackageNotFoundError = type("PackageNotFoundError", (LookupError,), {})


def get_tool_version() -> str:
    """Return SMSExtractor version if available."""
    try:
        if _importlib_metadata:
            return _importlib_metadata.version("smsextractor")
    except PackageNotFoundError:
        pass
    # Fallback: read from pyproject.toml or default
    try:
        pyproject = Path(__file__).parent / "pyproject.toml"
        if pyproject.exists():
            for line in pyproject.read_text().splitlines():
                if line.strip().startswith("version"):
                    return line.split("=")[1].strip().strip('"')
    except (OSError, ValueError, IndexError):
        pass
    return "1.0.0"


def compute_file_sha256(path: Path) -> str:
    """Compute SHA-256 of a file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def write_extraction_manifest(
    output_path: Path,
    backup_dir: Path,
    db_sha256: str,
    manifest_sha256: str = "",
    output_file_sha256: str = "",
    filters: dict[str, Any] | None = None,
    command: str = "",
    chat_identifier: str = "",
) -> Path:
    """Write extraction_manifest.json with forensic metadata."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    manifest = {
        "tool": "SMSExtractor",
        "version": get_tool_version(),
        "export_timestamp": datetime.now(timezone.utc).isoformat(),
        "backup_path": str(backup_dir.resolve()),
        "db_sha256": db_sha256,
        "manifest_db_sha256": manifest_sha256 or "",
        "output_file_sha256": output_file_sha256 or "",
        "chat_identifier": chat_identifier or "",
        "filters_applied": filters or {},
        "command": command or "",
    }

    manifest_path = output_path.parent / f"{output_path.stem}_manifest.json"
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)

    return manifest_path


def write_audit_log(
    audit_path: Path,
    steps: list[tuple[str, str]],
) -> None:
    """Append steps to an audit log file."""
    audit_path = Path(audit_path)
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).isoformat()
    with open(audit_path, "a", encoding="utf-8") as f:
        for step_name, step_detail in steps:
            f.write(f"[{timestamp}] {step_name}: {step_detail}\n")
