#!/usr/bin/env python3
"""
gmail_client.py - Gmail REST API integration over HTTPS (Port 443).
Communicates directly with Google's HTTPS endpoints (https://gmail.googleapis.com).
"""

import base64
import mimetypes
import sys
from email.encoders import encode_base64
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.config_loader import load_pipeline_config

CREDENTIALS_FILE = BASE_DIR / "credentials.json"
TOKEN_FILE = BASE_DIR / "token.json"

SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
]


def get_gmail_service(interactive=True):
    """
    Returns an authorized Gmail API service instance.
    Loads existing credentials from token.json or initiates OAuth2 login flow.
    """
    creds = None

    if TOKEN_FILE.exists():
        try:
            creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
        except Exception as e:
            print(f"[!] Warning reading existing token.json: {e}")
            creds = None

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                print("[*] Refreshing expired Gmail API OAuth token...")
                creds.refresh(Request())
                with open(TOKEN_FILE, "w", encoding="utf-8") as token:
                    token.write(creds.to_json())
                print("[✓] Gmail token refreshed successfully.")
            except Exception as e:
                print(f"[!] Token refresh failed: {e}. Re-authenticating...")
                creds = None

        if not creds:
            if not CREDENTIALS_FILE.exists():
                print(f"[!] credentials.json not found at {CREDENTIALS_FILE}")
                print("    Either place your Google OAuth Desktop credentials.json in the project root,")
                print("    or configure GMAIL_USER and GMAIL_APP_PASSWORD in .env instead.")
                return None

            if not interactive:
                print("[!] Gmail API not authenticated and interactive login is disabled.")
                return None

            cfg = load_pipeline_config()
            hint_email = cfg["candidate"].get("gmail_sender") or cfg["candidate"].get("report_recipient") or "your Gmail account"

            print(f"\n{'='*60}")
            print(" Gmail API One-Time Authentication")
            print(f"{'='*60}")
            print("A browser window will open asking you to sign into Google.")
            print(f"Please sign in with: {hint_email}")
            print("Grant access to send pipeline reports and read outcome notifications.")
            print(f"{'='*60}\n")

            flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_FILE), SCOPES)
            creds = flow.run_local_server(port=0)

            with open(TOKEN_FILE, "w", encoding="utf-8") as token:
                token.write(creds.to_json())
            print(f"[✓] Authentication successful! Saved OAuth credentials to {TOKEN_FILE.name}")

    service = build("gmail", "v1", credentials=creds)
    return service


def get_authenticated_email():
    """Returns the email address of the currently authenticated Gmail API user."""
    try:
        service = get_gmail_service(interactive=False)
        if service:
            profile = service.users().getProfile(userId="me").execute()
            return profile.get("emailAddress")
    except Exception:
        pass
    return None


def send_email_api(
    to_email: str,
    subject: str,
    text_body: str,
    html_body: str = None,
    from_email: str = None,
    attachments: list[Path] | None = None,
) -> bool:
    """Sends an email using Gmail REST API over HTTPS (Port 443), with optional file attachments."""
    try:
        service = get_gmail_service(interactive=False)
        if not service:
            print("[!] Cannot send email: Gmail API service unavailable (not authenticated).")
            return False

        sender = from_email or get_authenticated_email()

        valid_attachments = [Path(p) for p in (attachments or []) if p and Path(p).is_file()]
        alt_part = MIMEMultipart("alternative")
        alt_part.attach(MIMEText(text_body, "plain", "utf-8"))
        if html_body:
            alt_part.attach(MIMEText(html_body, "html", "utf-8"))

        if valid_attachments:
            msg = MIMEMultipart("mixed")
            msg.attach(alt_part)
            for file_path in valid_attachments:
                ctype, _ = mimetypes.guess_type(str(file_path))
                maintype, subtype = (ctype.split("/", 1) if ctype and "/" in ctype else ("application", "octet-stream"))
                part = MIMEBase(maintype, subtype)
                part.set_payload(file_path.read_bytes())
                encode_base64(part)
                part.add_header("Content-Disposition", "attachment", filename=file_path.name)
                msg.attach(part)
        else:
            msg = alt_part

        msg["To"] = to_email
        msg["Subject"] = subject
        if sender:
            msg["From"] = f"Job-Skill Assistant <{sender}>"

        raw_message = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
        send_payload = {"raw": raw_message}

        res = service.users().messages().send(userId="me", body=send_payload).execute()
        print(f"[✓] Email report delivered via Gmail REST API (Message ID: {res.get('id')})")
        return True
    except Exception as e:
        print(f"[!] Gmail API send error: {e}")
        return False


def search_messages_api(query: str, max_results: int = 5):
    """Searches Gmail inbox over HTTPS API and returns matching subject/sender snippets."""
    try:
        service = get_gmail_service(interactive=False)
        if not service:
            return []

        results = service.users().messages().list(userId="me", q=query, maxResults=max_results).execute()
        messages = results.get("messages", [])
        parsed_results = []

        for msg_ref in messages:
            msg_detail = service.users().messages().get(
                userId="me", id=msg_ref["id"], format="metadata",
                metadataHeaders=["Subject", "From", "Date"]
            ).execute()

            headers = msg_detail.get("payload", {}).get("headers", [])
            subj = next((h["value"] for h in headers if h["name"] == "Subject"), "No Subject")
            sender = next((h["value"] for h in headers if h["name"] == "From"), "Unknown Sender")
            date = next((h["value"] for h in headers if h["name"] == "Date"), "")
            snippet = msg_detail.get("snippet", "")

            parsed_results.append({
                "id": msg_ref["id"],
                "subject": subj,
                "from": sender,
                "date": date,
                "snippet": snippet,
            })

        return parsed_results
    except Exception as e:
        print(f"[!] Gmail API search error: {e}")
        return []
