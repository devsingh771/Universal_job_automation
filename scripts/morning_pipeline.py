#!/usr/bin/env python3
"""
morning_pipeline.py - Dynamic on-demand job search, apply, status check, and email report pipeline.
All settings (recipient, sender, track, mode, platforms, strategy) are loaded dynamically
from pipeline_config.json, user_profile.json, and .env (no hardcoded personal values or cron locks).
"""

import argparse
import csv
import json
import os
import smtplib
import socket
import subprocess
import sys
import time
from datetime import datetime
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
    ENV_PATH,
    SESSIONS_DIR,
    TRACKER_PATH,
    load_pipeline_config,
    load_profile,
)

load_dotenv(ENV_PATH)

try:
    from scripts.gmail_client import send_email_api
except ImportError:
    send_email_api = None

SEARCH_CACHE_PATH = BASE_DIR / "multi_platform_search.json"


def wait_for_internet(max_wait_seconds=60):
    if max_wait_seconds <= 0:
        return True
    print("[*] Verifying internet connectivity...")
    start = time.time()
    while time.time() - start < max_wait_seconds:
        try:
            socket.create_connection(("8.8.8.8", 53), timeout=3)
            print("[+] Internet connection active.")
            return True
        except OSError:
            time.sleep(3)
    print("[!] Warning: Proceeding without confirmed DNS connectivity.")
    return False


def run_command_logged(cmd, description):
    print(f"\n>>> Running: {description}")
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(cmd, cwd=str(BASE_DIR), capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    output = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    print(output)
    return output


def generate_status_report(profile: dict, cfg: dict, status_out: str, track: str, run_activity: dict):
    now_str = datetime.now().strftime("%d %b %Y, %I:%M %p")
    cand = cfg.get("candidate", {})
    search_cfg = cfg.get("search", {})
    owner_name = cand.get("report_owner_name") or profile.get("name", "Candidate")
    recipient = cand.get("report_recipient") or profile.get("email", "")

    scraped_jobs = run_activity.get("scraped_jobs", [])
    applied_jobs = run_activity.get("applied_jobs", [])
    ready_jobs = run_activity.get("ready_jobs", [])

    total_applied = 0
    total_ready = 0
    total_external = 0
    if TRACKER_PATH.exists():
        with open(TRACKER_PATH, "r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                st = (r.get("Status") or "").strip()
                if st == "Applied":
                    total_applied += 1
                elif "Ready" in st or "External" in st:
                    total_ready += 1
                    if "External" in st:
                        total_external += 1

    locs = ", ".join(search_cfg.get("target_locations") or profile.get("target_locations") or ["Any"])
    exp = profile.get("total_experience_years", 0)
    curr_ctc = profile.get("current_ctc_lpa", 0)
    exp_ctc = profile.get("expected_ctc_lpa", 0)
    notice = profile.get("notice_period_days", 0)

    applied_lines = "\n".join(
        f"• {j.get('Company')} — {j.get('Role')} ({j.get('Platform')})" for j in applied_jobs
    ) or "None in this run."

    ready_lines = "\n".join(
        f"• {j.get('company')} — {j.get('role')} ({j.get('platform')}, {j.get('fitness')}) -> {j.get('url')}"
        for j in ready_jobs
    ) or "None pending in this run."

    text_body = f"""JOB APPLICATION PIPELINE REPORT [{track.upper()} TRACK] — {now_str}
================================================================================

Hi {owner_name},

Here is your pipeline summary for track: {track.upper()} ({now_str}):

• Newly Scraped in This Run: {len(scraped_jobs)}
• Auto-Applied in This Run: {len(applied_jobs)}
• Queued (Ready to Apply) in This Run: {len(ready_jobs)}
• Cumulative Applied: {total_applied} | Cumulative Pending: {total_ready} (External: {total_external})

Profile & Strategy:
• Experience: {exp} Yrs | Current CTC: {curr_ctc} LPA | Expected CTC: {exp_ctc} LPA | Notice: {notice} Days
• Target Locations: {locs}

Applied in This Run:
{applied_lines}

Pending / Queue Links:
{ready_lines}

Status Check Output:
{status_out.strip()}
"""

    applied_rows_html = "".join(
        f"<tr><td style='padding:8px;border-bottom:1px solid #e2e8f0'><b>{j.get('Company')}</b></td>"
        f"<td style='padding:8px;border-bottom:1px solid #e2e8f0'>{j.get('Role')}</td>"
        f"<td style='padding:8px;border-bottom:1px solid #e2e8f0'>{j.get('Platform')}</td></tr>"
        for j in applied_jobs
    ) or "<tr><td colspan='3' style='padding:10px;color:#64748b'>No applications submitted in this run.</td></tr>"

    ready_rows_html = "".join(
        f"<tr><td style='padding:8px;border-bottom:1px solid #e2e8f0'><b>{j.get('company')}</b></td>"
        f"<td style='padding:8px;border-bottom:1px solid #e2e8f0'>{j.get('role')}</td>"
        f"<td style='padding:8px;border-bottom:1px solid #e2e8f0'>{j.get('platform')}</td>"
        f"<td style='padding:8px;border-bottom:1px solid #e2e8f0'><a href='{j.get('url')}'>Apply Link</a></td></tr>"
        for j in ready_jobs
    ) or "<tr><td colspan='4' style='padding:10px;color:#64748b'>No pending queued jobs from this run.</td></tr>"

    html_body = f"""
    <html>
    <body style="font-family:Arial,sans-serif;color:#1e293b;background:#f8fafc;padding:20px;">
      <div style="max-width:720px;margin:auto;background:#fff;border-radius:8px;padding:24px;border:1px solid #e2e8f0;">
        <h2 style="margin-top:0;color:#0f172a;">Job Application Pipeline Report [{track.upper()}]</h2>
        <p style="color:#475569;">Hi {owner_name}, summary for <strong>{now_str}</strong></p>
        <p><strong>Scraped:</strong> {len(scraped_jobs)} &bull; <strong>Applied This Run:</strong> {len(applied_jobs)} &bull; <strong>Total Applied:</strong> {total_applied} &bull; <strong>Total Pending:</strong> {total_ready}</p>
        <p style="font-size:13px;color:#475569;"><strong>Strategy:</strong> {locs} | {exp} Yrs Exp | Expected {exp_ctc} LPA</p>
        <h3>Applied in This Run</h3>
        <table style="width:100%;border-collapse:collapse;font-size:13px;">{applied_rows_html}</table>
        <h3>Queued / Ready to Apply</h3>
        <table style="width:100%;border-collapse:collapse;font-size:13px;">{ready_rows_html}</table>
        <p style="font-size:12px;color:#94a3b8;margin-top:20px;">Generated for {owner_name} ({recipient})</p>
      </div>
    </body>
    </html>
    """
    return text_body, html_body


def send_email_report(cfg: dict, text_body: str, html_body: str, track: str):
    cand = cfg.get("candidate", {})
    recipient = cand.get("report_recipient")
    sender = cand.get("gmail_sender") or os.getenv("GMAIL_USER")
    app_pw = os.getenv("GMAIL_APP_PASSWORD")

    if not recipient:
        print("[!] No report_recipient configured in pipeline_config.json or user_profile.json. Skipping email.")
        return False

    print(f"\n[*] Sending pipeline summary report ({track.upper()}) to {recipient}...")
    subject = f"[{track.upper()}] Job Application Pipeline Report — {datetime.now().strftime('%d %b %Y')}"

    if send_email_api:
        try:
            if send_email_api(to_email=recipient, subject=subject, text_body=text_body, html_body=html_body, from_email=sender):
                return True
        except Exception as e:
            print(f"[!] Gmail REST API send failed: {e}")

    if not sender or not app_pw or app_pw.strip() == "your_16_digit_app_password":
        print("[!] Gmail credentials missing (.env GMAIL_USER / GMAIL_APP_PASSWORD or token.json). Skipping email dispatch.")
        return False

    msg = MIMEMultipart("alternative")
    msg["From"] = f"Job-Skill Assistant <{sender}>"
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.attach(MIMEText(text_body, "plain"))
    msg.attach(MIMEText(html_body, "html"))

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=15) as server:
            server.login(sender, app_pw)
            server.send_message(msg)
        print(f"[+] Email report delivered via SMTP to {recipient}!")
        return True
    except Exception as e:
        print(f"[!] Failed to deliver email via SMTP: {e}")
        return False


def run_pipeline(track: str, mode: str):
    profile = load_profile()
    cfg = load_pipeline_config()
    pipe_cfg = cfg.get("pipeline", {})

    wait_for_internet(int(pipe_cfg.get("wait_for_internet_seconds", 60)))
    py_bin = sys.executable

    applied_urls_before = set()
    if TRACKER_PATH.exists():
        with open(TRACKER_PATH, "r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if (r.get("Status") or "").strip() == "Applied":
                    applied_urls_before.add((r.get("Job URL") or r.get("URL") or "").strip())

    if SEARCH_CACHE_PATH.exists():
        try:
            SEARCH_CACHE_PATH.unlink()
        except Exception:
            pass

    # 1. Search
    run_command_logged([py_bin, "scripts/multi_search.py", "--track", track], f"1. Multi-Platform Search ({track.upper()})")

    scraped_this_run = []
    if SEARCH_CACHE_PATH.exists():
        try:
            scraped_this_run = json.loads(SEARCH_CACHE_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass

    # 2. Apply on configured auto_apply_platforms
    auto_platforms = [p.lower() for p in pipe_cfg.get("auto_apply_platforms", ["naukri", "linkedin"])]
    for plat in auto_platforms:
        session_file = SESSIONS_DIR / f"{plat}_state.json"
        if not session_file.exists():
            print(f"[i] Skipping auto-apply for {plat}: {session_file.name} not found. Run setup_auth.py --platform {plat}.")
            continue
        run_command_logged(
            [py_bin, "scripts/apply_engine.py", "--platform", plat, "--mode", mode, "--track", track],
            f"2. Apply {plat.title()} ({mode}, {track.upper()})",
        )

    # 3. Check Status & Gmail Outcomes
    status_out = run_command_logged([py_bin, "scripts/check_gmail.py"], "3. Check Application Status & Inboxes")

    applied_this_run = []
    ready_this_run = []
    tracker_map = {}
    if TRACKER_PATH.exists():
        with open(TRACKER_PATH, "r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                u = (r.get("Job URL") or r.get("URL") or "").strip()
                if u:
                    tracker_map[u] = r
                if (r.get("Status") or "").strip() == "Applied" and u not in applied_urls_before:
                    applied_this_run.append(r)

    for sj in scraped_this_run:
        s_url = (sj.get("url") or "").strip()
        t_row = tracker_map.get(s_url, {})
        st = (t_row.get("Status") or "").strip()
        if st != "Applied":
            ready_this_run.append({
                "company": sj.get("company", "Company"),
                "role": sj.get("role", "Software Engineer"),
                "platform": sj.get("platform", "Job"),
                "location": sj.get("location", ""),
                "fitness": sj.get("fitness", "70% Fit"),
                "url": s_url,
                "status": st or "Ready to Apply",
            })

    run_activity = {
        "scraped_jobs": scraped_this_run,
        "applied_jobs": applied_this_run,
        "ready_jobs": ready_this_run,
    }

    # 4. Email Report (if enabled in pipeline_config.json)
    if pipe_cfg.get("send_email_report", True):
        text_rep, html_rep = generate_status_report(profile, cfg, status_out, track, run_activity)
        send_email_report(cfg, text_rep, html_rep, track)

    print(f"\n[+] Pipeline execution complete ({track.upper()}).")


def main():
    cfg = load_pipeline_config()
    pipe_cfg = cfg.get("pipeline", {})

    parser = argparse.ArgumentParser(description="On-demand dynamic job search, apply, and reporting pipeline.")
    parser.add_argument("--track", choices=["swe", "testing", "all"], default=pipe_cfg.get("default_track", "swe"))
    parser.add_argument("--mode", choices=["auto", "review"], default=pipe_cfg.get("apply_mode", "auto"))
    args = parser.parse_args()

    print(f"\n{'='*60}")
    print(f" Running Dynamic Job Pipeline [Track: {args.track.upper()} | Mode: {args.mode}]")
    print(f" Started: {datetime.now().strftime('%d %b %Y, %I:%M %p')}")
    print(f"{'='*60}")

    run_pipeline(track=args.track, mode=args.mode)


if __name__ == "__main__":
    main()
