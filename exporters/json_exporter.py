"""
json_exporter.py – Export messages to JSON for API ingestion and evidence management.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backup_reader import DeviceInfo
from message_parser import Attachment, ChatInfo, Message, Reaction


def _serialize(obj: Any) -> Any:
    """Convert dataclass/datetime/Path to JSON-serializable form."""
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, (Attachment, Reaction)):
        return {k: _serialize(v) for k, v in obj.__dict__.items() if not k.startswith("_")}
    if isinstance(obj, Message):
        d = {k: _serialize(v) for k, v in obj.__dict__.items() if not k.startswith("_")}
        d["attachments"] = [_serialize(a) for a in obj.attachments]
        d["reactions"] = [_serialize(r) for r in obj.reactions]
        return d
    if isinstance(obj, ChatInfo):
        return {k: _serialize(v) for k, v in obj.__dict__.items()}
    if isinstance(obj, DeviceInfo):
        return {k: _serialize(v) for k, v in obj.__dict__.items()}
    if isinstance(obj, list):
        return [_serialize(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _serialize(v) for k, v in obj.items()}
    return obj


def export_json(
    chat_info: ChatInfo,
    messages: list[Message],
    device_info: DeviceInfo,
    output_path: Path,
    db_sha256: str = "",
    manifest_sha256: str = "",
    date_from: str = "",
    date_to: str = "",
) -> Path:
    """Export chat and messages to JSON file."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    payload = {
        "export_metadata": {
            "export_date": datetime.now(timezone.utc).isoformat(),
            "db_sha256": db_sha256,
            "manifest_sha256": manifest_sha256,
            "date_from": date_from or None,
            "date_to": date_to or None,
        },
        "device": _serialize(device_info),
        "chat": _serialize(chat_info),
        "messages": [_serialize(m) for m in messages],
    }

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)

    return output_path
