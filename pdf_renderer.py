"""
pdf_renderer.py – Render messages to a court-ready PDF via Jinja2 + WeasyPrint.
Uses chunked processing for large message lists to avoid memory exhaustion.
"""

import logging
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Optional
from jinja2 import Environment, FileSystemLoader
from weasyprint import HTML
from pypdf import PdfWriter

from backup_reader import BackupHandle, DeviceInfo
from message_parser import ChatInfo, Message, load_attachments_for_messages

TEMPLATE_DIR = Path(__file__).parent / "templates"

# Chunk size for memory-efficient PDF generation. Only this many messages'
# attachments are loaded into memory at a time.
PDF_CHUNK_SIZE = 250

# Suppress noisy WeasyPrint CSS warnings
logging.getLogger("weasyprint").setLevel(logging.ERROR)
logging.getLogger("fontTools").setLevel(logging.ERROR)


# ── Jinja2 filters for local-time conversion ──

def _to_localtime(dt):
    """Convert a UTC datetime to the system's local timezone for display."""
    if dt is None:
        return ""
    return dt.astimezone().strftime("%I:%M:%S %p %Z")


def _to_localtime_short(dt):
    """Short local time (no seconds), e.g. '10:32 PM EST'."""
    if dt is None:
        return ""
    return dt.astimezone().strftime("%I:%M %p %Z")


def _to_localdate(dt):
    """Convert a UTC datetime to a local-timezone date string."""
    if dt is None:
        return ""
    return dt.astimezone().strftime("%A, %B %d, %Y")


def _to_rxn_time(dt):
    """Reaction timestamp — short local time."""
    if dt is None:
        return ""
    return dt.astimezone().strftime("%I:%M %p")


def _pdf_safe_text(text: str) -> str:
    """Fix replacement chars for PDF; keep emojis as-is."""
    if not text:
        return ""
    # Strip replacement/object chars (no visible placeholder; photo shown separately)
    s = text.replace("\ufffd", "").replace("\ufeff", "").replace("\ufffc", "")
    while s and ord(s[0]) in (0xFEFF, 0xFFFE, 0xFFFF):
        s = s[1:]
    return s


def _pdf_clean_attachment_name(name: str) -> str:
    """Strip junk from attachment names so they display cleanly."""
    if not name:
        return ""
    s = name.replace("\ufffd", "").replace("\ufeff", "").replace("\ufffc", "")
    return s.strip()


def _get_local_tz_label() -> str:
    """Return a human-readable label for the system timezone, e.g. 'EST (UTC-05:00)'."""
    now_local = datetime.now().astimezone()
    tz_abbr = now_local.strftime("%Z")          # e.g. "EST"
    utc_offset = now_local.strftime("%z")       # e.g. "-0500"
    # Format offset nicely: "-0500" → "UTC-05:00"
    offset_str = f"UTC{utc_offset[:3]}:{utc_offset[3:]}"
    return f"{tz_abbr} ({offset_str})"


def _render_html(
    template,
    chat_info: ChatInfo,
    messages: list[Message],
    device_info: DeviceInfo,
    db_sha256: str,
    export_date: str,
    tz_label: str,
    date_from: str,
    date_to: str,
    chunk_only: bool = False,
    total_message_count: Optional[int] = None,
    manifest_sha256: str = "",
) -> str:
    """Render messages (or cover only) to HTML string."""
    ctx = {
        "chat": chat_info,
        "messages": messages,
        "device": device_info,
        "db_sha256": db_sha256,
        "manifest_sha256": manifest_sha256,
        "export_date": export_date,
        "tz_label": tz_label,
        "date_range_start": date_from,
        "date_range_end": date_to,
        "chunk_only": chunk_only,
    }
    if total_message_count is not None:
        ctx["total_message_count"] = total_message_count
    return template.render(**ctx)


def render_html_to_file(
    chat_info: ChatInfo,
    messages: list[Message],
    device_info: DeviceInfo,
    db_sha256: str,
    output_path: Path,
    date_from: str = "",
    date_to: str = "",
    manifest_sha256: str = "",
) -> Path:
    """Render messages to standalone HTML file (no PDF conversion)."""
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=True,
    )
    env.filters["localtime"] = _to_localtime
    env.filters["localtime_short"] = _to_localtime_short
    env.filters["localdate"] = _to_localdate
    env.filters["rxn_time"] = _to_rxn_time
    env.filters["pdf_safe"] = _pdf_safe_text
    env.filters["pdf_clean_att"] = _pdf_clean_attachment_name

    template = env.get_template("messages.html")
    export_date = datetime.now().astimezone().strftime("%Y-%m-%d %I:%M:%S %p %Z")
    tz_label = _get_local_tz_label()
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    html_content = _render_html(
        template, chat_info, messages, device_info, db_sha256,
        export_date, tz_label, date_from, date_to,
        manifest_sha256=manifest_sha256,
    )
    output_path.write_text(html_content, encoding="utf-8")
    return output_path


def render_pdf(
    chat_info: ChatInfo,
    messages: list[Message],
    device_info: DeviceInfo,
    db_sha256: str,
    output_path: Path,
    date_from: str = "",
    date_to: str = "",
    manifest_sha256: str = "",
    progress_cb=None,
    handle: Optional[BackupHandle] = None,
) -> Path:
    """Render messages into a court-ready PDF and write to output_path.

    `progress_cb`, when provided, is called as ``progress_cb(fraction, status)``
    where *fraction* is a float 0–1 and *status* is a short description.

    When `handle` is provided and message count exceeds PDF_CHUNK_SIZE, uses
    chunked processing: loads attachments per chunk to avoid memory exhaustion.
    """
    def _progress(frac, msg):
        if progress_cb:
            progress_cb(frac, msg)

    _progress(0.02, "Preparing template…")

    env = Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=True,
    )
    env.filters["localtime"] = _to_localtime
    env.filters["localtime_short"] = _to_localtime_short
    env.filters["localdate"] = _to_localdate
    env.filters["rxn_time"] = _to_rxn_time
    env.filters["pdf_safe"] = _pdf_safe_text
    env.filters["pdf_clean_att"] = _pdf_clean_attachment_name

    template = env.get_template("messages.html")
    export_date = datetime.now().astimezone().strftime("%Y-%m-%d %I:%M:%S %p %Z")
    tz_label = _get_local_tz_label()
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    total = len(messages)
    use_chunked = handle is not None and total > PDF_CHUNK_SIZE

    if not use_chunked:
        # Small chat: load attachments if needed, then render all at once
        needs_attachments = any(
            att.is_image and not att.base64_data
            for msg in messages
            for att in msg.attachments
        )
        if needs_attachments and handle is not None:
            _progress(0.08, "Loading attachments…")
            load_attachments_for_messages(handle, messages)
        _progress(0.15, f"Rendering {total} messages to HTML…")
        html_content = _render_html(
            template, chat_info, messages, device_info, db_sha256,
            export_date, tz_label, date_from, date_to,
            manifest_sha256=manifest_sha256,
        )
        _progress(0.30, "Converting HTML → PDF…")
        html_doc = HTML(string=html_content)
        html_doc.write_pdf(str(output_path))
        _progress(1.0, "Done!")
        return output_path

    # Chunked mode: cover + message chunks, merge PDFs
    merger = PdfWriter()
    temp_files: list[Path] = []

    try:
        # 1. Cover page (no messages)
        _progress(0.05, "Rendering cover page…")
        cover_html = _render_html(
            template, chat_info, [], device_info, db_sha256,
            export_date, tz_label, date_from, date_to,
            chunk_only=False,
            total_message_count=total,
            manifest_sha256=manifest_sha256,
        )
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
            temp_cover = Path(tf.name)
        temp_files.append(temp_cover)
        HTML(string=cover_html).write_pdf(str(temp_cover))
        merger.append(str(temp_cover))

        # 2. Message chunks
        num_chunks = (total + PDF_CHUNK_SIZE - 1) // PDF_CHUNK_SIZE
        for i in range(num_chunks):
            start = i * PDF_CHUNK_SIZE
            end = min(start + PDF_CHUNK_SIZE, total)
            chunk = messages[start:end]
            _progress(
                0.1 + 0.8 * (i / num_chunks),
                f"Processing messages {start + 1}–{end} of {total}…",
            )

            load_attachments_for_messages(handle, chunk)
            chunk_html = _render_html(
                template, chat_info, chunk, device_info, db_sha256,
                export_date, tz_label, date_from, date_to,
                chunk_only=True,
                manifest_sha256=manifest_sha256,
            )
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                temp_chunk = Path(tf.name)
            temp_files.append(temp_chunk)
            HTML(string=chunk_html).write_pdf(str(temp_chunk))
            merger.append(str(temp_chunk))

            # Clear base64 from chunk to free memory before next chunk
            for msg in chunk:
                for att in msg.attachments:
                    att.base64_data = ""

        _progress(0.95, "Merging PDF…")
        with open(output_path, "wb") as f:
            merger.write(f)

        _progress(1.0, "Done!")
        return output_path
    finally:
        for p in temp_files:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
