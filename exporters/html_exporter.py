"""
html_exporter.py – Export messages to standalone HTML for browser-based search.
"""

from pathlib import Path

from backup_reader import DeviceInfo
from message_parser import ChatInfo, Message
from pdf_renderer import render_html_to_file


def export_html(
    chat_info: ChatInfo,
    messages: list[Message],
    device_info: DeviceInfo,
    output_path: Path,
    db_sha256: str = "",
    manifest_sha256: str = "",
    date_from: str = "",
    date_to: str = "",
) -> Path:
    """Export to standalone HTML (reuses PDF template, no WeasyPrint)."""
    return render_html_to_file(
        chat_info=chat_info,
        messages=messages,
        device_info=device_info,
        db_sha256=db_sha256,
        output_path=output_path,
        date_from=date_from,
        date_to=date_to,
        manifest_sha256=manifest_sha256,
    )
