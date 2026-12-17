#!/usr/bin/env python3
"""
scrape_naukri.py - Standalone Naukri scraper driven dynamically by
user_profile.json and pipeline_config.json.
"""

import json
import re
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.config_loader import SESSIONS_DIR, load_pipeline_config, load_profile
from scripts.multi_search import calculate_fitness


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def scrape_naukri(headless=False, max_jobs=10):
    from playwright.sync_api import sync_playwright

    profile = load_profile()
    cfg = load_pipeline_config()
    search_cfg = cfg.get("search", {})
    track = cfg.get("pipeline", {}).get("default_track", "swe")

    roles = profile.get("search_strategy", {}).get("target_roles") or ["Software Engineer"]
    locs = [l for l in (search_cfg.get("target_locations") or profile.get("target_locations") or []) if l.lower() != "remote"]
    primary_city = locs[0] if locs else (profile.get("current_city") or "Bangalore")
    exp_int = max(0, int(round(float(profile.get("total_experience_years", 1)))))
    max_age = int(search_cfg.get("max_job_age_days", 1))

    search_url = f"https://www.naukri.com/{_slugify(roles[0])}-jobs-in-{_slugify(primary_city)}?experience={exp_int}&jobAge={max_age}"
    session_file = SESSIONS_DIR / "naukri_state.json"

    print(f"\n[*] Launching browser to scrape Naukri: {search_url}")
    print("[*] Headless mode:", headless)

    scraped_jobs = []
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )
        storage_state = None
        if session_file.exists():
            with open(session_file, encoding="utf-8") as f:
                storage_state = json.load(f)

        context = browser.new_context(
            storage_state=storage_state,
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
            viewport={"width": 1280, "height": 800},
        )
        page = context.new_page()
        page.goto(search_url, wait_until="domcontentloaded", timeout=40000)
        page.wait_for_timeout(4000)

        cards = page.locator(".srp-jobtuple-wrapper, .cust-job-tuple, article.jobTuple").all()
        print(f"[✓] Located {len(cards)} live job tuples on Naukri!")

        for c in cards[:max_jobs]:
            try:
                title_elem = c.locator("a.title").first
                title = title_elem.inner_text().strip()
                direct_url = title_elem.get_attribute("href")
                comp_elem = c.locator("a.comp-name, .companyInfo a").first
                company = comp_elem.inner_text().strip() if comp_elem.count() > 0 else "Naukri Employer"
                loc_elem = c.locator(".loc-wrap, .locWdth").first
                loc = loc_elem.inner_text().strip() if loc_elem.count() > 0 else ""
                desc_elem = c.locator(".job-desc, .job-description").first
                desc = desc_elem.inner_text().strip() if desc_elem.count() > 0 else ""
                tags = [t.inner_text().strip() for t in c.locator(".tags-gt li, .tag-li").all()]

                fitness = calculate_fitness(f"{title} {loc} {desc} {' '.join(tags)}", track, profile, search_cfg)
                if fitness <= 0:
                    continue
                if direct_url and "job-listings" in direct_url:
                    scraped_jobs.append({
                        "Company": company,
                        "Role": title,
                        "Job URL": direct_url,
                        "Fitness": f"{fitness}% Fit",
                        "Tags": ", ".join(tags[:4]),
                    })
            except Exception:
                continue

        out_file = BASE_DIR / "scraped_naukri_jobs.json"
        with open(out_file, "w", encoding="utf-8") as f:
            json.dump(scraped_jobs, f, indent=2)
        print(f"[✓] Saved {len(scraped_jobs)} jobs to {out_file.name}")
        browser.close()

    return scraped_jobs


if __name__ == "__main__":
    scrape_naukri(headless="--headless" in sys.argv)
