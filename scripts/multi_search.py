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
from scripts.target_companies import load_target_companies, match_target_company

REMOTE_TERMS = ("remote", "work from home", "work-from-home", "wfh", "telecommute")
REMOTE_PATTERN = re.compile(r"\b(remote|work[\s\-]+from[\s\-]+home|wfh|telecommute)\b", re.I)


def _contains_remote_term(text: str) -> bool:
    return bool(REMOTE_PATTERN.search(text or ""))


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
            if min_y > max_exp:
                return True
        except ValueError:
            pass
    return False


def _passes_common_filters(title: str, full_text: str, track: str, search_cfg: dict) -> bool:
    lower_text = full_text.lower()
    if search_cfg.get("exclude_remote", False) and _contains_remote_term(lower_text):
        return False

    for conflict in search_cfg.get("conflicting_skills", []):
        cs = str(conflict).strip().lower()
        if cs and re.search(rf"(?<![a-z0-9]){re.escape(cs)}(?![a-z0-9])", lower_text):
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
        r"\b(video creator|video editor|video editing|animator|graphic designer|telecaller|"
        r"bpo|kpo|content writer|seo|digital marketing|advertising|branding|marketing|sales|"
        r"professor|assistant professor|lecturer|teacher|civil|highway|site engineer"
        + ("" if track in ("testing", "all") else "|manual tester|qa tester")
        + r")\b"
    )
    if re.search(non_target, title, re.I):
        return False

    max_exp = float(search_cfg.get("max_experience_years", 3))
    if not re.search(r"\b(intern|internship|trainee|fresher)\b", title or "", re.I):
        if _exceeds_max_experience(lower_text, max_exp):
            return False

    return True


def _matches_location(loc_text: str, card_text: str, loc_terms: list, allow_remote: bool) -> bool:
    combined = f"{loc_text} {card_text}".lower()
    if not allow_remote and _contains_remote_term(loc_text):
        return False
    if not loc_terms:
        return True
    if allow_remote and _contains_remote_term(combined):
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

        notes_parts = []
        if j.get("tags"):
            notes_parts.append(f"Tags: {', '.join(j.get('tags', []))}")
        else:
            notes_parts.append("Tags: ")
        if j.get("is_target_company"):
            notes_parts.append(f"[Target NCR QA: {j.get('target_company_match') or j.get('company', '')}]")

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
            "Notes": " | ".join(notes_parts),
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
    cities = []
    for l in (search_cfg.get("target_locations") or profile.get("target_locations") or []):
        s = str(l).strip()
        if s and s.lower() != "remote" and s not in cities:
            cities.append(s)
    if not cities:
        cities = [_get_primary_city(profile, search_cfg)]
    exp_int = max(0, int(round(float(profile.get("total_experience_years", 1)))))
    cfg_age = max(1, int(search_cfg.get("max_job_age_days", 1)))
    age_passes = [cfg_age] if cfg_age >= 3 else [cfg_age, 3, 7]

    loc_terms = expand_location_terms(search_cfg.get("target_locations") or profile.get("target_locations"))
    allow_remote = not search_cfg.get("exclude_remote", False)
    min_fit = int(search_cfg.get("minimum_fitness_score", 50))
    seen_in_session = set()

    for pass_age in age_passes:
        if len(results) >= target_count:
            break
        if custom:
            base_queries = custom
        else:
            base_queries = [
                f"https://www.naukri.com/{_slugify(role)}-jobs-in-{_slugify(city)}?experience={exp_int}&jobAge={pass_age}"
                for city in cities[:3]
                for role in _get_role_terms(profile, track)
            ]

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

                naukri_cards = page.locator(".srp-jobtuple-wrapper").all()
                if not naukri_cards:
                    naukri_cards = page.locator(".cust-job-tuple").all()
                for t in naukri_cards:
                    if len(results) >= target_count:
                        break
                    try:
                        day_elem = t.locator(".job-post-day").first
                        day_text = day_elem.inner_text().strip() if day_elem.count() > 0 else ""
                        if not _is_within_max_age(day_text, pass_age):
                            continue

                        title_elem = t.locator("a.title").first
                        title = title_elem.inner_text().strip()
                        direct_url = title_elem.get_attribute("href")
                        comp = t.locator("a.comp-name").first.inner_text().strip()
                        exp = t.locator(".exp-wrap").first.inner_text().strip() if t.locator(".exp-wrap").count() > 0 else ""
                        loc = t.locator(".loc-wrap").first.inner_text().strip() if t.locator(".loc-wrap").count() > 0 else ""
                        desc = t.locator(".job-desc").first.inner_text().strip() if t.locator(".job-desc").count() > 0 else ""
                        tags = [x.inner_text().strip() for x in t.locator(".tags-gt li").all()]

                        if not direct_url or "job-listings" not in direct_url:
                            continue
                        clean_url = direct_url.split("?")[0]
                        if clean_url in seen_in_session or clean_url in tracked_urls:
                            continue
                        if not _matches_location(loc, f"{title} {desc} {' '.join(tags)}", loc_terms, allow_remote):
                            continue

                        fit = calculate_fitness(f"{title} {exp} {loc} {desc} {' '.join(tags)}", track, profile, search_cfg)
                        if fit >= min_fit:
                            seen_in_session.add(clean_url)
                            results.append({
                                "platform": "Naukri",
                                "company": comp,
                                "role": title,
                                "url": clean_url,
                                "location": loc or _get_primary_city(profile, search_cfg),
                                "exp": exp,
                                "posted": day_text or f"Within {pass_age} day(s)",
                                "fitness": f"{fit}% Fit",
                                "tags": tags[:4],
                            })
                    except Exception:
                        continue
            except Exception as e:
                print(f"[!] Warning during Naukri search ({b_url}): {e}")
        if custom:
            break

    browser.close()
    print(f"[+] Retrieved {len(results)} qualifying jobs from Naukri.")
    return results


def _parse_linkedin_card_lines(card_text: str, default_city: str) -> tuple[str, str, str, str]:
    lines = []
    for raw_ln in card_text.splitlines():
        s = raw_ln.strip()
        if not s:
            continue
        s = re.sub(r"^Selected,\s*", "", s, flags=re.I)
        s = re.sub(r"\s*\(Verified job\)\s*$", "", s, flags=re.I).strip()
        if s:
            lines.append(s)
    # Remove decorative separators & duplicate title lines
    cleaned = []
    for ln in lines:
        if ln in ("·", "•") or ln.lower().startswith("be an early applicant") or ln.lower().startswith("promoted"):
            continue
        if ln.lower().startswith("posted "):
            continue
        if cleaned and ln == cleaned[0]:
            continue
        cleaned.append(ln)

    title = cleaned[0] if cleaned else "Software Engineer"
    comp = cleaned[1] if len(cleaned) > 1 else "Company"
    loc = cleaned[2] if len(cleaned) > 2 else default_city
    if re.search(r"(\d+\s*(?:hours?|days?|minutes?|weeks?)\s+ago|INR|LPA|\$|actively reviewing)", loc, re.I):
        loc = default_city
    posted_m = re.search(r"(\d+\s*\+?\s*(?:minutes?|hours?|days?|weeks?|months?)\s+ago)", card_text, re.I)
    posted = posted_m.group(1) if posted_m else ""
    return title, comp, loc, posted


def search_linkedin(p, target_count: int, track: str, profile: dict, search_cfg: dict):
    print(f"\n[*] Searching LinkedIn for top {target_count} openings in track '{track.upper()}'...")
    results = []
    tracked_urls = get_existing_tracker_urls()
    browser, context = _launch_chrome_context(p, "linkedin_state.json", headless=True)
    page = context.new_page()

    custom = search_cfg.get("custom_queries", {}).get("linkedin") or []
    city_primary = _get_primary_city(profile, search_cfg)
    city_q = urllib.parse.quote(f"{city_primary}, India" if "india" not in city_primary.lower() else city_primary)
    cfg_age = max(1, int(search_cfg.get("max_job_age_days", 1)))
    age_passes = [cfg_age] if cfg_age >= 3 else [cfg_age, 3]
    wt_param = "&f_WT=1%2C3" if search_cfg.get("exclude_remote", False) else ""

    loc_terms = expand_location_terms(search_cfg.get("target_locations") or profile.get("target_locations"))
    allow_remote = not search_cfg.get("exclude_remote", False)
    min_fit = int(search_cfg.get("minimum_fitness_score", 50))
    seen_in_session = set()

    for pass_age in age_passes:
        if len(results) >= target_count:
            break
        max_age_sec = pass_age * 86400
        queries = custom or [
            f"https://www.linkedin.com/jobs/search/?keywords={urllib.parse.quote(role)}&location={city_q}&f_TPR=r{max_age_sec}{wt_param}"
            for role in _get_role_terms(profile, track)[:3]
        ]

        for q_url in queries:
            if len(results) >= target_count:
                break
            try:
                page.goto(q_url, wait_until="domcontentloaded", timeout=40000)
                page.wait_for_timeout(2500)
                page.mouse.wheel(0, 1500)
                page.wait_for_timeout(1200)

                # Support both new LinkedIn AI Search UI (componentkey cards) and legacy (/jobs/view/ links)
                ck_items = page.evaluate("""() => {
                    return Array.from(document.querySelectorAll("div[role='button'][componentkey*='job-card']")).map(el => ({
                        ck: el.getAttribute("componentkey") || "",
                        text: (el.innerText || "").trim()
                    }));
                }""")
                if ck_items:
                    clicks_done = 0
                    for item in ck_items:
                        if len(results) >= target_count or clicks_done >= target_count * 3:
                            break
                        try:
                            ck = item.get("ck") or ""
                            m = re.search(r"(\d{9,})", ck)
                            if not m:
                                continue
                            jid = m.group(1)
                            view_url = f"https://www.linkedin.com/jobs/view/{jid}/"
                            search_url = f"https://www.linkedin.com/jobs/search/?currentJobId={jid}"
                            if view_url in seen_in_session or view_url in tracked_urls or search_url in tracked_urls:
                                continue

                            card_text = item.get("text") or ""
                            title, comp, loc, posted = _parse_linkedin_card_lines(card_text, city_primary)

                            if not _matches_location(loc, card_text, loc_terms, allow_remote):
                                continue
                            if posted and not _is_within_max_age(posted, pass_age):
                                continue
                            if not _passes_common_filters(title, f"{title} {card_text}", track, search_cfg):
                                continue

                            fit_card = calculate_fitness(f"{title} {comp} {card_text}", track, profile, search_cfg)
                            jd_text = ""
                            apply_type = "Easy Apply" if "easy apply" in card_text.lower() else "LinkedIn"
                            # Only click to inspect full JD when card text alone didn't reach min_fit (or to detect Easy Apply on top matches)
                            if (fit_card < min_fit or clicks_done < target_count) and clicks_done < target_count * 2:
                                clicks_done += 1
                                try:
                                    page.evaluate(
                                        """(key) => {
                                            const el = document.querySelector(`div[componentkey="${key}"]`);
                                            if (el) el.click();
                                        }""",
                                        ck,
                                    )
                                    page.wait_for_timeout(600)
                                    pane = page.evaluate("""() => {
                                        const ea = document.querySelector("button[aria-label*='Easy Apply'], a[aria-label*='Easy Apply']");
                                        const jd = document.querySelector("#job-details, .jobs-description__content, .jobs-box__html-content, [class*='job-details']");
                                        return {
                                            easy: !!ea,
                                            jd: jd ? (jd.innerText || "").slice(0, 2500) : ""
                                        };
                                    }""")
                                    jd_text = pane.get("jd", "")
                                    if pane.get("easy"):
                                        apply_type = "Easy Apply"
                                except Exception:
                                    pass

                            fit = max(fit_card, calculate_fitness(f"{title} {comp} {card_text} {jd_text}", track, profile, search_cfg))
                            if fit >= min_fit:
                                seen_in_session.add(view_url)
                                tags = [sk for sk in profile.get("skills", []) if sk.lower() in f"{title} {jd_text}".lower()][:4]
                                if apply_type == "Easy Apply" and "Easy Apply" not in tags:
                                    tags.insert(0, "Easy Apply")
                                results.append({
                                    "platform": "LinkedIn",
                                    "company": comp,
                                    "role": title,
                                    "url": view_url,
                                    "location": loc,
                                    "exp": "",
                                    "posted": posted or f"Within {pass_age} day(s)",
                                    "fitness": f"{fit}% Fit",
                                    "tags": tags or profile.get("skills", [])[:3],
                                })
                        except Exception:
                            continue
                else:
                    for a in page.locator("a[href*='/jobs/view/']").all():
                        if len(results) >= target_count:
                            break
                        try:
                            href = a.get_attribute("href") or ""
                            m = re.search(r"(\d{9,})", href)
                            if not m:
                                continue
                            jid = m.group(1)
                            view_url = f"https://www.linkedin.com/jobs/view/{jid}/"
                            search_url = f"https://www.linkedin.com/jobs/search/?currentJobId={jid}"
                            if view_url in seen_in_session or view_url in tracked_urls or search_url in tracked_urls:
                                continue

                            card = a.locator("xpath=ancestor::li[1]")
                            text = card.first.inner_text().strip() if card.count() > 0 else a.inner_text().strip()
                            title, comp, loc, posted = _parse_linkedin_card_lines(text, city_primary)
                            if card.count() > 0:
                                comp_el = card.first.locator(".base-search-card__subtitle, .artdeco-entity-lockup__subtitle, a[href*='/company/']").first
                                if comp_el.count() > 0 and comp_el.inner_text().strip():
                                    comp = comp_el.inner_text().strip()

                            if not _matches_location(loc, text, loc_terms, allow_remote):
                                continue
                            if posted and not _is_within_max_age(posted, pass_age):
                                continue

                            fit = calculate_fitness(f"{title} {comp} {text}", track, profile, search_cfg)
                            if fit >= min_fit:
                                seen_in_session.add(view_url)
                                results.append({
                                    "platform": "LinkedIn",
                                    "company": comp,
                                    "role": title,
                                    "url": view_url,
                                    "location": loc,
                                    "exp": "",
                                    "posted": posted or f"Within {pass_age} day(s)",
                                    "fitness": f"{fit}% Fit",
                                    "tags": profile.get("skills", [])[:3],
                                })
                        except Exception:
                            continue
            except Exception as e:
                print(f"[!] Warning during LinkedIn search ({q_url}): {e}")
        if custom:
            break

    browser.close()
    print(f"[+] Retrieved {len(results)} qualifying jobs from LinkedIn.")
    return results


def search_indeed(p, target_count: int, track: str, profile: dict, search_cfg: dict):
    print(f"\n[*] Searching Indeed for top {target_count} openings in track '{track.upper()}'...")
    results = []
    tracked_urls = get_existing_tracker_urls()

    custom = search_cfg.get("custom_queries", {}).get("indeed") or []
    if custom:
        queries = custom
    else:
        city_q = urllib.parse.quote(_get_primary_city(profile, search_cfg))
        fromage = max(3, int(search_cfg.get("max_job_age_days", 1)))
        queries = [
            f"https://in.indeed.com/jobs?q={urllib.parse.quote(role)}&l={city_q}&fromage={fromage}"
            for role in _get_role_terms(profile, track)[:2]
        ]

    min_fit = int(search_cfg.get("minimum_fitness_score", 50))
    loc_terms = expand_location_terms(search_cfg.get("target_locations") or profile.get("target_locations"))
    allow_remote = not search_cfg.get("exclude_remote", False)
    seen_in_session = set()

    for is_headless in (True, False):
        if len(results) >= target_count:
            break
        browser, context = _launch_chrome_context(p, "indeed_state.json", headless=is_headless)
        page = context.new_page()
        cloudflare_blocked = False

        for q_url in queries:
            if len(results) >= target_count:
                break
            try:
                page.goto(q_url, wait_until="domcontentloaded", timeout=35000)
                page.wait_for_timeout(2000)
                if "just a moment" in (page.title() or "").lower() or "additional verification" in page.locator("body").inner_text().lower():
                    cloudflare_blocked = True
                    break
                for c in page.locator(".cardOutline, .job_seen_beacon").all():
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
                        card_text = c.inner_text()

                        if not _matches_location(loc, card_text, loc_terms, allow_remote):
                            continue
                        fit = calculate_fitness(f"{title} {loc} {card_text}", track, profile, search_cfg)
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
        if not cloudflare_blocked:
            break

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
    city_slug = _slugify(_get_primary_city(profile, search_cfg))

    skill_slugs = []
    for sk in (profile.get("search_strategy", {}).get("keywords") or profile.get("skills") or ["python"])[:4]:
        s = _slugify(sk)
        if s and s not in skill_slugs:
            skill_slugs.append(s)
    if track == "testing":
        skill_slugs = ["qa", "testing", "selenium"]

    candidate_urls = ["https://www.instahyre.com/candidate/opportunities/?matching=true"] + [
        f"https://www.instahyre.com/{sk}-jobs-in-{city_slug}/" for sk in skill_slugs[:3]
    ]
    seen_in_session = set()
    detail_page = context.new_page()
    detail_checks = 0
    max_detail_checks = max(target_count * 4, 15)

    for u in candidate_urls:
        if len(results) >= target_count:
            break
        try:
            page.goto(u, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(2000)
            if "/login" in page.url.lower():
                continue

            for a in page.locator("a[href*='/job-']").all():
                if len(results) >= target_count or detail_checks >= max_detail_checks:
                    break
                try:
                    href = a.get_attribute("href") or ""
                    direct_url = ("https://www.instahyre.com" + href if href.startswith("/") else href).split("?")[0]
                    if not direct_url or direct_url in seen_in_session or direct_url in tracked_urls:
                        continue

                    card_text = a.inner_text().strip()
                    parent = a.locator("xpath=ancestor::div[contains(@class,'employer') or contains(@class,'job')][1]")
                    full_text = parent.first.inner_text().strip() if parent.count() > 0 else card_text
                    first_line = card_text.splitlines()[0].strip() if card_text else ""
                    if " - " in first_line:
                        comp, title = [x.strip() for x in first_line.split(" - ", 1)]
                    else:
                        comp, title = "Instahyre Employer", first_line

                    if not title or len(title) < 3:
                        continue
                    if not _matches_location(full_text, full_text, loc_terms, allow_remote):
                        continue

                    card_fit = calculate_fitness(f"{title} {full_text}", track, profile, search_cfg)
                    if card_fit == 0:
                        continue

                    # Inspect job detail page to verify actual experience requirement (cards omit "X-Y Years")
                    detail_text = ""
                    exp_str = ""
                    detail_checks += 1
                    try:
                        detail_page.goto(direct_url, wait_until="domcontentloaded", timeout=20000)
                        detail_page.wait_for_timeout(800)
                        raw_body = detail_page.locator("body").inner_text()
                        detail_main = raw_body.split("Similar jobs")[0]
                        if title in detail_main:
                            detail_main = detail_main[detail_main.index(title):]
                        detail_text = detail_main[:2500]
                        exp_m = re.search(r"\b(\d+\s*[-–to]+\s*\d+\s*years?|\d+\+?\s*years?)\b", detail_text[:500], re.I)
                        if exp_m:
                            exp_str = exp_m.group(1).strip()
                        if comp == "Instahyre Employer":
                            comp_m = re.search(r"(?:^|\n)at\s+([^\n]+)", detail_text[:300])
                            if comp_m:
                                comp = comp_m.group(1).strip()
                    except Exception:
                        pass

                    combined_text = f"{title} {full_text} {detail_text}"
                    if detail_text and not _matches_location(detail_text[:500], combined_text, loc_terms, allow_remote):
                        continue

                    fit = calculate_fitness(combined_text, track, profile, search_cfg)
                    if fit >= min_fit:
                        seen_in_session.add(direct_url)
                        results.append({
                            "platform": "Instahyre",
                            "company": comp,
                            "role": title,
                            "url": direct_url,
                            "location": _get_primary_city(profile, search_cfg),
                            "exp": exp_str,
                            "posted": "Recent",
                            "fitness": f"{fit}% Fit",
                            "tags": profile.get("skills", [])[:3],
                        })
                except Exception:
                    continue
        except Exception as e:
            print(f"[!] Warning during Instahyre search ({u}): {e}")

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
    loc_terms = expand_location_terms(search_cfg.get("target_locations") or profile.get("target_locations"))
    allow_remote = not search_cfg.get("exclude_remote", False)
    min_fit = int(search_cfg.get("minimum_fitness_score", 50))
    seen_in_session = set()

    for role in _get_role_terms(profile, track)[:2]:
        if len(results) >= target_count:
            break
        q_url = f"https://www.foundit.in/srp/results?sort=1&limit=20&query={urllib.parse.quote(role)}&locations={city_q}"
        try:
            page.goto(q_url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(2000)
            for c in page.locator(".srpResultCardContainer").all():
                if len(results) >= target_count:
                    break
                try:
                    card_inner = c.locator(".cardContainer[id]").first
                    jid = card_inner.get_attribute("id") if card_inner.count() > 0 else ""
                    link = c.locator("a[href*='/job/']").first
                    direct_url = link.get_attribute("href") if link.count() > 0 else (f"https://www.foundit.in/job/{jid}" if jid else "")
                    if direct_url.startswith("/"):
                        direct_url = "https://www.foundit.in" + direct_url
                    direct_url = direct_url.split("?")[0]
                    if not direct_url or direct_url in seen_in_session or direct_url in tracked_urls:
                        continue

                    title_el = c.locator("#jobCardTitle, .jobTitle").first
                    title = title_el.inner_text().strip() if title_el.count() > 0 else ""
                    comp_img = c.locator(".companyLogo img[alt]").first
                    comp = (comp_img.get_attribute("alt") or "").strip() if comp_img.count() > 0 else "Foundit Employer"
                    txt = c.inner_text()
                    if not title:
                        continue
                    if not _matches_location(txt, txt, loc_terms, allow_remote):
                        continue
                    fit = calculate_fitness(f"{title} {txt}", track, profile, search_cfg)
                    if fit >= min_fit:
                        seen_in_session.add(direct_url)
                        results.append({
                            "platform": "Foundit",
                            "company": comp or "Foundit Employer",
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


def _collect_cutshort_jobs_from_json(node, out: list):
    if isinstance(node, dict):
        if ("headline" in node or "title" in node) and ("publicUrl" in node or "slug" in node or "_id" in node):
            out.append(node)
            return
        for v in node.values():
            _collect_cutshort_jobs_from_json(v, out)
    elif isinstance(node, list):
        for item in node:
            _collect_cutshort_jobs_from_json(item, out)


def search_cutshort_or_wellfound(platform_name: str, p, target_count: int, track: str, profile: dict, search_cfg: dict):
    print(f"\n[*] Searching {platform_name} for top {target_count} openings in track '{track.upper()}'...")
    results = []
    tracked_urls = get_existing_tracker_urls()
    browser, context = _launch_chrome_context(p, None, headless=True)
    page = context.new_page()

    min_fit = int(search_cfg.get("minimum_fitness_score", 50))
    seen_in_session = set()
    loc_terms = expand_location_terms(search_cfg.get("target_locations") or profile.get("target_locations"))
    allow_remote = not search_cfg.get("exclude_remote", False)

    if platform_name == "Cutshort":
        primary_skill = _slugify((profile.get("skills") or ["python"])[0])
        urls = [f"https://cutshort.io/jobs/{primary_skill}-jobs", "https://cutshort.io/jobs/backend-developer-jobs"]
        for q_url in urls:
            if len(results) >= target_count:
                break
            try:
                page.goto(q_url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(1500)
                nd_el = page.locator("#__NEXT_DATA__").first
                if nd_el.count() > 0:
                    raw_jobs = []
                    _collect_cutshort_jobs_from_json(json.loads(nd_el.inner_text()), raw_jobs)
                    for rj in raw_jobs:
                        if len(results) >= target_count:
                            break
                        slug = rj.get("publicUrl") or rj.get("slug") or rj.get("_id") or ""
                        if not slug:
                            continue
                        direct_url = slug if str(slug).startswith("http") else f"https://cutshort.io/job/{slug}"
                        if direct_url in seen_in_session or direct_url in tracked_urls:
                            continue
                        title = (rj.get("headline") or rj.get("title") or "").strip()
                        comp_obj = rj.get("companyDetails") or rj.get("company") or {}
                        comp = comp_obj.get("name", "Cutshort Startup") if isinstance(comp_obj, dict) else str(comp_obj or "Cutshort Startup")
                        locs = ", ".join(rj.get("locations", [])) if isinstance(rj.get("locations"), list) else str(rj.get("location", ""))
                        skills = rj.get("skills") or []
                        if not allow_remote and (rj.get("isRemote") or rj.get("remote") or rj.get("workFromHome")):
                            continue
                        if not _matches_location(locs, f"{title} {locs}", loc_terms, allow_remote):
                            continue
                        fit = calculate_fitness(f"{title} {locs} {' '.join(map(str, skills))}", track, profile, search_cfg)
                        if fit >= min_fit:
                            seen_in_session.add(direct_url)
                            results.append({
                                "platform": "Cutshort",
                                "company": comp,
                                "role": title,
                                "url": direct_url,
                                "location": locs or _get_primary_city(profile, search_cfg),
                                "exp": "",
                                "posted": "Recent",
                                "fitness": f"{fit}% Fit",
                                "tags": [str(s) for s in skills[:4]],
                            })
            except Exception as e:
                print(f"[!] Warning during Cutshort search: {e}")
    else:
        role_slugs = ["software-engineer", "backend-engineer"] if track != "testing" else ["qa-engineer", "sdet"]
        max_age_days = max(1, int(search_cfg.get("max_job_age_days", 4)))
        for r_slug in role_slugs:
            if len(results) >= target_count:
                break
            q_url = f"https://wellfound.com/role/{r_slug}"
            try:
                page.goto(q_url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(1500)
                for a in page.locator("a[href*='/jobs/']").all():
                    if len(results) >= target_count:
                        break
                    try:
                        href = a.get_attribute("href") or ""
                        direct_url = ("https://wellfound.com" + href if href.startswith("/") else href).split("?")[0]
                        if not direct_url or direct_url.rstrip("/") == "https://wellfound.com/jobs" or direct_url in seen_in_session or direct_url in tracked_urls:
                            continue
                        title = a.inner_text().strip().split("\n")[0]
                        if len(title) < 4:
                            continue
                        row = a.locator("xpath=ancestor::div[count(.//a[contains(@href,'/jobs/')]) = 1 and count(.//a[contains(@href,'/company/')]) = 0][last()]")
                        if row.count() == 0:
                            row = a.locator("xpath=ancestor::div[string-length(normalize-space(.)) > 20][1]")
                        card_text = row.first.inner_text().strip() if row.count() > 0 else title

                        if not _matches_location(card_text, card_text, loc_terms, allow_remote):
                            continue
                        posted_m = re.search(r"\b(\d+\s+(?:day|week|month|year)s?\s+ago|today|yesterday)\b", card_text, re.I)
                        posted_str = posted_m.group(1) if posted_m else "Recent"
                        if posted_m and not _is_within_max_age(posted_str, max_age_days):
                            continue

                        exp_m = re.search(r"\b(\d+(?:\s*[-–to]+\s*\d+)?\+?\s*(?:years?|yrs?)(?:\s+of\s+exp)?)\b", card_text, re.I)
                        exp_str = exp_m.group(1).strip() if exp_m else ""

                        fit = calculate_fitness(f"{title} {card_text}", track, profile, search_cfg)
                        if fit >= min_fit:
                            comp_name = "Wellfound Startup"
                            try:
                                startup_card = a.locator("xpath=ancestor::div[.//a[contains(@href,'/company/')] or @data-test='StartupResult'][1]")
                                if startup_card.count() > 0:
                                    comp_el = startup_card.first.locator("a[href*='/company/'] h2, a[href*='/company/']").first
                                    if comp_el.count() > 0 and comp_el.inner_text().strip():
                                        comp_name = comp_el.inner_text().strip().splitlines()[0]
                            except Exception:
                                pass
                            seen_in_session.add(direct_url)
                            results.append({
                                "platform": "Wellfound",
                                "company": comp_name,
                                "role": title,
                                "url": direct_url,
                                "location": _get_primary_city(profile, search_cfg),
                                "exp": exp_str,
                                "posted": posted_str,
                                "fitness": f"{fit}% Fit",
                                "tags": [],
                            })
                    except Exception:
                        continue
            except Exception as e:
                print(f"[!] Warning during Wellfound search: {e}")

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

    target_entries = load_target_companies()
    highlighted_hits = []
    for job in combined:
        m = match_target_company(job.get("company", ""), target_entries)
        job["is_target_company"] = bool(m)
        job["target_company_match"] = m["matched_name"] if m else ""
        if m:
            highlighted_hits.append(job)

    out_file = BASE_DIR / "multi_platform_search.json"
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(combined, f, indent=2)

    print(f"\n[+] Search complete: {len(combined)} total qualifying jobs found.")
    if highlighted_hits:
        print(f"\n{'*'*60}")
        print(f" [★] HIGHLIGHTED DELHI NCR QA LIST MATCHES ({len(highlighted_hits)} job(s))")
        print(f"{'*'*60}")
        for hj in highlighted_hits:
            print(
                f"  ★ {hj.get('company')} [List: {hj.get('target_company_match')}] — "
                f"{hj.get('role')} ({hj.get('platform')}, {hj.get('location')}) -> {hj.get('url')}"
            )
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
