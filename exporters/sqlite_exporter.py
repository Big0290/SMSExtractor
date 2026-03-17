"""
sqlite_exporter.py – Export messages to SQLite for forensic DB tools and SQL queries.
"""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from backup_reader import DeviceInfo
from message_parser import Attachment, ChatInfo, Message, Reaction


def export_sqlite(
    chat_info: ChatInfo,
    messages: list[Message],
    device_info: DeviceInfo,
    output_path: Path,
    db_sha256: str = "",
    manifest_sha256: str = "",
    date_from: str = "",
    date_to: str = "",
) -> Path:
    """Export to SQLite with normalized tables for forensic analysis."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists():
        output_path.unlink()

    conn = sqlite3.connect(str(output_path))
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS export_metadata (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE IF NOT EXISTS device_info (
            device_name TEXT,
            phone_number TEXT,
            ios_version TEXT,
            product_type TEXT,
            serial_number TEXT,
            udid TEXT,
            backup_date TEXT,
            db_sha256 TEXT,
            manifest_sha256 TEXT
        );
        CREATE TABLE IF NOT EXISTS chat (
            chat_id INTEGER PRIMARY KEY,
            chat_identifier TEXT,
            display_name TEXT,
            is_group INTEGER,
            participants TEXT
        );
        CREATE TABLE IF NOT EXISTS message (
            rowid INTEGER PRIMARY KEY,
            guid TEXT UNIQUE,
            text TEXT,
            timestamp TEXT,
            is_from_me INTEGER,
            sender TEXT,
            date_read TEXT,
            date_delivered TEXT,
            service TEXT,
            is_group INTEGER,
            associated_message_guid TEXT,
            associated_message_type INTEGER,
            subject TEXT,
            thread_originator_guid TEXT,
            is_recovered INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS attachment (
            attachment_id INTEGER PRIMARY KEY,
            message_rowid INTEGER,
            filename TEXT,
            mime_type TEXT,
            transfer_name TEXT,
            total_bytes INTEGER,
            file_sha256 TEXT,
            is_image INTEGER,
            error_note TEXT,
            FOREIGN KEY (message_rowid) REFERENCES message(rowid)
        );
        CREATE TABLE IF NOT EXISTS reaction (
            message_rowid INTEGER,
            reaction_type INTEGER,
            emoji TEXT,
            label TEXT,
            sender TEXT,
            is_from_me INTEGER,
            timestamp TEXT,
            FOREIGN KEY (message_rowid) REFERENCES message(rowid)
        );
        CREATE INDEX IF NOT EXISTS idx_message_timestamp ON message(timestamp);
        CREATE INDEX IF NOT EXISTS idx_message_sender ON message(sender);
        CREATE INDEX IF NOT EXISTS idx_message_service ON message(service);
    """)

    export_date = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "INSERT OR REPLACE INTO export_metadata (key, value) VALUES (?, ?)",
        ("export_date", export_date),
    )
    conn.execute(
        "INSERT OR REPLACE INTO export_metadata (key, value) VALUES (?, ?)",
        ("db_sha256", db_sha256),
    )
    conn.execute(
        "INSERT OR REPLACE INTO export_metadata (key, value) VALUES (?, ?)",
        ("manifest_sha256", manifest_sha256),
    )
    conn.execute(
        "INSERT OR REPLACE INTO export_metadata (key, value) VALUES (?, ?)",
        ("date_from", date_from or ""),
    )
    conn.execute(
        "INSERT OR REPLACE INTO export_metadata (key, value) VALUES (?, ?)",
        ("date_to", date_to or ""),
    )

    conn.execute(
        """INSERT INTO device_info VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            device_info.device_name,
            device_info.phone_number,
            device_info.ios_version,
            device_info.product_type,
            device_info.serial_number,
            device_info.udid,
            device_info.backup_date,
            db_sha256,
            manifest_sha256,
        ),
    )

    conn.execute(
        """INSERT INTO chat VALUES (?, ?, ?, ?, ?)""",
        (
            chat_info.chat_id,
            chat_info.chat_identifier,
            chat_info.display_name,
            1 if chat_info.is_group else 0,
            ",".join(chat_info.participants),
        ),
    )

    for msg in messages:
        is_recovered = getattr(msg, "is_recovered", False) or 0
        conn.execute(
            """INSERT INTO message VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                msg.rowid,
                msg.guid,
                msg.text,
                msg.timestamp.isoformat() if msg.timestamp else None,
                1 if msg.is_from_me else 0,
                msg.sender,
                msg.date_read.isoformat() if msg.date_read else None,
                msg.date_delivered.isoformat() if msg.date_delivered else None,
                msg.service,
                1 if msg.is_group else 0,
                msg.associated_message_guid,
                msg.associated_message_type or 0,
                msg.subject,
                msg.thread_originator_guid,
                is_recovered,
            ),
        )
        for att in msg.attachments:
            conn.execute(
                """INSERT INTO attachment VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    att.attachment_id,
                    msg.rowid,
                    att.filename,
                    att.mime_type,
                    att.transfer_name,
                    att.total_bytes,
                    att.file_sha256,
                    1 if att.is_image else 0,
                    att.error_note,
                ),
            )
        for rxn in msg.reactions:
            conn.execute(
                """INSERT INTO reaction VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    msg.rowid,
                    rxn.reaction_type,
                    rxn.emoji,
                    rxn.label,
                    rxn.sender,
                    1 if rxn.is_from_me else 0,
                    rxn.timestamp.isoformat() if rxn.timestamp else None,
                ),
            )

    conn.commit()
    conn.close()
    return output_path
