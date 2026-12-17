#!/usr/bin/env python3
"""
linkedin_outreach.py - LinkedIn connection & message template automation.
Reads extracted HR/employee contacts from company_contacts.csv, renders personalized
message templates from pipeline_config.json + user_profile.json, and either previews
(review mode) or sends (auto mode) connection requests and direct messages on LinkedIn.
"""

import argparse
import csv
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.config_loader import (
    CONTACTS_CSV_PATH,
    CONTACTS_JSON_PATH,
    OUTREACH_DIR,
    SESSIONS_DIR,
    TRACKER_PATH,
    load_pipeline_config,
    load_profile,
)
from scripts.contact_extractor import CONTACTS_FIELDNAMES


def _safe_filename(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_\-]+", "_", (text or "contact").strip()).strip("_")[:50] or "contact"


def truncate_note(text: str, max_chars: int = 280) -> str:
    """Truncate a LinkedIn connection note cleanly within LinkedIn's character limit."""
    cleaned = re.sub(r"\s+", " ", (text or "")).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    if max_chars <= 3:
        return cleaned[:max_chars]
    cut = cleaned[: max_chars - 3].rsplit(" ", 1)[0].strip()
    if not cut:
        cut = cleaned[: max_chars - 3]
    return cut + "..."


def render_message_template(
    template: str,
    contact: dict,
    profile: dict,
    max_chars: int | None = None,
) -> str:
    """Render a message or connection-note template with candidate, contact, and job placeholders."""
    contact_name = (contact.get("Contact Name") or "").strip()
    first_name = contact_name.split()[0] if contact_name and "company" not in contact_name.lower() else "there"

    cand_name = (profile.get("name") or "Candidate").strip()
    cand_first = cand_name.split()[0] if cand_name else "Candidate"

    skills_list = [str(s).strip() for s in (profile.get("skills") or []) if str(s).strip()]
    top_skills = ", ".join(skills_list[:3]) or "Software Development"
    all_skills = ", ".join(skills_list[:5]) or top_skills

    values = {
        "contact_name": contact_name or "there",
        "contact_first_name": first_name,
        "contact_role": (contact.get("Contact Title") or "").strip() or "your team",
        "contact_title": (contact.get("Contact Title") or "").strip() or "your team",
        "company": (contact.get("Company") or "").strip() or "your company",
        "job_role": (contact.get("Job Role") or "").strip() or (profile.get("current_role") or "Software Engineer"),
        "job_url": (contact.get("Job URL") or "").strip(),
        "candidate_name": cand_name,
        "candidate_first_name": cand_first,
        "candidate_role": (profile.get("current_role") or "Software Engineer").strip(),
        "experience_years": str(profile.get("total_experience_years", "")),
        "skills": all_skills,
        "top_skills": top_skills,
        "candidate_email": (profile.get("email") or "").strip(),
        "candidate_phone": (profile.get("phone") or "").strip(),
        "linkedin_url": (profile.get("linkedin_url") or "").strip(),
        "github_url": (profile.get("github_url") or "").strip(),
    }

    rendered = re.sub(r"\{([a-zA-Z0-9_]+)\}", lambda m: values.get(m.group(1), m.group(0)), template or "")
    # Clean extra blank lines if optional fields (like job_url) were empty
    rendered = re.sub(r"\n{3,}", "\n\n", rendered).strip()
    if max_chars is not None:
        rendered = truncate_note(rendered, max_chars=max_chars)
    return rendered


def _select_template(contact: dict, action_type: str, outreach_cfg: dict, custom_template: str | None = None) -> str:
    templates = outreach_cfg.get("templates", {})
    if custom_template:
        if custom_template in templates:
            return templates[custom_template]
        return custom_template

    cat = (contact.get("Contact Category") or "").strip().lower()
    is_hr = cat in ("hr", "hiring manager")
    if action_type == "connect":
        key = "hr_connect_note" if is_hr else "employee_connect_note"
    else:
        key = "hr_message_template" if is_hr else "employee_message_template"
    return templates.get(key, "")


def _load_contacts_rows() -> list[dict]:
    if not CONTACTS_CSV_PATH.exists():
        return []
    with open(CONTACTS_CSV_PATH, "r", encoding="utf-8") as f:
        return [{k: r.get(k, "") for k in CONTACTS_FIELDNAMES} for r in csv.DictReader(f)]


def _save_contacts_rows(rows: list[dict]) -> None:
    with open(CONTACTS_CSV_PATH, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CONTACTS_FIELDNAMES)
        writer.writeheader()
        writer.writerows(rows)
    CONTACTS_JSON_PATH.write_text(json.dumps(rows, indent=2), encoding="utf-8")


def _enrich_missing_job_info(rows: list[dict]) -> None:
    """Backfill Job Role / Job URL from job_tracker.csv if missing on a contact row."""
    if not TRACKER_PATH.exists():
        return
    comp_to_job = {}
    with open(TRACKER_PATH, "r", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            comp = (r.get("Company") or "").strip().lower()
            if comp and comp not in comp_to_job:
                comp_to_job[comp] = {
                    "role": (r.get("Role") or "").strip(),
                    "url": (r.get("Job URL") or r.get("URL") or "").strip(),
                }
    for row in rows:
        comp_l = (row.get("Company") or "").strip().lower()
        if comp_l in comp_to_job:
            if not row.get("Job Role"):
                row["Job Role"] = comp_to_job[comp_l]["role"]
            if not row.get("Job URL"):
                row["Job URL"] = comp_to_job[comp_l]["url"]


def _is_known_first_degree(contact: dict) -> bool:
    deg = (contact.get("Connection Degree") or "").strip().lower()
    return deg == "1st"


def _is_known_non_first_degree(contact: dict) -> bool:
    deg = (contact.get("Connection Degree") or "").strip().lower()
    return deg.startswith(("2nd", "3rd"))


def _matches_category_filter(contact_cat: str, category_filter: str, allowed_categories: list[str]) -> bool:
    cat_l = (contact_cat or "").strip().lower()
    if category_filter == "hr":
        return cat_l in ("hr", "hiring manager")
    if category_filter == "employee":
        return cat_l == "employee"
    if allowed_categories:
        allowed_l = {c.strip().lower() for c in allowed_categories}
        return cat_l in allowed_l
    return True


def _click_first_visible(locator_list) -> bool:
    for loc in locator_list:
        try:
            elem = loc.first
            if elem.count() > 0 and elem.is_visible():
                elem.click()
                return True
        except Exception:
            continue
    return False


def _send_linkedin_message(page, contact: dict, message_text: str, mode: str) -> str:
    """Open the LinkedIn Message composer on a 1st-degree profile and preview/send a message."""
    OUTREACH_DIR.mkdir(parents=True, exist_ok=True)
    msg_btn = page.locator(
        "main button:has-text('Message'), main a:has-text('Message'), button[aria-label^='Message ']"
    ).first
    if msg_btn.count() == 0 or not msg_btn.is_visible():
        return "Failed"

    msg_btn.click()
    time.sleep(2)

    subject_inp = page.locator("input[name='subject'], input[placeholder*='Subject']").first
    if subject_inp.count() > 0 and subject_inp.is_visible():
        subj = f"{contact.get('Job Role') or 'Opportunity'} at {contact.get('Company')}"
        subject_inp.fill(subj[:100])

    box = page.locator("div.msg-form__contenteditable[contenteditable='true'], div[role='textbox'][contenteditable='true']").first
    if box.count() == 0 or not box.is_visible():
        return "Failed"

    box.click()
    box.fill(message_text)
    time.sleep(1)

    base_name = f"{_safe_filename(contact.get('Company'))}_{_safe_filename(contact.get('Contact Name'))}"
    if mode == "review":
        shot = OUTREACH_DIR / f"{base_name}_message_review.png"
        page.screenshot(path=str(shot))
        print(f"    [*] Message review preview saved: {shot}")
        return "Message Previewed"

    send_btn = page.locator("button.msg-form__send-button, button[type='submit']:has-text('Send')").first
    if send_btn.count() == 0 or not send_btn.is_visible():
        return "Failed"
    send_btn.click()
    time.sleep(2.5)
    shot = OUTREACH_DIR / f"{base_name}_message_sent.png"
    page.screenshot(path=str(shot))
    print(f"    [+] Direct message sent! Screenshot: {shot}")
    return "Message Sent"


def _send_linkedin_connection(
    page,
    contact: dict,
    note_text: str,
    send_note: bool,
    mode: str,
) -> str:
    """Send or preview a LinkedIn connection invitation with an optional personalized note."""
    OUTREACH_DIR.mkdir(parents=True, exist_ok=True)
    main_section = page.locator("main").first

    # Check if already pending
    pending_btn = main_section.locator("button:has-text('Pending'), button[aria-label*='Pending']").first
    if pending_btn.count() > 0 and pending_btn.is_visible():
        print("    [i] Connection request is already Pending.")
        return "Already Pending"

    # Locate Connect button (either directly or inside More dropdown)
    connect_clicked = _click_first_visible([
        main_section.locator("button[aria-label*='Invite'][aria-label*='connect']"),
        main_section.locator("section.artdeco-card button:has-text('Connect')"),
        main_section.locator("button:has-text('Connect')"),
    ])

    if not connect_clicked:
        more_btn = main_section.locator("button[aria-label='More actions'], button:has-text('More')").first
        if more_btn.count() > 0 and more_btn.is_visible():
            more_btn.click()
            time.sleep(1)
            connect_clicked = _click_first_visible([
                page.locator("div.artdeco-dropdown__content div[role='button']:has-text('Connect')"),
                page.locator("div.artdeco-dropdown__content li:has-text('Connect')"),
                page.locator("div[role='menu'] span:has-text('Connect')"),
            ])

    if not connect_clicked:
        print("    [!] Could not locate Connect button on profile.")
        return "Failed"

    time.sleep(1.8)
    modal = page.locator("div[role='dialog'], .artdeco-modal").first
    base_name = f"{_safe_filename(contact.get('Company'))}_{_safe_filename(contact.get('Contact Name'))}"

    if modal.count() > 0 and modal.is_visible():
        if send_note and note_text:
            add_note_btn = modal.locator("button:has-text('Add a note'), button[aria-label*='Add a note']").first
            if add_note_btn.count() > 0 and add_note_btn.is_visible():
                add_note_btn.click()
                time.sleep(1)

            textarea = modal.locator("textarea[name='message'], textarea#custom-message, textarea").first
            if textarea.count() > 0 and textarea.is_visible():
                textarea.fill(note_text)
                time.sleep(0.8)

        if mode == "review":
            shot = OUTREACH_DIR / f"{base_name}_connect_review.png"
            page.screenshot(path=str(shot))
            print(f"    [*] Connection review preview saved: {shot}")
            dismiss = modal.locator("button[aria-label='Dismiss'], button:has-text('Cancel')").first
            if dismiss.count() > 0 and dismiss.is_visible():
                dismiss.click()
            return "Connection Previewed"

        send_clicked = _click_first_visible([
            modal.locator("button:has-text('Send'):not(:has-text('without'))"),
            modal.locator("button[aria-label*='Send invitation']"),
            modal.locator("button:has-text('Send without a note')"),
            modal.locator("button:has-text('Send now')"),
        ])
        if not send_clicked:
            print("    [!] Could not find Send button in connection modal.")
            return "Failed"

        time.sleep(2.5)
        shot = OUTREACH_DIR / f"{base_name}_connect_sent.png"
        page.screenshot(path=str(shot))
        print(f"    [+] Connection request sent! Screenshot: {shot}")
        return "Connection Sent"

    if mode == "review":
        shot = OUTREACH_DIR / f"{base_name}_connect_review.png"
        page.screenshot(path=str(shot))
        return "Connection Previewed"
    return "Connection Sent"


def run_outreach(
    mode: str | None = None,
    action: str = "all",
    category: str = "all",
    company: str | None = None,
    limit: int | None = None,
    custom_template: str | None = None,
    headless: bool | None = None,
) -> dict:
    """Execute LinkedIn connection requests and/or direct message templates for extracted contacts."""
    profile = load_profile()
    cfg = load_pipeline_config()
    outreach_cfg = cfg.get("linkedin_outreach", {})

    eff_mode = mode or outreach_cfg.get("mode", "review")
    eff_headless = outreach_cfg.get("headless", True) if headless is None else headless
    max_connect = limit if limit is not None else int(outreach_cfg.get("max_connect_per_run", 10))
    max_messages = limit if limit is not None else int(outreach_cfg.get("max_messages_per_run", 10))
    delay_sec = int(outreach_cfg.get("delay_between_actions_seconds", 8))
    send_note = bool(outreach_cfg.get("send_note_with_connect", True))
    max_note_chars = int(outreach_cfg.get("max_note_chars", 280))
    allowed_cats = outreach_cfg.get("target_categories", ["HR", "Hiring Manager", "Employee"])

    session_file = SESSIONS_DIR / "linkedin_state.json"
    if not session_file.exists():
        print(f"\n[!] LinkedIn session not found at {session_file}.")
        print("    Run first: python scripts/setup_auth.py --platform linkedin\n")
        return {"connected": 0, "messaged": 0, "previewed": 0, "skipped": 0, "failed": 0}

    rows = _load_contacts_rows()
    if not rows:
        print(f"[i] No contacts found in {CONTACTS_CSV_PATH.name}. Run: python scripts/contact_extractor.py")
        return {"connected": 0, "messaged": 0, "previewed": 0, "skipped": 0, "failed": 0}

    _enrich_missing_job_info(rows)

    candidates = []
    for idx, row in enumerate(rows):
        li_url = (row.get("LinkedIn URL") or "").strip()
        if "/in/" not in li_url:
            continue
        if company and company.strip().lower() not in (row.get("Company") or "").strip().lower():
            continue
        if not _matches_category_filter(row.get("Contact Category", ""), category, allowed_cats):
            continue

        status_l = (row.get("Outreach Status") or "").strip().lower()
        has_li_done = any(tok in status_l for tok in ("connection sent", "already pending", "message sent"))
        if action == "connect" and (has_li_done or "connected" in status_l):
            continue
        if action == "message" and "message sent" in status_l:
            continue
        if action == "all" and has_li_done:
            continue
        candidates.append((idx, row))

    if not candidates:
        print("[i] No eligible LinkedIn contacts pending outreach.")
        return {"connected": 0, "messaged": 0, "previewed": 0, "skipped": 0, "failed": 0}

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("[!] Playwright is required for LinkedIn outreach.")
        sys.exit(1)

    print(f"\n{'='*60}")
    print(f" LinkedIn Outreach Automation [Mode: {eff_mode.upper()} | Action: {action.upper()}]")
    print(f" Eligible contacts: {len(candidates)} (Connect cap: {max_connect}, Message cap: {max_messages})")
    print(f"{'='*60}\n")

    stats = {"connected": 0, "messaged": 0, "previewed": 0, "skipped": 0, "failed": 0}
    today_str = datetime.now().strftime("%Y-%m-%d")

    with sync_playwright() as p:
        launch_args = ["--disable-blink-features=AutomationControlled", "--no-sandbox"]
        try:
            browser = p.chromium.launch(channel="chrome", headless=eff_headless, args=launch_args)
        except Exception:
            browser = p.chromium.launch(headless=eff_headless, args=launch_args)

        storage_state = json.loads(session_file.read_text(encoding="utf-8"))
        context = browser.new_context(
            storage_state=storage_state,
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
            viewport={"width": 1280, "height": 800},
        )
        context.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
            window.chrome = { runtime: {} };
            Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
            Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
        """)
        page = context.new_page()

        connect_attempts = 0
        message_attempts = 0
        session_blocked = False

        for n_idx, (row_idx, contact) in enumerate(candidates, 1):
            if action == "connect" and connect_attempts >= max_connect:
                print("[i] Reached configured connection cap for this run.")
                break
            if action == "message" and message_attempts >= max_messages:
                print("[i] Reached configured message cap for this run.")
                break
            if action == "all" and connect_attempts >= max_connect and message_attempts >= max_messages:
                print("[i] Reached configured per-run outreach caps.")
                break

            if action == "all" and connect_attempts >= max_connect:
                if not any(_is_known_first_degree(c) for _, c in candidates[n_idx - 1 :]):
                    print("[i] Reached connection cap and no remaining 1st-degree contacts to message.")
                    break
                if not _is_known_first_degree(contact):
                    stats["skipped"] += 1
                    continue

            if action == "message" and _is_known_non_first_degree(contact):
                stats["skipped"] += 1
                continue

            li_url = contact["LinkedIn URL"].strip()
            comp_name = contact.get("Company", "Company")
            c_name = contact.get("Contact Name", "Contact")
            c_cat = contact.get("Contact Category", "Employee")
            print(f"[{n_idx}/{len(candidates)}] {c_name} ({c_cat}) @ {comp_name} -> {li_url}")

            try:
                page.goto(li_url, wait_until="domcontentloaded", timeout=35000)
                page.wait_for_timeout(2000)
            except Exception as e:
                print(f"    [!] Failed to load profile: {e}")
                stats["failed"] += 1
                continue

            cur_url_l = page.url.lower()
            if any(tok in cur_url_l for tok in ["/login", "/authwall", "/checkpoint"]):
                session_blocked = True
                print(f"[!] LinkedIn stopped session ({page.url}). Re-authenticate: python scripts/setup_auth.py --platform linkedin")
                break

            main_text = page.locator("main").first.inner_text() if page.locator("main").count() > 0 else ""
            is_first_degree = bool(re.search(r"\b1st\b", main_text[:800])) or (
                page.locator("main button:has-text('Connect')").count() == 0
                and page.locator("main button:has-text('Pending')").count() == 0
                and page.locator("main button:has-text('Message')").count() > 0
                and "1st" in main_text[:1000]
            )

            new_status = ""
            used_msg = ""

            if is_first_degree and action in ("message", "all"):
                if message_attempts >= max_messages:
                    print("    [i] Reached message cap for this run; skipping.")
                    stats["skipped"] += 1
                    continue
                tmpl = _select_template(contact, "message", outreach_cfg, custom_template=custom_template)
                used_msg = render_message_template(tmpl, contact, profile)
                new_status = _send_linkedin_message(page, contact, used_msg, eff_mode)
                if new_status == "Message Sent":
                    stats["messaged"] += 1
                    message_attempts += 1
                elif new_status == "Message Previewed":
                    stats["previewed"] += 1
                    message_attempts += 1
                else:
                    stats["failed"] += 1
            elif is_first_degree and action == "connect":
                print("    [i] Already 1st-degree connected; skipping connect-only action.")
                new_status = "Connected"
                stats["skipped"] += 1
            elif action == "message":
                print("    [i] Not yet 1st-degree connected; cannot direct-message yet.")
                stats["skipped"] += 1
                continue
            else:
                if connect_attempts >= max_connect:
                    print("    [i] Reached connection cap for this run; skipping.")
                    stats["skipped"] += 1
                    continue
                tmpl = _select_template(contact, "connect", outreach_cfg, custom_template=custom_template)
                used_msg = render_message_template(tmpl, contact, profile, max_chars=max_note_chars) if send_note else ""
                new_status = _send_linkedin_connection(page, contact, used_msg, send_note, eff_mode)
                if new_status == "Connection Sent":
                    stats["connected"] += 1
                    connect_attempts += 1
                elif new_status == "Connection Previewed":
                    stats["previewed"] += 1
                    connect_attempts += 1
                elif new_status == "Already Pending":
                    stats["skipped"] += 1
                else:
                    stats["failed"] += 1

            if new_status:
                prev_st = (rows[row_idx].get("Outreach Status") or "").strip()
                prev_notes = (rows[row_idx].get("Notes") or "").strip()
                if "email sent" in (prev_st + " " + prev_notes).lower() and "email sent" not in new_status.lower() and new_status in ("Connection Sent", "Message Sent", "Already Pending", "Connected"):
                    rows[row_idx]["Outreach Status"] = f"{new_status} + Email Sent"
                else:
                    rows[row_idx]["Outreach Status"] = new_status
                rows[row_idx]["Last Action Date"] = today_str
                if used_msg:
                    rows[row_idx]["Message Used"] = used_msg
                if is_first_degree and not rows[row_idx].get("Connection Degree"):
                    rows[row_idx]["Connection Degree"] = "1st"
                _save_contacts_rows(rows)

            time.sleep(delay_sec)

        if not session_blocked:
            try:
                context.storage_state(path=str(session_file))
            except Exception:
                pass
        browser.close()

    print(
        f"\n[+] Outreach finished: {stats['connected']} connected, {stats['messaged']} messaged, "
        f"{stats['previewed']} previewed, {stats['skipped']} skipped, {stats['failed']} failed."
    )
    return stats


def main():
    cfg = load_pipeline_config()
    outreach_cfg = cfg.get("linkedin_outreach", {})

    parser = argparse.ArgumentParser(
        description="Automate LinkedIn connection requests and message templates for extracted company contacts."
    )
    parser.add_argument(
        "--mode",
        choices=["review", "auto"],
        default=outreach_cfg.get("mode", "review"),
        help="review (capture screenshots without sending) or auto (send requests/messages)",
    )
    parser.add_argument(
        "--action",
        choices=["connect", "message", "all"],
        default="all",
        help="connect (2nd/3rd degree), message (1st degree), or all (auto-choose per connection state)",
    )
    parser.add_argument(
        "--category",
        choices=["all", "hr", "employee"],
        default="all",
        help="Filter contacts by category",
    )
    parser.add_argument("--company", default=None, help="Filter contacts by company name")
    parser.add_argument("--limit", type=int, default=None, help="Override max actions per run")
    parser.add_argument("--template", default=None, help="Custom message template string or template key")
    parser.add_argument("--visible", action="store_true", help="Show Chrome window while running outreach")
    args = parser.parse_args()

    run_outreach(
        mode=args.mode,
        action=args.action,
        category=args.category,
        company=args.company,
        limit=args.limit,
        custom_template=args.template,
        headless=False if args.visible else None,
    )


if __name__ == "__main__":
    main()
