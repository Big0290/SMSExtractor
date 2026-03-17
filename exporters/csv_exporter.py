"""
csv_exporter.py – Export messages to CSV for spreadsheet analysis.
"""

import csv
from datetime import datetime, timezone
from pathlib import Path

from backup_reader import DeviceInfo
from message_parser import ChatInfo, Message


def _safe_cell(val: str | None) -> str:
    """Escape CSV cell content."""
    if val is None:
        return ""
    s = str(val).replace('"', '""')
    return f'"{s}"' if "," in s or "\n" in s or '"' in s else s


def export_csv(
    chat_info: ChatInfo,
    messages: list[Message],
    device_info: DeviceInfo,
    output_path: Path,
    db_sha256: str = "",
    date_from: str = "",
    date_to: str = "",
) -> Path:
    """Export messages to flat CSV: timestamp, sender, text, guid, service, has_attachment."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    headers = [
        "timestamp_utc",
        "timestamp_local",
        "sender",
        "text",
        "guid",
        "service",
        "is_from_me",
        "has_attachment",
        "attachment_count",
        "date_delivered",
        "date_read",
    ]

    with open(output_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(headers)

        for msg in messages:
            ts_utc = msg.timestamp.isoformat() if msg.timestamp else ""
            ts_local = msg.timestamp.astimezone().isoformat() if msg.timestamp else ""
            text = (msg.text or "").replace("\r\n", "\n").replace("\r", "\n")
            writer.writerow([
                ts_utc,
                ts_local,
                msg.sender,
                text,
                msg.guid,
                msg.service,
                "1" if msg.is_from_me else "0",
                "1" if msg.attachments else "0",
                len(msg.attachments),
                msg.date_delivered.isoformat() if msg.date_delivered else "",
                msg.date_read.isoformat() if msg.date_read else "",
            ])

    return output_path
