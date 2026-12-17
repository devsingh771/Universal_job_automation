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
from dotenv import dotenv_values, load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
RESOURCE_DIR = BASE_DIR / "resource"
SESSIONS_DIR = BASE_DIR / ".sessions"
APPLICATIONS_DIR = BASE_DIR / "applications"
OUTREACH_DIR = APPLICATIONS_DIR / "outreach"
PROFILE_PATH = BASE_DIR / "user_profile.json"
PROFILE_EXAMPLE_PATH = BASE_DIR / "user_profile.example.json"
PIPELINE_CONFIG_PATH = BASE_DIR / "pipeline_config.json"
PIPELINE_CONFIG_EXAMPLE_PATH = BASE_DIR / "pipeline_config.example.json"
TRACKER_PATH = BASE_DIR / "job_tracker.csv"
CONTACTS_CSV_PATH = BASE_DIR / "company_contacts.csv"
CONTACTS_JSON_PATH = BASE_DIR / "company_contacts.json"
ENV_PATH = BASE_DIR / ".env"
PARENT_ENV_PATH = BASE_DIR.parent / ".env"

PLACEHOLDER_EMAILS = {"", "your_email@gmail.com"}
PLACEHOLDER_PASSWORDS = {"", "your_16_digit_app_password"}


def _clean_env_val(val: str | None, placeholders: set[str]) -> str:
    cleaned = (val or "").strip()
    return "" if cleaned in placeholders else cleaned


def load_env_files() -> None:
    """Load project .env and backfill missing/placeholder Gmail keys from parent .env if present."""
    if ENV_PATH.exists():
        load_dotenv(ENV_PATH, override=False)

    if PARENT_ENV_PATH.exists():
        parent_vals = dotenv_values(PARENT_ENV_PATH)
        for key, placeholders in (
            ("GMAIL_USER", PLACEHOLDER_EMAILS),
            ("GMAIL_APP_PASSWORD", PLACEHOLDER_PASSWORDS),
            ("GMAIL_USER_2", PLACEHOLDER_EMAILS),
            ("GMAIL_APP_PASSWORD_2", PLACEHOLDER_PASSWORDS),
        ):
            cur = _clean_env_val(os.getenv(key), placeholders)
            fallback = _clean_env_val(parent_vals.get(key), placeholders)
            if not cur and fallback:
                os.environ[key] = fallback


load_env_files()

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
        "exclude_remote": True,
        "work_models": ["On-site", "Hybrid"],
        "target_locations": ["Delhi-NCR", "Bangalore"],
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
    "contact_extraction": {
        "enabled": True,
        "max_companies_per_run": 10,
        "max_hr_per_company": 5,
        "max_employees_per_company": 5,
        "crawl_company_website": True,
        "extract_linkedin_people": True,
        "extract_linkedin_contact_info": True,
        "hr_search_keywords": [
            "HR",
            "Recruiter",
            "Talent Acquisition",
            "People Operations",
            "Hiring Manager",
        ],
        "employee_search_keywords": [
            "Software Engineer",
            "Engineering Manager",
            "Tech Lead",
            "Developer",
            "QA",
        ],
    },
    "linkedin_outreach": {
        "enabled": False,
        "mode": "review",
        "target_categories": ["HR", "Hiring Manager", "Employee"],
        "max_connect_per_run": 10,
        "max_messages_per_run": 10,
        "delay_between_actions_seconds": 8,
        "send_note_with_connect": True,
        "max_note_chars": 280,
        "headless": True,
        "templates": {
            "hr_connect_note": (
                "Hi {contact_first_name}, I recently applied for the {job_role} role at {company}. "
                "With {experience_years} yrs in {top_skills}, I'd love to connect and learn more about the team!"
            ),
            "employee_connect_note": (
                "Hi {contact_first_name}, I came across the {job_role} opening at {company} and noticed your work there. "
                "I'm a {candidate_role} ({top_skills}) and would love to connect!"
            ),
            "hr_message_template": (
                "Hi {contact_first_name},\n\n"
                "Hope you're doing well! I noticed the {job_role} opening at {company} and wanted to reach out directly. "
                "I have {experience_years} years of experience working with {skills} and would be excited to contribute to {company}.\n\n"
                "Could you let me know if my profile aligns with what your team is looking for? Happy to share my resume.\n"
                "Job link: {job_url}\n\n"
                "Best regards,\n{candidate_name}\n{candidate_phone} | {candidate_email}"
            ),
            "employee_message_template": (
                "Hi {contact_first_name},\n\n"
                "Hope you're doing well! I'm interested in the {job_role} role at {company} and saw you're part of the team. "
                "I bring {experience_years} years of experience in {skills}.\n\n"
                "If you're open to it, I'd really appreciate any insights on the team or a referral if my background fits.\n"
                "Job link: {job_url}\n\n"
                "Thanks,\n{candidate_name}"
            ),
        },
    },
    "email_outreach": {
        "enabled": False,
        "mode": "review",
        "target_categories": ["HR", "Hiring Manager", "Employee", "Company Contact"],
        "max_emails_per_run": 10,
        "delay_between_emails_seconds": 4,
        "attach_resume": True,
        "templates": {
            "hr_email_subject": "Application for {job_role} at {company} — {candidate_name}",
            "hr_email_body": (
                "Hi {contact_first_name},\n\n"
                "Hope you're doing well! I noticed the {job_role} opening at {company} and wanted to reach out directly.\n\n"
                "I have {experience_years} years of experience working with {skills} and have attached my resume for your review.\n"
                "Job link: {job_url}\n\n"
                "I would be grateful for an opportunity to connect or discuss how I can contribute to {company}.\n\n"
                "Best regards,\n{candidate_name}\n{candidate_phone} | {candidate_email}"
            ),
            "employee_email_subject": "Quick inquiry / referral for {job_role} at {company}",
            "employee_email_body": (
                "Hi {contact_first_name},\n\n"
                "Hope you're doing well! I came across the {job_role} opening at {company} and noticed you are part of the team.\n\n"
                "I bring {experience_years} years of experience in {skills} and have attached my resume. "
                "If my background aligns, I would truly appreciate any team insights or a referral.\n"
                "Job link: {job_url}\n\n"
                "Thanks,\n{candidate_name}\n{candidate_phone} | {candidate_email}"
            ),
            "company_email_subject": "Application for {job_role} at {company} — {candidate_name}",
            "company_email_body": (
                "Hello {company} Hiring Team,\n\n"
                "I am writing to express my interest in the {job_role} position at {company}.\n\n"
                "I have {experience_years} years of experience in {skills} and have attached my resume for your consideration.\n"
                "Job link: {job_url}\n\n"
                "Best regards,\n{candidate_name}\n{candidate_phone} | {candidate_email}"
            ),
        },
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

    env_gmail = _clean_env_val(os.getenv("GMAIL_USER"), PLACEHOLDER_EMAILS)
    env_gmail_2 = _clean_env_val(os.getenv("GMAIL_USER_2"), PLACEHOLDER_EMAILS)
    profile_email = _clean_env_val(profile.get("email"), PLACEHOLDER_EMAILS)

    # Backfill candidate info dynamically from user_profile.json and .env
    if not cfg["candidate"].get("report_owner_name"):
        cfg["candidate"]["report_owner_name"] = profile.get("name", "Candidate")
    if not _clean_env_val(cfg["candidate"].get("report_recipient"), PLACEHOLDER_EMAILS):
        cfg["candidate"]["report_recipient"] = profile_email or env_gmail
    if not _clean_env_val(cfg["candidate"].get("gmail_sender"), PLACEHOLDER_EMAILS):
        cfg["candidate"]["gmail_sender"] = env_gmail or profile_email
    if not _clean_env_val(cfg["candidate"].get("secondary_gmail"), PLACEHOLDER_EMAILS):
        sec = profile.get("secondary_emails") or []
        sec_first = _clean_env_val(sec[0], PLACEHOLDER_EMAILS) if sec else ""
        cfg["candidate"]["secondary_gmail"] = env_gmail_2 or sec_first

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
