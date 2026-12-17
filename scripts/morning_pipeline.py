#!/usr/bin/env python3
"""
morning_pipeline.py - Dynamic on-demand job search, apply, status check, and email report pipeline.
All settings (recipient, sender, track, mode, platforms, strategy) are loaded dynamically
from pipeline_config.json, user_profile.json, and .env (no hardcoded personal values or cron locks).
"""

import argparse
import csv
import html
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
    CONTACTS_CSV_PATH,
    ENV_PATH,
    PLACEHOLDER_EMAILS,
    PLACEHOLDER_PASSWORDS,
    SESSIONS_DIR,
    TRACKER_PATH,
    load_pipeline_config,
    load_profile,
)
from scripts.target_companies import (
    load_target_companies,
    match_target_company,
    normalize_company_name,
)

load_dotenv(ENV_PATH)

try:
    from scripts.gmail_client import TOKEN_FILE, send_email_api
except ImportError:
    TOKEN_FILE = BASE_DIR / "token.json"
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
    print(f"\n>>> Running: {description}", flush=True)
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    lines = []
    proc = subprocess.Popen(
        cmd,
        cwd=str(BASE_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        env=env,
    )
    if proc.stdout:
        for line in proc.stdout:
            print(line, end="", flush=True)
            lines.append(line)
    proc.wait()
    return "".join(lines)


def _esc(val) -> str:
    return html.escape(str(val or ""), quote=True)


def _safe_http_url(url: str) -> str:
    u = (url or "").strip()
    if u.startswith(("http://", "https://")):
        return html.escape(u, quote=True)
    return ""


def _badge_html(text: str, bg: str = "#e2e8f0", fg: str = "#334155") -> str:
    return (
        f"<span style=\"display:inline-block;padding:3px 9px;border-radius:999px;"
        f"font-size:11px;font-weight:600;line-height:1.4;background:{bg};color:{fg};"
        f"white-space:nowrap;\">{_esc(text)}</span>"
    )


def _category_badge(category: str) -> str:
    cat_l = (category or "").strip().lower()
    if cat_l == "hr":
        return _badge_html("HR", "#dbeafe", "#1d4ed8")
    if cat_l == "hiring manager":
        return _badge_html("Hiring Manager", "#ede9fe", "#6d28d9")
    if cat_l == "employee":
        return _badge_html("Employee", "#f1f5f9", "#334155")
    return _badge_html(category or "Contact", "#f1f5f9", "#475569")


def _status_badge(status: str) -> str:
    st = (status or "Extracted").strip()
    st_l = st.lower()
    if "sent" in st_l or st_l == "applied" or st_l == "connected":
        return _badge_html(st, "#dcfce7", "#15803d")
    if "preview" in st_l or "pending" in st_l:
        return _badge_html(st, "#fef3c7", "#b45309")
    if "fail" in st_l:
        return _badge_html(st, "#fee2e2", "#b91c1c")
    return _badge_html(st, "#e2e8f0", "#334155")


def _fitness_badge(fitness: str) -> str:
    raw = (fitness or "").strip()
    if not raw:
        return _badge_html("Match", "#f1f5f9", "#475569")
    digits = "".join(ch for ch in raw if ch.isdigit())
    score = int(digits) if digits else 0
    if score >= 80:
        return _badge_html(raw, "#dcfce7", "#15803d")
    if score >= 65:
        return _badge_html(raw, "#dbeafe", "#1d4ed8")
    return _badge_html(raw, "#fef3c7", "#b45309")


def _kpi_card_html(
    label: str,
    value: str | int,
    subtext: str = "",
    accent: str = "#0f172a",
    width: str = "20%",
) -> str:
    sub_html = (
        f"<div style=\"font-size:11px;color:#64748b;margin-top:3px;\">{_esc(subtext)}</div>"
        if subtext
        else ""
    )
    return (
        f"<td style=\"width:{width};padding:4px;vertical-align:top;\">"
        "<div style=\"background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:12px 10px;text-align:center;\">"
        f"<div style=\"font-size:22px;font-weight:700;color:{accent};line-height:1.15;\">{_esc(value)}</div>"
        f"<div style=\"font-size:11px;font-weight:600;color:#475569;text-transform:uppercase;letter-spacing:0.4px;margin-top:5px;\">{_esc(label)}</div>"
        f"{sub_html}"
        "</div>"
        "</td>"
    )


def _match_contacts_for_job(
    job_company: str,
    job_url: str,
    matched_name: str,
    extracted_contacts: list[dict],
    target_entries: list[dict],
) -> list[dict]:
    """Return prioritized HR/Hiring Manager contacts linked to a job post or its company."""
    j_url = (job_url or "").strip().rstrip("/")
    j_norm = normalize_company_name(job_company, strip_suffixes=True) or normalize_company_name(
        job_company, strip_suffixes=False
    )
    m_norm = normalize_company_name(matched_name, strip_suffixes=True) or normalize_company_name(
        matched_name, strip_suffixes=False
    )

    matched: list[dict] = []
    seen = set()
    for c in extracted_contacts or []:
        c_url = (c.get("Job URL") or "").strip().rstrip("/")
        c_comp = (c.get("Company") or "").strip()
        c_norm = normalize_company_name(c_comp, strip_suffixes=True) or normalize_company_name(
            c_comp, strip_suffixes=False
        )
        c_match = match_target_company(c_comp, target_entries) if c_comp else None

        url_hit = bool(j_url and c_url and j_url == c_url)
        comp_hit = bool(j_norm and c_norm and (j_norm == c_norm or (m_norm and m_norm == c_norm)))
        target_hit = bool(c_match and matched_name and c_match["matched_name"].lower() == matched_name.lower())
        if not (url_hit or comp_hit or target_hit):
            continue

        dedup_key = (
            (c.get("LinkedIn URL") or "").strip().lower().rstrip("/"),
            (c.get("Email") or "").strip().lower(),
            (c.get("Phone") or "").strip(),
            (c.get("Contact Name") or "").strip().lower(),
        )
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        matched.append(c)

    cat_rank = {"hr": 0, "hiring manager": 1, "company contact": 2, "employee": 3}

    def _sort_key(c: dict):
        cat = (c.get("Contact Category") or "").strip().lower()
        rank = cat_rank.get(cat, 4)
        has_direct = 0 if (c.get("Email") or c.get("Phone") or c.get("LinkedIn URL")) else 1
        c_url = (c.get("Job URL") or "").strip().rstrip("/")
        exact_url = 0 if (j_url and c_url == j_url) else 1
        return (rank, exact_url, has_direct, (c.get("Contact Name") or "").lower())

    matched.sort(key=_sort_key)
    hr_only = [
        c for c in matched
        if (c.get("Contact Category") or "").strip().lower() in ("hr", "hiring manager", "company contact")
    ]
    if hr_only:
        return hr_only[:5]
    return matched[:3]


def build_target_company_highlights(
    jobs: list[dict],
    tracker_map: dict | None,
    extracted_contacts: list[dict],
    target_entries: list[dict] | None = None,
) -> list[dict]:
    """Identify search jobs from delhi_ncr_qa_companies.md and attach HR contacts for each job post."""
    entries = target_entries if target_entries is not None else load_target_companies()
    if not entries or not jobs:
        return []

    t_map = tracker_map or {}
    highlights: list[dict] = []
    seen_urls: set[str] = set()

    for sj in jobs:
        comp = (sj.get("company") or sj.get("Company") or "").strip()
        if not comp:
            continue
        m = match_target_company(comp, entries)
        if not m:
            continue
        s_url = (sj.get("url") or sj.get("Job URL") or sj.get("URL") or "").strip()
        dedup_k = s_url or f"{comp.lower()}|{(sj.get('role') or sj.get('Role') or '').lower()}"
        if dedup_k in seen_urls:
            continue
        seen_urls.add(dedup_k)

        t_row = t_map.get(s_url, {})
        st = (t_row.get("Status") or sj.get("status") or sj.get("Status") or "Ready to Apply").strip()
        hr_contacts = _match_contacts_for_job(
            job_company=comp,
            job_url=s_url,
            matched_name=m["matched_name"],
            extracted_contacts=extracted_contacts,
            target_entries=entries,
        )
        highlights.append({
            "company": comp,
            "matched_name": m["matched_name"],
            "section": m.get("section", ""),
            "role": (sj.get("role") or sj.get("Role") or "QA Engineer").strip(),
            "platform": (sj.get("platform") or sj.get("Platform") or "Job").strip(),
            "location": (sj.get("location") or sj.get("Location") or "").strip(),
            "fitness": (sj.get("fitness") or sj.get("Fitness Score") or "").strip(),
            "url": s_url,
            "status": st,
            "hr_contacts": hr_contacts,
        })

    return highlights


def print_target_company_highlights(highlights: list[dict]) -> None:
    """Print highlighted Delhi NCR QA list matches and their HR contacts to console."""
    print(f"\n{'='*70}")
    print(f" [★] DELHI NCR QA LIST MATCHES IN MULTI-JOB SEARCH ({len(highlights)})")
    print(f"{'='*70}")
    if not highlights:
        print("  No companies from delhi_ncr_qa_companies.md matched in this search run.")
        return

    for idx, item in enumerate(highlights, 1):
        alias_note = (
            f" [Matched List: {item['matched_name']}]"
            if item["matched_name"].lower() != item["company"].lower()
            else ""
        )
        print(
            f"\n  [{idx}] ★ {item['company']}{alias_note} — {item['role']} "
            f"({item['platform']} | {item['location'] or 'Delhi NCR'} | {item['status']})"
        )
        if item.get("url"):
            print(f"      Job Post : {item['url']}")
        hrs = item.get("hr_contacts") or []
        if hrs:
            for c in hrs:
                parts = [f"{c.get('Contact Name', 'HR Contact')} ({c.get('Contact Category', 'HR')})"]
                if c.get("Contact Title"):
                    parts.append(c["Contact Title"])
                if c.get("Email"):
                    parts.append(f"Email: {c['Email']}")
                if c.get("Phone"):
                    parts.append(f"Phone: {c['Phone']}")
                if c.get("LinkedIn URL"):
                    parts.append(f"LinkedIn: {c['LinkedIn URL']}")
                print("      HR Contact: " + " | ".join(parts))
        else:
            print("      HR Contact: Not found on posting / company lookup yet.")


def generate_status_report(profile: dict, cfg: dict, status_out: str, track: str, run_activity: dict):
    now_str = datetime.now().strftime("%d %b %Y, %I:%M %p")
    cand = cfg.get("candidate", {})
    search_cfg = cfg.get("search", {})
    owner_name = cand.get("report_owner_name") or profile.get("name", "Candidate")
    recipient = cand.get("report_recipient") or profile.get("email", "")

    scraped_jobs = run_activity.get("scraped_jobs", [])
    applied_jobs = run_activity.get("applied_jobs", [])
    ready_jobs = run_activity.get("ready_jobs", [])
    extracted_contacts = run_activity.get("extracted_contacts", [])
    target_entries = load_target_companies()

    if "target_highlights" in run_activity:
        target_highlights = run_activity.get("target_highlights") or []
    else:
        combined_for_highlights = list(scraped_jobs) + list(ready_jobs) + list(applied_jobs)
        target_highlights = build_target_company_highlights(
            combined_for_highlights,
            tracker_map=None,
            extracted_contacts=extracted_contacts,
            target_entries=target_entries,
        )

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

    def _is_target_comp(comp_name: str) -> bool:
        return bool(match_target_company(comp_name, target_entries))

    applied_lines = "\n".join(
        f"• {'[★ NCR QA LIST] ' if _is_target_comp(j.get('Company', '')) else ''}"
        f"{j.get('Company')} — {j.get('Role')} ({j.get('Platform')})"
        for j in applied_jobs
    ) or "None in this run."

    ready_lines = "\n".join(
        f"• {'[★ NCR QA LIST] ' if _is_target_comp(j.get('company', '')) else ''}"
        f"{j.get('company')} — {j.get('role')} ({j.get('platform')}, {j.get('fitness')}) -> {j.get('url')}"
        for j in ready_jobs
    ) or "None pending in this run."

    highlight_blocks = []
    for h in target_highlights:
        alias_suffix = (
            f" [List: {h['matched_name']}]"
            if h.get("matched_name") and h["matched_name"].lower() != h["company"].lower()
            else ""
        )
        block_lines = [
            f"★ {h['company']}{alias_suffix} — {h['role']} ({h['platform']}, {h.get('location') or 'Delhi NCR'}, {h['status']})",
            f"  Job URL: {h.get('url') or '-'}",
        ]
        hrs = h.get("hr_contacts") or []
        if hrs:
            for c in hrs:
                hr_info = (
                    f"  HR Contact: {c.get('Contact Name')} ({c.get('Contact Category')})"
                    f" | Title: {c.get('Contact Title') or '-'}"
                    f" | Email: {c.get('Email') or '-'}"
                    f" | Phone: {c.get('Phone') or '-'}"
                    f" | LinkedIn: {c.get('LinkedIn URL') or '-'}"
                )
                block_lines.append(hr_info)
        else:
            block_lines.append("  HR Contact: Not found on posting / company lookup yet.")
        highlight_blocks.append("\n".join(block_lines))
    highlight_lines = "\n".join(highlight_blocks) or "No matches from delhi_ncr_qa_companies.md in this run."

    contact_lines = "\n".join(
        f"• {'[★ NCR QA LIST] ' if _is_target_comp(c.get('Company', '')) else ''}"
        f"{c.get('Company')} | {c.get('Contact Name')} ({c.get('Contact Category')}) "
        f"| Email: {c.get('Email') or '-'} | Phone: {c.get('Phone') or '-'} | Status: {c.get('Outreach Status') or 'Extracted'}"
        for c in extracted_contacts[:15]
    ) or "No contacts extracted yet."

    text_body = f"""JOB APPLICATION PIPELINE REPORT [{track.upper()} TRACK] — {now_str}
================================================================================

Hi {owner_name},

Here is your pipeline summary for track: {track.upper()} ({now_str}):

• Newly Scraped in This Run: {len(scraped_jobs)}
• Delhi NCR QA List Matches: {len(target_highlights)}
• Auto-Applied in This Run: {len(applied_jobs)}
• Queued (Ready to Apply) in This Run: {len(ready_jobs)}
• Extracted HR/Employee Contacts Tracked: {len(extracted_contacts)}
• Cumulative Applied: {total_applied} | Cumulative Pending: {total_ready} (External: {total_external})

Profile & Strategy:
• Experience: {exp} Yrs | Current CTC: {curr_ctc} LPA | Expected CTC: {exp_ctc} LPA | Notice: {notice} Days
• Target Locations: {locs}

★ Target Delhi NCR QA Companies & HR Contacts ({len(target_highlights)}):
{highlight_lines}

Applied in This Run:
{applied_lines}

Pending / Queue Links:
{ready_lines}

Extracted HR & Employee Contacts:
{contact_lines}

Status Check Output:
{status_out.strip()}
"""

    th_style = (
        "padding:10px 12px;text-align:left;font-size:11px;font-weight:700;"
        "color:#475569;text-transform:uppercase;letter-spacing:0.4px;"
        "background:#f8fafc;border-bottom:2px solid #e2e8f0;"
    )

    highlight_rows = []
    for h in target_highlights:
        safe_url = _safe_http_url(h.get("url", ""))
        action_html = (
            f"<a href='{safe_url}' style='display:inline-block;padding:5px 10px;background:#b45309;"
            "color:#ffffff;text-decoration:none;border-radius:6px;font-size:11px;font-weight:600;white-space:nowrap;'>"
            "Job Post &rarr;</a>"
            if safe_url
            else "<span style='color:#94a3b8;font-size:11px;'>No URL</span>"
        )
        alias_sub = (
            f"<div style='font-size:11px;color:#92400e;margin-top:2px;'>List: {_esc(h['matched_name'])}</div>"
            if h.get("matched_name") and h["matched_name"].lower() != h["company"].lower()
            else ""
        )
        loc_txt = (h.get("location") or "").strip()
        role_sub = f"<div style='font-size:11px;color:#64748b;margin-top:2px;'>{_esc(loc_txt)} &bull; {_esc(h.get('platform'))}</div>"
        hrs = h.get("hr_contacts") or []
        if hrs:
            hr_items_html = []
            for c in hrs:
                c_email = (c.get("Email") or "").strip()
                c_phone = (c.get("Phone") or "").strip()
                c_li = _safe_http_url(c.get("LinkedIn URL", ""))
                c_title = (c.get("Contact Title") or "").strip()
                links = []
                if c_email:
                    links.append(f"<a href='mailto:{_esc(c_email)}' style='color:#2563eb;text-decoration:none;'>{_esc(c_email)}</a>")
                if c_phone:
                    tel_clean = "".join(ch for ch in c_phone if ch.isdigit() or ch == "+")
                    links.append(f"<a href='tel:{_esc(tel_clean)}' style='color:#334155;text-decoration:none;'>{_esc(c_phone)}</a>")
                if c_li:
                    links.append(f"<a href='{c_li}' style='color:#0a66c2;text-decoration:none;font-weight:600;'>LinkedIn &nearr;</a>")
                links_html = " &bull; ".join(links) if links else "<span style='color:#94a3b8;'>No direct contact info</span>"
                title_part = f" <span style='color:#64748b;'>({_esc(c_title)})</span>" if c_title else ""
                hr_items_html.append(
                    "<div style='margin-bottom:6px;'>"
                    f"{_category_badge(c.get('Contact Category', 'HR'))} "
                    f"<strong style='color:#0f172a;'>{_esc(c.get('Contact Name'))}</strong>{title_part}"
                    f"<div style='font-size:11px;margin-top:2px;'>{links_html}</div>"
                    "</div>"
                )
            hr_cell_html = "".join(hr_items_html)
        else:
            hr_cell_html = "<span style='color:#92400e;font-size:12px;'>No HR contact found on posting/lookup yet</span>"

        highlight_rows.append(
            "<tr style='background:#fffbeb;'>"
            f"<td style='padding:11px 12px;border-bottom:1px solid #fde68a;vertical-align:top;'>"
            f"<div style='font-weight:700;color:#92400e;'>{_esc(h['company'])}</div>"
            f"<div style='margin-top:4px;'>{_badge_html('★ NCR QA List', '#fef3c7', '#b45309')}</div>"
            f"{alias_sub}</td>"
            f"<td style='padding:11px 12px;border-bottom:1px solid #fde68a;color:#0f172a;vertical-align:top;'>"
            f"<div style='font-weight:600;'>{_esc(h['role'])}</div>{role_sub}"
            f"<div style='margin-top:4px;'>{_status_badge(h['status'])}</div></td>"
            f"<td style='padding:11px 12px;border-bottom:1px solid #fde68a;font-size:12px;vertical-align:top;'>{hr_cell_html}</td>"
            f"<td style='padding:11px 12px;border-bottom:1px solid #fde68a;text-align:right;vertical-align:top;'>{action_html}</td>"
            "</tr>"
        )
    highlight_rows_html = "".join(highlight_rows) or (
        "<tr><td colspan='4' style='padding:14px 12px;text-align:center;color:#64748b;font-size:13px;'>"
        "No jobs matched companies in <code>delhi_ncr_qa_companies.md</code> during this search run."
        "</td></tr>"
    )

    applied_rows = []
    for idx, j in enumerate(applied_jobs):
        is_target = _is_target_comp(j.get("Company", ""))
        row_bg = "#fffbeb" if is_target else ("#ffffff" if idx % 2 == 0 else "#f8fafc")
        target_badge = f"<div>{_badge_html('★ NCR QA List', '#fef3c7', '#b45309')}</div>" if is_target else ""
        applied_rows.append(
            f"<tr style='background:{row_bg};'>"
            f"<td style='padding:11px 12px;border-bottom:1px solid #e2e8f0;font-weight:600;color:#0f172a;'>{_esc(j.get('Company'))}{target_badge}</td>"
            f"<td style='padding:11px 12px;border-bottom:1px solid #e2e8f0;color:#334155;'>{_esc(j.get('Role'))}</td>"
            f"<td style='padding:11px 12px;border-bottom:1px solid #e2e8f0;color:#475569;'>{_esc(j.get('Platform'))}</td>"
            f"<td style='padding:11px 12px;border-bottom:1px solid #e2e8f0;text-align:right;'>{_status_badge('Applied')}</td>"
            "</tr>"
        )
    applied_rows_html = "".join(applied_rows) or (
        "<tr><td colspan='4' style='padding:16px 12px;text-align:center;color:#64748b;font-size:13px;'>"
        "No applications auto-submitted during this run."
        "</td></tr>"
    )

    ready_rows = []
    for idx, j in enumerate(ready_jobs):
        is_target = _is_target_comp(j.get("company", ""))
        row_bg = "#fffbeb" if is_target else ("#ffffff" if idx % 2 == 0 else "#f8fafc")
        target_badge = f"<div style='margin-top:3px;'>{_badge_html('★ NCR QA List', '#fef3c7', '#b45309')}</div>" if is_target else ""
        safe_url = _safe_http_url(j.get("url", ""))
        action_html = (
            f"<a href='{safe_url}' style='display:inline-block;padding:6px 12px;background:#2563eb;"
            "color:#ffffff;text-decoration:none;border-radius:6px;font-size:12px;font-weight:600;white-space:nowrap;'>"
            "Apply &rarr;</a>"
            if safe_url
            else "<span style='color:#94a3b8;font-size:12px;'>No URL</span>"
        )
        loc_txt = (j.get("location") or "").strip()
        role_sub = f"<div style='font-size:11px;color:#64748b;margin-top:2px;'>{_esc(loc_txt)}</div>" if loc_txt else ""
        ready_rows.append(
            f"<tr style='background:{row_bg};'>"
            f"<td style='padding:11px 12px;border-bottom:1px solid #e2e8f0;font-weight:600;color:#0f172a;vertical-align:top;'>{_esc(j.get('company'))}{target_badge}</td>"
            f"<td style='padding:11px 12px;border-bottom:1px solid #e2e8f0;color:#334155;vertical-align:top;'>{_esc(j.get('role'))}{role_sub}</td>"
            f"<td style='padding:11px 12px;border-bottom:1px solid #e2e8f0;color:#475569;vertical-align:top;'>{_esc(j.get('platform'))}</td>"
            f"<td style='padding:11px 12px;border-bottom:1px solid #e2e8f0;vertical-align:top;'>{_fitness_badge(j.get('fitness', ''))}</td>"
            f"<td style='padding:11px 12px;border-bottom:1px solid #e2e8f0;text-align:right;vertical-align:top;'>{action_html}</td>"
            "</tr>"
        )
    ready_rows_html = "".join(ready_rows) or (
        "<tr><td colspan='5' style='padding:16px 12px;text-align:center;color:#64748b;font-size:13px;'>"
        "No pending queued jobs from this run."
        "</td></tr>"
    )

    shown_contacts = extracted_contacts[:15]
    contact_rows = []
    for idx, c in enumerate(shown_contacts):
        is_target = _is_target_comp(c.get("Company", ""))
        row_bg = "#fffbeb" if is_target else ("#ffffff" if idx % 2 == 0 else "#f8fafc")
        target_badge = f"<div style='margin-top:3px;'>{_badge_html('★ NCR QA List', '#fef3c7', '#b45309')}</div>" if is_target else ""
        email_val = (c.get("Email") or "").strip()
        phone_val = (c.get("Phone") or "").strip()
        li_val = _safe_http_url(c.get("LinkedIn URL", ""))
        title_val = (c.get("Contact Title") or "").strip()

        reach_parts = []
        if email_val:
            reach_parts.append(
                f"<div><a href='mailto:{_esc(email_val)}' style='color:#2563eb;text-decoration:none;font-weight:500;'>{_esc(email_val)}</a></div>"
            )
        if phone_val:
            tel_clean = "".join(ch for ch in phone_val if ch.isdigit() or ch == "+")
            reach_parts.append(
                f"<div style='margin-top:2px;'><a href='tel:{_esc(tel_clean)}' style='color:#334155;text-decoration:none;'>{_esc(phone_val)}</a></div>"
            )
        if li_val:
            reach_parts.append(
                f"<div style='margin-top:3px;'><a href='{li_val}' style='color:#0a66c2;text-decoration:none;font-size:11px;font-weight:600;'>LinkedIn Profile &nearr;</a></div>"
            )
        reach_html = "".join(reach_parts) or "<span style='color:#94a3b8;'>&mdash;</span>"
        title_html = f"<div style='font-size:11px;color:#64748b;margin-top:2px;'>{_esc(title_val)}</div>" if title_val else ""

        contact_rows.append(
            f"<tr style='background:{row_bg};'>"
            f"<td style='padding:11px 12px;border-bottom:1px solid #e2e8f0;font-weight:600;color:#0f172a;vertical-align:top;'>{_esc(c.get('Company'))}{target_badge}</td>"
            f"<td style='padding:11px 12px;border-bottom:1px solid #e2e8f0;color:#0f172a;vertical-align:top;'>"
            f"<div style='font-weight:600;'>{_esc(c.get('Contact Name'))}</div>{title_html}</td>"
            f"<td style='padding:11px 12px;border-bottom:1px solid #e2e8f0;vertical-align:top;'>{_category_badge(c.get('Contact Category', ''))}</td>"
            f"<td style='padding:11px 12px;border-bottom:1px solid #e2e8f0;font-size:12px;vertical-align:top;'>{reach_html}</td>"
            f"<td style='padding:11px 12px;border-bottom:1px solid #e2e8f0;text-align:right;vertical-align:top;'>{_status_badge(c.get('Outreach Status') or 'Extracted')}</td>"
            "</tr>"
        )
    contact_rows_html = "".join(contact_rows) or (
        "<tr><td colspan='5' style='padding:16px 12px;text-align:center;color:#64748b;font-size:13px;'>"
        "No contacts extracted yet."
        "</td></tr>"
    )
    contacts_more_note = (
        f"<p style='margin:10px 0 0;font-size:12px;color:#64748b;'>Showing top 15 of {len(extracted_contacts)} tracked contacts. Full list saved in <code>company_contacts.csv</code>.</p>"
        if len(extracted_contacts) > 15
        else ""
    )

    cleaned_status_lines = [ln.strip() for ln in (status_out or "").splitlines() if ln.strip()]
    status_preview = "\n".join(cleaned_status_lines[-12:]) if cleaned_status_lines else "No new inbox or portal updates."

    preheader = (
        f"{track.upper()} Track: {len(scraped_jobs)} scraped, {len(target_highlights)} NCR QA targets, "
        f"{len(applied_jobs)} applied, {total_ready} pending, {len(extracted_contacts)} contacts."
    )

    kpi_row_html = (
        _kpi_card_html("Scraped", len(scraped_jobs), "This run", "#2563eb", width="16.66%")
        + _kpi_card_html("NCR Targets", len(target_highlights), "QA list hits", "#b45309", width="16.66%")
        + _kpi_card_html("Applied", len(applied_jobs), "This run", "#16a34a", width="16.66%")
        + _kpi_card_html("Total Applied", total_applied, "All time", "#0f172a", width="16.66%")
        + _kpi_card_html("Pending", total_ready, f"External: {total_external}", "#d97706", width="16.66%")
        + _kpi_card_html("Contacts", len(extracted_contacts), "HR & Team", "#7c3aed", width="16.66%")
    )

    html_body = f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1.0"></head>
<body style="margin:0;padding:0;background:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;color:#1e293b;">
  <div style="display:none;max-height:0;overflow:hidden;opacity:0;color:transparent;">{_esc(preheader)}</div>
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f1f5f9;padding:24px 12px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:740px;background:#ffffff;border-radius:14px;overflow:hidden;border:1px solid #e2e8f0;box-shadow:0 4px 14px rgba(15,23,42,0.06);">
          <!-- Header -->
          <tr>
            <td style="background:#0f172a;padding:24px 28px;color:#ffffff;">
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
                <tr>
                  <td>
                    <span style="display:inline-block;padding:4px 10px;border-radius:999px;background:#1e40af;color:#dbeafe;font-size:11px;font-weight:700;letter-spacing:0.6px;text-transform:uppercase;">{_esc(track.upper())} TRACK</span>
                    <h1 style="margin:10px 0 4px;font-size:21px;font-weight:700;color:#ffffff;line-height:1.25;">Job Application Pipeline Report</h1>
                    <p style="margin:0;font-size:13px;color:#cbd5e1;">Hi {_esc(owner_name)} &bull; Generated {_esc(now_str)}</p>
                  </td>
                </tr>
              </table>
            </td>
          </tr>

          <!-- KPI Cards -->
          <tr>
            <td style="padding:22px 24px 8px;">
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="table-layout:fixed;">
                <tr>{kpi_row_html}</tr>
              </table>
            </td>
          </tr>

          <!-- Strategy Bar -->
          <tr>
            <td style="padding:8px 28px 16px;">
              <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:10px 14px;font-size:12px;color:#475569;">
                <strong style="color:#0f172a;">Target Profile:</strong>
                {_esc(locs)} &nbsp;&bull;&nbsp; {_esc(exp)} Yrs Exp &nbsp;&bull;&nbsp; Current {_esc(curr_ctc)} LPA &rarr; Expected {_esc(exp_ctc)} LPA &nbsp;&bull;&nbsp; Notice {_esc(notice)} Days
              </div>
            </td>
          </tr>

          <!-- Target Delhi NCR QA Companies -->
          <tr>
            <td style="padding:10px 28px 18px;">
              <h2 style="margin:0 0 10px;font-size:15px;font-weight:700;color:#92400e;">&#9733; Highlighted Delhi NCR QA Companies &amp; HR Contacts ({len(target_highlights)})</h2>
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;border:2px solid #f59e0b;border-radius:8px;overflow:hidden;font-size:13px;">
                <thead>
                  <tr>
                    <th style="{th_style}background:#fef3c7;color:#92400e;border-bottom:2px solid #f59e0b;">Company</th>
                    <th style="{th_style}background:#fef3c7;color:#92400e;border-bottom:2px solid #f59e0b;">Job Post &amp; Status</th>
                    <th style="{th_style}background:#fef3c7;color:#92400e;border-bottom:2px solid #f59e0b;">HR Contact(s)</th>
                    <th style="{th_style}background:#fef3c7;color:#92400e;border-bottom:2px solid #f59e0b;text-align:right;">Link</th>
                  </tr>
                </thead>
                <tbody>{highlight_rows_html}</tbody>
              </table>
            </td>
          </tr>

          <!-- Applied in This Run -->
          <tr>
            <td style="padding:10px 28px 18px;">
              <h2 style="margin:0 0 10px;font-size:15px;font-weight:700;color:#0f172a;">Applied in This Run ({len(applied_jobs)})</h2>
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;border:1px solid #e2e8f0;border-radius:8px;overflow:hidden;font-size:13px;">
                <thead>
                  <tr>
                    <th style="{th_style}">Company</th>
                    <th style="{th_style}">Role</th>
                    <th style="{th_style}">Platform</th>
                    <th style="{th_style}text-align:right;">Status</th>
                  </tr>
                </thead>
                <tbody>{applied_rows_html}</tbody>
              </table>
            </td>
          </tr>

          <!-- Queued / Ready to Apply -->
          <tr>
            <td style="padding:6px 28px 18px;">
              <h2 style="margin:0 0 10px;font-size:15px;font-weight:700;color:#0f172a;">Queued / Ready to Apply ({len(ready_jobs)})</h2>
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;border:1px solid #e2e8f0;border-radius:8px;overflow:hidden;font-size:13px;">
                <thead>
                  <tr>
                    <th style="{th_style}">Company</th>
                    <th style="{th_style}">Role</th>
                    <th style="{th_style}">Platform</th>
                    <th style="{th_style}">Fit</th>
                    <th style="{th_style}text-align:right;">Action</th>
                  </tr>
                </thead>
                <tbody>{ready_rows_html}</tbody>
              </table>
            </td>
          </tr>

          <!-- HR & Employee Contacts -->
          <tr>
            <td style="padding:6px 28px 18px;">
              <h2 style="margin:0 0 10px;font-size:15px;font-weight:700;color:#0f172a;">HR &amp; Employee Contacts ({len(extracted_contacts)})</h2>
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;border:1px solid #e2e8f0;border-radius:8px;overflow:hidden;font-size:13px;">
                <thead>
                  <tr>
                    <th style="{th_style}">Company</th>
                    <th style="{th_style}">Contact</th>
                    <th style="{th_style}">Role Type</th>
                    <th style="{th_style}">Reach Out</th>
                    <th style="{th_style}text-align:right;">Outreach</th>
                  </tr>
                </thead>
                <tbody>{contact_rows_html}</tbody>
              </table>
              {contacts_more_note}
            </td>
          </tr>

          <!-- Inbox & Portal Check -->
          <tr>
            <td style="padding:6px 28px 20px;">
              <h2 style="margin:0 0 8px;font-size:15px;font-weight:700;color:#0f172a;">Inbox &amp; Portal Status Check</h2>
              <pre style="margin:0;background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:12px 14px;font-family:Consolas,'Courier New',monospace;font-size:12px;line-height:1.5;color:#334155;white-space:pre-wrap;word-break:break-word;">{_esc(status_preview)}</pre>
            </td>
          </tr>

          <!-- Footer -->
          <tr>
            <td style="background:#f8fafc;border-top:1px solid #e2e8f0;padding:14px 28px;font-size:12px;color:#64748b;text-align:center;">
              Job-Skill Assistant &bull; Generated for {_esc(owner_name)} ({_esc(recipient)})
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""
    return text_body, html_body


def send_email_report(cfg: dict, text_body: str, html_body: str, track: str):
    cand = cfg.get("candidate", {})
    env_user = (os.getenv("GMAIL_USER") or "").strip()
    if env_user in PLACEHOLDER_EMAILS:
        env_user = ""

    recipient = (cand.get("report_recipient") or "").strip()
    if recipient in PLACEHOLDER_EMAILS:
        recipient = env_user

    sender = (cand.get("gmail_sender") or "").strip()
    if sender in PLACEHOLDER_EMAILS:
        sender = env_user

    app_pw = (os.getenv("GMAIL_APP_PASSWORD") or "").strip()
    if app_pw in PLACEHOLDER_PASSWORDS:
        app_pw = ""

    if not recipient:
        print("[!] No report_recipient configured in pipeline_config.json or user_profile.json. Skipping email.")
        return False

    print(f"\n[*] Sending pipeline summary report ({track.upper()}) to {recipient}...")
    subject = f"[{track.upper()}] Job Application Pipeline Report — {datetime.now().strftime('%d %b %Y')}"

    if send_email_api and TOKEN_FILE.exists():
        try:
            if send_email_api(to_email=recipient, subject=subject, text_body=text_body, html_body=html_body, from_email=sender or None):
                return True
        except Exception as e:
            print(f"[!] Gmail REST API send failed: {e}")

    if not sender or not app_pw:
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


def run_pipeline(
    track: str,
    mode: str,
    extract_contacts: bool | None = None,
    run_outreach: bool | None = None,
    run_email_outreach: bool | None = None,
    outreach_mode: str | None = None,
):
    profile = load_profile()
    cfg = load_pipeline_config()
    pipe_cfg = cfg.get("pipeline", {})
    extract_cfg = cfg.get("contact_extraction", {})
    outreach_cfg = cfg.get("linkedin_outreach", {})
    email_outreach_cfg = cfg.get("email_outreach", {})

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

    # 3. Extract HR & Employee Contacts (if enabled)
    do_extract = extract_cfg.get("enabled", True) if extract_contacts is None else extract_contacts
    if do_extract:
        run_command_logged(
            [py_bin, "scripts/contact_extractor.py", "--source", "search"],
            "3. Extract HR & Employee Contacts (Emails, Phones, LinkedIn)",
        )

    # 4. Automated Email Outreach to Extracted Contacts (if enabled)
    do_email_outreach = email_outreach_cfg.get("enabled", False) if run_email_outreach is None else run_email_outreach
    eff_email_mode = outreach_mode or email_outreach_cfg.get("mode", "review")
    if do_email_outreach:
        run_command_logged(
            [py_bin, "scripts/email_outreach.py", "--mode", eff_email_mode],
            f"4. Email Outreach to Extracted Contacts ({eff_email_mode})",
        )

    # 5. LinkedIn Outreach Automation (if enabled)
    do_outreach = outreach_cfg.get("enabled", False) if run_outreach is None else run_outreach
    eff_outreach_mode = outreach_mode or outreach_cfg.get("mode", "review")
    if do_outreach:
        if (SESSIONS_DIR / "linkedin_state.json").exists():
            run_command_logged(
                [py_bin, "scripts/linkedin_outreach.py", "--mode", eff_outreach_mode, "--action", "all"],
                f"5. LinkedIn Connection & Message Outreach ({eff_outreach_mode})",
            )
        else:
            print("[i] Skipping LinkedIn outreach: linkedin_state.json not found. Run setup_auth.py --platform linkedin.")

    # 6. Check Status & Gmail Outcomes
    status_out = run_command_logged([py_bin, "scripts/check_gmail.py"], "6. Check Application Status & Inboxes")

    extracted_contacts = []
    if CONTACTS_CSV_PATH.exists():
        with open(CONTACTS_CSV_PATH, "r", encoding="utf-8") as f:
            extracted_contacts = list(csv.DictReader(f))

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

    target_highlights = build_target_company_highlights(
        scraped_this_run,
        tracker_map=tracker_map,
        extracted_contacts=extracted_contacts,
    )
    print_target_company_highlights(target_highlights)

    run_activity = {
        "scraped_jobs": scraped_this_run,
        "applied_jobs": applied_this_run,
        "ready_jobs": ready_this_run,
        "extracted_contacts": extracted_contacts,
        "target_highlights": target_highlights,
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
    parser.add_argument("--extract-contacts", dest="extract_contacts", action="store_true", default=None, help="Enable HR/employee contact extraction")
    parser.add_argument("--no-extract-contacts", dest="extract_contacts", action="store_false", help="Skip HR/employee contact extraction")
    parser.add_argument("--linkedin-outreach", dest="linkedin_outreach", action="store_true", default=None, help="Enable LinkedIn connection & message outreach stage")
    parser.add_argument("--no-linkedin-outreach", dest="linkedin_outreach", action="store_false", help="Skip LinkedIn outreach stage")
    parser.add_argument("--email-outreach", dest="email_outreach", action="store_true", default=None, help="Enable automated email outreach to extracted contacts")
    parser.add_argument("--no-email-outreach", dest="email_outreach", action="store_false", help="Skip automated email outreach stage")
    parser.add_argument("--outreach-mode", choices=["review", "auto"], default=None, help="Override outreach mode (review/auto)")
    args = parser.parse_args()

    print(f"\n{'='*60}")
    print(f" Running Dynamic Job Pipeline [Track: {args.track.upper()} | Mode: {args.mode}]")
    print(f" Started: {datetime.now().strftime('%d %b %Y, %I:%M %p')}")
    print(f"{'='*60}")

    run_pipeline(
        track=args.track,
        mode=args.mode,
        extract_contacts=args.extract_contacts,
        run_outreach=args.linkedin_outreach,
        run_email_outreach=args.email_outreach,
        outreach_mode=args.outreach_mode,
    )


if __name__ == "__main__":
    main()
