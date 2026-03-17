"""
app.py – Streamlit dashboard for forensic iOS backup extraction.

Run with:
    streamlit run app.py
"""

import html as _html_mod
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import streamlit as st

from backup_reader import list_backups, open_backup, is_backup_encrypted
from contacts import list_contacts, load_contacts, resolve_sender
from ios_sources import extract_photos, extract_call_history, extract_safari_history, extract_notes
from ios_sources.photos import resolve_photo_path
from message_parser import list_chats, get_messages, load_attachments_for_messages
from pdf_renderer import render_pdf

# ── Page config ──
st.set_page_config(
    page_title="SMSExtractor",
    page_icon="💬",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Custom CSS ──
st.markdown("""
<style>
    #MainMenu { visibility: hidden; }
    footer { visibility: hidden; }
    header { visibility: hidden; }
    .msg-sent {
        background: linear-gradient(135deg, #007aff 0%, #0056b3 100%);
        color: white;
        padding: 10px 16px;
        border-radius: 18px 18px 4px 18px;
        margin: 6px 0 6px 25%;
        max-width: 70%;
        word-wrap: break-word;
        box-shadow: 0 1px 2px rgba(0,0,0,0.08);
    }
    .msg-received {
        background: #f0f0f2;
        color: #1d1d1f;
        padding: 10px 16px;
        border-radius: 18px 18px 18px 4px;
        margin: 6px 25% 6px 0;
        max-width: 70%;
        word-wrap: break-word;
        box-shadow: 0 1px 2px rgba(0,0,0,0.04);
    }
    .msg-meta { font-size: 0.7em; color: #999; margin: 0 0 8px 0; padding: 0 4px; }
    .msg-meta-sent { text-align: right; }
    .msg-sender {
        font-size: 0.75em; color: #666; margin-bottom: 2px;
        padding-left: 4px; font-weight: 500;
    }
    .reaction-badge {
        display: inline-block;
        font-size: 0.75em;
        background: #fff;
        border: 1px solid #e0e0e0;
        border-radius: 12px;
        padding: 2px 8px;
        margin: 2px 2px;
        color: #555;
    }
    .date-sep {
        text-align: center;
        color: #888;
        font-size: 0.8em;
        font-weight: 600;
        margin: 20px 0 12px;
        letter-spacing: 0.5px;
    }
    .cover-stat {
        background: linear-gradient(135deg, #f8f9fa 0%, #eef2f8 100%);
        border-radius: 12px;
        padding: 16px 20px;
        text-align: center;
        border: 1px solid #e8ecf0;
    }
    .cover-stat h3 { margin: 0; font-size: 1.8em; color: #007aff; }
    .cover-stat p { margin: 0; color: #888; font-size: 0.85em; }
    .dashboard-card {
        background: linear-gradient(180deg, #ffffff 0%, #f8fafc 100%);
        border: 1px solid #d1d9e6;
        border-radius: 14px;
        padding: 24px 20px;
        margin-bottom: 20px;
        text-align: center;
        box-shadow: 0 2px 8px rgba(0,0,0,0.06);
        min-height: 120px;
        display: flex;
        flex-direction: column;
        justify-content: center;
    }
    .dashboard-card h4 {
        margin: 0 0 12px 0;
        font-size: 1.15em;
        font-weight: 600;
        color: #1a1a2e;
        letter-spacing: 0.3px;
    }
    .dashboard-card .count {
        font-size: 2.4em;
        font-weight: 800;
        color: #007aff;
        letter-spacing: -0.5px;
        line-height: 1.2;
    }
    .dashboard-card p {
        margin: 8px 0 0 0;
        font-size: 0.9em;
        font-weight: 500;
        color: #64748b;
    }
    .dashboard-card.unavailable {
        opacity: 0.65;
        background: linear-gradient(180deg, #f1f5f9 0%, #e2e8f0 100%);
    }
    .dashboard-card.unavailable .count { color: #94a3b8; }
</style>
""", unsafe_allow_html=True)


def _format_ts(dt: datetime) -> str:
    if dt is None:
        return ""
    return dt.astimezone().strftime("%I:%M:%S %p %Z")


def _format_ts_short(dt: datetime) -> str:
    if dt is None:
        return ""
    return dt.astimezone().strftime("%I:%M %p %Z")


def _format_date(dt: datetime) -> str:
    if dt is None:
        return ""
    return dt.astimezone().strftime("%A, %B %d, %Y")


def _ui_safe(text: str) -> str:
    if not text:
        return text
    s = text.replace("\ufffd", "").replace("\ufeff", "").replace("\ufffc", "")
    while s and ord(s[0]) in (0xFEFF, 0xFFFE, 0xFFFF):
        s = s[1:]
    while s and ord(s[-1]) in (0xFEFF, 0xFFFD, 0xFFFE, 0xFFFF):
        s = s[:-1]
    return s.strip()


def _clean_attachment_name(name: str) -> str:
    if not name:
        return name
    s = name.replace("\ufffd", "").replace("\ufeff", "").replace("\ufffc", "")
    return s.strip()


# ── Session state ──
PAGES = ["overview", "messages", "contacts", "photos", "calls", "web", "notes"]
if "current_page" not in st.session_state:
    st.session_state.current_page = "overview"
if "recent_chats" not in st.session_state:
    st.session_state.recent_chats = []
if "pending_chat" not in st.session_state:
    st.session_state.pending_chat = None

# ── Sidebar: Backup & Navigation ──
st.sidebar.title("💬 SMSExtractor")
st.sidebar.caption("Forensic Backup Dashboard")
st.sidebar.markdown("---")

# Discover backups
backups = list_backups()
if not backups:
    st.error(
        "**No completed backups found**\n\n"
        "Create an iPhone backup first:\n"
        "1. Connect your iPhone\n"
        "2. Open Finder (macOS) or iTunes (Windows)\n"
        "3. Select your device → Back Up Now\n\n"
        "Backups: `~/Library/Application Support/MobileSync/Backup/`"
    )
    st.stop()

# Backup selector
backup_idx = st.session_state.get("backup_select", len(backups) - 1)
CHAT_PENDING = st.session_state.pending_chat
if CHAT_PENDING and isinstance(CHAT_PENDING, (list, tuple)):
    target_path, _, _ = tuple(CHAT_PENDING)
    if str(target_path) == str(backups[backup_idx]):
        st.session_state.backup_select = backup_idx

st.sidebar.markdown("**1. Select backup**")
backup_labels = [f"{b.name} {'🔒' if is_backup_encrypted(b) else '🔓'}" for b in backups]
selected_idx = st.sidebar.selectbox(
    "Backup",
    range(len(backups)),
    format_func=lambda i: backup_labels[i],
    index=min(backup_idx, len(backups) - 1),
    key="backup_select",
    label_visibility="collapsed",
)

BACKUP_PATH = str(backups[selected_idx])
backup_encrypted = is_backup_encrypted(backups[selected_idx])

# Password input
PASSPHRASE = None
if backup_encrypted:
    st.sidebar.markdown("**2. Enter password**")
    PASSPHRASE = st.sidebar.text_input(
        "Backup password",
        type="password",
        placeholder="iTunes/Finder backup password",
        key="backup_password",
        label_visibility="collapsed",
    )
    if not PASSPHRASE:
        st.info("**Encrypted backup** — Enter your backup password in the sidebar.")
        st.stop()

@st.cache_resource(show_spinner="Opening backup...")
def load_backup(path: str, pw: str = ""):
    """Open and decrypt an iOS backup. Results are cached by path and passphrase."""
    return open_backup(Path(path), passphrase=pw or None)

# ── Cached loaders (defined before Clear cache button) ──
@st.cache_data(show_spinner="Loading messages...", max_entries=20)
def load_messages(
    path: str, pw: str, chat_id: int, df: str, dt: str,
    search: str = "", sender: str = "", attachments_only: bool = False, service: str = "",
    include_contacts: bool = False,
):
    """Load messages for a chat with optional filters. Returns (chat_info, messages)."""
    bk = load_backup(path, pw)
    _tz = datetime.now().astimezone().tzinfo
    d_from = (
        datetime.strptime(df, "%Y-%m-%d").replace(tzinfo=_tz).astimezone(timezone.utc)
        if df else None
    )
    d_to = (
        datetime.strptime(dt, "%Y-%m-%d").replace(
            hour=23, minute=59, second=59, tzinfo=_tz
        ).astimezone(timezone.utc)
        if dt else None
    )
    svc = None if not service or service == "All" else service
    chat_info, messages = get_messages(
        bk, chat_id=chat_id, date_from=d_from, date_to=d_to, load_attachments=False,
        search=search or None, sender=sender or None, attachments_only=attachments_only,
        service=svc,
    )
    if include_contacts:
        try:
            contacts = load_contacts(bk)
            for msg in messages:
                msg.sender = resolve_sender(contacts, msg.sender)
            for msg in messages:
                for rxn in msg.reactions:
                    rxn.sender = resolve_sender(contacts, rxn.sender)
        except (ImportError, OSError, KeyError, AttributeError, TypeError):
            pass
    return chat_info, messages

@st.cache_data(show_spinner="Loading...", max_entries=5)
def load_chats(path: str, pw: str):
    """Load chat list from the backup. Results are cached."""
    return list_chats(load_backup(path, pw))

@st.cache_data(show_spinner="Loading contacts...", max_entries=5)
def load_contacts_list(path: str, pw: str):
    """Load contacts from the backup. Results are cached."""
    return list_contacts(load_backup(path, pw))

@st.cache_data(show_spinner="Loading photos...", max_entries=5)
def load_photos(path: str, pw: str):
    """Load photos from the backup. Results are cached."""
    return extract_photos(load_backup(path, pw))

@st.cache_data(show_spinner="Loading call history...", max_entries=5)
def load_calls(path: str, pw: str):
    """Load call history from the backup. Results are cached."""
    return extract_call_history(load_backup(path, pw))

@st.cache_data(show_spinner="Loading web history...", max_entries=5)
def load_safari(path: str, pw: str):
    """Load Safari/web history from the backup. Results are cached."""
    return extract_safari_history(load_backup(path, pw))

@st.cache_data(show_spinner="Loading notes...", max_entries=5)
def load_notes(path: str, pw: str):
    """Load notes from the backup. Results are cached."""
    return extract_notes(load_backup(path, pw))

try:
    backup = load_backup(BACKUP_PATH, PASSPHRASE or "")
except (ImportError, OSError, KeyError, AttributeError, TypeError) as e:
    st.error(f"**Failed to open backup:** {e}")
    st.stop()

# Navigation
st.sidebar.markdown("---")
st.sidebar.markdown("**2. Navigate**")
_NAV_LABELS = {
    "overview": "📊 Overview",
    "messages": "💬 Messages",
    "contacts": "👤 Contacts",
    "photos": "📷 Photos",
    "calls": "📞 Call History",
    "web": "🌐 Web History",
    "notes": "📝 Notes",
}
page = st.sidebar.radio(
    "Section",
    options=PAGES,
    format_func=lambda p: _NAV_LABELS[p],
    key="nav_radio",
    label_visibility="collapsed",
)
st.session_state.current_page = page

# Device info
with st.sidebar.expander("📋 Device Info", expanded=False):
    di = backup.device_info
    st.text(f"Device:  {di.device_name or 'N/A'}")
    st.text(f"Phone:   {di.phone_number or 'N/A'}")
    st.text(f"iOS:     {di.ios_version or 'N/A'}")
    st.text(f"UDID:    {di.udid or 'N/A'}")
    st.caption(f"DB SHA-256: `{backup.sms_db_sha256[:24]}...`")
    if st.button("Clear cache", key="clear_cache"):
        load_backup.clear()
        load_chats.clear()
        load_messages.clear()
        load_contacts_list.clear()
        load_photos.clear()
        load_calls.clear()
        load_safari.clear()
        load_notes.clear()
        st.rerun()

st.sidebar.markdown("---")

# ── Overview page ──
def render_overview():
    """Render the backup overview page with data source stats."""
    st.title("📊 Backup Overview")
    st.caption("Data sources available in this backup")

    def _stat_card(label: str, count: int, available: bool):
        cls = "" if available else " unavailable"
        st.markdown(f'''
            <div class="dashboard-card{cls}">
                <h4>{label}</h4>
                <div class="count">{count}</div>
                <p>{"Available" if available else "Not found"}</p>
            </div>
        ''', unsafe_allow_html=True)

    cols = st.columns(3)
    with cols[0]:
        try:
            contacts = load_contacts_list(BACKUP_PATH, PASSPHRASE or "")
            _stat_card("Contacts", len(contacts), True)
        except (ImportError, OSError, KeyError, AttributeError, TypeError):
            _stat_card("Contacts", 0, False)
        try:
            chats = load_chats(BACKUP_PATH, PASSPHRASE or "")
            _stat_card("Messages", len(chats), True)
        except (ImportError, OSError, KeyError, AttributeError, TypeError):
            _stat_card("Messages", 0, False)
    with cols[1]:
        try:
            photos = load_photos(BACKUP_PATH, PASSPHRASE or "")
            _stat_card("Photos", len(photos), True)
        except (ImportError, OSError, KeyError, AttributeError, TypeError):
            _stat_card("Photos", 0, False)
        try:
            calls = load_calls(BACKUP_PATH, PASSPHRASE or "")
            _stat_card("Call History", len(calls), True)
        except (ImportError, OSError, KeyError, AttributeError, TypeError):
            _stat_card("Call History", 0, False)
    with cols[2]:
        try:
            safari = load_safari(BACKUP_PATH, PASSPHRASE or "")
            _stat_card("Web History", len(safari), True)
        except (ImportError, OSError, KeyError, AttributeError, TypeError):
            _stat_card("Web History", 0, False)
        try:
            notes = load_notes(BACKUP_PATH, PASSPHRASE or "")
            _stat_card("Notes", len(notes), True)
        except (ImportError, OSError, KeyError, AttributeError, TypeError):
            _stat_card("Notes", 0, False)

# ── Contacts page ──
def render_contacts():
    """Render the contacts page with search and contact details."""
    st.title("👤 Contacts")
    try:
        contacts = load_contacts_list(BACKUP_PATH, PASSPHRASE or "")
    except (ImportError, OSError, KeyError, AttributeError, TypeError) as e:
        st.error(f"Could not load contacts: {e}")
        return
    if not contacts:
        st.info("No contacts found in this backup.")
        return
    search = st.text_input(
        "Search contacts",
        placeholder="Search by name, phone, or email...",
        key="contact_search",
    )
    if search:
        search_lower = search.lower()
        contacts = [c for c in contacts if search_lower in c.name.lower() or
                    any(search_lower in p.lower() for p in c.phones) or
                    any(search_lower in e.lower() for e in c.emails)]
    st.caption(f"{len(contacts)} contact(s)")
    for c in contacts:
        with st.expander(f"**{c.name}**" + (f" — {c.organization}" if c.organization else "")):
            if c.phones:
                st.write("**Phones:**", ", ".join(c.phones))
            if c.emails:
                st.write("**Emails:**", ", ".join(c.emails))

# ── Photos page ──
def render_photos():
    """Render the photos page with pagination and image display."""
    st.title("📷 Photos")
    try:
        photos = load_photos(BACKUP_PATH, PASSPHRASE or "")
    except (ImportError, OSError, KeyError, AttributeError, TypeError) as e:
        st.error(f"Could not load photos: {e}")
        return
    if not photos:
        st.info("No photos found in this backup.")
        return
    st.caption(f"{len(photos)} photo(s)")
    page_size = 24
    total_photo_pages = max(1, (len(photos) + page_size - 1) // page_size)
    photo_page_num = st.number_input(
        "Page", min_value=1, max_value=total_photo_pages, value=1, key="photo_page"
    )
    start = (photo_page_num - 1) * page_size
    page_photos = photos[start:start + page_size]
    cols = st.columns(4)
    for idx, rec in enumerate(page_photos):
        with cols[idx % 4]:
            path = resolve_photo_path(backup, rec)
            if path and path.exists():
                try:
                    st.image(str(path), caption=rec.filename or rec.asset_id, width="stretch")
                except (ImportError, OSError, KeyError, AttributeError, TypeError):
                    st.caption(rec.filename)
            else:
                st.caption(rec.filename)
            if rec.created:
                st.caption(rec.created.strftime("%Y-%m-%d %H:%M"))

# ── Calls page ──
def render_calls():
    """Render the call history page with search and call details."""
    st.title("📞 Call History")
    try:
        calls = load_calls(BACKUP_PATH, PASSPHRASE or "")
    except (ImportError, OSError, KeyError, AttributeError, TypeError) as e:
        st.error(f"Could not load call history: {e}")
        return
    if not calls:
        st.info("No call history found in this backup.")
        return
    search = st.text_input("Search contacts", placeholder="Filter by number...", key="call_search")
    if search:
        calls = [c for c in calls if search.lower() in (c.address or "").lower()]
    rows = [
        {
            "Date": c.date.strftime("%Y-%m-%d %H:%M") if c.date else "",
            "Number": c.address,
            "Duration": f"{c.duration:.0f}s",
            "Type": c.call_type,
        }
        for c in calls
    ]
    st.dataframe(rows, width="stretch", hide_index=True)

# ── Web History page ──
def render_web():
    """Render the web history page with search and visit details."""
    st.title("🌐 Web History")
    try:
        visits = load_safari(BACKUP_PATH, PASSPHRASE or "")
    except (ImportError, OSError, KeyError, AttributeError, TypeError) as e:
        st.error(f"Could not load web history: {e}")
        return
    if not visits:
        st.info("No web history found in this backup.")
        return
    search = st.text_input("Search URLs", placeholder="Filter by URL or title...", key="web_search")
    if search:
        search_lower = search.lower()
        visits = [
            v for v in visits
            if search_lower in (v.url or "").lower() or search_lower in (v.title or "").lower()
        ]
    rows = [
        {
            "Date": v.visit_time.strftime("%Y-%m-%d %H:%M") if v.visit_time else "",
            "URL": v.url[:80] + "..." if v.url and len(v.url) > 80 else v.url,
            "Title": (v.title or "")[:50],
        }
        for v in visits[:500]
    ]
    st.dataframe(rows, width="stretch", hide_index=True)

# ── Notes page ──
def render_notes():
    """Render the notes page with search and note details."""
    st.title("📝 Notes")
    try:
        notes = load_notes(BACKUP_PATH, PASSPHRASE or "")
    except (ImportError, OSError, KeyError, AttributeError, TypeError) as e:
        st.error(f"Could not load notes: {e}")
        return
    if not notes:
        st.info("No notes found in this backup.")
        return
    search = st.text_input(
        "Search notes",
        placeholder="Search in title or body...",
        key="note_search",
    )
    if search:
        search_lower = search.lower()
        notes = [
            n for n in notes
            if search_lower in (n.title or "").lower() or search_lower in (n.body or "").lower()
        ]
    for n in notes:
        title = f"**{n.title or 'Untitled'}**"
        if n.created:
            title += f" — {n.created.strftime('%Y-%m-%d')}"
        with st.expander(title):
            st.write(n.body or "")

# ── Messages page (existing logic) ──
def render_messages():
    """Render the messages page with chat selection and message display."""
    chats = load_chats(BACKUP_PATH, PASSPHRASE or "")
    if not chats:
        st.warning("No conversations found in this backup.")
        return

    _contacts = load_contacts(backup)
    def _resolve(s):
        return resolve_sender(_contacts, s)

    chat_options = []
    for c in chats:
        if c.is_group:
            label = c.display_name or c.chat_identifier
        else:
            resolved = _resolve(c.chat_identifier)
            label = (
                resolved if resolved != c.chat_identifier
                else (c.display_name or c.chat_identifier)
            )
        chat_type = "👥" if c.is_group else "👤"
        chat_options.append((f"{chat_type} {label}", c.chat_identifier))

    chat_idx = st.session_state.get("chat_select", 0)
    pending_chat = st.session_state.pending_chat
    if pending_chat and isinstance(pending_chat, (list, tuple)):
        pending_path, pending_chat_id, _ = tuple(pending_chat)
        if str(pending_path) == BACKUP_PATH:
            for idx, c in enumerate(chats):
                if c.chat_id == int(pending_chat_id):
                    chat_idx = idx
                    break
            st.session_state.pending_chat = None

    selected_chat_idx = st.sidebar.selectbox(
        "Select conversation",
        range(len(chats)),
        format_func=lambda i: chat_options[i][0],
        index=min(chat_idx, len(chats) - 1),
        key="chat_select",
    )
    selected_chat = chats[selected_chat_idx]

    with st.sidebar.expander("🔍 Filters", expanded=False):
        search_query = st.text_input("Keyword search", key="search")
        sender_filter = st.text_input("Sender", key="sender_filter")
        attachments_only = st.checkbox("Attachments only", False, key="attachments_only")
        service_filter = st.selectbox("Service", ["All", "iMessage", "SMS"], key="service_filter")
        date_from = st.date_input("From", value=None, key="date_from")
        date_to = st.date_input("To", value=None, key="date_to")
        include_contacts = st.checkbox("Resolve contact names", False, key="include_contacts")

    df_str = date_from.isoformat() if date_from else ""
    dt_str = date_to.isoformat() if date_to else ""

    chat_info, messages = load_messages(
        BACKUP_PATH, PASSPHRASE or "", selected_chat.chat_id, df_str, dt_str,
        search=search_query or "", sender=sender_filter or "", attachments_only=attachments_only,
        service=service_filter if service_filter != "All" else "",
        include_contacts=include_contacts,
    )

    _opt_label = chat_options[selected_chat_idx][0]
    _display_for_recent = _opt_label.split(" ", 1)[-1] if " " in _opt_label else _opt_label
    entry = {
        "BACKUP_PATH": BACKUP_PATH,
        "chat_id": selected_chat.chat_id,
        "display_name": _display_for_recent,
    }
    entry_key = (entry["BACKUP_PATH"], entry["chat_id"])
    recent = [
        r for r in st.session_state.recent_chats
        if (r["BACKUP_PATH"], r["chat_id"]) != entry_key
    ]
    recent.insert(0, entry)
    st.session_state.recent_chats = recent[:10]

    st.title(f"💬 {_display_for_recent}")
    if chat_info.is_group:
        st.caption("Group chat · " + ", ".join(chat_info.participants))
    else:
        st.caption("1:1 · " + ", ".join(chat_info.participants))

    cols = st.columns(4)
    sent = sum(1 for m in messages if m.is_from_me)
    att_count = sum(len(m.attachments) for m in messages)
    _stat_html = '<div class="cover-stat"><h3>{}</h3><p>{}</p></div>'
    with cols[0]:
        st.markdown(_stat_html.format(len(messages), "Messages"), unsafe_allow_html=True)
    with cols[1]:
        st.markdown(_stat_html.format(sent, "Sent"), unsafe_allow_html=True)
    with cols[2]:
        st.markdown(_stat_html.format(len(messages) - sent, "Received"), unsafe_allow_html=True)
    with cols[3]:
        st.markdown(_stat_html.format(att_count, "Attachments"), unsafe_allow_html=True)

    # Export
    if st.sidebar.button("⬇️ Export PDF", type="primary", key="export_btn"):
        try:
            load_attachments_for_messages(backup, messages)
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            render_pdf(
                chat_info=chat_info, messages=messages, device_info=backup.device_info,
                db_sha256=backup.sms_db_sha256, output_path=tmp_path,
                date_from=df_str, date_to=dt_str,
                manifest_sha256=getattr(backup, "manifest_db_sha256", "") or "",
                handle=backup,
            )
            with open(tmp_path, "rb") as f:
                data = f.read()
            st.sidebar.download_button(
                "Download PDF", data=data, file_name=f"{_display_for_recent}.pdf",
                mime="application/pdf", key="dl_pdf",
            )
        except (ValueError, OSError) as e:
            st.sidebar.error(str(e))

    if not messages:
        st.info("No messages match your filters.")
        return

    page_size = 50
    total_pages = max(1, (len(messages) + page_size - 1) // page_size)
    def _page_label(p):
        start = (p - 1) * page_size + 1
        end = min(p * page_size, len(messages))
        return f"Page {p} (msgs {start}–{end})"
    msg_page = st.selectbox(
        "Page", range(1, total_pages + 1), index=total_pages - 1, key="msg_page",
        format_func=_page_label,
    )
    page_start = (msg_page - 1) * page_size
    page_messages = messages[page_start:page_start + page_size]
    load_attachments_for_messages(backup, page_messages)

    all_html_parts = []
    last_date = ""
    for msg in page_messages:
        msg_date = _format_date(msg.timestamp)
        if msg_date != last_date:
            last_date = msg_date
            all_html_parts.append(f'<div class="date-sep">── {msg_date} ──</div>')
        css_class = "msg-sent" if msg.is_from_me else "msg-received"
        meta_class = "msg-meta msg-meta-sent" if msg.is_from_me else "msg-meta"
        if msg.is_group and not msg.is_from_me:
            _sender_esc = _html_mod.escape(_ui_safe(msg.sender))
            all_html_parts.append(f'<div class="msg-sender">{_sender_esc}</div>')
        bubble_content = ""
        if msg.subject:
            _subj_esc = _html_mod.escape(_ui_safe(msg.subject))
            _subj_style = "font-size:0.8em;opacity:0.9;margin-bottom:4px;"
            bubble_content += f'<div style="{_subj_style}">Subject: {_subj_esc}</div>'
        for att in msg.attachments:
            if att.is_image and att.base64_data:
                _img_style = (
                    "max-width:100%;max-height:200px;border-radius:8px;"
                    "margin-bottom:4px;display:block;"
                )
                bubble_content += (
                    f'<img src="data:{att.mime_type};base64,{att.base64_data}" '
                    f'style="{_img_style}">'
                )
            else:
                err = ""
                if att.error_note:
                    _err_esc = _html_mod.escape(_ui_safe(att.error_note))
                    err = f'<div style="font-size:0.75em;color:#c00;">{_err_esc}</div>'
                _att_name = _html_mod.escape(_clean_attachment_name(att.transfer_name))
                _att_style = (
                    "font-size:0.8em;background:#f5f5f5;border:1px solid #ddd;"
                    "border-radius:6px;padding:4px 8px;margin:2px 0;"
                )
                bubble_content += (
                    f'<div style="{_att_style}">📎 {_att_name} ({att.mime_type}){err}</div>'
                )
        if msg.text:
            bubble_content += _html_mod.escape(_ui_safe(msg.text)).replace("\n", "<br>")
        elif not msg.attachments:
            bubble_content += '<em style="opacity:0.6;">[No content]</em>'
        all_html_parts.append(f'<div class="{css_class}">{bubble_content}</div>')
        if msg.reactions:
            def _rxn_badge(r):
                label = r.sender if not r.is_from_me else "Me"
                lbl_esc = _html_mod.escape(_ui_safe(label))
                return f'<span class="reaction-badge">{_ui_safe(r.emoji)} {lbl_esc}</span>'
            rxn_html = "".join(_rxn_badge(r) for r in msg.reactions if r.reaction_type < 3000)
            if rxn_html:
                all_html_parts.append(f'<div style="margin:0 0 2px;">{rxn_html}</div>')
        meta_parts = [_format_ts(msg.timestamp)]
        if msg.is_from_me:
            if msg.date_delivered:
                meta_parts.append(
                    f"Delivered {_format_ts_short(msg.date_delivered)}"
                )
            if msg.date_read:
                meta_parts.append(f"Read {_format_ts_short(msg.date_read)}")
        meta_parts.append(msg.service)
        _meta_str = " · ".join(meta_parts)
        _guid_span = f'<span style="font-size:0.8em;color:#ccc;">{msg.guid}</span>'
        all_html_parts.append(f'<div class="{meta_class}">{_meta_str}<br>{_guid_span}</div>')

    st.markdown("".join(all_html_parts), unsafe_allow_html=True)

# ── Dispatch ──
if page == "overview":
    render_overview()
elif page == "messages":
    render_messages()
elif page == "contacts":
    render_contacts()
elif page == "photos":
    render_photos()
elif page == "calls":
    render_calls()
elif page == "web":
    render_web()
elif page == "notes":
    render_notes()
