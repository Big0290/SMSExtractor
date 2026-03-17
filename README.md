# SMSExtractor

**Forensic analysis tool for extracting iMessages and SMS from iPhone backups** — generating court-ready PDFs, JSON, CSV, SQLite, and HTML with full metadata, chain of custody, and optional contact resolution.

[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![Platform](https://img.shields.io/badge/platform-macOS-lightgrey.svg)](https://www.apple.com/mac/)

---

## Features

| Feature                   | Description                                                                                   |
| ------------------------- | --------------------------------------------------------------------------------------------- |
| **Full metadata**         | Timestamps (UTC), message GUIDs, delivery/read receipts, service type (iMessage vs SMS)       |
| **Reactions & tapbacks**  | Who reacted, which emoji, and when                                                            |
| **Attachments**           | Images embedded inline; other files with name, size, type, and SHA-256 hash                   |
| **Cover page**            | Device info, backup date, export date, SHA-256 of sms.db and Manifest.db for chain of custody |
| **Legal formatting**      | Page numbers and header/footer on every page                                                  |
| **Date filtering**        | Export only messages within a date range                                                      |
| **Bulk export**           | Export all conversations at once as separate PDFs                                             |
| **Encrypted backups**     | Supported via password (interactive prompt or `--password`)                                   |
| **HEIC support**          | Converts HEIC images to JPEG for embedding in PDFs                                            |
| **Multi-format export**   | PDF, JSON, CSV, SQLite, HTML for evidence management and integration                          |
| **Search & filter**       | Keyword search, sender filter, attachments-only, service filter                               |
| **Extraction manifest**   | JSON manifest with hashes, filters, timestamp for audit trail                                 |
| **Contact resolution**    | Resolve phone/email to contact names from AddressBook                                         |
| **Attachment extraction** | Export all attachments to disk with CSV manifest                                              |
| **Additional sources**    | Call history, Notes, Safari history, Photos (via `--list-sources` or web UI)                  |
| **WAL recovery**          | Recover deleted messages from WAL (`--recover-deleted`, experimental)                         |
| **Cross-platform**        | Use `IOS_BACKUP_ROOT` env var for Windows/Linux backup paths                                  |

---

## Requirements

- **macOS** (default) — reads from `~/Library/Application Support/MobileSync/Backup/`
- **Windows** — set `IOS_BACKUP_ROOT` to `%APPDATA%\Apple Computer\MobileSync\Backup`
- **Python 3.10+**
- **Local iPhone backup** — created via Finder or iTunes
  - Unencrypted: works out of the box
  - Encrypted: provide your backup password when prompted

---

## Installation

```bash
# Clone the repository
git clone https://github.com/YOUR_USERNAME/SMSExtractor.git
cd SMSExtractor

# Create a virtual environment (recommended)
python3 -m venv venv
source venv/bin/activate

# Install dependencies
pip install -r requirements.txt
```

> **WeasyPrint system dependencies:** If installation fails, install Pango and libffi:
>
> ```bash
> brew install pango libffi
> ```

---

## Usage

### Command-line interface

**List all conversations:**

```bash
python extract.py --list-chats
```

**Export a specific conversation:**

```bash
# By phone number or email
python extract.py --chat "+15551234567"
python extract.py --chat "jane@example.com"

# With date range
python extract.py --chat "+15551234567" --date-from 2024-01-01 --date-to 2024-12-31

# Custom output path
python extract.py --chat "+15551234567" --output exhibits/exhibit_A.pdf
```

**Export all conversations:**

```bash
python extract.py --all-chats
```

**Export formats (JSON, CSV, SQLite, HTML):**

```bash
python extract.py --chat "+15551234567" --format json --output evidence.json
python extract.py --chat "+15551234567" --format csv
python extract.py --chat "+15551234567" --format sqlite --output messages.db
```

**Search and filter:**

```bash
python extract.py --chat "+15551234567" --search "keyword"
python extract.py --chat "+15551234567" --sender "+15551234567" --attachments-only
```

**Forensic options:**

```bash
python extract.py --chat "+15551234567" --include-contacts --extract-attachments ./attachments/
python extract.py --chat "+15551234567" --recover-deleted   # Attempt WAL recovery (experimental)
python extract.py --chat "+15551234567" --audit-log audit.txt   # Append audit steps
python extract.py --list-sources   # List available data sources
```

**Use a specific backup:**

```bash
python extract.py --backup-dir ~/Library/Application\ Support/MobileSync/Backup/XXXXX --list-chats
```

**Encrypted backups:**

```bash
# Interactive password prompt
python extract.py --list-chats

# Or pass password directly
python extract.py --chat "+15551234567" --password "your-backup-password"
```

### Web interface (Streamlit)

For a visual, interactive experience:

```bash
streamlit run app.py
```

The web UI lets you:

- Choose a backup (including encrypted ones)
- Browse and select conversations
- Set date filters
- Preview messages in chat bubbles
- Generate and download PDFs

---

## Output

PDFs are saved to `./output/` by default. Each PDF includes:

1. **Cover page** — Chat identifier, participants, device name, phone number, iOS version, serial number, UDID, backup date, SHA-256 hash of `sms.db`, and export timestamp.

2. **Message pages** — iMessage-style chat bubbles (blue = sent, gray = received), sender labels for group chats, full timestamps, message GUIDs, delivery/read receipts, inline images, file attachment metadata, and reaction badges.

---

## Project structure

```text
SMSExtractor/
├── extract.py             # CLI entry point
├── app.py                 # Streamlit web UI
├── backup_reader.py       # iOS backup discovery and file resolution
├── message_parser.py      # sms.db query engine and data models
├── pdf_renderer.py        # Jinja2 + WeasyPrint PDF generation
├── forensic_manifest.py   # Extraction manifest and chain of custody
├── contacts.py            # Contact resolution from AddressBook
├── attachment_extractor.py # Attachment extraction with manifest
├── wal_recovery.py        # Deleted message recovery (experimental)
├── exporters/             # Multi-format export (JSON, CSV, SQLite, HTML)
├── ios_sources/           # Call history, Notes, Safari, Photos
├── templates/
│   └── messages.html      # HTML/CSS template for PDF output
├── requirements.txt
└── README.md
```

---

## Limitations

- **macOS default** — Uses `~/Library/Application Support/MobileSync/Backup/`; override with `IOS_BACKUP_ROOT` on Windows/Linux
- **Large conversations** — Many image attachments may produce large PDF files

---

## License

[Add your license here — e.g., MIT, Apache 2.0]
