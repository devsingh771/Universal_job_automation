#!/usr/bin/env python3
"""
apply_engine.py - Automated & Review application execution engine.
Supports Instahyre, LinkedIn (Easy Apply), Naukri, and Indeed using
dynamic fields from user_profile.json, pipeline_config.json, and resume in resource/.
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
    APPLICATIONS_DIR,
    SESSIONS_DIR,
    TRACKER_PATH,
    find_resume_file,
    load_pipeline_config,
    load_profile,
)


def check_playwright():
    try:
        from playwright.sync_api import sync_playwright
        return sync_playwright
    except ImportError:
        print("\n[!] Playwright is required to run apply_engine.")
        print("Install it with: pip install -r requirements.txt && python -m playwright install chromium\n")
        sys.exit(1)


def update_tracker(job_id, status="Applied", outcome="Pending"):
    if not TRACKER_PATH.exists():
        return
    rows = []
    updated = False
    norm_id = str(job_id).rstrip("/").lower()
    with open(TRACKER_PATH, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        for r in reader:
            r_id = str(r.get("Job ID", "")).lower()
            r_url = str(r.get("Job URL", "")).rstrip("/").lower()
            if norm_id and (r_id == norm_id or r_url == norm_id or norm_id in r_url or (len(norm_id) >= 8 and norm_id in r_id)):
                r["Status"] = status
                r["Date Applied"] = datetime.now().strftime("%Y-%m-%d")
                r["Outcome"] = outcome
                updated = True
            rows.append(r)

    if updated and fieldnames:
        with open(TRACKER_PATH, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        print(f"[+] Tracker updated for {job_id} -> Status: {status}")


def _safe_attach_resume(container, resume_path: Path | None):
    if not resume_path or not resume_path.exists():
        return
    try:
        file_inputs = container.locator("input[type='file']").all()
        for finp in file_inputs:
            if not finp.input_value():
                finp.set_input_files(str(resume_path))
                print(f"    [Auto-Attach] Uploaded resume: {resume_path.name}")
    except Exception:
        pass


def apply_instahyre(page, job_url, company, role, profile, mode="review"):
    target_url = job_url if "instahyre.com/job" in job_url else "https://www.instahyre.com/candidate/opportunities/?matching=true"
    print(f"\n[*] Navigating to Instahyre: {target_url}")
    page.goto(target_url, wait_until="domcontentloaded", timeout=60000)
    time.sleep(3)

    if "opportunities" in page.url:
        card = page.locator(f".opportunity-card:has-text('{company}'), .job-card:has-text('{company}')").first
        if card.is_visible():
            view_btn = card.locator("text='View job »'").first
            if view_btn.is_visible():
                view_btn.click()
                time.sleep(2)

    if "already applied" in page.content().lower():
        print(f"[i] Already applied to {company} on Instahyre.")
        return True

    apply_button = None
    for sel in ["button:has-text('Apply')", "button:has-text('Interested')", "a:has-text('Apply')", ".btn-apply", "#apply-btn"]:
        elem = page.locator(sel).first
        if elem.is_visible():
            apply_button = elem
            break

    if not apply_button:
        print(f"[!] Could not locate active 'Apply' button for {company}.")
        return False

    apply_button.click()
    time.sleep(2)

    company_dir = APPLICATIONS_DIR / f"{company.replace(' ', '_')}"
    company_dir.mkdir(parents=True, exist_ok=True)
    preview_path = company_dir / f"{company}_review_preview.png"
    page.screenshot(path=str(preview_path))

    if mode == "review":
        print(f"[*] Review preview saved at: {preview_path}")
        return True

    confirm_btn = page.locator("button:has-text('Send application'), button:has-text('Apply now'), button.btn-primary:has-text('Apply')").first
    if confirm_btn.is_visible():
        confirm_btn.click()
        time.sleep(3)

    submitted_path = company_dir / f"{company}_instahyre_submitted.png"
    page.screenshot(path=str(submitted_path))
    print(f"[+] Confirmed submission screenshot saved at: {submitted_path}")
    return True


def apply_naukri(page, job_url, company, role, profile, mode="review", track="all"):
    print(f"\n[*] Navigating to Naukri: {job_url}")
    page.goto(job_url, wait_until="domcontentloaded", timeout=60000)
    time.sleep(3)

    if "already applied" in page.content().lower():
        print(f"[i] Already applied to {company} on Naukri.")
        return True

    apply_btn = page.locator("#apply-button, button:has-text('Apply'), a:has-text('Apply on company site')").first
    if not apply_btn.is_visible():
        print(f"[!] Apply button not found for {company} on Naukri.")
        return False

    btn_text = apply_btn.inner_text().strip()
    if "company site" in btn_text.lower():
        print(f"[i] Job at {company} requires applying on external company site.")
        update_tracker(job_url, status="Ready to Apply (External)")
        return False

    company_dir = APPLICATIONS_DIR / f"{company.replace(' ', '_')}"
    company_dir.mkdir(parents=True, exist_ok=True)

    if mode == "review":
        rev_path = company_dir / f"{company}_naukri_review.png"
        page.screenshot(path=str(rev_path))
        print(f"[*] Review preview saved at: {rev_path}")
        return True

    apply_btn.click()
    time.sleep(4)

    drawer = page.locator("._chatBotContainer, .chatbot_Overlay, .apply-drawer").first
    if drawer.is_visible():
        chat_input = drawer.locator("input[placeholder*='Type message'], input[type='text']").first
        if chat_input.is_visible():
            reason_text = (
                "Looking for QA automation and SDET engineering opportunities working with modern test frameworks."
                if track == "testing"
                else f"Looking for impactful {profile.get('current_role', 'software engineering')} opportunities."
            )
            chat_input.fill(reason_text)
            chat_input.press("Enter")
            time.sleep(2)

        save_btn = drawer.locator("button:has-text('Save'), button:has-text('Save and Apply'), button:has-text('Submit'), .save-btn").first
        if save_btn.is_visible():
            save_btn.click()
            time.sleep(4)

    sub_path = company_dir / f"{company}_naukri_submitted.png"
    page.screenshot(path=str(sub_path))
    print(f"[+] Naukri submission confirmed! Screenshot: {sub_path}")
    return True


def fill_linkedin_modal_fields(modal, profile, resume_path: Path | None):
    _safe_attach_resume(modal, resume_path)

    full_name = (profile.get("name") or "").strip()
    first_name = full_name.split()[0] if full_name else ""
    last_name = full_name.split()[-1] if len(full_name.split()) > 1 else ""
    city = profile.get("current_city") or (profile.get("target_locations") or [""])[0]
    phone = str(profile.get("phone", "")).replace("+91-", "").replace("+91", "").strip()

    for inp in modal.locator("input[type='text'], input[type='tel'], input[type='number'], input:not([type])").all():
        if inp.input_value().strip():
            continue
        inp_id = inp.get_attribute("id") or ""
        label_text = ""
        if inp_id:
            lbl = modal.locator(f"label[for='{inp_id}']").first
            if lbl.count() > 0:
                label_text = lbl.inner_text().strip().lower()
        if not label_text:
            label_text = inp.locator("xpath=..").first.inner_text().strip().lower()

        if any(w in label_text for w in ["current salary", "current ctc"]):
            inp.fill(str(profile.get("current_ctc_lpa", 0)))
        elif any(w in label_text for w in ["expected salary", "expected ctc", "salary", "ctc", "compensation"]):
            inp.fill(str(profile.get("expected_ctc_lpa", 0)))
        elif "notice" in label_text:
            inp.fill(str(profile.get("notice_period_days", 30)))
        elif any(w in label_text for w in ["experience", "years"]):
            inp.fill(str(profile.get("total_experience_years", 0)))
        elif any(w in label_text for w in ["phone", "mobile"]) and phone:
            inp.fill(phone)
        elif any(w in label_text for w in ["city", "location", "address"]) and city:
            inp.fill(city)
        elif "first name" in label_text and first_name:
            inp.fill(first_name)
        elif "last name" in label_text and last_name:
            inp.fill(last_name)
        else:
            inp.fill("1")

    for sel in modal.locator("select").all():
        curr = sel.input_value()
        if not curr or curr == "Select an option":
            opt_texts = [o.inner_text().strip() for o in sel.locator("option").all()]
            chosen = next((o for o in opt_texts if o.lower() in ["yes", "30 days", "immediate", "1 month", "0-30 days"]), None)
            if not chosen:
                chosen = next((o for o in opt_texts[1:] if o and "select" not in o.lower()), None)
            if chosen:
                sel.select_option(label=chosen)

    for fieldset in modal.locator("fieldset").all():
        legend = fieldset.locator("legend").first
        leg_text = legend.inner_text().strip().lower() if legend.count() > 0 else ""
        if any(w in leg_text for w in ["authorized", "commute", "relocate", "on-site", "bachelor", "degree", "comfortable", "hybrid"]):
            yes_btn = fieldset.locator("label:has-text('Yes'), input[value='Yes']").first
            if yes_btn.count() > 0:
                yes_btn.click()
        elif "sponsorship" in leg_text:
            no_btn = fieldset.locator("label:has-text('No'), input[value='No']").first
            if no_btn.count() > 0:
                no_btn.click()


def apply_linkedin(page, job_url, company, role, profile, resume_path: Path | None, mode="review", job_id=None):
    m_id = re.search(r"currentJobId=(\d{9,})", job_url)
    if m_id:
        job_url = f"https://www.linkedin.com/jobs/view/{m_id.group(1)}/"
    print(f"\n[*] Navigating to LinkedIn: {job_url}")
    page.goto(job_url, wait_until="domcontentloaded", timeout=60000)
    time.sleep(3)

    if any(p in page.url.lower() for p in ["/login", "/authwall", "/checkpoint"]):
        print("[!] LinkedIn session expired / login required. Run: python scripts/setup_auth.py --platform linkedin")
        return False

    body_text = page.locator("body").inner_text().lower()
    if "application submitted" in body_text or ("applied" in body_text and "view resume" in body_text):
        print(f"[i] Already applied to {company} on LinkedIn.")
        return True

    easy_apply_selector = (
        "a[aria-label*='Easy Apply to this job'], "
        "button[aria-label*='Easy Apply to this job'], "
        ".jobs-apply-button--top-card button, "
        ".jobs-s-apply button[aria-label*='Easy Apply'], "
        "a.jobs-apply-button"
    )
    easy_apply = None
    try:
        page.wait_for_selector(easy_apply_selector, timeout=7000)
        easy_apply = page.locator(easy_apply_selector).first
    except Exception:
        pass

    if not easy_apply or not easy_apply.is_visible():
        ext = page.locator("a[aria-label*='Apply on company website'], button[aria-label*='Apply on company website']").first
        if ext.is_visible():
            print(f"[i] {company} requires external application portal.")
            update_tracker(job_id or job_url, status="Ready to Apply (External)")
        else:
            print(f"[!] No Easy Apply button found for {company}.")
        return False

    easy_apply.click()
    time.sleep(3)

    company_dir = APPLICATIONS_DIR / f"{company.replace(' ', '_')}"
    company_dir.mkdir(parents=True, exist_ok=True)
    modal = page.locator("div[role='dialog'], dialog, .jobs-easy-apply-modal, .artdeco-modal").first
    try:
        modal.wait_for(state="visible", timeout=6000)
    except Exception:
        pass
    if not modal.is_visible():
        update_tracker(job_id or job_url, status="Expired / Cap Reached")
        return False

    for step in range(10):
        time.sleep(1.5)
        if not modal.is_visible():
            return True

        fill_linkedin_modal_fields(modal, profile, resume_path)

        submit_btn = modal.locator("button:has-text('Submit application'), button[aria-label*='Submit application']").first
        review_btn = modal.locator("button:has-text('Review'), button[aria-label*='Review your application']").first
        next_btn = modal.locator("button:has-text('Next'), button[aria-label*='Continue to next step']").first

        if submit_btn.is_visible():
            preview_path = company_dir / f"{company}_linkedin_review.png"
            page.screenshot(path=str(preview_path))
            if mode == "review":
                print(f"[*] Review preview captured: {preview_path}")
                return True
            submit_btn.click()
            time.sleep(4)
            try:
                done_btn = modal.locator("button:has-text('Done'), button[aria-label*='Dismiss']").first
                if done_btn.is_visible():
                    done_btn.click(timeout=3000)
            except Exception:
                pass
            sub_path = company_dir / f"{company}_linkedin_submitted.png"
            page.screenshot(path=str(sub_path))
            print(f"[+] LinkedIn Easy Apply submitted! Screenshot: {sub_path}")
            return True
        elif review_btn.is_visible():
            review_btn.click()
        elif next_btn.is_visible():
            next_btn.click()
        else:
            time.sleep(2)
            if not modal.is_visible():
                return True

    return False


def apply_indeed(page, job_url, company, role, profile, resume_path: Path | None, mode="review", job_id=None):
    print(f"\n[*] Navigating to Indeed: {job_url}")
    page.goto(job_url, wait_until="domcontentloaded", timeout=60000)
    time.sleep(3)

    if "sign in" in page.title().lower() or "auth" in page.url.lower() or "login" in page.url.lower():
        print("[i] Indeed session required. Run: python scripts/setup_auth.py --platform indeed")
        return False

    body_text = page.locator("body").inner_text().lower()
    if any(w in body_text for w in ["you have applied", "application submitted", "applied on indeed", "you applied"]):
        print(f"[i] Already applied to {company} on Indeed.")
        return True

    ext = page.locator("a:has-text('Apply on company site'), button:has-text('Apply on company site')").first
    if ext.count() > 0 and ext.is_visible():
        update_tracker(job_id or job_url, status="Ready to Apply (External)")
        return False

    apply_btn_selector = "#indeedApplyButton, button#indeedApplyButton, button:has-text('Apply now'), button:has-text('Easily apply')"
    apply_btn = page.locator(apply_btn_selector).first
    if not apply_btn.is_visible():
        print(f"[!] No Indeed Apply button found for {company}.")
        return False

    company_dir = APPLICATIONS_DIR / f"{company.replace(' ', '_')}"
    company_dir.mkdir(parents=True, exist_ok=True)
    target_page = page
    try:
        with page.expect_popup(timeout=4000) as popup_info:
            apply_btn.click()
        target_page = popup_info.value
        target_page.wait_for_load_state("domcontentloaded")
    except Exception:
        pass

    city = profile.get("current_city") or (profile.get("target_locations") or [""])[0]
    for _ in range(10):
        time.sleep(2)
        ctx = target_page
        for f in target_page.frames:
            if any(w in (f.url or "").lower() or w in (f.name or "").lower() for w in ["indeedapply", "smartapply", "apply"]):
                ctx = f
                break

        curr_text = target_page.locator("body").inner_text().lower()
        if any(w in curr_text for w in ["application submitted", "successfully applied", "thank you for applying"]):
            sub_path = company_dir / f"{company}_indeed_submitted.png"
            target_page.screenshot(path=str(sub_path))
            return True

        _safe_attach_resume(ctx, resume_path)

        submit_btn = ctx.locator("button:has-text('Submit your application'), button:has-text('Submit application'), button:has-text('Submit')").first
        if submit_btn.count() > 0 and submit_btn.is_visible():
            if mode == "review":
                rev_path = company_dir / f"{company}_indeed_review.png"
                target_page.screenshot(path=str(rev_path))
                return True
            submit_btn.click()
            time.sleep(3)
            sub_path = company_dir / f"{company}_indeed_submitted.png"
            target_page.screenshot(path=str(sub_path))
            return True

        name_inp = ctx.locator("input[name*='name'], input[id*='name']").first
        if name_inp.count() > 0 and name_inp.is_visible() and not name_inp.input_value().strip() and profile.get("name"):
            name_inp.fill(profile["name"])

        phone_inp = ctx.locator("input[type='tel'], input[name*='phone']").first
        if phone_inp.count() > 0 and phone_inp.is_visible() and not phone_inp.input_value().strip() and profile.get("phone"):
            phone_inp.fill(str(profile["phone"]))

        for inp in ctx.locator("input[type='text'], input[type='number']").all():
            try:
                if not inp.is_visible() or inp.input_value().strip():
                    continue
                lbl = (inp.get_attribute("aria-label") or inp.get_attribute("name") or "").lower()
                if "experience" in lbl or "years" in lbl:
                    inp.fill(str(profile.get("total_experience_years", 0)))
                elif "notice" in lbl:
                    inp.fill(str(profile.get("notice_period_days", 30)))
                elif "ctc" in lbl or "salary" in lbl:
                    inp.fill(str(profile.get("expected_ctc_lpa", 0)))
                elif ("city" in lbl or "location" in lbl) and city:
                    inp.fill(city)
            except Exception:
                continue

        review_btn = ctx.locator("button:has-text('Review your application'), button:has-text('Review')").first
        continue_btn = ctx.locator("button:has-text('Continue'), button:has-text('Next')").first
        if review_btn.count() > 0 and review_btn.is_visible():
            review_btn.click()
        elif continue_btn.count() > 0 and continue_btn.is_visible():
            continue_btn.click()

    return False


def run_applications(platform="instahyre", mode="review", target_job_id=None, track="all"):
    profile = load_profile()
    cfg = load_pipeline_config()
    resume_path = find_resume_file(profile)
    session_file = SESSIONS_DIR / f"{platform}_state.json"

    storage_state = None
    if session_file.exists():
        try:
            with open(session_file, "r", encoding="utf-8") as f:
                storage_state = json.load(f)
        except Exception:
            pass
    else:
        print(f"\n[!] No active session found for {platform.upper()} in {session_file}.")
        print(f"    Run first: python scripts/setup_auth.py --platform {platform}\n")
        return

    sync_playwright = check_playwright()

    jobs_to_apply = []
    if TRACKER_PATH.exists():
        with open(TRACKER_PATH, "r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                role_str = (r.get("Role", "") + " " + r.get("Notes", "")).lower()
                if track == "testing" and not any(tk in role_str for tk in ["sdet", "qa", "test", "testing", "quality assurance"]):
                    continue
                elif track == "swe" and any(dk in role_str for dk in ["sdet", "qa tester", "qa automation"]):
                    continue

                if target_job_id and (r.get("Job ID") == target_job_id or target_job_id in r.get("Job URL", "")):
                    jobs_to_apply.append(r)
                elif not target_job_id and r.get("Platform", "").lower() == platform and r.get("Status") in ["Ready to Apply", "Found"]:
                    jobs_to_apply.append(r)

    if not jobs_to_apply:
        print(f"[i] No pending jobs found for '{platform}' (Track: {track.upper()}) in {TRACKER_PATH.name}.")
        return

    max_limit_map = cfg.get("pipeline", {}).get("max_apply_per_execution", {})
    max_limit = int(max_limit_map.get(platform, 5 if platform == "indeed" else (30 if platform == "naukri" else 20)))
    delay_sec = int(cfg.get("pipeline", {}).get("delay_between_applications_seconds", 5))

    print(f"\n{'='*60}")
    print(f" Apply Engine: {platform.upper()} [Track: {track.upper()}] (Mode: {mode})")
    print(f" Found {len(jobs_to_apply)} job(s) in queue (Limit: {max_limit})")
    print(f"{'='*60}\n")

    with sync_playwright() as p:
        is_headless = False if platform in ["naukri", "indeed"] else True
        launch_args = ["--disable-blink-features=AutomationControlled", "--no-sandbox"]
        try:
            browser = p.chromium.launch(channel="chrome", headless=is_headless, args=launch_args)
        except Exception:
            browser = p.chromium.launch(headless=is_headless, args=launch_args)

        context = browser.new_context(
            storage_state=storage_state,
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
            viewport={"width": 1280, "height": 800},
        )
        page = context.new_page()

        applied_count = 0
        for idx, job in enumerate(jobs_to_apply, 1):
            if applied_count >= max_limit:
                print(f"\n[i] Reached max apply limit of {max_limit} for {platform.upper()}.")
                break

            job_url = job.get("Job URL") or job.get("URL")
            company = job.get("Company", "Company")
            role = job.get("Role", "Software Engineer")
            job_id = job.get("Job ID", f"{platform}-{idx}")

            print(f"\n[{idx}/{len(jobs_to_apply)}] Processing: {company} - {role} ({job_id})")
            if not job_url:
                continue

            success = False
            if platform == "instahyre":
                success = apply_instahyre(page, job_url, company, role, profile, mode=mode)
            elif platform == "linkedin":
                success = apply_linkedin(page, job_url, company, role, profile, resume_path, mode=mode, job_id=job_id)
            elif platform == "naukri":
                success = apply_naukri(page, job_url, company, role, profile, mode=mode, track=track)
            elif platform == "indeed":
                success = apply_indeed(page, job_url, company, role, profile, resume_path, mode=mode, job_id=job_id)

            if success and mode == "auto":
                applied_count += 1
                update_tracker(job_id, status="Applied")
            elif success:
                applied_count += 1

            time.sleep(delay_sec)

        browser.close()
        print(f"\n[+] Finished {platform.upper()} ({applied_count} processed).")


def main():
    cfg = load_pipeline_config()
    default_track = cfg.get("pipeline", {}).get("default_track", "all")

    parser = argparse.ArgumentParser(description="Automated / Review application engine.")
    parser.add_argument("--platform", choices=["instahyre", "linkedin", "naukri", "indeed"], default="instahyre")
    parser.add_argument("--mode", choices=["review", "auto"], default="review")
    parser.add_argument("--track", choices=["all", "swe", "testing"], default=default_track)
    parser.add_argument("--job-id", default=None)
    args = parser.parse_args()

    run_applications(platform=args.platform, mode=args.mode, target_job_id=args.job_id, track=args.track)


if __name__ == "__main__":
    main()
