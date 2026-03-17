"""
message_parser.py – Query the iMessage sms.db and build structured message models.
"""

import base64
import hashlib
import io
import mimetypes
import plistlib
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

from backup_reader import BackupHandle

try:
    from PIL import Image
    from pillow_heif import register_heif_opener
except ImportError:
    Image = None  # type: ignore[misc, assignment]
    register_heif_opener = None  # type: ignore[misc, assignment]

# Apple epoch: 2001-01-01 00:00:00 UTC
APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)

# UUID pattern (GUIDs that appear as metadata in attributedBody)
_UUID_RE = re.compile(
    r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\s*"
)

# Nanosecond threshold — dates after ~2100 in seconds are clearly nanoseconds
NANO_THRESHOLD = 1_000_000_000_000

# Reaction type mapping
REACTION_MAP = {
    2000: "♥️ Loved",
    2001: "👍 Liked",
    2002: "👎 Disliked",
    2003: "😂 Laughed at",
    2004: "‼️ Emphasized",
    2005: "❓ Questioned",
    3000: "Removed ♥️ from",
    3001: "Removed 👍 from",
    3002: "Removed 👎 from",
    3003: "Removed 😂 from",
    3004: "Removed ‼️ from",
    3005: "Removed ❓ from",
}

REACTION_EMOJI = {
    2000: "♥️",
    2001: "👍",
    2002: "👎",
    2003: "😂",
    2004: "‼️",
    2005: "❓",
}


@dataclass
class Attachment:
    """A message attachment (image, video, file, etc.)."""
    attachment_id: int
    filename: str
    mime_type: str
    transfer_name: str
    total_bytes: int
    backup_path: Optional[Path]  # resolved path in the backup, or None if missing
    is_image: bool = False
    base64_data: str = ""  # base64 encoded data for embedding in HTML
    file_sha256: str = ""
    error_note: str = ""  # e.g. "HEIC conversion failed" or "Not found in backup"


@dataclass
class Reaction:
    """A tapback/reaction on a message."""
    reaction_type: int
    emoji: str
    label: str
    sender: str  # handle id (phone/email)
    is_from_me: bool
    timestamp: Optional[datetime]


@dataclass
class Message:
    """A single iMessage/SMS with full metadata."""
    rowid: int
    guid: str
    text: Optional[str]
    timestamp: datetime
    is_from_me: bool
    sender: str  # handle id or "Me"
    date_read: Optional[datetime]
    date_delivered: Optional[datetime]
    service: str  # "iMessage" or "SMS"
    is_group: bool
    attachments: list[Attachment] = field(default_factory=list)
    reactions: list[Reaction] = field(default_factory=list)
    associated_message_guid: Optional[str] = None
    associated_message_type: int = 0
    subject: Optional[str] = None
    thread_originator_guid: Optional[str] = None
    has_attributed_body: bool = False  # True if attributedBody blob existed
    is_recovered: bool = False  # True if recovered from WAL/deleted data


@dataclass
class ChatInfo:
    """Conversation metadata."""
    chat_id: int
    chat_identifier: str  # phone number or email
    display_name: str
    is_group: bool
    participants: list[str] = field(default_factory=list)


def _apple_ts_to_datetime(ts: Optional[int]) -> Optional[datetime]:
    """Convert an Apple Core Data timestamp to a timezone-aware datetime."""
    if ts is None or ts == 0:
        return None
    if ts > NANO_THRESHOLD:
        ts = ts / 1_000_000_000  # nanoseconds → seconds
    return APPLE_EPOCH + timedelta(seconds=ts)


def _read_typedstream_length(data: bytes, pos: int) -> tuple[int, int]:
    """Read a variable-length encoded integer (ASN.1 DER style).

    Returns (length_value, bytes_consumed).  Returns (0, 0) on failure.
    """
    if pos >= len(data):
        return (0, 0)
    first = data[pos]
    if first < 0x80:
        return (first, 1)
    nbytes = first & 0x7F
    if nbytes == 0 or pos + 1 + nbytes > len(data):
        return (0, 0)
    length = int.from_bytes(data[pos + 1 : pos + 1 + nbytes], byteorder="big")
    return (length, 1 + nbytes)


# Chars that render as � (box/diamond) - replace or strip
_REPLACEMENT_CHAR = "\ufffd"
_BOM = "\ufeff"
_OBJECT_REPLACEMENT = "\ufffc"


def _strip_leading_junk(s: str) -> str:
    """Remove leading chars that render as � (format, surrogate, private use, replacement)."""
    while s:
        c = s[0]
        cat = unicodedata.category(c)
        code = ord(c)
        if cat in ("Cf", "Cs", "Co") or code == 0xFFFD or code == 0xFEFF or code == 0xFFFC:
            s = s[1:]
        elif code < 0x20 and c not in "\t\n\r":
            s = s[1:]
        else:
            break
    return s


def _clean_message_text(text: Optional[str]) -> Optional[str]:
    """Strip leading GUIDs, BOM, and fix replacement chars that leak from attributedBody."""
    if not text or not text.strip():
        return text
    s = _strip_leading_junk(text)
    s = s.replace(_REPLACEMENT_CHAR, "").replace(_OBJECT_REPLACEMENT, "")
    # Strip leading UUID lines (metadata that sometimes appears in attributedBody)
    while True:
        stripped = _UUID_RE.sub("", s).lstrip("\n\r\t ")
        if stripped == s:
            break
        s = stripped
    return s.strip() or text


def _is_uuid_like(s: str) -> bool:
    """True if string looks like a UUID (8-4-4-4-12 hex)."""
    return bool(_UUID_RE.match(s.strip()))


def _clean_attachment_name(name: str) -> str:
    """Strip junk from attachment names so they display cleanly."""
    if not name:
        return name
    s = name.replace(_REPLACEMENT_CHAR, "").replace(_BOM, "").replace(_OBJECT_REPLACEMENT, "")
    return s.strip()


def _extract_attributed_body_text(blob: Optional[bytes]) -> Optional[str]:
    """Extract plain text from the attributedBody column.

    iOS stores message text in two places: the `text` column (plain text) and
    `attributedBody` (NSAttributedString).  Starting around iOS 14-15 many
    messages only populate `attributedBody`.  This function handles the
    NSKeyedArchiver (binary plist) and several typedstream encoding variants.
    """
    if not blob:
        return None

    # ── Method 1: Binary plist / NSKeyedArchiver ──
    if blob[:6] == b"bplist":
        try:
            plist = plistlib.loads(blob)
            candidates = []
            for obj in plist.get("$objects", []):
                if isinstance(obj, str) and obj and obj != "$null":
                    candidates.append(obj)
                if isinstance(obj, dict):
                    ns_str = obj.get("NS.string")
                    if isinstance(ns_str, str) and ns_str:
                        candidates.append(ns_str)
            # Prefer longest non-UUID string (GUIDs are metadata, not message content)
            for c in sorted(candidates, key=len, reverse=True):
                if not _is_uuid_like(c) and len(c) > 1:
                    return c
            # Fallback: first non-UUID
            for c in candidates:
                if not _is_uuid_like(c):
                    return c
        except (OSError, ValueError, TypeError, ImportError) as e:
            print(f"Error parsing attributedBody: {e}")
            return None

    # ── Method 2: Typedstream – exact class+marker patterns ──
    for marker in (b"NSString\x01+", b"NSMutableString\x01+"):
        idx = blob.find(marker)
        if idx < 0:
            continue
        pos = idx + len(marker)
        length, consumed = _read_typedstream_length(blob, pos)
        if length <= 0 or consumed == 0:
            continue
        text_start = pos + consumed
        text_end = min(text_start + length, len(blob))
        try:
            text = blob[text_start:text_end].decode("utf-8", errors="replace")
            if text.strip():
                return text
        except (UnicodeDecodeError, ValueError, TypeError):
            pass

    # ── Method 3: Broad \x01+ scan ──
    # In the typedstream format the \x01+ (0x01 0x2B) marker precedes the
    # length-prefixed UTF-8 text.  There can be extra bytes between the class
    # name and this marker that Method 2 misses.  Walk every occurrence.
    search_start = 0
    while search_start < len(blob):
        idx = blob.find(b"\x01+", search_start)
        if idx < 0:
            break
        pos = idx + 2
        length, consumed = _read_typedstream_length(blob, pos)
        if length > 0 and consumed > 0:
            text_start = pos + consumed
            text_end = min(text_start + length, len(blob))
            try:
                text = blob[text_start:text_end].decode("utf-8", errors="replace")
                if text.strip():
                    return text
            except (UnicodeDecodeError, ValueError, TypeError):
                pass
        search_start = idx + 2

    return None


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _heic_to_jpeg_base64(heic_path: Path) -> tuple[str, str, str]:
    """Convert HEIC image to JPEG. Returns (base64_data, mime_type, error_note)."""
    if Image is None or register_heif_opener is None:
        return "", "", "HEIC conversion failed"
    try:
        register_heif_opener()
        with Image.open(heic_path) as img:
            if img.mode in ("RGBA", "P"):
                img = img.convert("RGB")
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=90)
            return base64.b64encode(buf.getvalue()).decode("ascii"), "image/jpeg", ""
    except (OSError, ValueError, TypeError, ImportError) as e:
        print(f"Error converting HEIC to JPEG: {e}")
        return "", "", "HEIC conversion failed"


def list_chats(handle: BackupHandle) -> list[ChatInfo]:
    """List all conversations in the backup."""
    conn = sqlite3.connect(str(handle.sms_db_path))
    conn.row_factory = sqlite3.Row

    rows = conn.execute("""
        SELECT
            c.ROWID as chat_id,
            c.chat_identifier,
            c.display_name,
            c.group_id,
            c.style
        FROM chat c
        ORDER BY c.ROWID
    """).fetchall()

    chats = []
    for r in rows:
        is_group = r["style"] == 43  # 43 = group chat, 45 = individual
        participants = []
        handles = conn.execute("""
            SELECT h.id FROM handle h
            JOIN chat_handle_join chj ON chj.handle_id = h.ROWID
            WHERE chj.chat_id = ?
        """, (r["chat_id"],)).fetchall()
        participants = [h["id"] for h in handles]

        chats.append(ChatInfo(
            chat_id=r["chat_id"],
            chat_identifier=r["chat_identifier"],
            display_name=r["display_name"] or "",
            is_group=is_group,
            participants=participants,
        ))

    conn.close()
    return chats


def load_attachments_for_messages(
    _handle: BackupHandle,
    messages: list[Message],
) -> None:
    """Load base64 data for image attachments of the given messages. Mutates in place.
    Use this to avoid loading all images into memory when processing large chats.
    Skips attachments that already have base64_data.
    """
    for msg in messages:
        for att in msg.attachments:
            if not att.is_image or att.base64_data:
                continue
            if not att.backup_path or not att.backup_path.exists():
                att.error_note = "Not found in backup"
                continue
            att.file_sha256 = _file_sha256(att.backup_path)
            is_heic = (
                att.mime_type in ("image/heic", "image/heic-sequence")
                or (att.filename or "").lower().endswith(".heic")
            )
            if is_heic:
                att.base64_data, att.mime_type, att.error_note = (
                    _heic_to_jpeg_base64(att.backup_path)
                )
            else:
                with open(att.backup_path, "rb") as f:
                    att.base64_data = base64.b64encode(f.read()).decode("ascii")


def get_messages(
    handle: BackupHandle,
    chat_identifier: Optional[str] = None,
    chat_id: Optional[int] = None,
    date_from: Optional[datetime] = None,
    date_to: Optional[datetime] = None,
    load_attachments: bool = True,
    search: Optional[str] = None,
    sender: Optional[str] = None,
    attachments_only: bool = False,
    service: Optional[str] = None,
) -> tuple[ChatInfo, list[Message]]:
    """Fetch all messages for a given chat, with reactions and attachments resolved.

    When load_attachments=False, Attachment objects have metadata but no base64_data.
    Use load_attachments_for_messages() to load images for a subset when needed.
    This avoids memory exhaustion for large chats with many images.
    """
    conn = sqlite3.connect(str(handle.sms_db_path))
    conn.row_factory = sqlite3.Row

    # Resolve chat
    _chat_cols = "ROWID, chat_identifier, display_name, group_id, style"
    if chat_id is not None:
        chat_row = conn.execute(
            f"SELECT {_chat_cols} FROM chat WHERE ROWID = ?",
            (chat_id,),
        ).fetchone()
    elif chat_identifier is not None:
        chat_row = conn.execute(
            f"SELECT {_chat_cols} FROM chat WHERE chat_identifier LIKE ?",
            (f"%{chat_identifier}%",),
        ).fetchone()
    else:
        raise ValueError("Must provide chat_identifier or chat_id")

    if chat_row is None:
        conn.close()
        raise ValueError(f"Chat not found: {chat_identifier or chat_id}")

    cid = chat_row["ROWID"]
    is_group = chat_row["style"] == 43

    # Get participants
    handles = conn.execute("""
        SELECT h.id FROM handle h
        JOIN chat_handle_join chj ON chj.handle_id = h.ROWID
        WHERE chj.chat_id = ?
    """, (cid,)).fetchall()
    participants = [h["id"] for h in handles]

    chat_info = ChatInfo(
        chat_id=cid,
        chat_identifier=chat_row["chat_identifier"],
        display_name=chat_row["display_name"] or "",
        is_group=is_group,
        participants=participants,
    )

    # Build date filter
    date_clause = ""
    params: list = [cid]
    if date_from:
        ts_from = int((date_from - APPLE_EPOCH).total_seconds() * 1_000_000_000)
        date_clause += " AND m.date >= ?"
        params.append(ts_from)
    if date_to:
        ts_to = int((date_to - APPLE_EPOCH).total_seconds() * 1_000_000_000)
        date_clause += " AND m.date <= ?"
        params.append(ts_to)

    # Check if attributedBody column exists (added in iOS ~14)
    col_info = conn.execute("PRAGMA table_info(message)").fetchall()
    has_attr_body_col = any(c["name"] == "attributedBody" for c in col_info)
    attr_body_select = "m.attributedBody," if has_attr_body_col else ""

    # Fetch messages
    rows = conn.execute(f"""
        SELECT
            m.ROWID,
            m.guid,
            m.text,
            {attr_body_select}
            m.date,
            m.is_from_me,
            m.handle_id,
            m.date_read,
            m.date_delivered,
            m.service,
            m.associated_message_guid,
            m.associated_message_type,
            m.subject,
            m.thread_originator_guid,
            h.id as sender_id
        FROM message m
        JOIN chat_message_join cmj ON cmj.message_id = m.ROWID
        LEFT JOIN handle h ON h.ROWID = m.handle_id
        WHERE cmj.chat_id = ?{date_clause}
        ORDER BY m.date ASC
    """, params).fetchall()

    # Build message objects and separate reactions
    messages_by_guid: dict[str, Message] = {}
    reaction_rows: list[sqlite3.Row] = []
    all_messages: list[Message] = []

    for r in rows:
        # Use attributedBody as fallback when text is NULL
        text = r["text"]
        attributed_body = r["attributedBody"] if has_attr_body_col else None
        has_attributed_body = attributed_body is not None and len(attributed_body) > 0
        if not text:
            text = _extract_attributed_body_text(attributed_body)
        text = _clean_message_text(text)

        msg = Message(
            rowid=r["ROWID"],
            guid=r["guid"],
            text=text,
            timestamp=_apple_ts_to_datetime(r["date"]) or datetime.now(timezone.utc),
            is_from_me=bool(r["is_from_me"]),
            sender=r["sender_id"] or ("Me" if r["is_from_me"] else "Unknown"),
            date_read=_apple_ts_to_datetime(r["date_read"]),
            date_delivered=_apple_ts_to_datetime(r["date_delivered"]),
            service=r["service"] or "iMessage",
            is_group=is_group,
            associated_message_guid=r["associated_message_guid"],
            associated_message_type=r["associated_message_type"] or 0,
            subject=r["subject"],
            thread_originator_guid=r["thread_originator_guid"],
            has_attributed_body=has_attributed_body,
        )

        if msg.associated_message_type in REACTION_MAP:
            reaction_rows.append(r)
        else:
            messages_by_guid[msg.guid] = msg
            all_messages.append(msg)

    # Attach reactions to their parent messages
    for r in reaction_rows:
        assoc_guid = r["associated_message_guid"] or ""
        # The associated_message_guid has format "p:0/GUID" or "bp:GUID"
        # Strip the prefix to get the actual target GUID
        target_guid = assoc_guid
        for prefix in ("p:0/", "p:1/", "bp:", "p:"):
            if target_guid.startswith(prefix):
                target_guid = target_guid[len(prefix):]
                break

        parent = messages_by_guid.get(target_guid)
        if parent is not None:
            rtype = r["associated_message_type"] or 0
            parent.reactions.append(Reaction(
                reaction_type=rtype,
                emoji=REACTION_EMOJI.get(rtype, ""),
                label=REACTION_MAP.get(rtype, f"Unknown ({rtype})"),
                sender=r["sender_id"] or ("Me" if r["is_from_me"] else "Unknown"),
                is_from_me=bool(r["is_from_me"]),
                timestamp=_apple_ts_to_datetime(r["date"]),
            ))

    # Resolve attachments (metadata always; base64 only when load_attachments=True)
    for msg in all_messages:
        att_rows = conn.execute("""
            SELECT a.ROWID, a.filename, a.mime_type, a.transfer_name, a.total_bytes
            FROM attachment a
            JOIN message_attachment_join maj ON maj.attachment_id = a.ROWID
            WHERE maj.message_id = ?
        """, (msg.rowid,)).fetchall()

        for ar in att_rows:
            filename = ar["filename"] or ""
            guessed = mimetypes.guess_type(filename)[0]
            mime = ar["mime_type"] or guessed or "application/octet-stream"
            is_image = mime.startswith("image/")
            backup_path = handle.resolve_attachment_path(filename) if filename else None

            raw_name = ar["transfer_name"] or Path(filename).name if filename else "unknown"
            att = Attachment(
                attachment_id=ar["ROWID"],
                filename=filename,
                mime_type=mime,
                transfer_name=_clean_attachment_name(raw_name),
                total_bytes=ar["total_bytes"] or 0,
                backup_path=backup_path,
                is_image=is_image,
            )

            if load_attachments:
                # Embed images as base64 for the HTML template
                if backup_path and backup_path.exists():
                    att.file_sha256 = _file_sha256(backup_path)
                    if is_image:
                        is_heic = (
                            mime in ("image/heic", "image/heic-sequence")
                            or filename.lower().endswith(".heic")
                        )
                        if is_heic:
                            att.base64_data, att.mime_type, att.error_note = (
                                _heic_to_jpeg_base64(backup_path)
                            )
                        else:
                            with open(backup_path, "rb") as f:
                                att.base64_data = base64.b64encode(f.read()).decode("ascii")
                else:
                    if is_image:
                        att.error_note = "Not found in backup"
            else:
                # Metadata only; base64/file_sha256 loaded later via load_attachments_for_messages
                path_missing = not backup_path or not backup_path.exists()
                if is_image and path_missing:
                    att.error_note = "Not found in backup"

            msg.attachments.append(att)

    # Remove messages that are completely empty (no text, no attachments,
    # and no attributedBody blob at all).  Keep messages where we have an
    # attributedBody we couldn't parse – they'll show as "[No content]" but
    # won't be silently dropped.
    all_messages = [
        m for m in all_messages
        if m.text or m.attachments or m.has_attributed_body
    ]

    # Apply post-query filters
    if search:
        search_lower = search.lower()
        try:
            pattern = re.compile(search, re.IGNORECASE)
            all_messages = [
                m for m in all_messages
                if m.text and pattern.search(m.text)
            ]
        except re.error:
            all_messages = [
                m for m in all_messages
                if m.text and search_lower in m.text.lower()
            ]
    if sender:
        sender_lower = sender.lower().strip()
        all_messages = [
            m for m in all_messages
            if (m.sender or "").lower().strip() == sender_lower
        ]
    if attachments_only:
        all_messages = [m for m in all_messages if m.attachments]
    if service:
        svc = service.lower()
        if svc in ("imessage", "ims"):
            all_messages = [m for m in all_messages if (m.service or "").lower() == "imessage"]
        elif svc == "sms":
            all_messages = [m for m in all_messages if (m.service or "").lower() == "sms"]
        else:
            all_messages = [m for m in all_messages if (m.service or "").lower() == svc]

    conn.close()
    return chat_info, all_messages
