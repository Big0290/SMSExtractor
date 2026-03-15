#!/usr/bin/env python3
"""
extract.py – CLI entry point for the iMessage Backup Extractor.

Usage examples:
    python extract.py --list-chats
    python extract.py --chat "+15551234567"
    python extract.py --chat "+15551234567" --date-from 2024-01-01 --date-to 2024-06-30
    python extract.py --all-chats
"""

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

from backup_reader import list_backups, open_backup, is_backup_encrypted, DEFAULT_BACKUP_ROOT
from message_parser import list_chats, get_messages
from pdf_renderer import render_pdf


def _parse_date(s: str) -> datetime:
    """Parse a date string (YYYY-MM-DD) into a timezone-aware datetime."""
    try:
        dt = datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        try:
            dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            print(f"Error: Cannot parse date '{s}'. Use YYYY-MM-DD or YYYY-MM-DD HH:MM:SS", file=sys.stderr)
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
        import getpass
        return getpass.getpass("Backup password (set in Finder/iTunes): ")
    return None


def cmd_list_chats(args):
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
            print(f"{c.chat_id:<6} {chat_type:<8} {c.chat_identifier:<30} {c.display_name:<20} {participants}")
    finally:
        backup.close()


def cmd_export_chat(args):
    backup = open_backup(args.backup_dir, passphrase=_get_passphrase(args))
    try:
        date_from = _parse_date(args.date_from) if args.date_from else None
        date_to = _parse_date(args.date_to) if args.date_to else None

        print(f"Opening backup: {backup.device_info.udid}")
        print(f"Database SHA-256: {backup.sms_db_sha256}")
        print(f"Extracting chat: {args.chat}")

        chat_info, messages = get_messages(
            backup,
            chat_identifier=args.chat,
            date_from=date_from,
            date_to=date_to,
        )

        if not messages:
            print("No messages found for the given criteria.")
            return

        print(f"Found {len(messages)} message(s)")

        # Determine output path
        if args.output:
            output_path = Path(args.output)
        else:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            safe_id = _safe_filename(chat_info.chat_identifier)
            output_path = Path("output") / f"{safe_id}_{timestamp}.pdf"

        print(f"Generating PDF → {output_path}")

        render_pdf(
            chat_info=chat_info,
            messages=messages,
            device_info=backup.device_info,
            db_sha256=backup.sms_db_sha256,
            output_path=output_path,
            date_from=args.date_from or "",
            date_to=args.date_to or "",
        )

        print(f"Done! PDF saved to: {output_path.resolve()}")
    finally:
        backup.close()


def cmd_export_all(args):
    backup = open_backup(args.backup_dir, passphrase=_get_passphrase(args))
    try:
        date_from = _parse_date(args.date_from) if args.date_from else None
        date_to = _parse_date(args.date_to) if args.date_to else None

        chats = list_chats(backup)
        if not chats:
            print("No conversations found.")
            return

        print(f"Found {len(chats)} conversation(s). Exporting all...\n")
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

        for i, chat in enumerate(chats, 1):
            try:
                chat_info, messages = get_messages(
                    backup,
                    chat_id=chat.chat_id,
                    date_from=date_from,
                    date_to=date_to,
                )
                if not messages:
                    print(f"  [{i}/{len(chats)}] {chat.chat_identifier} — no messages, skipping")
                    continue

                safe_id = _safe_filename(chat.chat_identifier)
                output_path = Path("output") / f"{safe_id}_{timestamp}.pdf"

                render_pdf(
                    chat_info=chat_info,
                    messages=messages,
                    device_info=backup.device_info,
                    db_sha256=backup.sms_db_sha256,
                    output_path=output_path,
                    date_from=args.date_from or "",
                    date_to=args.date_to or "",
                )
                print(f"  [{i}/{len(chats)}] {chat.chat_identifier} — {len(messages)} msgs → {output_path}")

            except Exception as e:
                print(f"  [{i}/{len(chats)}] {chat.chat_identifier} — ERROR: {e}", file=sys.stderr)

        print(f"\nAll exports complete. Files saved in: {Path('output').resolve()}")
    finally:
        backup.close()


def main():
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

    # Encryption
    parser.add_argument(
        "--password", "-p",
        type=str,
        help="Backup password for encrypted backups. If omitted, will prompt interactively.",
    )

    # Filters
    parser.add_argument("--date-from", type=str, help="Start date filter (YYYY-MM-DD).")
    parser.add_argument("--date-to", type=str, help="End date filter (YYYY-MM-DD).")

    # Output
    parser.add_argument(
        "--output", "-o",
        type=str,
        help="Output PDF file path (default: ./output/<identifier>_<timestamp>.pdf).",
    )

    args = parser.parse_args()

    # Auto-detect backup if not specified
    if not args.backup_dir:
        backups = list_backups()
        if not backups:
            print(
                f"Error: No completed backups found in {DEFAULT_BACKUP_ROOT}\n"
                "Make sure you have a completed local backup.\n"
                "Or specify --backup-dir explicitly.",
                file=sys.stderr,
            )
            sys.exit(1)
        args.backup_dir = backups[0]
        print(f"Auto-detected backup: {args.backup_dir.name}")

    # Dispatch
    if args.list_chats:
        cmd_list_chats(args)
    elif args.chat:
        cmd_export_chat(args)
    elif args.all_chats:
        cmd_export_all(args)


if __name__ == "__main__":
    main()
