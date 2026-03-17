"""
contacts.py – Resolve phone/email to contact names from iOS AddressBook.
"""

import re
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from backup_reader import BackupHandle, extract_file_lenient


@dataclass
class ContactRecord:
    """A single contact with full details."""
    name: str
    phones: list[str]
    emails: list[str]
    organization: str


def _normalize_phone(phone: str) -> str:
    """Normalize phone for matching: strip non-digits, handle +1."""
    digits = re.sub(r"\D", "", phone)
    if len(digits) == 11 and digits.startswith("1"):
        return digits[1:]
    return digits


def _normalize_email(email: str) -> str:
    """Normalize email for matching: lowercase, strip whitespace."""
    return (email or "").lower().strip()


def list_contacts(handle: BackupHandle) -> list[ContactRecord]:
    """Load all contacts from AddressBook as structured records."""
    records: list[ContactRecord] = []

    paths_to_try = [
        "Library/AddressBook/AddressBook.sqlitedb",
        "Library/AddressBook/AddressBook-v22.sqlitedb",
    ]

    conn = handle.manifest_conn
    for rel_path in paths_to_try:
        row = conn.execute(
            "SELECT fileID FROM Files WHERE relativePath = ? AND domain = ?",
            (rel_path, "HomeDomain"),
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT fileID FROM Files WHERE relativePath LIKE ? AND domain = ?",
                ("%AddressBook%.sqlitedb", "HomeDomain"),
            ).fetchone()
        if row is None:
            continue

        file_id = row[0]
        if handle.is_encrypted and handle.encrypted_backup is not None:
            data = extract_file_lenient(handle.encrypted_backup, rel_path, "HomeDomain")
            if data is None:
                data = extract_file_lenient(handle.encrypted_backup, rel_path, "%")
            if data is None:
                continue
            with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
                tf.write(data)
                db_path = Path(tf.name)
            try:
                records = _list_contacts_from_db(db_path)
            finally:
                db_path.unlink(missing_ok=True)
        else:
            hashed_path = handle.backup_dir / file_id[:2] / file_id
            if hashed_path.exists():
                records = _list_contacts_from_db(hashed_path)
        break

    return records


def _list_contacts_from_db(db_path: Path) -> list[ContactRecord]:
    """Query AddressBook DB and return list of ContactRecord."""
    records: list[ContactRecord] = []
    try:
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        tables = [
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        ]
        if "ABPerson" not in tables or "ABMultiValue" not in tables:
            conn.close()
            return records

        # Build person_id -> (first, last, org)
        person_info: dict[int, tuple[str, str, str]] = {}
        for r in conn.execute(
            "SELECT ROWID, First, Last, Organization FROM ABPerson"
        ).fetchall():
            person_info[r["ROWID"]] = (
                (r["First"] or "").strip(),
                (r["Last"] or "").strip(),
                (r["Organization"] or "").strip(),
            )

        # Build person_id -> {phones: [], emails: []}
        person_data: dict[int, dict] = {}
        for r in conn.execute("""
            SELECT record_id, property, value FROM ABMultiValue
            WHERE property IN (3, 4) AND value IS NOT NULL
        """).fetchall():
            rid = r["record_id"]
            if rid not in person_data:
                person_data[rid] = {"phones": [], "emails": []}
            val = (r["value"] or "").strip()
            if not val:
                continue
            if r["property"] == 3:
                person_data[rid]["phones"].append(val)
            else:
                person_data[rid]["emails"].append(val)

        for rid, (first, last, org) in person_info.items():
            data = person_data.get(rid, {"phones": [], "emails": []})
            name = f"{first} {last}".strip() if (first or last) else org or "Unknown"
            records.append(ContactRecord(
                name=name,
                phones=data["phones"],
                emails=data["emails"],
                organization=org,
            ))

        conn.close()
    except OSError:
        pass
    return records


def load_contacts(handle: BackupHandle) -> dict[str, str]:
    """Load contact names from AddressBook, return dict mapping phone/email -> display name."""
    result: dict[str, str] = {}

    # Find AddressBook path in Manifest
    paths_to_try = [
        "Library/AddressBook/AddressBook.sqlitedb",
        "Library/AddressBook/AddressBook-v22.sqlitedb",
    ]

    conn = handle.manifest_conn
    for rel_path in paths_to_try:
        row = conn.execute(
            "SELECT fileID FROM Files WHERE relativePath = ? AND domain = ?",
            (rel_path, "HomeDomain"),
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT fileID FROM Files WHERE relativePath LIKE ? AND domain = ?",
                ("%AddressBook%.sqlitedb", "HomeDomain"),
            ).fetchone()
        if row is None:
            continue

        file_id = row[0]
        if handle.is_encrypted and handle.encrypted_backup is not None:
            data = extract_file_lenient(handle.encrypted_backup, rel_path, "HomeDomain")
            if data is None:
                data = extract_file_lenient(handle.encrypted_backup, rel_path, "%")
            if data is None:
                continue
            with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
                tf.write(data)
                db_path = Path(tf.name)
            try:
                _query_contacts_db(db_path, result)
            finally:
                db_path.unlink(missing_ok=True)
        else:
            hashed_path = handle.backup_dir / file_id[:2] / file_id
            if hashed_path.exists():
                _query_contacts_db(hashed_path, result)
        break

    return result


def _query_contacts_db(db_path: Path, result: dict[str, str]) -> None:
    """Query AddressBook DB and populate result dict."""
    try:
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row

        # Check if ABPerson and ABMultiValue exist (schema varies by iOS version)
        tables = [
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        ]
        if "ABPerson" not in tables or "ABMultiValue" not in tables:
            conn.close()
            return

        # property 3 = phone, 4 = email
        rows = conn.execute("""
            SELECT ABPerson.First, ABPerson.Last, ABPerson.Organization,
                   ABMultiValue.property, ABMultiValue.value
            FROM ABPerson
            JOIN ABMultiValue ON ABMultiValue.record_id = ABPerson.ROWID
            WHERE ABMultiValue.property IN (3, 4) AND ABMultiValue.value IS NOT NULL
        """).fetchall()

        for r in rows:
            first = (r["First"] or "").strip()
            last = (r["Last"] or "").strip()
            org = (r["Organization"] or "").strip()
            if first or last:
                name = f"{first} {last}".strip()
            elif org:
                name = org
            else:
                name = r["value"]

            value = (r["value"] or "").strip()
            if not value:
                continue

            if r["property"] == 3:
                key = _normalize_phone(value)
                if key:
                    result[key] = name
                result[value] = name
            else:
                key = _normalize_email(value)
                if key:
                    result[key] = name
                result[value] = name

        conn.close()
    except OSError:
        pass


def resolve_sender(contacts: dict[str, str], sender: str) -> str:
    """Resolve sender (phone/email) to contact name if available."""
    if not sender or sender in ("Me", "Unknown"):
        return sender
    s = sender.strip()
    if s in contacts:
        return contacts[s]
    norm_phone = _normalize_phone(s)
    if norm_phone in contacts:
        return contacts[norm_phone]
    norm_email = _normalize_email(s)
    if norm_email in contacts:
        return contacts[norm_email]
    return sender
