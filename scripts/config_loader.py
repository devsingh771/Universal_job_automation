#!/usr/bin/env python3
"""
config_loader.py - Shared configuration loader for the portable job-apply suite.
Reads user_profile.json, pipeline_config.json, .env, and locates the user's resume
in resource/ with zero hardcoded personal details.
"""

import json
import os
import sys
from copy import deepcopy
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
RESOURCE_DIR = BASE_DIR / "resource"
SESSIONS_DIR = BASE_DIR / ".sessions"
APPLICATIONS_DIR = BASE_DIR / "applications"
PROFILE_PATH = BASE_DIR / "user_profile.json"
PROFILE_EXAMPLE_PATH = BASE_DIR / "user_profile.example.json"
PIPELINE_CONFIG_PATH = BASE_DIR / "pipeline_config.json"
PIPELINE_CONFIG_EXAMPLE_PATH = BASE_DIR / "pipeline_config.example.json"
TRACKER_PATH = BASE_DIR / "job_tracker.csv"
ENV_PATH = BASE_DIR / ".env"

CITY_ALIASES = {
    "delhi-ncr": ["delhi", "new delhi", "ncr", "delhi-ncr", "delhi ncr", "noida", "gurgaon", "gurugram", "faridabad", "ghaziabad"],
    "delhi": ["delhi", "new delhi", "ncr", "noida", "gurgaon", "gurugram"],
    "ncr": ["ncr", "delhi", "new delhi", "noida", "gurgaon", "gurugram", "faridabad", "ghaziabad"],
    "bangalore": ["bangalore", "bengaluru"],
    "bengaluru": ["bengaluru", "bangalore"],
    "mumbai": ["mumbai", "navi mumbai", "thane"],
    "hyderabad": ["hyderabad", "secunderabad"],
    "pune": ["pune", "pimpri", "chinchwad"],
    "chennai": ["chennai"],
    "kolkata": ["kolkata", "calcutta"],
    "ahmedabad": ["ahmedabad", "gandhinagar"],
    "gurgaon": ["gurgaon", "gurugram"],
    "gurugram": ["gurugram", "gurgaon"],
}

DEFAULT_PIPELINE_CONFIG = {
    "candidate": {
        "report_owner_name": "",
        "report_recipient": "",
        "gmail_sender": "",
        "secondary_gmail": "",
    },
    "pipeline": {
        "default_track": "swe",
        "apply_mode": "auto",
        "auto_apply_platforms": ["naukri", "linkedin"],
        "queue_only_platforms": ["indeed", "instahyre", "cutshort", "foundit", "wellfound"],
        "max_apply_per_execution": {
            "naukri": 30,
            "linkedin": 20,
            "indeed": 5,
            "instahyre": 20,
        },
        "send_email_report": True,
        "wait_for_internet_seconds": 60,
        "delay_between_applications_seconds": 5,
        "chrome_profile": "Default",
    },
    "search": {
        "max_job_age_days": 1,
        "exclude_remote": False,
        "work_models": ["On-site", "Hybrid", "Remote"],
        "target_locations": ["Delhi-NCR", "Bangalore", "Remote"],
        "min_experience_years": 0,
        "max_experience_years": 3,
        "minimum_fitness_score": 50,
        "exclude_senior_titles": True,
        "conflicting_skills": [],
        "custom_queries": {
            "naukri": [],
            "linkedin": [],
            "indeed": [],
        },
        "distribution": {
            "naukri": 5,
            "linkedin": 5,
            "indeed": 5,
            "instahyre": 5,
            "cutshort": 5,
            "foundit": 5,
            "wellfound": 5,
        },
    },
    "gmail_scanner": {
        "scan_from_tracker": True,
        "extra_watch_keywords": ["Instahyre", "Naukri", "LinkedIn", "Interview", "Shortlisted"],
        "max_companies_to_scan": 25,
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    merged = deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        elif v is not None:
            merged[k] = v
    return merged


def load_profile(exit_on_missing: bool = True) -> dict:
    if PROFILE_PATH.exists():
        with open(PROFILE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)

    msg = (
        f"[!] Profile not found at {PROFILE_PATH}.\n"
        f"    Drop your resume (.pdf/.docx/.txt) inside '{RESOURCE_DIR.name}/' and run:\n"
        f"        python scripts/setup_resume.py\n"
        f"    Or copy user_profile.example.json to user_profile.json and edit it."
    )
    if exit_on_missing:
        print(msg)
        sys.exit(1)

    if PROFILE_EXAMPLE_PATH.exists():
        with open(PROFILE_EXAMPLE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def load_pipeline_config() -> dict:
    cfg = deepcopy(DEFAULT_PIPELINE_CONFIG)
    if PIPELINE_CONFIG_PATH.exists():
        try:
            with open(PIPELINE_CONFIG_PATH, "r", encoding="utf-8") as f:
                user_cfg = json.load(f)
            cfg = _deep_merge(cfg, user_cfg)
        except Exception as e:
            print(f"[!] Warning reading {PIPELINE_CONFIG_PATH.name}: {e}")

    profile = load_profile(exit_on_missing=False)
    strategy = profile.get("search_strategy", {})

    # Backfill candidate info dynamically from user_profile.json and .env
    if not cfg["candidate"].get("report_owner_name"):
        cfg["candidate"]["report_owner_name"] = profile.get("name", "Candidate")
    if not cfg["candidate"].get("report_recipient"):
        cfg["candidate"]["report_recipient"] = profile.get("email") or os.getenv("GMAIL_USER", "")
    if not cfg["candidate"].get("gmail_sender"):
        cfg["candidate"]["gmail_sender"] = os.getenv("GMAIL_USER") or profile.get("email", "")
    if not cfg["candidate"].get("secondary_gmail"):
        sec = profile.get("secondary_emails") or []
        cfg["candidate"]["secondary_gmail"] = os.getenv("GMAIL_USER_2") or (sec[0] if sec else "")

    # Sync search/pipeline fallbacks from user_profile.json if not explicitly overridden
    if not PIPELINE_CONFIG_PATH.exists() and strategy:
        if "distribution" in strategy:
            cfg["search"]["distribution"] = _deep_merge(cfg["search"]["distribution"], strategy["distribution"])
        if "exclude_remote" in strategy:
            cfg["search"]["exclude_remote"] = strategy["exclude_remote"]
        if "auto_apply_platforms" in strategy:
            cfg["pipeline"]["auto_apply_platforms"] = strategy["auto_apply_platforms"]
        if "max_apply_per_execution" in strategy:
            cfg["pipeline"]["max_apply_per_execution"] = _deep_merge(
                cfg["pipeline"]["max_apply_per_execution"], strategy["max_apply_per_execution"]
            )
        if profile.get("target_locations"):
            cfg["search"]["target_locations"] = profile["target_locations"]
        if profile.get("total_experience_years") is not None:
            exp = float(profile.get("total_experience_years", 1.0))
            cfg["search"]["max_experience_years"] = max(2, int(round(exp + 2)))

    return cfg


def expand_location_terms(locations: list) -> list:
    terms = []
    for loc in locations or []:
        loc_l = str(loc).strip().lower()
        if not loc_l:
            continue
        if loc_l == "remote":
            continue
        terms.append(loc_l)
        for alias in CITY_ALIASES.get(loc_l, []):
            if alias not in terms:
                terms.append(alias)
        # Also split composite names like "Delhi / NCR" or "Delhi-NCR"
        for part in loc_l.replace("/", " ").replace("-", " ").split():
            if len(part) >= 3 and part not in terms:
                terms.append(part)
    return terms


def find_resume_file(profile: dict = None) -> Path | None:
    if profile and profile.get("resume_path"):
        p = Path(profile["resume_path"])
        if not p.is_absolute():
            p = BASE_DIR / p
        if p.exists() and p.is_file():
            return p

    if not RESOURCE_DIR.exists():
        return None

    candidates = []
    for ext in ("*.pdf", "*.docx", "*.doc", "*.txt"):
        candidates.extend(RESOURCE_DIR.glob(ext))
    # Ignore README.md or hidden files
    candidates = [c for c in candidates if c.is_file() and not c.name.startswith(".")]
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]
