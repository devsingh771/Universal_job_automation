#!/usr/bin/env python3
"""
check_gmail.py - Automated status & outcome detector.
Scans:
1. Instahyre Candidate Portal (Activity & Recruiter Inbox)
2. Gmail Inbox (REST API or IMAP across configured emails for companies in job_tracker.csv)
"""

import csv
import imaplib
import json
import os
import re
import sys
from datetime import datetime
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
    ENV_PATH,
    PLACEHOLDER_EMAILS,
    PLACEHOLDER_PASSWORDS,
    SESSIONS_DIR,
    TRACKER_PATH,
    load_pipeline_config,
)

load_dotenv(ENV_PATH)


def _pick_first_valid(candidates, placeholders):
    for val in candidates:
        cleaned = (val or "").strip()
        if cleaned and cleaned not in placeholders:
            return cleaned
    return ""


def get_gmail_accounts(cfg: dict):
    accounts = []
    user1 = _pick_first_valid(
        [os.getenv("GMAIL_USER"), os.getenv("GMAIL_EMAIL"), cfg["candidate"].get("gmail_sender")],
        PLACEHOLDER_EMAILS,
    )
    pass1 = _pick_first_valid([os.getenv("GMAIL_APP_PASSWORD")], PLACEHOLDER_PASSWORDS)
    if user1 and pass1:
        accounts.append({"email": user1, "password": pass1})

    user2 = _pick_first_valid(
        [os.getenv("GMAIL_USER_2"), cfg["candidate"].get("secondary_gmail")],
        PLACEHOLDER_EMAILS,
    )
    pass2 = _pick_first_valid([os.getenv("GMAIL_APP_PASSWORD_2")], PLACEHOLDER_PASSWORDS)
    if user2 and pass2:
        if not any(acc["email"] == user2 for acc in accounts):
            accounts.append({"email": user2, "password": pass2})
    return accounts


def get_watch_terms(cfg: dict) -> list:
    scanner_cfg = cfg.get("gmail_scanner", {})
    terms = []
    seen = set()

    if scanner_cfg.get("scan_from_tracker", True) and TRACKER_PATH.exists():
        max_companies = int(scanner_cfg.get("max_companies_to_scan", 25))
        with open(TRACKER_PATH, "r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                comp = (r.get("Company") or "").strip()
                if comp and comp.lower() not in ("company", "unknown", "employer") and comp.lower() not in seen:
                    seen.add(comp.lower())
                    terms.append(comp)
                    if len(terms) >= max_companies:
                        break

    for kw in scanner_cfg.get("extra_watch_keywords", []):
        kw_s = str(kw).strip()
        if kw_s and kw_s.lower() not in seen:
            seen.add(kw_s.lower())
            terms.append(kw_s)

    return terms


def check_instahyre_status():
    instahyre_session = SESSIONS_DIR / "instahyre_state.json"
    if not instahyre_session.exists():
        return []

    print("[*] Checking Instahyre candidate portal (Activity & Inbox)...")
    updates = []
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
            )
            with open(instahyre_session, "r", encoding="utf-8") as f:
                state = json.load(f)
            context = browser.new_context(
                storage_state=state,
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
            )
            page = context.new_page()

            page.goto("https://www.instahyre.com/candidate/activity/", wait_until="networkidle", timeout=30000)
            body_text = page.locator("body").inner_text()

            contacted_match = re.search(r"Contacted\s*\((\d+)\)", body_text)
            viewed_match = re.search(r"Viewed\s*\((\d+)\)", body_text)
            not_shortlisted_match = re.search(r"Not Shortlisted\s*\((\d+)\)", body_text)

            contacted = int(contacted_match.group(1)) if contacted_match else 0
            viewed = int(viewed_match.group(1)) if viewed_match else 0
            not_shortlisted = int(not_shortlisted_match.group(1)) if not_shortlisted_match else 0

            print(f"[✓] Instahyre Portal Stats: Viewed: {viewed} | Contacted: {contacted} | Not Shortlisted: {not_shortlisted}")

            page.goto("https://www.instahyre.com/candidate/inbox/", wait_until="networkidle", timeout=30000)
            inbox_text = page.locator("body").inner_text()
            unread_match = re.search(r"Unread\s*\((\d+)\)", inbox_text)
            unread = int(unread_match.group(1)) if unread_match else 0
            print(f"[✓] Instahyre Recruiter Inbox: {unread} unread conversation(s)")

            browser.close()
    except Exception as e:
        print(f"[!] Instahyre portal check error: {e}")

    return updates


def scan_gmail_inboxes(cfg: dict):
    watch_terms = get_watch_terms(cfg)
    if not watch_terms:
        print("[i] No companies or watch keywords to scan yet.")
        return

    accounts = get_gmail_accounts(cfg)

    try:
        from scripts.gmail_client import TOKEN_FILE, get_authenticated_email, search_messages_api
    except ImportError:
        TOKEN_FILE = BASE_DIR / "token.json"
        search_messages_api = None
        get_authenticated_email = lambda: None

    if search_messages_api and TOKEN_FILE.exists():
        active_email = get_authenticated_email()
        if active_email:
            print(f"\n[*] Scanning Gmail mailbox ({active_email}) via Google REST API (HTTPS Port 443)...")
            found_any = False
            for comp in watch_terms:
                msgs = search_messages_api(f'subject:"{comp}"', max_results=3)
                if msgs:
                    found_any = True
                    print(f"    [✓] Found {len(msgs)} update(s) regarding '{comp}':")
                    for m in msgs:
                        print(f"        • From: {m['from']} | Subject: {m['subject']} ({m['date']})")
            if not found_any:
                print("    [i] No new interview/application outcome emails found in primary mailbox.")
    elif not accounts:
        print("[i] Gmail not configured yet. Add GMAIL_USER & GMAIL_APP_PASSWORD to .env, or run: python scripts/setup_auth.py --platform gmail")

    if not accounts:
        return

    for acc in accounts:
        email_addr = acc["email"]
        app_pw = acc["password"]
        if not app_pw:
            continue
        print(f"\n[*] Checking IMAP for {email_addr}...")
        try:
            mail = imaplib.IMAP4_SSL("imap.gmail.com", port=993, timeout=15)
            mail.login(email_addr, app_pw)
            mail.select("inbox")
            print(f"[✓] Gmail IMAP authenticated for {email_addr}.")

            for comp in watch_terms:
                try:
                    safe_comp = comp.replace('"', "")
                    status, msg_ids = mail.search(None, f'(SUBJECT "{safe_comp}")')
                    if status == "OK" and msg_ids[0]:
                        ids = msg_ids[0].split()
                        print(f"    [!] Found {len(ids)} update(s) from/about '{comp}' in {email_addr}")
                except Exception:
                    pass

            mail.logout()
        except Exception as e:
            print(f"[i] Gmail IMAP note for {email_addr}: {e}")


def display_pending_jobs():
    if not TRACKER_PATH.exists():
        print("[!] No job tracker found at job_tracker.csv")
        return

    ready_jobs = []
    total_applied = 0
    total_ready = 0

    with open(TRACKER_PATH, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for r in reader:
            status = (r.get("Status") or "").strip()
            if status == "Applied":
                total_applied += 1
            elif "Ready" in status or "External" in status:
                total_ready += 1
                ready_jobs.append(r)

    print(f"\n{'='*75}")
    print(f" PENDING JOBS QUEUE (Ready to Apply: {total_ready} | Applied: {total_applied})")
    print(f"{'='*75}\n")

    if not ready_jobs:
        print("No pending jobs awaiting application right now.\n")
        return

    print(f"{'#':<3} | {'Company':<22} | {'Role':<28} | {'Platform':<10} | {'Fit':<7} | {'Status':<15}")
    print("-" * 95)
    for idx, job in enumerate(ready_jobs, 1):
        comp = (job.get("Company") or "Unknown")[:22]
        role = (job.get("Role") or "Unknown")[:28]
        plat = (job.get("Platform") or "N/A")[:10]
        fit = job.get("Fitness Score") or "N/A"
        st = "External ATS" if "External" in (job.get("Status") or "") else "Ready"
        url = job.get("Job URL") or job.get("URL") or "N/A"
        print(f"{idx:<3} | {comp:<22} | {role:<28} | {plat:<10} | {fit:<7} | {st:<15}")
        print(f"    -> Apply Link: {url}")
        print("-" * 95)


def main():
    print(f"\n{'='*60}")
    print(f" Application Status & Outcome Scanner — {datetime.now().strftime('%d %b %Y, %I:%M %p')}")
    print(f"{'='*60}\n")

    cfg = load_pipeline_config()
    check_instahyre_status()
    scan_gmail_inboxes(cfg)
    display_pending_jobs()

    print("\n[✓] Status check complete.")


if __name__ == "__main__":
    main()
