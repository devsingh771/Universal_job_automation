#!/usr/bin/env python3
"""
email_outreach.py - Automated cold email outreach to extracted HR, hiring manager,
and employee contacts in company_contacts.csv.

Supports review mode (saves previews in applications/outreach/) and auto mode
(sends personalized emails with optional resume attachment via Gmail API or SMTP).
"""

import argparse
import html
import mimetypes
import os
import smtplib
import sys
import time
from datetime import datetime
from email.encoders import encode_base64
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from dotenv import load_dotenv

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.config_loader import (
    CONTACTS_CSV_PATH,
    ENV_PATH,
    OUTREACH_DIR,
    PLACEHOLDER_EMAILS,
    PLACEHOLDER_PASSWORDS,
    find_resume_file,
    load_pipeline_config,
    load_profile,
)
from scripts.contact_extractor import IGNORED_EMAIL_DOMAINS, IGNORED_EMAIL_PREFIXES
from scripts.linkedin_outreach import (
    _enrich_missing_job_info,
    _load_contacts_rows,
    _safe_filename,
    _save_contacts_rows,
    render_message_template,
)

load_dotenv(ENV_PATH)

try:
    from scripts.gmail_client import TOKEN_FILE, send_email_api
except ImportError:
    TOKEN_FILE = BASE_DIR / "token.json"
    send_email_api = None


def _is_sendable_email(email_addr: str) -> bool:
    em = (email_addr or "").strip().lower()
    if not em or "@" not in em or " " in em:
        return False
    local, domain = em.split("@", 1)
    if not local or "." not in domain:
        return False
    if local.startswith(IGNORED_EMAIL_PREFIXES) or domain in IGNORED_EMAIL_DOMAINS:
        return False
    return True


def _has_email_sent(row: dict) -> bool:
    status_l = (row.get("Outreach Status") or "").strip().lower()
    notes_l = (row.get("Notes") or "").strip().lower()
    return "email sent" in status_l or "email sent:" in notes_l


def _matches_email_category(contact_cat: str, category_filter: str, allowed_categories: list[str]) -> bool:
    cat_l = (contact_cat or "").strip().lower()
    if category_filter == "hr":
        return cat_l in ("hr", "hiring manager")
    if category_filter == "employee":
        return cat_l == "employee"
    if category_filter == "company":
        return cat_l in ("company contact", "hr")
    if allowed_categories:
        allowed_l = {c.strip().lower() for c in allowed_categories}
        return cat_l in allowed_l
    return True


def _select_email_templates(contact: dict, email_cfg: dict) -> tuple[str, str]:
    templates = email_cfg.get("templates", {})
    cat_l = (contact.get("Contact Category") or "").strip().lower()
    if cat_l in ("hr", "hiring manager"):
        subj = templates.get("hr_email_subject") or "Application for {job_role} at {company} — {candidate_name}"
        body = templates.get("hr_email_body") or ""
    elif cat_l == "employee":
        subj = templates.get("employee_email_subject") or "Quick question / referral for {job_role} at {company}"
        body = templates.get("employee_email_body") or ""
    else:
        subj = templates.get("company_email_subject") or "Application for {job_role} at {company} — {candidate_name}"
        body = templates.get("company_email_body") or templates.get("hr_email_body") or ""
    return subj, body


def _text_to_html(text_body: str) -> str:
    paragraphs = []
    for block in (text_body or "").strip().split("\n\n"):
        lines_html = "<br>".join(html.escape(ln.strip()) for ln in block.splitlines() if ln.strip())
        if lines_html:
            paragraphs.append(f"<p style='margin:0 0 12px;line-height:1.55;color:#1e293b;'>{lines_html}</p>")
    inner = "".join(paragraphs)
    return (
        "<!DOCTYPE html><html><body style='font-family:-apple-system,BlinkMacSystemFont,"
        "\"Segoe UI\",Roboto,Arial,sans-serif;font-size:14px;color:#1e293b;'>"
        f"<div style='max-width:640px;'>{inner}</div></body></html>"
    )


def _resolve_gmail_sender(cfg: dict) -> tuple[str, str]:
    cand = cfg.get("candidate", {})
    env_user = (os.getenv("GMAIL_USER") or "").strip()
    if env_user in PLACEHOLDER_EMAILS:
        env_user = ""

    sender = (cand.get("gmail_sender") or "").strip()
    if sender in PLACEHOLDER_EMAILS:
        sender = env_user
    if not sender:
        sender = env_user

    app_pw = (os.getenv("GMAIL_APP_PASSWORD") or "").strip()
    if app_pw in PLACEHOLDER_PASSWORDS:
        app_pw = ""
    return sender, app_pw


def _send_via_smtp(
    sender: str,
    app_pw: str,
    sender_name: str,
    to_email: str,
    subject: str,
    text_body: str,
    html_body: str,
    attachments: list[Path] | None = None,
) -> bool:
    if not sender or not app_pw:
        return False

    valid_attachments = [Path(p) for p in (attachments or []) if p and Path(p).is_file()]
    alt_part = MIMEMultipart("alternative")
    alt_part.attach(MIMEText(text_body, "plain", "utf-8"))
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

    display_from = f"{sender_name} <{sender}>" if sender_name else sender
    msg["From"] = display_from
    msg["To"] = to_email
    msg["Subject"] = subject

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as server:
        server.login(sender, app_pw)
        server.send_message(msg)
    return True


def _dispatch_email(
    cfg: dict,
    profile: dict,
    to_email: str,
    subject: str,
    text_body: str,
    attachments: list[Path] | None = None,
) -> bool:
    html_body = _text_to_html(text_body)
    sender, app_pw = _resolve_gmail_sender(cfg)
    sender_name = (profile.get("name") or cfg.get("candidate", {}).get("report_owner_name") or "").strip()

    if send_email_api and TOKEN_FILE.exists():
        try:
            if send_email_api(
                to_email=to_email,
                subject=subject,
                text_body=text_body,
                html_body=html_body,
                from_email=sender or None,
                attachments=attachments,
            ):
                return True
        except Exception as e:
            print(f"    [!] Gmail REST API send failed: {e}")

    if not sender or not app_pw:
        print("    [!] Gmail credentials missing (.env GMAIL_USER / GMAIL_APP_PASSWORD or token.json).")
        return False

    try:
        return _send_via_smtp(
            sender=sender,
            app_pw=app_pw,
            sender_name=sender_name,
            to_email=to_email,
            subject=subject,
            text_body=text_body,
            html_body=html_body,
            attachments=attachments,
        )
    except Exception as e:
        print(f"    [!] SMTP send failed for {to_email}: {e}")
        return False


def _record_email_outcome(row: dict, outcome: str, to_email: str, subject: str, body: str, today_str: str) -> None:
    prev_status = (row.get("Outreach Status") or "").strip()
    if outcome == "Email Sent":
        if not prev_status or prev_status in ("Extracted", "Email Previewed", "Connection Previewed"):
            row["Outreach Status"] = "Email Sent"
        elif "email sent" not in prev_status.lower():
            row["Outreach Status"] = f"{prev_status} + Email Sent"
        note_tag = f"Email Sent: {to_email} ({today_str})"
        prev_notes = (row.get("Notes") or "").strip()
        if note_tag.lower() not in prev_notes.lower():
            row["Notes"] = f"{prev_notes} | {note_tag}".strip(" |")
    elif not prev_status or prev_status == "Extracted":
        row["Outreach Status"] = outcome

    row["Last Action Date"] = today_str
    if not (row.get("Message Used") or "").strip():
        row["Message Used"] = f"Subject: {subject}\n\n{body}"


def run_email_outreach(
    mode: str | None = None,
    category: str = "all",
    company: str | None = None,
    limit: int | None = None,
    attach_resume: bool | None = None,
) -> dict:
    """Send or preview personalized outreach emails to extracted contacts in company_contacts.csv."""
    profile = load_profile()
    cfg = load_pipeline_config()
    email_cfg = cfg.get("email_outreach", {})

    eff_mode = mode or email_cfg.get("mode", "review")
    max_emails = limit if limit is not None else int(email_cfg.get("max_emails_per_run", 10))
    delay_sec = int(email_cfg.get("delay_between_emails_seconds", 4))
    allowed_cats = email_cfg.get("target_categories", ["HR", "Hiring Manager", "Employee", "Company Contact"])
    should_attach = email_cfg.get("attach_resume", True) if attach_resume is None else attach_resume

    rows = _load_contacts_rows()
    if not rows:
        print(f"[i] No contacts found in {CONTACTS_CSV_PATH.name}. Run: python scripts/contact_extractor.py")
        return {"sent": 0, "previewed": 0, "skipped": 0, "failed": 0}

    _enrich_missing_job_info(rows)

    resume_path = find_resume_file(profile) if should_attach else None
    attachments = [resume_path] if resume_path else []

    already_emailed = {
        (row.get("Email") or "").strip().lower()
        for row in rows
        if _has_email_sent(row) and (row.get("Email") or "").strip()
    }

    candidates = []
    seen_emails = set(already_emailed)
    for idx, row in enumerate(rows):
        em = (row.get("Email") or "").strip()
        if not _is_sendable_email(em):
            continue
        em_l = em.lower()
        if em_l in seen_emails:
            continue
        if company and company.strip().lower() not in (row.get("Company") or "").strip().lower():
            continue
        if not _matches_email_category(row.get("Contact Category", ""), category, allowed_cats):
            continue
        if _has_email_sent(row):
            continue
        seen_emails.add(em_l)
        candidates.append((idx, row))

    if not candidates:
        print("[i] No eligible contact emails pending outreach.")
        return {"sent": 0, "previewed": 0, "skipped": 0, "failed": 0}

    if eff_mode == "auto":
        sender, app_pw = _resolve_gmail_sender(cfg)
        has_api = bool(send_email_api and TOKEN_FILE.exists())
        if not has_api and (not sender or not app_pw):
            print("[!] Gmail credentials missing (.env GMAIL_USER / GMAIL_APP_PASSWORD or token.json). Skipping email outreach.")
            return {"sent": 0, "previewed": 0, "skipped": len(candidates), "failed": 0}

    print(f"\n{'='*60}")
    print(f" Email Outreach Automation [Mode: {eff_mode.upper()}]")
    print(f" Eligible emails: {len(candidates)} (Cap: {max_emails}, Resume attached: {'Yes' if attachments else 'No'})")
    print(f"{'='*60}\n")

    OUTREACH_DIR.mkdir(parents=True, exist_ok=True)
    stats = {"sent": 0, "previewed": 0, "skipped": 0, "failed": 0}
    today_str = datetime.now().strftime("%Y-%m-%d")

    for n_idx, (row_idx, contact) in enumerate(candidates, 1):
        if (stats["sent"] + stats["previewed"]) >= max_emails:
            print("[i] Reached configured email outreach cap for this run.")
            break

        to_email = contact["Email"].strip()
        comp_name = contact.get("Company", "Company")
        c_name = contact.get("Contact Name", "Contact")
        c_cat = contact.get("Contact Category", "Contact")

        subj_tmpl, body_tmpl = _select_email_templates(contact, email_cfg)
        subject = render_message_template(subj_tmpl, contact, profile)
        body = render_message_template(body_tmpl, contact, profile)

        print(f"[{n_idx}/{len(candidates)}] {c_name} ({c_cat}) @ {comp_name} -> {to_email}")

        if eff_mode == "review":
            base_name = f"{_safe_filename(comp_name)}_{_safe_filename(c_name)}"
            preview_path = OUTREACH_DIR / f"{base_name}_email_review.txt"
            preview_content = (
                f"To: {to_email}\n"
                f"Subject: {subject}\n"
                f"Attachment: {resume_path.name if resume_path else 'None'}\n"
                f"{'-'*60}\n{body}\n"
            )
            preview_path.write_text(preview_content, encoding="utf-8")
            print(f"    [*] Email review preview saved: {preview_path}")
            _record_email_outcome(rows[row_idx], "Email Previewed", to_email, subject, body, today_str)
            _save_contacts_rows(rows)
            stats["previewed"] += 1
            continue

        ok = _dispatch_email(
            cfg=cfg,
            profile=profile,
            to_email=to_email,
            subject=subject,
            text_body=body,
            attachments=attachments,
        )
        if ok:
            print(f"    [+] Email sent to {to_email}" + (f" (attached {resume_path.name})" if resume_path else ""))
            _record_email_outcome(rows[row_idx], "Email Sent", to_email, subject, body, today_str)
            _save_contacts_rows(rows)
            stats["sent"] += 1
            time.sleep(delay_sec)
        else:
            stats["failed"] += 1

    print(
        f"\n[+] Email outreach finished: {stats['sent']} sent, "
        f"{stats['previewed']} previewed, {stats['skipped']} skipped, {stats['failed']} failed."
    )
    return stats


def main():
    cfg = load_pipeline_config()
    email_cfg = cfg.get("email_outreach", {})

    parser = argparse.ArgumentParser(
        description="Send or preview personalized outreach emails to extracted HR & employee contacts."
    )
    parser.add_argument(
        "--mode",
        choices=["review", "auto"],
        default=email_cfg.get("mode", "review"),
        help="review (save draft previews) or auto (send emails via Gmail)",
    )
    parser.add_argument(
        "--category",
        choices=["all", "hr", "employee", "company"],
        default="all",
        help="Filter contacts by category",
    )
    parser.add_argument("--company", default=None, help="Filter contacts by company name")
    parser.add_argument("--limit", type=int, default=None, help="Override max emails per run")
    parser.add_argument("--no-resume", action="store_true", help="Do not attach resume PDF/DOCX")
    args = parser.parse_args()

    run_email_outreach(
        mode=args.mode,
        category=args.category,
        company=args.company,
        limit=args.limit,
        attach_resume=False if args.no_resume else None,
    )


if __name__ == "__main__":
    main()
