"""
pdf_renderer.py – Render messages to a court-ready PDF via Jinja2 + WeasyPrint.
"""

import logging
from datetime import datetime, timezone
from pathlib import Path
from jinja2 import Environment, FileSystemLoader
from weasyprint import HTML

from backup_reader import BackupHandle, DeviceInfo
from message_parser import ChatInfo, Message

TEMPLATE_DIR = Path(__file__).parent / "templates"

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


def render_pdf(
    chat_info: ChatInfo,
    messages: list[Message],
    device_info: DeviceInfo,
    db_sha256: str,
    output_path: Path,
    date_from: str = "",
    date_to: str = "",
    progress_cb=None,
) -> Path:
    """Render messages into a court-ready PDF and write to output_path.

    `progress_cb`, when provided, is called as ``progress_cb(fraction, status)``
    where *fraction* is a float 0–1 and *status* is a short description.
    """
    def _progress(frac, msg):
        if progress_cb:
            progress_cb(frac, msg)

    _progress(0.05, "Preparing template…")

    env = Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=True,
    )

    # Register local-time filters
    env.filters["localtime"] = _to_localtime
    env.filters["localtime_short"] = _to_localtime_short
    env.filters["localdate"] = _to_localdate
    env.filters["rxn_time"] = _to_rxn_time
    env.filters["pdf_safe"] = _pdf_safe_text
    env.filters["pdf_clean_att"] = _pdf_clean_attachment_name

    template = env.get_template("messages.html")

    export_date = datetime.now().astimezone().strftime("%Y-%m-%d %I:%M:%S %p %Z")
    tz_label = _get_local_tz_label()

    _progress(0.15, f"Rendering {len(messages)} messages to HTML…")

    html_content = template.render(
        chat=chat_info,
        messages=messages,
        device=device_info,
        db_sha256=db_sha256,
        export_date=export_date,
        tz_label=tz_label,
        date_range_start=date_from,
        date_range_end=date_to,
    )

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    _progress(0.30, "Converting HTML → PDF (this may take a moment)…")

    html_doc = HTML(string=html_content)
    html_doc.write_pdf(str(output_path))

    _progress(1.0, "Done!")
    return output_path
