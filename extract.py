#!/usr/bin/env python3
"""
extract.py – CLI entry point for the iMessage Backup Extractor.

Usage examples:
    python extract.py --list-chats
    python extract.py --chat "+15551234567"
    python extract.py --chat "+15551234567" --date-from 2024-01-01 --date-to 2024-06-30
    python extract.py --all-chats
    python extract.py --chat "+15551234567" --format json --output evidence.json
"""

import argparse
import getpass
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

from backup_reader import list_backups, open_backup, is_backup_encrypted, DEFAULT_BACKUP_ROOT
from message_parser import Message, list_chats, get_messages, load_attachments_for_messages
from pdf_renderer import render_pdf
from forensic_manifest import write_extraction_manifest, write_audit_log, compute_file_sha256

try:
    from contacts import load_contacts, resolve_sender
except ImportError:
    load_contacts = None  # type: ignore[misc, assignment]
    resolve_sender = None  # type: ignore[misc, assignment]

try:
    import yaml
except ImportError:
    yaml = None  # type: ignore[misc, assignment]

try:
    from ios_sources.call_history import extract_call_history
except ImportError:
    extract_call_history = None  # type: ignore[misc, assignment]

try:
    from ios_sources.notes import extract_notes
except ImportError:
    extract_notes = None  # type: ignore[misc, assignment]

try:
    from ios_sources.safari import extract_safari_history
except ImportError:
    extract_safari_history = None  # type: ignore[misc, assignment]

try:
    from exporters.json_exporter import export_json
    from exporters.csv_exporter import export_csv
    from exporters.sqlite_exporter import export_sqlite
    from exporters.html_exporter import export_html
except ImportError:
    export_json = None  # type: ignore[misc, assignment]
    export_csv = None  # type: ignore[misc, assignment]
    export_sqlite = None  # type: ignore[misc, assignment]
    export_html = None  # type: ignore[misc, assignment]

try:
    from wal_recovery import recover_deleted_messages
except ImportError:
    recover_deleted_messages = None  # type: ignore[misc, assignment]

try:
    from attachment_extractor import extract_attachments
except ImportError:
    extract_attachments = None  # type: ignore[misc, assignment]


def _parse_date(s: str) -> datetime:
    """Parse a date string (YYYY-MM-DD) into a timezone-aware datetime."""
    try:
        dt = datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        try:
            dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            print(
                f"Error: Cannot parse date '{s}'. Use YYYY-MM-DD or YYYY-MM-DD HH:MM:SS",
                file=sys.stderr,
            )
            sys.exit(1)
    return dt.replace(tzinfo=timezone.utc)


def _safe_filename(s: str) -> str:
    """Convert a string to a safe filename."""
    return "".join(c if c.isalnum() or c in "._-+" else "_" for c in s)


def _get_passphrase(args) -> str | None:
    """Get passphrase from args, prompting interactively if needed."""
    if args.password:
        return args.password
    if is_backup_encrypted(args.backup_dir):
        return getpass.getpass("Backup password (set in Finder/iTunes): ")
    return None


def _log(args, msg: str):
    """Print message unless --quiet."""
    if not getattr(args, "quiet", False):
        print(msg)


_FORMAT_EXT = {"pdf": ".pdf", "json": ".json", "csv": ".csv", "sqlite": ".db", "html": ".html"}


def _output_path_for_format(base_path: Path, fmt: str) -> Path:
    """Ensure output path has correct extension for format."""
    ext = _FORMAT_EXT.get(fmt, ".pdf")
    if base_path.suffix.lower() != ext:
        return base_path.with_suffix(ext)
    return base_path


def cmd_list_sources(args):
    """List available data sources in the backup."""
    backup = open_backup(args.backup_dir, passphrase=_get_passphrase(args))
    try:
        _log(args, "Checking available data sources...\n")
        sources = [("SMS/iMessage", True, "sms.db")]

        try:
            if load_contacts:
                c = load_contacts(backup)
                sources.append(("Contacts", bool(c), "AddressBook.sqlitedb"))
            else:
                sources.append(("Contacts", False, "AddressBook.sqlitedb"))
        except (ImportError, OSError, KeyError, AttributeError, TypeError, ValueError):
            sources.append(("Contacts", False, "AddressBook.sqlitedb"))

        try:
            if extract_call_history:
                calls = extract_call_history(backup)
                sources.append(("Call history", bool(calls), "CallHistory.storedata"))
            else:
                sources.append(("Call history", False, "CallHistory.storedata"))
        except (OSError, KeyError, AttributeError, TypeError, ValueError):
            sources.append(("Call history", False, "CallHistory.storedata"))

        try:
            if extract_notes:
                notes = extract_notes(backup)
                sources.append(("Notes", bool(notes), "notes.sqlite"))
            else:
                sources.append(("Notes", False, "notes.sqlite"))
        except (OSError, KeyError, AttributeError, TypeError, ValueError):
            sources.append(("Notes", False, "notes.sqlite"))

        try:
            if extract_safari_history:
                safari = extract_safari_history(backup)
                sources.append(("Safari history", bool(safari), "History.db"))
            else:
                sources.append(("Safari history", False, "History.db"))
        except (OSError, KeyError, AttributeError, TypeError, ValueError):
            sources.append(("Safari history", False, "History.db"))

        for name, available, db in sources:
            status = "✓" if available else "✗"
            _log(args, f"  {status} {name} ({db})")
    finally:
        backup.close()


def cmd_list_chats(args):
    """List all conversations in the backup."""
    backup = open_backup(args.backup_dir, passphrase=_get_passphrase(args))
    try:
        chats = list_chats(backup)
        if not chats:
            print("No conversations found in this backup.")
            return

        print(f"\nFound {len(chats)} conversation(s) in backup: {backup.device_info.udid}\n")
        print(f"{'ID':<6} {'Type':<8} {'Identifier':<30} {'Display Name':<20} {'Participants'}")
        print("─" * 100)
        for c in chats:
            chat_type = "Group" if c.is_group else "1-on-1"
            participants = ", ".join(c.participants[:3])
            if len(c.participants) > 3:
                participants += f" (+{len(c.participants) - 3} more)"
            row = f"{c.chat_id:<6} {chat_type:<8} {c.chat_identifier:<30} {c.display_name:<20}"
            print(f"{row} {participants}")
    finally:
        backup.close()


def _run_export(
    backup,
    chat_info,
    messages,
    args,
    output_path: Path,
    chat_identifier: str,
):
    """Run export in the requested format."""
    fmt = getattr(args, "format", "pdf") or "pdf"
    date_from = args.date_from or ""
    date_to = args.date_to or ""
    manifest_sha = getattr(backup, "manifest_db_sha256", "") or ""

    # Load attachments for formats that need them (PDF, HTML)
    needs_attachments = fmt in ("pdf", "html")
    if needs_attachments:
        load_attachments_for_messages(backup, messages)

    if fmt == "pdf":
        render_pdf(
            chat_info=chat_info,
            messages=messages,
            device_info=backup.device_info,
            db_sha256=backup.sms_db_sha256,
            output_path=output_path,
            date_from=date_from,
            date_to=date_to,
            manifest_sha256=manifest_sha,
            handle=backup,
        )
    elif fmt == "json":
        if export_json is None:
            raise ImportError("exporters.json_exporter not available")
        export_json(
            chat_info=chat_info,
            messages=messages,
            device_info=backup.device_info,
            output_path=output_path,
            db_sha256=backup.sms_db_sha256,
            manifest_sha256=manifest_sha,
            date_from=date_from,
            date_to=date_to,
        )
    elif fmt == "csv":
        if export_csv is None:
            raise ImportError("exporters.csv_exporter not available")
        export_csv(
            chat_info=chat_info,
            messages=messages,
            device_info=backup.device_info,
            output_path=output_path,
            db_sha256=backup.sms_db_sha256,
            date_from=date_from,
            date_to=date_to,
        )
    elif fmt == "sqlite":
        if export_sqlite is None:
            raise ImportError("exporters.sqlite_exporter not available")
        export_sqlite(
            chat_info=chat_info,
            messages=messages,
            device_info=backup.device_info,
            output_path=output_path,
            db_sha256=backup.sms_db_sha256,
            manifest_sha256=manifest_sha,
            date_from=date_from,
            date_to=date_to,
        )
    elif fmt == "html":
        if export_html is None:
            raise ImportError("exporters.html_exporter not available")
        export_html(
            chat_info=chat_info,
            messages=messages,
            device_info=backup.device_info,
            output_path=output_path,
            db_sha256=backup.sms_db_sha256,
            manifest_sha256=manifest_sha,
            date_from=date_from,
            date_to=date_to,
        )
    else:
        raise ValueError(f"Unknown format: {fmt}")

    output_sha = ""
    if output_path.exists():
        output_sha = compute_file_sha256(output_path)

    # Write extraction manifest if requested
    if getattr(args, "manifest", True):
        filters = {}
        if args.search:
            filters["search"] = args.search
        if args.sender:
            filters["sender"] = args.sender
        if getattr(args, "attachments_only", False):
            filters["attachments_only"] = True
        if args.service:
            filters["service"] = args.service
        if date_from:
            filters["date_from"] = date_from
        if date_to:
            filters["date_to"] = date_to

        write_extraction_manifest(
            output_path=output_path,
            backup_dir=backup.backup_dir,
            db_sha256=backup.sms_db_sha256,
            manifest_sha256=manifest_sha,
            output_file_sha256=output_sha,
            filters=filters,
            command=" ".join(sys.argv),
            chat_identifier=chat_identifier,
        )

    return output_path


def cmd_export_chat(args):
    """Export a specific chat."""
    backup = open_backup(args.backup_dir, passphrase=_get_passphrase(args))
    try:
        date_from = _parse_date(args.date_from) if args.date_from else None
        date_to = _parse_date(args.date_to) if args.date_to else None

        _log(args, f"Opening backup: {backup.device_info.udid}")
        _log(args, f"Database SHA-256: {backup.sms_db_sha256}")
        _log(args, f"Extracting chat: {args.chat}")

        chat_info, messages = get_messages(
            backup,
            chat_identifier=args.chat,
            date_from=date_from,
            date_to=date_to,
            load_attachments=False,
            search=getattr(args, "search", None),
            sender=getattr(args, "sender", None),
            attachments_only=getattr(args, "attachments_only", False),
            service=getattr(args, "service", None),
        )

        if not messages:
            _log(args, "No messages found for the given criteria.")
            sys.exit(2)

        if getattr(args, "recover_deleted", False):
            try:
                if recover_deleted_messages:
                    recovered = recover_deleted_messages(backup, _chat_identifier=args.chat)
                else:
                    recovered = []
                if recovered:
                    for r in recovered:
                        msg = Message(
                            rowid=r.rowid, guid=r.guid, text=r.text, timestamp=r.timestamp,
                            is_from_me=r.is_from_me, sender=r.sender,
                            date_read=None, date_delivered=None,
                            service=r.service, is_group=chat_info.is_group,
                            attachments=[], reactions=[], associated_message_guid=None,
                            associated_message_type=0, subject=None, thread_originator_guid=None,
                            has_attributed_body=False, is_recovered=True,
                        )
                        messages.append(msg)
                    _min_ts = datetime.min.replace(tzinfo=timezone.utc)
                    messages.sort(key=lambda m: m.timestamp or _min_ts)
                    _log(args, f"Recovered {len(recovered)} deleted message(s)")
            except (ImportError, OSError, KeyError, AttributeError, TypeError, ValueError) as e:
                _log(args, f"Warning: Deleted recovery failed: {e}")

        if getattr(args, "include_contacts", False) and load_contacts and resolve_sender:
            try:
                contacts = load_contacts(backup)
                for msg in messages:
                    msg.sender = resolve_sender(contacts, msg.sender)
                for msg in messages:
                    for rxn in msg.reactions:
                        rxn.sender = resolve_sender(contacts, rxn.sender)
            except (ImportError, OSError, KeyError, AttributeError, TypeError, ValueError) as e:
                _log(args, f"Warning: Could not load contacts: {e}")

        _log(args, f"Found {len(messages)} message(s)")

        fmt = getattr(args, "format", "pdf") or "pdf"
        if args.output:
            output_path = _output_path_for_format(Path(args.output), fmt)
        else:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            safe_id = _safe_filename(chat_info.chat_identifier)
            ext = _FORMAT_EXT.get(fmt, ".pdf")
            output_path = Path("output") / f"{safe_id}_{timestamp}{ext}"

        _log(args, f"Exporting to {fmt.upper()} → {output_path}")

        if getattr(args, "audit_log", None):
            write_audit_log(
                Path(args.audit_log),
                [
                    ("backup_opened", str(backup.backup_dir)),
                    ("db_sha256", backup.sms_db_sha256),
                    ("messages_extracted", str(len(messages))),
                ],
            )

        _run_export(
            backup=backup,
            chat_info=chat_info,
            messages=messages,
            args=args,
            output_path=output_path,
            chat_identifier=chat_info.chat_identifier,
        )

        if getattr(args, "extract_attachments", None):
            if extract_attachments:
                try:
                    extract_attachments(
                        backup, messages, Path(args.extract_attachments),
                        chat_info.chat_identifier, getattr(args, "quiet", False),
                    )
                except (OSError, KeyError, AttributeError, TypeError, ValueError) as e:
                    _log(args, f"Warning: Attachment extraction failed: {e}")
            else:
                _log(args, "Warning: attachment_extractor not available, skipping "
                     "--extract-attachments")

        _log(args, f"Done! Saved to {output_path.resolve()}")
    finally:
        backup.close()


def cmd_export_all(args):
    """Export all conversations as separate PDFs."""
    backup = open_backup(args.backup_dir, passphrase=_get_passphrase(args))
    try:
        date_from = _parse_date(args.date_from) if args.date_from else None
        date_to = _parse_date(args.date_to) if args.date_to else None

        chats = list_chats(backup)
        if not chats:
            _log(args, "No conversations found.")
            sys.exit(1)

        _log(args, f"Found {len(chats)} conversation(s). Exporting all...\n")
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        fmt = getattr(args, "format", "pdf") or "pdf"
        ext = _FORMAT_EXT.get(fmt, ".pdf")

        if getattr(args, "include_contacts", False):
            try:
                if load_contacts is None:
                    raise ImportError("contacts module not available")
                _contacts_cache = load_contacts(backup)
            except (ImportError, OSError, KeyError, AttributeError, TypeError, ValueError):
                _contacts_cache = {}
        else:
            _contacts_cache = {}

        for i, chat in enumerate(chats, 1):
            try:
                chat_info, messages = get_messages(
                    backup,
                    chat_id=chat.chat_id,
                    date_from=date_from,
                    date_to=date_to,
                    load_attachments=False,
                    search=getattr(args, "search", None),
                    sender=getattr(args, "sender", None),
                    attachments_only=getattr(args, "attachments_only", False),
                    service=getattr(args, "service", None),
                )
                if not messages:
                    _log(args, f"  [{i}/{len(chats)}] {chat.chat_identifier} — no messages, "
                         "skipping")
                    continue

                if _contacts_cache and resolve_sender:
                    for msg in messages:
                        msg.sender = resolve_sender(_contacts_cache, msg.sender)
                    for msg in messages:
                        for rxn in msg.reactions:
                            rxn.sender = resolve_sender(_contacts_cache, rxn.sender)

                safe_id = _safe_filename(chat.chat_identifier)
                output_path = Path("output") / f"{safe_id}_{timestamp}{ext}"

                _run_export(
                    backup=backup,
                    chat_info=chat_info,
                    messages=messages,
                    args=args,
                    output_path=output_path,
                    chat_identifier=chat.chat_identifier,
                )
                _log(args, f"  [{i}/{len(chats)}] {chat.chat_identifier} — "
                     f"{len(messages)} msgs → {output_path}")

            except (ImportError, OSError, KeyError, AttributeError, TypeError, ValueError) as e:
                _log(args, f"  [{i}/{len(chats)}] {chat.chat_identifier} — ERROR: {e}")
                if not getattr(args, "quiet", False):
                    print(str(e), file=sys.stderr)

        _log(args, f"\nAll exports complete. Files saved in: {Path('output').resolve()}")
    finally:
        backup.close()


def main():
    """Main entry point for the CLI."""
    parser = argparse.ArgumentParser(
        description="Extract iMessages from an iOS backup and generate court-ready PDFs.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s --list-chats
  %(prog)s --chat "+15551234567"
  %(prog)s --chat "+15551234567" --date-from 2024-01-01 --date-to 2024-12-31
  %(prog)s --chat "+15551234567" --output evidence_exhibit_A.pdf
  %(prog)s --all-chats
        """,
    )

    # Backup location
    parser.add_argument(
        "--backup-dir",
        type=Path,
        help="Path to the iOS backup directory. If omitted, auto-detects the most recent backup.",
    )

    # Actions (mutually exclusive)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--list-chats",
        action="store_true",
        help="List all conversations in the backup.",
    )
    action.add_argument(
        "--chat",
        type=str,
        metavar="IDENTIFIER",
        help="Export a specific chat by phone number, email, or chat identifier.",
    )
    action.add_argument(
        "--all-chats",
        action="store_true",
        help="Export all conversations as separate PDFs.",
    )
    action.add_argument(
        "--list-sources",
        action="store_true",
        help="List available data sources (SMS, contacts, calls, notes, Safari).",
    )

    # Encryption
    parser.add_argument(
        "--password", "-p",
        type=str,
        help="Backup password for encrypted backups. If omitted, will prompt interactively.",
    )

    # Filters
    parser.add_argument("--date-from", type=str, help="Start date filter (YYYY-MM-DD).")
    parser.add_argument("--date-to", type=str, help="End date filter (YYYY-MM-DD).")
    parser.add_argument(
        "--search", type=str,
        help="Keyword search (case-insensitive; regex if valid).",
    )
    parser.add_argument("--sender", type=str, help="Filter by sender (phone/email).")
    parser.add_argument(
        "--attachments-only", action="store_true",
        help="Export only messages with attachments.",
    )
    parser.add_argument("--service", type=str, choices=["iMessage", "SMS", "imessage", "sms"],
                        help="Filter by service type.")

    # Output
    parser.add_argument(
        "--output", "-o",
        type=str,
        help="Output path (default: ./output/<identifier>_<timestamp>.<ext>).",
    )
    parser.add_argument(
        "--format", "-f",
        type=str,
        choices=["pdf", "json", "csv", "sqlite", "html"],
        default="pdf",
        help="Export format (default: pdf).",
    )

    # Forensic
    parser.add_argument("--no-manifest", action="store_true", help="Skip extraction manifest JSON.")
    parser.add_argument("--audit-log", type=str, metavar="FILE", help="Append audit steps to file.")
    parser.add_argument("--extract-attachments", type=str, metavar="DIR",
                        help="Extract all attachments to directory.")
    parser.add_argument("--include-contacts", action="store_true",
                        help="Resolve contact names from AddressBook (phone/email -> name).")
    parser.add_argument(
        "--recover-deleted", action="store_true",
        help="Attempt to recover deleted messages from WAL (experimental).",
    )

    # Batch/scripting
    parser.add_argument("--quiet", "-q", action="store_true", help="Suppress progress output.")
    parser.add_argument(
        "--config", type=str, metavar="FILE",
        help="Load options from YAML config (future).",
    )

    args = parser.parse_args()
    args.manifest = not args.no_manifest

    # Load config file if specified
    if args.config:
        try:
            if yaml is None:
                raise ImportError("PyYAML not installed")
            with open(args.config, encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            for k, v in cfg.items():
                if hasattr(args, k) and getattr(args, k) in (None, False, ""):
                    setattr(args, k, v)
        except ImportError:
            if not getattr(args, "quiet", False):
                print(
                    "Warning: PyYAML not installed, --config ignored. pip install pyyaml",
                    file=sys.stderr,
                )
        except (OSError, KeyError, AttributeError, TypeError, ValueError) as e:
            if not getattr(args, "quiet", False):
                print(f"Warning: Could not load config: {e}", file=sys.stderr)

    # Auto-detect backup if not specified
    if not args.backup_dir:
        backups = list_backups()
        if not backups:
            if not getattr(args, "quiet", False):
                print(
                    f"Error: No completed backups found in {DEFAULT_BACKUP_ROOT}\n"
                    "Make sure you have a completed local backup.\n"
                    "Or specify --backup-dir explicitly.\n"
                    "On Windows: %%APPDATA%%\\Apple Computer\\MobileSync\\Backup",
                    file=sys.stderr,
                )
            sys.exit(1)
        args.backup_dir = backups[0]
        _log(args, f"Auto-detected backup: {args.backup_dir.name}")

    # Dispatch (exit codes: 0=success, 1=no backup, 2=no messages, 3=error)
    try:
        if args.list_chats:
            cmd_list_chats(args)
        elif args.list_sources:
            cmd_list_sources(args)
        elif args.chat:
            cmd_export_chat(args)
        elif args.all_chats:
            cmd_export_all(args)
    except Exception as e:  # pylint: disable=broad-except
        if not getattr(args, "quiet", False):
            print(f"Error: {e}", file=sys.stderr)
            traceback.print_exc()
        sys.exit(3)


if __name__ == "__main__":
    main()
