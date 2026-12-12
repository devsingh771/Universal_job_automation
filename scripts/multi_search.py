#!/usr/bin/env python3
"""
multi_search.py - Profile-driven multi-platform job search aggregator.
Searches Naukri, LinkedIn, Indeed, Instahyre, Cutshort, Foundit, and Wellfound
using dynamic roles, skills, locations, and thresholds from user_profile.json
and pipeline_config.json, then syncs qualifying jobs into job_tracker.csv.
"""

import argparse
import csv
import json
import re
import sys
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from playwright.sync_api import sync_playwright

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.config_loader import (
    SESSIONS_DIR,
    TRACKER_PATH,
    expand_location_terms,
    load_pipeline_config,
    load_profile,
)

REMOTE_TERMS = ("remote", "work from home", "wfh")


def get_existing_tracker_urls():
    urls = set()
    if TRACKER_PATH.exists():
        with open(TRACKER_PATH, "r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                u = r.get("Job URL") or r.get("URL") or ""
                if u.strip():
                    urls.add(u.strip())
    return urls


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _is_within_max_age(posted_text: str, max_days: int = 1) -> bool:
    txt = (posted_text or "").strip().lower()
    if not txt:
        return True
    if max_days <= 1:
        if any(w in txt for w in ["week", "month", "year ago", "years ago", "30+", "15+"]):
            return False
        if re.search(r"\b([2-9]|\d{2,})\s*\+?\s*days?\b", txt):
            return False

    day_m = re.search(r"\b(\d+)\s*\+?\s*days?\b", txt)
    if day_m and int(day_m.group(1)) > max_days:
        return False

    iso_m = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", txt)
    if iso_m:
        try:
            dt = datetime.strptime(iso_m.group(1), "%Y-%m-%d").date()
            return (datetime.now().date() - dt).days <= max_days
        except ValueError:
            pass

    dmy_m = re.search(r"\b(\d{1,2}\s+[a-z]{3}\s+\d{4})\b", txt)
    if dmy_m:
        try:
            dt = datetime.strptime(dmy_m.group(1), "%d %b %Y").date()
            return (datetime.now().date() - dt).days <= max_days
        except ValueError:
            pass

    return True


def _exceeds_max_experience(text: str, max_exp: float) -> bool:
    lower_text = (text or "").lower()
    exp_matches = re.findall(r"(\d+)\s*(?:-|to|–|—)?\s*(\d+)?\s*(?:\+)?\s*(?:years?|yrs?)", lower_text)
    for min_s, max_s in exp_matches:
        try:
            min_y = int(min_s)
            if min_y > max_exp + 1:
                return True
        except ValueError:
            pass
    return False


def _passes_common_filters(title: str, full_text: str, track: str, search_cfg: dict) -> bool:
    lower_text = full_text.lower()
    if search_cfg.get("exclude_remote", False) and any(r in lower_text for r in REMOTE_TERMS):
        return False

    for conflict in search_cfg.get("conflicting_skills", []):
        cs = str(conflict).strip().lower()
        if cs and re.search(rf"\b{re.escape(cs)}\b", lower_text):
            return False

    if search_cfg.get("exclude_senior_titles", True):
        max_exp = float(search_cfg.get("max_experience_years", 3))
        if max_exp <= 4 and re.search(
            r"\b(sr\.?|senior|lead|principal|architect|manager|management|staff|director|vp|head|avp)\b",
            title,
            re.I,
        ):
            return False

    if track == "testing" and not re.search(
        r"\b(sdet|qa|sqa|test|tester|testing|quality\s*assurance|selenium|playwright|cypress)\b",
        title,
        re.I,
    ):
        return False

    non_target = (
        r"\b(video creator|video editor|animator|graphic designer|telecaller|"
        r"bpo|kpo|content writer|seo|digital marketing|civil|highway|site engineer"
        + ("" if track in ("testing", "all") else "|manual tester|qa tester")
        + r")\b"
    )
    if re.search(non_target, title, re.I):
        return False

    max_exp = float(search_cfg.get("max_experience_years", 3))
    if not any(w in lower_text for w in ["intern", "internship", "trainee", "fresher"]):
        if _exceeds_max_experience(lower_text, max_exp):
            return False

    return True


def _matches_location(loc_text: str, card_text: str, loc_terms: list, allow_remote: bool) -> bool:
    if not loc_terms:
        return True
    combined = f"{loc_text} {card_text}".lower()
    if allow_remote and "remote" in combined:
        return True
    return any(term in combined for term in loc_terms)


def calculate_fitness(text: str, track: str, profile: dict, search_cfg: dict) -> int:
    text_lower = (text or "").lower()

    if not _passes_common_filters(text, text, track, search_cfg):
        return 0

    if track == "all":
        return max(
            calculate_fitness(text, "swe", profile, search_cfg),
            calculate_fitness(text, "testing", profile, search_cfg),
        )

    user_skills = [str(s).lower() for s in profile.get("skills", []) if str(s).strip()]
    user_keywords = [str(k).lower() for k in profile.get("search_strategy", {}).get("keywords", []) if str(k).strip()]
    user_roles = [str(r).lower() for r in profile.get("search_strategy", {}).get("target_roles", []) if str(r).strip()]

    score = 40
    matched_skills = 0
    for sk in set(user_skills + user_keywords):
        if sk and re.search(rf"\b{re.escape(sk)}\b", text_lower):
            matched_skills += 1
    score += min(matched_skills * 10, 40)

    if any(r in text_lower for r in user_roles):
        score += 12

    if track == "testing":
        testing_terms = ["sdet", "qa", "sqa", "testing", "selenium", "playwright", "cypress", "pytest", "api testing"]
        if any(t in text_lower for t in testing_terms):
            score += 10
        elif matched_skills == 0:
            return 0
    else:
        if any(w in text_lower for w in ["software", "developer", "engineer", "backend", "full stack", "fullstack", "frontend"]):
            score += 8

    return min(score, 98) if matched_skills > 0 or any(r in text_lower for r in user_roles) else 0


def sync_to_tracker(jobs: list) -> int:
    existing_urls = get_existing_tracker_urls()
    new_rows = []
    today_str = datetime.now().strftime("%Y-%m-%d")

    default_headers = [
        "Date Found", "Company", "Role", "Job ID", "Platform", "Location",
        "Posted Date", "Job URL", "Fitness Score", "Resume Generated",
        "Cover Letter", "Status", "Date Applied", "Response Date",
        "Outcome", "Interview Stage", "Notes",
    ]
    if TRACKER_PATH.exists():
        with open(TRACKER_PATH, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            fieldnames = reader.fieldnames or default_headers
    else:
        fieldnames = default_headers
        with open(TRACKER_PATH, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()

    for j in jobs:
        url = j.get("url", "").strip()
        if not url or url in existing_urls:
            continue

        platform_code = j.get("platform", "JOB")[:3].upper()
        job_id = f"{platform_code}-{int(time.time())}-{len(new_rows)+1}"

        row_raw = {
            "Job ID": job_id,
            "Platform": j.get("platform", "Job"),
            "Role": j.get("role", "Software Engineer"),
            "Company": j.get("company", "Company"),
            "Location": j.get("location", ""),
            "Experience": j.get("exp", ""),
            "Fitness Score": j.get("fitness", "70% Fit"),
            "Status": "Ready to Apply",
            "Date Found": today_str,
            "Date Applied": "",
            "Job URL": url,
            "Posted Date": j.get("posted", "Within 24 hours"),
            "Notes": f"Tags: {', '.join(j.get('tags', []))}",
        }
        clean_row = {k: row_raw.get(k, "") for k in fieldnames}
        new_rows.append(clean_row)
        existing_urls.add(url)

    if new_rows:
        with open(TRACKER_PATH, "a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writerows(new_rows)
        print(f"[+] Added {len(new_rows)} fresh new job(s) to {TRACKER_PATH.name} as 'Ready to Apply'!")

    return len(new_rows)


def _launch_chrome_context(p, session_filename=None, headless=True):
    try:
        browser = p.chromium.launch(
            channel="chrome",
            headless=headless,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )
    except Exception:
        browser = p.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )
    storage_state = None
    if session_filename:
        session_file = SESSIONS_DIR / session_filename
        if session_file.exists():
            try:
                with open(session_file, encoding="utf-8") as f:
                    storage_state = json.load(f)
            except Exception:
                pass
    context = browser.new_context(
        storage_state=storage_state,
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
        viewport={"width": 1280, "height": 800},
    )
    return browser, context


def _get_role_terms(profile: dict, track: str) -> list:
    if track == "testing":
        return ["SDET", "QA Automation Engineer", "Software Test Engineer"]
    roles = profile.get("search_strategy", {}).get("target_roles") or []
    if roles:
        return roles[:4]
    return ["Software Engineer", "Backend Developer", "Full Stack Developer"]


def _get_primary_city(profile: dict, search_cfg: dict) -> str:
    locs = search_cfg.get("target_locations") or profile.get("target_locations") or []
    for l in locs:
        if str(l).strip().lower() != "remote":
            return str(l).strip()
    return profile.get("current_city") or "Bangalore"


def search_naukri(p, target_count: int, track: str, profile: dict, search_cfg: dict):
    print(f"\n[*] Searching Naukri for top {target_count} openings in track '{track.upper()}'...")
    results = []
    tracked_urls = get_existing_tracker_urls()
    browser, context = _launch_chrome_context(p, "naukri_state.json", headless=True)
    page = context.new_page()

    custom = search_cfg.get("custom_queries", {}).get("naukri") or []
    if custom:
        base_queries = custom
    else:
        city_slug = _slugify(_get_primary_city(profile, search_cfg))
        exp_int = max(0, int(round(float(profile.get("total_experience_years", 1)))))
        max_age = int(search_cfg.get("max_job_age_days", 1))
        base_queries = [
            f"https://www.naukri.com/{_slugify(role)}-jobs-in-{city_slug}?experience={exp_int}&jobAge={max_age}"
            for role in _get_role_terms(profile, track)
        ]

    loc_terms = expand_location_terms(search_cfg.get("target_locations") or profile.get("target_locations"))
    allow_remote = not search_cfg.get("exclude_remote", False)
    min_fit = int(search_cfg.get("minimum_fitness_score", 50))
    max_age = int(search_cfg.get("max_job_age_days", 1))
    seen_in_session = set()

    for b_url in base_queries:
        if len(results) >= target_count:
            break
        try:
            page.goto(b_url, wait_until="domcontentloaded", timeout=40000)
            try:
                page.wait_for_selector(".srp-jobtuple-wrapper, .cust-job-tuple", timeout=8000)
            except Exception:
                pass
            page.evaluate("window.scrollTo(0, document.body.scrollHeight / 2)")
            page.wait_for_timeout(1000)
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(1200)

            for t in page.locator(".srp-jobtuple-wrapper, .cust-job-tuple").all():
                if len(results) >= target_count:
                    break
                try:
                    day_elem = t.locator(".job-post-day").first
                    day_text = day_elem.inner_text().strip() if day_elem.count() > 0 else ""
                    if not _is_within_max_age(day_text, max_age):
                        continue

                    title_elem = t.locator("a.title").first
                    title = title_elem.inner_text().strip()
                    direct_url = title_elem.get_attribute("href")
                    comp = t.locator("a.comp-name").first.inner_text().strip()
                    exp = t.locator(".exp-wrap").first.inner_text().strip() if t.locator(".exp-wrap").count() > 0 else ""
                    loc = t.locator(".loc-wrap").first.inner_text().strip() if t.locator(".loc-wrap").count() > 0 else ""
                    tags = [x.inner_text().strip() for x in t.locator(".tags-gt li").all()]

                    if not direct_url or "job-listings" not in direct_url:
                        continue
                    clean_url = direct_url.split("?")[0]
                    if clean_url in seen_in_session or clean_url in tracked_urls:
                        continue
                    if not _matches_location(loc, f"{title} {' '.join(tags)}", loc_terms, allow_remote):
                        continue

                    fit = calculate_fitness(f"{title} {exp} {' '.join(tags)}", track, profile, search_cfg)
                    if fit >= min_fit:
                        seen_in_session.add(clean_url)
                        results.append({
                            "platform": "Naukri",
                            "company": comp,
                            "role": title,
                            "url": clean_url,
                            "location": loc or _get_primary_city(profile, search_cfg),
                            "exp": exp,
                            "posted": day_text or f"Within {max_age} day(s)",
                            "fitness": f"{fit}% Fit",
                            "tags": tags[:4],
                        })
                except Exception:
                    continue
        except Exception as e:
            print(f"[!] Warning during Naukri search ({b_url}): {e}")

    browser.close()
    print(f"[+] Retrieved {len(results)} qualifying jobs from Naukri.")
    return results


def search_linkedin(p, target_count: int, track: str, profile: dict, search_cfg: dict):
    print(f"\n[*] Searching LinkedIn for top {target_count} openings in track '{track.upper()}'...")
    results = []
    tracked_urls = get_existing_tracker_urls()
    browser, context = _launch_chrome_context(p, "linkedin_state.json", headless=True)
    page = context.new_page()

    custom = search_cfg.get("custom_queries", {}).get("linkedin") or []
    if custom:
        queries = custom
    else:
        city_q = urllib.parse.quote(_get_primary_city(profile, search_cfg))
        max_age_sec = int(search_cfg.get("max_job_age_days", 1)) * 86400
        wt_param = "&f_WT=1%2C3" if search_cfg.get("exclude_remote", False) else ""
        queries = [
            f"https://www.linkedin.com/jobs/search/?keywords={urllib.parse.quote(role)}&location={city_q}&f_TPR=r{max_age_sec}{wt_param}"
            for role in _get_role_terms(profile, track)[:3]
        ]

    loc_terms = expand_location_terms(search_cfg.get("target_locations") or profile.get("target_locations"))
    allow_remote = not search_cfg.get("exclude_remote", False)
    min_fit = int(search_cfg.get("minimum_fitness_score", 50))
    max_age = int(search_cfg.get("max_job_age_days", 1))
    seen_in_session = set()

    for q_url in queries:
        if len(results) >= target_count:
            break
        try:
            page.goto(q_url, wait_until="domcontentloaded", timeout=40000)
            page.wait_for_timeout(1500)
            page.mouse.wheel(0, 1500)
            page.wait_for_timeout(1000)

            for a in page.locator("a[href*='/jobs/view/']").all():
                if len(results) >= target_count:
                    break
                try:
                    href = a.get_attribute("href") or ""
                    m = re.search(r"(\d{9,})", href)
                    if not m:
                        continue
                    jid = m.group(1)
                    direct_url = f"https://www.linkedin.com/jobs/search/?currentJobId={jid}"
                    if direct_url in seen_in_session or direct_url in tracked_urls or f"https://www.linkedin.com/jobs/view/{jid}/" in tracked_urls:
                        continue

                    card = a.locator("xpath=ancestor::li[1]")
                    text = card.first.inner_text().strip() if card.count() > 0 else a.inner_text().strip()
                    full_card_text = text.lower()
                    lines = [l.strip() for l in text.splitlines() if l.strip()]

                    title = lines[0] if lines else a.inner_text().strip().split("\n")[0].strip()
                    comp = lines[1] if len(lines) > 1 and lines[1] != title else "Company"
                    loc = lines[2] if len(lines) > 2 and lines[2] != comp else _get_primary_city(profile, search_cfg)

                    if not _matches_location(loc, full_card_text, loc_terms, allow_remote):
                        continue
                    posted_matches = re.findall(r"\b(\d+\s*\+?\s*(?:days?|weeks?|months?)\s+ago)\b", full_card_text)
                    if any(not _is_within_max_age(pm, max_age) for pm in posted_matches):
                        continue

                    fit = calculate_fitness(f"{title} {comp} {full_card_text}", track, profile, search_cfg)
                    if fit >= min_fit:
                        seen_in_session.add(direct_url)
                        results.append({
                            "platform": "LinkedIn",
                            "company": comp,
                            "role": title,
                            "url": direct_url,
                            "location": loc,
                            "exp": "",
                            "posted": f"Within {max_age} day(s)",
                            "fitness": f"{fit}% Fit",
                            "tags": profile.get("skills", [])[:3],
                        })
                except Exception:
                    continue
        except Exception as e:
            print(f"[!] Warning during LinkedIn search ({q_url}): {e}")

    browser.close()
    print(f"[+] Retrieved {len(results)} qualifying jobs from LinkedIn.")
    return results


def search_indeed(p, target_count: int, track: str, profile: dict, search_cfg: dict):
    print(f"\n[*] Searching Indeed for top {target_count} openings in track '{track.upper()}'...")
    results = []
    tracked_urls = get_existing_tracker_urls()
    browser, context = _launch_chrome_context(p, "indeed_state.json", headless=True)
    page = context.new_page()

    custom = search_cfg.get("custom_queries", {}).get("indeed") or []
    if custom:
        queries = custom
    else:
        city_q = urllib.parse.quote(_get_primary_city(profile, search_cfg))
        fromage = max(1, int(search_cfg.get("max_job_age_days", 1)))
        queries = [
            f"https://in.indeed.com/jobs?q={urllib.parse.quote(role)}&l={city_q}&fromage={fromage}"
            for role in _get_role_terms(profile, track)[:2]
        ]

    min_fit = int(search_cfg.get("minimum_fitness_score", 50))
    seen_in_session = set()

    for q_url in queries:
        if len(results) >= target_count:
            break
        try:
            page.goto(q_url, wait_until="domcontentloaded", timeout=40000)
            page.wait_for_timeout(1500)
            cards = page.locator(".cardOutline, .job_seen_beacon").all()
            for c in cards:
                if len(results) >= target_count:
                    break
                try:
                    title_elem = c.locator("a.jcs-JobTitle, h2.jobTitle a").first
                    if title_elem.count() == 0:
                        continue
                    title = title_elem.inner_text().strip()
                    jk = title_elem.get_attribute("data-jk")
                    if not jk:
                        m = re.search(r"jk=([a-zA-Z0-9]+)", title_elem.get_attribute("href") or "")
                        jk = m.group(1) if m else None
                    if not jk:
                        continue
                    direct_url = f"https://in.indeed.com/viewjob?jk={jk}"
                    if direct_url in seen_in_session or direct_url in tracked_urls:
                        continue
                    comp_el = c.locator("[data-testid='company-name'], .companyName").first
                    comp = comp_el.inner_text().strip() if comp_el.count() > 0 else "Employer"
                    loc_el = c.locator("[data-testid='text-location'], .companyLocation").first
                    loc = loc_el.inner_text().strip() if loc_el.count() > 0 else _get_primary_city(profile, search_cfg)

                    fit = calculate_fitness(f"{title} {c.inner_text()}", track, profile, search_cfg)
                    if fit >= min_fit:
                        seen_in_session.add(direct_url)
                        results.append({
                            "platform": "Indeed",
                            "company": comp,
                            "role": title,
                            "url": direct_url,
                            "location": loc,
                            "exp": "",
                            "posted": "Recent",
                            "fitness": f"{fit}% Fit",
                            "tags": [loc],
                        })
                except Exception:
                    continue
        except Exception as e:
            print(f"[!] Warning during Indeed search ({q_url}): {e}")

    browser.close()
    print(f"[+] Retrieved {len(results)} qualifying jobs from Indeed.")
    return results


def search_instahyre(p, target_count: int, track: str, profile: dict, search_cfg: dict):
    print(f"\n[*] Searching Instahyre for top {target_count} openings in track '{track.upper()}'...")
    results = []
    tracked_urls = get_existing_tracker_urls()
    browser, context = _launch_chrome_context(p, "instahyre_state.json", headless=True)
    page = context.new_page()

    loc_terms = expand_location_terms(search_cfg.get("target_locations") or profile.get("target_locations"))
    allow_remote = not search_cfg.get("exclude_remote", False)
    min_fit = int(search_cfg.get("minimum_fitness_score", 50))
    years_filter = max(0, int(round(float(profile.get("total_experience_years", 1)))))
    skill_queries = (profile.get("search_strategy", {}).get("keywords") or profile.get("skills") or ["Python"])[:4]
    seen_in_session = set()

    for skill in skill_queries:
        if len(results) >= target_count:
            break
        api_url = (
            f"https://www.instahyre.com/api/v1/job_search?"
            f"company_size=0&job_type=0&search=true&skills={urllib.parse.quote(skill)}&years={years_filter}&offset=0"
        )
        try:
            page.goto(api_url, wait_until="domcontentloaded", timeout=25000)
            payload = json.loads(page.locator("body").inner_text())
            for obj in payload.get("objects", []):
                if len(results) >= target_count:
                    break
                direct_url = (obj.get("public_url") or "").strip()
                if not direct_url or direct_url in seen_in_session or direct_url in tracked_urls:
                    continue
                loc = (obj.get("locations") or "").strip()
                if not _matches_location(loc, loc, loc_terms, allow_remote):
                    continue
                title = (obj.get("title") or obj.get("candidate_title") or "").strip()
                comp = (obj.get("employer", {}).get("company_name") or "Instahyre Employer").strip()
                keywords = obj.get("keywords") or []
                fit = calculate_fitness(f"{title} {' '.join(keywords)}", track, profile, search_cfg)
                if fit >= min_fit:
                    seen_in_session.add(direct_url)
                    results.append({
                        "platform": "Instahyre",
                        "company": comp,
                        "role": title,
                        "url": direct_url,
                        "location": loc,
                        "exp": "",
                        "posted": "Recent",
                        "fitness": f"{fit}% Fit",
                        "tags": keywords[:4],
                    })
        except Exception as e:
            print(f"[!] Warning during Instahyre search ({skill}): {e}")

    browser.close()
    print(f"[+] Retrieved {len(results)} qualifying jobs from Instahyre.")
    return results


def search_foundit(p, target_count: int, track: str, profile: dict, search_cfg: dict):
    print(f"\n[*] Searching Foundit for top {target_count} openings in track '{track.upper()}'...")
    results = []
    tracked_urls = get_existing_tracker_urls()
    browser, context = _launch_chrome_context(p, None, headless=True)
    page = context.new_page()

    city_q = urllib.parse.quote(_get_primary_city(profile, search_cfg))
    min_fit = int(search_cfg.get("minimum_fitness_score", 50))
    seen_in_session = set()

    for role in _get_role_terms(profile, track)[:2]:
        if len(results) >= target_count:
            break
        q_url = f"https://www.foundit.in/srp/results?sort=1&limit=20&query={urllib.parse.quote(role)}&locations={city_q}"
        try:
            page.goto(q_url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1500)
            cards = page.locator(".srpResultCardContainer, .card-apply-content").all()
            for c in cards:
                if len(results) >= target_count:
                    break
                try:
                    link = c.locator("a[href*='/job/']").first
                    if link.count() == 0:
                        continue
                    direct_url = link.get_attribute("href") or ""
                    if direct_url.startswith("/"):
                        direct_url = "https://www.foundit.in" + direct_url
                    direct_url = direct_url.split("?")[0]
                    if not direct_url or direct_url in seen_in_session or direct_url in tracked_urls:
                        continue
                    title = link.inner_text().strip()
                    txt = c.inner_text()
                    fit = calculate_fitness(f"{title} {txt}", track, profile, search_cfg)
                    if fit >= min_fit:
                        seen_in_session.add(direct_url)
                        results.append({
                            "platform": "Foundit",
                            "company": "Foundit Employer",
                            "role": title,
                            "url": direct_url,
                            "location": _get_primary_city(profile, search_cfg),
                            "exp": "",
                            "posted": "Recent",
                            "fitness": f"{fit}% Fit",
                            "tags": [],
                        })
                except Exception:
                    continue
        except Exception as e:
            print(f"[!] Warning during Foundit search ({role}): {e}")

    browser.close()
    print(f"[+] Retrieved {len(results)} qualifying jobs from Foundit.")
    return results


def search_cutshort_or_wellfound(platform_name: str, p, target_count: int, track: str, profile: dict, search_cfg: dict):
    print(f"\n[*] Searching {platform_name} for top {target_count} openings in track '{track.upper()}'...")
    results = []
    tracked_urls = get_existing_tracker_urls()
    browser, context = _launch_chrome_context(p, None, headless=True)
    page = context.new_page()

    city_slug = _slugify(_get_primary_city(profile, search_cfg))
    min_fit = int(search_cfg.get("minimum_fitness_score", 50))
    seen_in_session = set()

    if platform_name == "Cutshort":
        urls = [f"https://cutshort.io/jobs/startup-jobs-in-{city_slug}"]
        href_filter = "/job/"
        domain = "https://cutshort.io"
    else:
        urls = [f"https://wellfound.com/location/{city_slug}"]
        href_filter = "/jobs/"
        domain = "https://wellfound.com"

    for q_url in urls:
        if len(results) >= target_count:
            break
        try:
            page.goto(q_url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1500)
            for a in page.locator(f"a[href*='{href_filter}']").all():
                if len(results) >= target_count:
                    break
                try:
                    href = a.get_attribute("href") or ""
                    direct_url = domain + href if href.startswith("/") else href
                    direct_url = direct_url.split("?")[0]
                    if not direct_url or direct_url in seen_in_session or direct_url in tracked_urls:
                        continue
                    title = a.inner_text().strip().split("\n")[0]
                    if len(title) < 4:
                        continue
                    fit = calculate_fitness(title, track, profile, search_cfg)
                    if fit >= min_fit:
                        seen_in_session.add(direct_url)
                        results.append({
                            "platform": platform_name,
                            "company": f"{platform_name} Startup",
                            "role": title,
                            "url": direct_url,
                            "location": _get_primary_city(profile, search_cfg),
                            "exp": "",
                            "posted": "Recent",
                            "fitness": f"{fit}% Fit",
                            "tags": [],
                        })
                except Exception:
                    continue
        except Exception as e:
            print(f"[!] Warning during {platform_name} search: {e}")

    browser.close()
    print(f"[+] Retrieved {len(results)} qualifying jobs from {platform_name}.")
    return results


def run_multi_search(
    naukri_count=None,
    linkedin_count=None,
    indeed_count=None,
    instahyre_count=None,
    cutshort_count=None,
    foundit_count=None,
    wellfound_count=None,
    track=None,
):
    profile = load_profile()
    cfg = load_pipeline_config()
    search_cfg = cfg.get("search", {})
    dist = search_cfg.get("distribution", {})

    track = track or cfg.get("pipeline", {}).get("default_track", "swe")
    counts = {
        "naukri": naukri_count if naukri_count is not None else int(dist.get("naukri", 5)),
        "linkedin": linkedin_count if linkedin_count is not None else int(dist.get("linkedin", 5)),
        "indeed": indeed_count if indeed_count is not None else int(dist.get("indeed", 5)),
        "instahyre": instahyre_count if instahyre_count is not None else int(dist.get("instahyre", 5)),
        "cutshort": cutshort_count if cutshort_count is not None else int(dist.get("cutshort", 5)),
        "foundit": foundit_count if foundit_count is not None else int(dist.get("foundit", 5)),
        "wellfound": wellfound_count if wellfound_count is not None else int(dist.get("wellfound", 5)),
    }

    print(f"\n{'='*60}")
    print(f" Multi-Platform Search [{track.upper()} TRACK] for {profile.get('name', 'Candidate')}")
    print(f" Target Locations: {', '.join(search_cfg.get('target_locations', [])) or 'Any'}")
    print(f"{'='*60}")

    combined = []
    with sync_playwright() as p:
        runners = [
            ("Naukri", counts["naukri"], lambda c: search_naukri(p, c, track, profile, search_cfg)),
            ("LinkedIn", counts["linkedin"], lambda c: search_linkedin(p, c, track, profile, search_cfg)),
            ("Indeed", counts["indeed"], lambda c: search_indeed(p, c, track, profile, search_cfg)),
            ("Instahyre", counts["instahyre"], lambda c: search_instahyre(p, c, track, profile, search_cfg)),
            ("Foundit", counts["foundit"], lambda c: search_foundit(p, c, track, profile, search_cfg)),
            ("Cutshort", counts["cutshort"], lambda c: search_cutshort_or_wellfound("Cutshort", p, c, track, profile, search_cfg)),
            ("Wellfound", counts["wellfound"], lambda c: search_cutshort_or_wellfound("Wellfound", p, c, track, profile, search_cfg)),
        ]
        for label, cnt, fn in runners:
            if cnt > 0:
                try:
                    combined.extend(fn(cnt))
                except Exception as e:
                    print(f"[!] Error querying {label}: {e}")

    out_file = BASE_DIR / "multi_platform_search.json"
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(combined, f, indent=2)

    print(f"\n[+] Search complete: {len(combined)} total qualifying jobs found.")
    new_synced = sync_to_tracker(combined)
    print(f"[+] Synced {new_synced} newly discovered job(s) into job_tracker.csv.")
    return combined


def main():
    cfg = load_pipeline_config()
    dist = cfg.get("search", {}).get("distribution", {})
    default_track = cfg.get("pipeline", {}).get("default_track", "swe")

    parser = argparse.ArgumentParser(description="Dynamic multi-platform job search aggregator.")
    parser.add_argument("--track", choices=["swe", "testing", "all"], default=default_track)
    parser.add_argument("--naukri-count", type=int, default=dist.get("naukri", 5))
    parser.add_argument("--linkedin-count", type=int, default=dist.get("linkedin", 5))
    parser.add_argument("--indeed-count", type=int, default=dist.get("indeed", 5))
    parser.add_argument("--instahyre-count", type=int, default=dist.get("instahyre", 5))
    parser.add_argument("--cutshort-count", type=int, default=dist.get("cutshort", 5))
    parser.add_argument("--foundit-count", type=int, default=dist.get("foundit", 5))
    parser.add_argument("--wellfound-count", type=int, default=dist.get("wellfound", 5))
    args = parser.parse_args()

    run_multi_search(
        naukri_count=args.naukri_count,
        linkedin_count=args.linkedin_count,
        indeed_count=args.indeed_count,
        instahyre_count=args.instahyre_count,
        cutshort_count=args.cutshort_count,
        foundit_count=args.foundit_count,
        wellfound_count=args.wellfound_count,
        track=args.track,
    )


if __name__ == "__main__":
    main()
