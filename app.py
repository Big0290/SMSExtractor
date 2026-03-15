"""
app.py – Streamlit UI for the iMessage Backup Extractor.

Run with:
    streamlit run app.py
"""

import html as _html_mod
import streamlit as st
import tempfile
from datetime import datetime, timezone, date
from pathlib import Path

from backup_reader import list_backups, open_backup, is_backup_encrypted
from message_parser import list_chats, get_messages, ChatInfo, Message
from pdf_renderer import render_pdf

# ── Page config ──
st.set_page_config(
    page_title="SMSExtractor",
    page_icon="💬",
    layout="wide",
)

# ── Custom CSS ──
st.markdown("""
<style>
    /* Chat bubble styling */
    .msg-sent {
        background: #007aff;
        color: white;
        padding: 8px 14px;
        border-radius: 16px 16px 4px 16px;
        margin: 4px 0 4px 30%;
        max-width: 70%;
        word-wrap: break-word;
    }
    .msg-received {
        background: #e9e9eb;
        color: #1d1d1f;
        padding: 8px 14px;
        border-radius: 16px 16px 16px 4px;
        margin: 4px 30% 4px 0;
        max-width: 70%;
        word-wrap: break-word;
    }
    .msg-meta {
        font-size: 0.7em;
        color: #999;
        margin: 0 0 8px 0;
        padding: 0 4px;
    }
    .msg-meta-sent { text-align: right; }
    .msg-sender {
        font-size: 0.75em;
        color: #888;
        margin-bottom: 2px;
        padding-left: 4px;
    }
    .reaction-badge {
        display: inline-block;
        font-size: 0.75em;
        background: #f0f0f0;
        border: 1px solid #ddd;
        border-radius: 10px;
        padding: 1px 6px;
        margin: 2px 2px;
        color: #555;
    }
    .date-sep {
        text-align: center;
        color: #999;
        font-size: 0.8em;
        font-weight: 600;
        margin: 16px 0 8px;
    }
    .cover-stat {
        background: #f8f9fa;
        border-radius: 8px;
        padding: 12px 16px;
        text-align: center;
    }
    .cover-stat h3 { margin: 0; font-size: 1.8em; color: #007aff; }
    .cover-stat p { margin: 0; color: #888; font-size: 0.85em; }
</style>
""", unsafe_allow_html=True)


def _format_ts(dt: datetime) -> str:
    """Format a UTC datetime as local time with timezone."""
    if dt is None:
        return ""
    return dt.astimezone().strftime("%I:%M:%S %p %Z")


def _format_ts_short(dt: datetime) -> str:
    if dt is None:
        return ""
    return dt.astimezone().strftime("%I:%M %p %Z")


def _format_date(dt: datetime) -> str:
    """Format a UTC datetime as a local-timezone date."""
    if dt is None:
        return ""
    return dt.astimezone().strftime("%A, %B %d, %Y")


def _ui_safe(text: str) -> str:
    """Strip replacement/object chars and BOM so it displays cleanly."""
    if not text:
        return text
    s = text.replace("\ufffd", "").replace("\ufeff", "").replace("\ufffc", "")
    while s and ord(s[0]) in (0xFEFF, 0xFFFE, 0xFFFF):
        s = s[1:]
    while s and ord(s[-1]) in (0xFEFF, 0xFFFD, 0xFFFE, 0xFFFF):
        s = s[:-1]
    return s.strip()


def _clean_attachment_name(name: str) -> str:
    """Strip leading/trailing junk from attachment names so they display cleanly."""
    if not name:
        return name
    s = name.replace("\ufffd", "").replace("\ufeff", "").replace("\ufffc", "")
    return s.strip()


# ── Session state for recent chats and pending selection ──
if "recent_chats" not in st.session_state:
    st.session_state.recent_chats = []
if "pending_chat" not in st.session_state:
    st.session_state.pending_chat = None

# ── Sidebar: Backup & Chat Selection ──
st.sidebar.title("💬 SMSExtractor")
st.sidebar.markdown("---")

# Discover backups
backups = list_backups()
if not backups:
    st.error(
        "**No completed backups found.**\n\n"
        "Make sure you have a completed iPhone backup in:\n"
        "`~/Library/Application Support/MobileSync/Backup/`"
    )
    st.stop()

# Process pending_chat to determine backup selection
backup_idx = st.session_state.get("backup_select", len(backups) - 1)
if st.session_state.pending_chat:
    pending_path, pending_chat_id, _ = st.session_state.pending_chat
    for i, b in enumerate(backups):
        if str(b) == pending_path:
            backup_idx = i
            break
    st.session_state.backup_select = backup_idx

# Backup selector
backup_labels = []
for b in backups:
    encrypted = is_backup_encrypted(b)
    label = f"{b.name} {'🔒' if encrypted else '🔓'}"
    backup_labels.append(label)

selected_idx = st.sidebar.selectbox(
    "📱 Select Backup",
    range(len(backups)),
    format_func=lambda i: backup_labels[i],
    index=min(backup_idx, len(backups) - 1),
    key="backup_select",
)

backup_path = str(backups[selected_idx])
backup_encrypted = is_backup_encrypted(backups[selected_idx])

# Password input for encrypted backups
passphrase = None
if backup_encrypted:
    st.sidebar.markdown("🔒 **Encrypted backup** — password required")
    passphrase = st.sidebar.text_input(
        "Backup Password",
        type="password",
        placeholder="Enter your iTunes/Finder backup password",
        key="backup_password",
    )
    if not passphrase:
        st.info(
            "**This backup is encrypted.** Enter your backup password in the sidebar to continue.\n\n"
            "This is the password you set in Finder or iTunes when enabling encrypted backups."
        )
        st.stop()


@st.cache_resource(show_spinner="Decrypting and opening backup...")
def load_backup(backup_path: str, passphrase: str = ""):
    return open_backup(Path(backup_path), passphrase=passphrase or None)


@st.cache_data(show_spinner="Loading conversations...")
def load_chats(backup_path: str, passphrase: str = ""):
    backup = load_backup(backup_path, passphrase)
    return list_chats(backup)


try:
    backup = load_backup(backup_path, passphrase or "")
    chats = load_chats(backup_path, passphrase or "")
except Exception as e:
    st.error(f"**Failed to open backup:** {e}")
    st.stop()

# Cache status indicator for encrypted backups
if backup_encrypted:
    st.sidebar.caption("Backup decrypted and cached")

# Device info in sidebar
with st.sidebar.expander("📋 Device Info", expanded=False):
    di = backup.device_info
    st.text(f"Device:  {di.device_name or 'N/A'}")
    st.text(f"Phone:   {di.phone_number or 'N/A'}")
    st.text(f"iOS:     {di.ios_version or 'N/A'}")
    st.text(f"UDID:    {di.udid or 'N/A'}")
    st.text(f"Backup:  {di.backup_date or 'N/A'}")
    st.caption(f"DB SHA-256: `{backup.sms_db_sha256[:24]}...`")
    if st.button("Clear cache", key="clear_cache"):
        load_backup.clear()
        load_chats.clear()
        load_messages.clear()
        st.rerun()

st.sidebar.markdown("---")

# Chat selector
if not chats:
    st.warning("No conversations found in this backup.")
    st.stop()

# Process pending_chat to find chat_idx (now that we have chats)
chat_idx = st.session_state.get("chat_select", 0)
pending_was_applied = False
if st.session_state.pending_chat:
    pending_path, pending_chat_id, _ = st.session_state.pending_chat
    if pending_path == backup_path:
        for i, c in enumerate(chats):
            if c.chat_id == pending_chat_id:
                chat_idx = i
                break
        else:
            st.toast("Chat no longer found in backup")
        st.session_state.pending_chat = None
        pending_was_applied = True
        st.session_state.chat_select = chat_idx
    else:
        chat_idx = st.session_state.get("chat_select", 0)

chat_options = []
for c in chats:
    label = c.display_name or c.chat_identifier
    chat_type = "👥" if c.is_group else "👤"
    chat_options.append(f"{chat_type} {label}")

# Recent conversations section
if st.session_state.recent_chats:
    st.sidebar.subheader("Recent")
    for r in st.session_state.recent_chats[:10]:
        label = r["display_name"]
        if r["backup_path"] != backup_path:
            label = f"{r['display_name']} ({Path(r['backup_path']).name})"
        if st.sidebar.button(
            label,
            key=f"recent_{r['backup_path']}_{r['chat_id']}",
            use_container_width=True,
        ):
            st.session_state.pending_chat = (r["backup_path"], r["chat_id"], r["display_name"])
            if r["backup_path"] != backup_path:
                for i, b in enumerate(backups):
                    if str(b) == r["backup_path"]:
                        st.session_state.backup_select = i
                        break
            st.rerun()
    st.sidebar.markdown("---")

selected_chat_idx = st.sidebar.selectbox(
    "💬 Select Conversation",
    range(len(chats)),
    format_func=lambda i: chat_options[i],
    index=min(chat_idx, len(chats) - 1),
    key="chat_select",
)

st.sidebar.markdown("---")

# Date filters
st.sidebar.subheader("📅 Date Range (optional)")
col_from, col_to = st.sidebar.columns(2)
date_from = col_from.date_input("From", value=None, key="date_from")
date_to = col_to.date_input("To", value=None, key="date_to")

# Interpret user-selected dates as local time, then convert to UTC for querying
_local_tz = datetime.now().astimezone().tzinfo
date_from_dt = datetime(date_from.year, date_from.month, date_from.day, tzinfo=_local_tz).astimezone(timezone.utc) if date_from else None
date_to_dt = datetime(date_to.year, date_to.month, date_to.day, 23, 59, 59, tzinfo=_local_tz).astimezone(timezone.utc) if date_to else None

st.sidebar.markdown("---")

# ── Load messages ──
selected_chat = chats[selected_chat_idx]


@st.cache_data(show_spinner="Loading messages...")
def load_messages(backup_path: str, passphrase: str, chat_id: int, df: str, dt: str):
    bk = load_backup(backup_path, passphrase)
    _tz = datetime.now().astimezone().tzinfo
    d_from = datetime.strptime(df, "%Y-%m-%d").replace(tzinfo=_tz).astimezone(timezone.utc) if df else None
    d_to = datetime.strptime(dt, "%Y-%m-%d").replace(hour=23, minute=59, second=59, tzinfo=_tz).astimezone(timezone.utc) if dt else None
    return get_messages(bk, chat_id=chat_id, date_from=d_from, date_to=d_to)


df_str = date_from.isoformat() if date_from else ""
dt_str = date_to.isoformat() if date_to else ""
chat_info, messages = load_messages(backup_path, passphrase or "", selected_chat.chat_id, df_str, dt_str)

# Add to recent chats (dedupe, max 10)
entry = {
    "backup_path": backup_path,
    "chat_id": selected_chat.chat_id,
    "display_name": chat_info.display_name or chat_info.chat_identifier,
}
recent = st.session_state.recent_chats
recent = [r for r in recent if (r["backup_path"], r["chat_id"]) != (entry["backup_path"], entry["chat_id"])]
recent.insert(0, entry)
st.session_state.recent_chats = recent[:10]

# ── Main area: Header ──
title = chat_info.display_name or chat_info.chat_identifier
st.title(f"💬 {title}")

# Stats row
cols = st.columns(4)
with cols[0]:
    st.markdown(f'<div class="cover-stat"><h3>{len(messages)}</h3><p>Messages</p></div>', unsafe_allow_html=True)
with cols[1]:
    sent = sum(1 for m in messages if m.is_from_me)
    st.markdown(f'<div class="cover-stat"><h3>{sent}</h3><p>Sent</p></div>', unsafe_allow_html=True)
with cols[2]:
    received = len(messages) - sent
    st.markdown(f'<div class="cover-stat"><h3>{received}</h3><p>Received</p></div>', unsafe_allow_html=True)
with cols[3]:
    att_count = sum(len(m.attachments) for m in messages)
    st.markdown(f'<div class="cover-stat"><h3>{att_count}</h3><p>Attachments</p></div>', unsafe_allow_html=True)

st.markdown("**Participants:** " + ", ".join(chat_info.participants))

# ── Export button ──
st.sidebar.subheader("📄 Export PDF")

if st.sidebar.button("🔽 Generate PDF", type="primary", use_container_width=True):
    try:
        progress_bar = st.progress(0, text="Starting PDF generation…")
        status_text = st.empty()

        def _update_progress(frac, msg):
            progress_bar.progress(min(frac, 1.0), text=msg)

        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
            tmp_path = Path(tmp.name)

        _update_progress(0.05, f"Generating PDF for {len(messages)} messages…")

        render_pdf(
            chat_info=chat_info,
            messages=messages,
            device_info=backup.device_info,
            db_sha256=backup.sms_db_sha256,
            output_path=tmp_path,
            date_from=df_str,
            date_to=dt_str,
            progress_cb=_update_progress,
        )

        _update_progress(0.95, "Reading generated PDF…")

        with open(tmp_path, "rb") as f:
            pdf_bytes = f.read()

        _update_progress(1.0, "Done!")
        progress_bar.empty()

        safe_name = "".join(c if c.isalnum() or c in "._-+" else "_" for c in chat_info.chat_identifier)
        filename = f"{safe_name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf"

        st.sidebar.download_button(
            label="⬇️ Download PDF",
            data=pdf_bytes,
            file_name=filename,
            mime="application/pdf",
            use_container_width=True,
        )
        st.sidebar.success(
            f"PDF ready! ({len(pdf_bytes) / 1024:.0f} KB) · "
            f"{len(messages)} messages exported"
        )
    except Exception as e:
        import traceback
        progress_bar.empty() if 'progress_bar' in dir() else None
        st.sidebar.error(f"PDF generation failed: {e}")
        st.error(
            f"**PDF generation failed**\n\n"
            f"```\n{traceback.format_exc()}\n```"
        )

# ── Message display ──
st.markdown("---")

if not messages:
    st.info("No messages found for the selected criteria.")
    st.stop()


@st.fragment
def _render_messages(messages: list):
    """Render messages in a fragment so page changes only rerun this block, not the full app."""
    PAGE_SIZE = 50
    total_pages = max(1, (len(messages) + PAGE_SIZE - 1) // PAGE_SIZE)
    if total_pages > 1:
        page = st.slider("Page", 1, total_pages, total_pages, key="msg_page",
                         help=f"{PAGE_SIZE} messages per page · {len(messages)} total")
    else:
        page = 1
    page_start = (page - 1) * PAGE_SIZE
    page_end = min(page_start + PAGE_SIZE, len(messages))
    page_messages = messages[page_start:page_end]

    if total_pages > 1:
        st.caption(f"Showing messages {page_start + 1}–{page_end} of {len(messages)}")

    # Render messages as chat bubbles — batched into a single HTML block
    # to avoid hundreds of individual st.markdown() calls that flood the WebSocket.
    all_html_parts = []
    last_date = ""
    for msg in page_messages:
        msg_date = _format_date(msg.timestamp)
        if msg_date != last_date:
            last_date = msg_date
            all_html_parts.append(f'<div class="date-sep">── {msg_date} ──</div>')

        # Build bubble HTML
        css_class = "msg-sent" if msg.is_from_me else "msg-received"
        meta_class = "msg-meta msg-meta-sent" if msg.is_from_me else "msg-meta"

        # Sender label for group chats
        if msg.is_group and not msg.is_from_me:
            all_html_parts.append(f'<div class="msg-sender">{_html_mod.escape(_ui_safe(msg.sender))}</div>')

        # Bubble content
        bubble_content = ""

        # Subject (SMS)
        if msg.subject:
            bubble_content += f'<div style="font-size:0.8em;opacity:0.9;margin-bottom:4px;">Subject: {_html_mod.escape(_ui_safe(msg.subject))}</div>'

        # Attachments
        for att in msg.attachments:
            if att.is_image and att.base64_data:
                bubble_content += f'<img src="data:{att.mime_type};base64,{att.base64_data}" style="max-width:100%;max-height:200px;border-radius:8px;margin-bottom:4px;display:block;">'
            else:
                err = f'<div style="font-size:0.75em;color:#c00;margin-top:2px;">{_html_mod.escape(_ui_safe(att.error_note))}</div>' if att.error_note else ""
                bubble_content += f'<div style="font-size:0.8em;background:#f5f5f5;border:1px solid #ddd;border-radius:6px;padding:4px 8px;margin:2px 0;color:#555;">📎 {_html_mod.escape(_clean_attachment_name(att.transfer_name))} ({att.mime_type}, {att.total_bytes / 1024:.1f} KB){err}</div>'

        # Text
        if msg.text:
            safe_text = _html_mod.escape(_ui_safe(msg.text)).replace("\n", "<br>")
            bubble_content += safe_text
        elif not msg.attachments:
            bubble_content += '<em style="opacity:0.6;">[No content]</em>'

        all_html_parts.append(f'<div class="{css_class}">{bubble_content}</div>')

        # Reactions
        active_reactions = [r for r in msg.reactions if r.reaction_type < 3000]
        if active_reactions:
            rxn_html = ""
            align = "text-align:right;" if msg.is_from_me else ""
            for rxn in active_reactions:
                who = "Me" if rxn.is_from_me else rxn.sender
                rxn_html += f'<span class="reaction-badge">{_ui_safe(rxn.emoji)} {_html_mod.escape(_ui_safe(who))}</span>'
            all_html_parts.append(f'<div style="margin:0 0 2px;{align}">{rxn_html}</div>')

        # Metadata
        ts = _format_ts(msg.timestamp)
        meta_parts = [ts]
        if msg.is_from_me:
            if msg.date_delivered:
                meta_parts.append(f"Delivered {_format_ts_short(msg.date_delivered)}")
            if msg.date_read:
                meta_parts.append(f"Read {_format_ts_short(msg.date_read)}")
        meta_parts.append(msg.service)
        meta_str = " · ".join(meta_parts)
        all_html_parts.append(f'<div class="{meta_class}">{meta_str}<br><span style="font-size:0.8em;color:#ccc;">{msg.guid}</span></div>')

    # Single render call for all messages
    st.markdown("".join(all_html_parts), unsafe_allow_html=True)


_render_messages(messages)
