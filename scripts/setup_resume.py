#!/usr/bin/env python3
"""
setup_resume.py - Parse a resume placed in resource/ and generate user_profile.json
and pipeline_config.json automatically so any user can bootstrap after cloning.

Usage:
    python scripts/setup_resume.py
    python scripts/setup_resume.py --file resource/my_resume.pdf
    python scripts/setup_resume.py --non-interactive
"""

import argparse
import json
import os
import re
import shutil
import sys
import urllib.request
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
    DEFAULT_PIPELINE_CONFIG,
    ENV_PATH,
    PIPELINE_CONFIG_PATH,
    PROFILE_PATH,
    RESOURCE_DIR,
    TRACKER_PATH,
    find_resume_file,
)

load_dotenv(ENV_PATH)

SKILL_TAXONOMY = [
    ("Python", [r"\bpython\b"]),
    ("Java", [r"\bjava\b"]),
    ("JavaScript", [r"\bjavascript\b", r"\bjs\b"]),
    ("TypeScript", [r"\btypescript\b", r"\bts\b"]),
    ("C++", [r"\bc\+\+\b"]),
    ("C#", [r"\bc#\b"]),
    ("Go", [r"\bgolang\b", r"\bgo\b"]),
    ("PHP", [r"\bphp\b"]),
    ("Ruby", [r"\bruby\b", r"\brails\b"]),
    ("FastAPI", [r"\bfastapi\b"]),
    ("Django", [r"\bdjango\b"]),
    ("Flask", [r"\bflask\b"]),
    ("Spring Boot", [r"\bspring\s*boot\b", r"\bspringboot\b"]),
    ("Node.js", [r"\bnode\.?js\b", r"\bnodejs\b"]),
    ("Express.js", [r"\bexpress\.?js\b", r"\bexpress\b"]),
    ("React", [r"\breact(?:\.?js)?\b"]),
    ("Next.js", [r"\bnext\.?js\b"]),
    ("Angular", [r"\bangular\b"]),
    ("Vue.js", [r"\bvue(?:\.?js)?\b"]),
    ("HTML", [r"\bhtml5?\b"]),
    ("CSS", [r"\bcss3?\b"]),
    ("Tailwind CSS", [r"\btailwind\b"]),
    ("PostgreSQL", [r"\bpostgres(?:ql)?\b"]),
    ("MySQL", [r"\bmysql\b"]),
    ("MongoDB", [r"\bmongodb\b"]),
    ("Redis", [r"\bredis\b"]),
    ("SQL", [r"\bsql\b"]),
    ("Docker", [r"\bdocker\b"]),
    ("Kubernetes", [r"\bkubernetes\b", r"\bk8s\b"]),
    ("AWS", [r"\baws\b", r"\bamazon web services\b"]),
    ("GCP", [r"\bgcp\b", r"\bgoogle cloud\b"]),
    ("Azure", [r"\bazure\b"]),
    ("Git", [r"\bgit\b", r"\bgithub\b", r"\bgitlab\b"]),
    ("CI/CD", [r"\bci/cd\b", r"\bjenkins\b", r"\bgithub actions\b"]),
    ("Linux", [r"\blinux\b", r"\bubuntu\b"]),
    ("REST APIs", [r"\brest(?:ful)?\s*apis?\b"]),
    ("GraphQL", [r"\bgraphql\b"]),
    ("Selenium", [r"\bselenium\b"]),
    ("Playwright", [r"\bplaywright\b"]),
    ("Cypress", [r"\bcypress\b"]),
    ("PyTest", [r"\bpytest\b"]),
    ("TestNG", [r"\btestng\b"]),
    ("JUnit", [r"\bjunit\b"]),
    ("Postman", [r"\bpostman\b"]),
    ("REST Assured", [r"\brest\s*assured\b"]),
    ("Appium", [r"\bappium\b"]),
    ("JIRA", [r"\bjira\b"]),
    ("Machine Learning", [r"\bmachine learning\b", r"\bscikit-learn\b"]),
    ("PyTorch", [r"\bpytorch\b"]),
    ("TensorFlow", [r"\btensorflow\b"]),
    ("Pandas", [r"\bpandas\b"]),
    ("NumPy", [r"\bnumpy\b"]),
]

KNOWN_CITIES = [
    ("Delhi-NCR", [r"\bdelhi\b", r"\bnew delhi\b", r"\bncr\b", r"\bnoida\b", r"\bgurgaon\b", r"\bgurugram\b", r"\bfaridabad\b", r"\bghaziabad\b"]),
    ("Bangalore", [r"\bbangalore\b", r"\bbengaluru\b"]),
    ("Hyderabad", [r"\bhyderabad\b"]),
    ("Pune", [r"\bpune\b"]),
    ("Mumbai", [r"\bmumbai\b", r"\bnavi mumbai\b", r"\bthane\b"]),
    ("Chennai", [r"\bchennai\b"]),
    ("Kolkata", [r"\bkolkata\b"]),
    ("Ahmedabad", [r"\bahmedabad\b"]),
    ("Jaipur", [r"\bjaipur\b"]),
    ("Chandigarh", [r"\bchandigarh\b"]),
]

QA_SKILLS = {"Selenium", "Playwright", "Cypress", "PyTest", "TestNG", "JUnit", "REST Assured", "Appium", "Postman"}


def extract_resume_text(resume_path: Path) -> str:
    suffix = resume_path.suffix.lower()
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
            reader = PdfReader(str(resume_path))
            pages = [page.extract_text() or "" for page in reader.pages]
            return "\n".join(pages).strip()
        except ImportError:
            print("[!] pypdf is not installed. Run: pip install -r requirements.txt")
            sys.exit(1)
    elif suffix == ".docx":
        try:
            from docx import Document
            doc = Document(str(resume_path))
            parts = [p.text for p in doc.paragraphs if p.text.strip()]
            for table in doc.tables:
                for row in table.rows:
                    parts.append(" | ".join(cell.text.strip() for cell in row.cells if cell.text.strip()))
            return "\n".join(parts).strip()
        except ImportError:
            print("[!] python-docx is not installed. Run: pip install -r requirements.txt")
            sys.exit(1)
    elif suffix in (".txt", ".md"):
        return resume_path.read_text(encoding="utf-8-sig", errors="ignore").strip()
    else:
        print(f"[!] Unsupported resume format: {suffix}. Please upload .pdf, .docx, or .txt.")
        sys.exit(1)


SECTION_HEADERS = {
    "summary", "profile", "objective", "career objective", "resume", "cv",
    "curriculum vitae", "experience", "work experience", "education", "skills",
    "technical skills", "projects", "contact", "about", "about me",
}


def _guess_name(text: str) -> str:
    for line in text.lstrip("\ufeff").splitlines()[:8]:
        cleaned = line.strip().lstrip("\ufeff")
        if not cleaned or "@" in cleaned or "http" in cleaned.lower():
            continue
        cleaned = re.split(r"[|•·]", cleaned)[0].strip()
        if cleaned.lower() in SECTION_HEADERS or any(ch.isdigit() for ch in cleaned):
            continue
        words = cleaned.split()
        if 1 <= len(words) <= 4 and all(re.match(r"^[A-Za-z.\-']+$", w) for w in words):
            return cleaned.title() if cleaned.isupper() else cleaned
    return "Your Full Name"


def _guess_experience_years(text: str) -> float:
    lower = text.lower()
    explicit = re.findall(r"(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)\s*(?:of\s+)?(?:experience|exp)?", lower)
    vals = []
    for m in explicit:
        try:
            v = float(m)
            if 0 <= v <= 25:
                vals.append(v)
        except ValueError:
            pass
    if vals:
        return round(max(vals), 1)

    # Fallback: estimate from year ranges near experience sections
    year_ranges = re.findall(r"(20[0-2]\d)\s*[-–to]+\s*(20[0-2]\d|present|current|till date)", lower)
    total_years = 0.0
    cur_year = datetime.now().year
    for start_s, end_s in year_ranges:
        try:
            start_y = int(start_s)
            end_y = cur_year if end_s in ("present", "current", "till date") else int(end_s)
            if 1995 <= start_y <= end_y <= cur_year + 1:
                total_years += max(0.5, float(end_y - start_y))
        except ValueError:
            pass
    if total_years > 0:
        return round(min(total_years, 20.0), 1)
    return 0.0


def _guess_city(text: str) -> str:
    header_chunk = "\n".join(text.splitlines()[:18]).lower()
    for city_name, patterns in KNOWN_CITIES:
        if any(re.search(pat, header_chunk) for pat in patterns):
            return city_name
    full_lower = text.lower()
    for city_name, patterns in KNOWN_CITIES:
        if any(re.search(pat, full_lower) for pat in patterns):
            return city_name
    return "Delhi-NCR"


def _infer_roles_and_track(text: str, skills: list) -> tuple[str, str, list]:
    lower = text.lower()
    qa_hits = len([s for s in skills if s in QA_SKILLS])
    swe_hits = len([s for s in skills if s in {"Python", "Java", "JavaScript", "TypeScript", "FastAPI", "Django", "Flask", "React", "Next.js", "Node.js", "Spring Boot"}])

    qa_keywords = sum(1 for kw in ["sdet", "qa engineer", "quality assurance", "test automation", "software tester", "manual testing"] if kw in lower)
    if qa_hits >= 2 or qa_keywords >= 2:
        track = "all" if swe_hits >= 3 else "testing"
    else:
        track = "swe"

    roles = []
    if track in ("swe", "all"):
        if "Python" in skills:
            roles.append("Python Developer")
        if any(s in skills for s in ("FastAPI", "Django", "Flask", "Node.js", "Spring Boot")):
            roles.append("Backend Developer")
        if any(s in skills for s in ("React", "Next.js", "Angular", "Vue.js")):
            roles.append("Full Stack Developer")
        roles.append("Software Engineer")
    if track in ("testing", "all"):
        roles.extend(["SDET", "QA Automation Engineer", "Software Test Engineer"])

    # Deduplicate preserving order
    seen = set()
    unique_roles = []
    for r in roles:
        if r not in seen:
            seen.add(r)
            unique_roles.append(r)

    current_role = unique_roles[0] if unique_roles else "Software Engineer"
    return track, current_role, unique_roles[:5]


def parse_resume_locally(text: str) -> dict:
    email_m = re.search(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", text)
    phone_m = re.search(r"(?:\+?91[\-\s]?)?[6-9]\d{9}\b|\+\d{1,3}[\-\s]?\d{8,12}", text)
    linkedin_m = re.search(r"https?://(?:www\.)?linkedin\.com/in/[A-Za-z0-9\-_/%]+", text, re.I)
    github_m = re.search(r"https?://(?:www\.)?github\.com/[A-Za-z0-9\-_]+", text, re.I)

    skills = []
    for canonical, patterns in SKILL_TAXONOMY:
        if any(re.search(pat, text, re.I) for pat in patterns):
            skills.append(canonical)

    name = _guess_name(text)
    email = email_m.group(0) if email_m else "your_email@gmail.com"
    phone = phone_m.group(0).strip() if phone_m else "+91-9876543210"
    city = _guess_city(text)
    exp_years = _guess_experience_years(text)
    track, current_role, target_roles = _infer_roles_and_track(text, skills)

    return {
        "name": name,
        "email": email,
        "phone": phone,
        "linkedin_url": linkedin_m.group(0) if linkedin_m else "",
        "github_url": github_m.group(0) if github_m else "",
        "current_city": city,
        "target_locations": [city] if city != "Delhi-NCR" else ["Delhi-NCR", "Gurgaon", "Noida"],
        "current_role": current_role,
        "total_experience_years": exp_years,
        "skills": skills or ["Python", "SQL", "Git"],
        "target_roles": target_roles,
        "keywords": (skills[:8] or ["Python", "SQL", "Git"]),
        "track": track,
    }


def refine_with_llm_if_available(text: str, local_data: dict) -> dict:
    """Optionally refines parsed fields if GEMINI_API_KEY, GROQ_API_KEY, or OPENAI_API_KEY is set."""
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    openai_key = os.getenv("OPENAI_API_KEY", "").strip()

    if not (gemini_key or groq_key or openai_key):
        return local_data

    prompt = (
        "Extract structured candidate JSON from this resume. Return ONLY valid JSON with keys: "
        "name, email, phone, current_city, target_locations (array), current_role, "
        "total_experience_years (number), skills (array), target_roles (array), keywords (array), "
        "track ('swe' | 'testing' | 'all').\n\nResume:\n" + text[:8000]
    )

    try:
        raw_text = ""
        if gemini_key:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={gemini_key}"
            body = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
        elif groq_key or openai_key:
            api_url = "https://api.groq.com/openai/v1/chat/completions" if groq_key else "https://api.openai.com/v1/chat/completions"
            key = groq_key or openai_key
            model = "llama-3.3-70b-versatile" if groq_key else "gpt-4o-mini"
            body = json.dumps({
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.1,
            }).encode("utf-8")
            req = urllib.request.Request(api_url, data=body, headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {key}",
            })
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                raw_text = data["choices"][0]["message"]["content"]

        json_m = re.search(r"\{.*\}", raw_text, re.S)
        if json_m:
            llm_parsed = json.loads(json_m.group(0))
            merged = dict(local_data)
            for k, v in llm_parsed.items():
                if v not in (None, "", []):
                    merged[k] = v
            print("[+] Refined resume extraction using configured LLM API key.")
            return merged
    except Exception as e:
        print(f"[i] Optional LLM refinement skipped ({e}); using local parser output.")
    return local_data


def _prompt_with_default(label: str, default_val: str) -> str:
    try:
        val = input(f"  {label} [{default_val}]: ").strip()
        return val if val else default_val
    except EOFError:
        return default_val


def build_configs(parsed: dict, resume_rel_path: str, interactive: bool = True):
    if interactive:
        print("\n" + "=" * 60)
        print(" Review & Complete Candidate Setup (Press Enter to accept default)")
        print("=" * 60)
        parsed["name"] = _prompt_with_default("Full Name", parsed["name"])
        parsed["email"] = _prompt_with_default("Email (also used for reports)", parsed["email"])
        parsed["phone"] = _prompt_with_default("Phone", parsed["phone"])
        parsed["current_city"] = _prompt_with_default("Current City", parsed["current_city"])

        locs_default = ", ".join(parsed["target_locations"])
        locs_in = _prompt_with_default("Target Locations (comma-separated)", locs_default)
        parsed["target_locations"] = [x.strip() for x in locs_in.split(",") if x.strip()]

        parsed["track"] = _prompt_with_default("Preferred Track (swe / testing / all)", parsed["track"]).lower()
        if parsed["track"] not in ("swe", "testing", "all"):
            parsed["track"] = "swe"

        exp_s = _prompt_with_default("Total Experience (years)", str(parsed["total_experience_years"]))
        try:
            parsed["total_experience_years"] = float(exp_s)
        except ValueError:
            pass

        curr_ctc = _prompt_with_default("Current CTC (LPA, 0 if fresher)", "0.0" if parsed["total_experience_years"] == 0 else "4.0")
        exp_ctc = _prompt_with_default("Expected CTC (LPA)", "5.0" if parsed["total_experience_years"] == 0 else "6.0")
        notice = _prompt_with_default("Notice Period (days)", "0" if parsed["total_experience_years"] == 0 else "30")
        excl_remote = _prompt_with_default("Exclude Remote jobs? (y/n)", "n").lower().startswith("y")
        report_email = _prompt_with_default("Pipeline Report Recipient Email", parsed["email"])
    else:
        curr_ctc = "0.0" if parsed["total_experience_years"] == 0 else "4.0"
        exp_ctc = "5.0" if parsed["total_experience_years"] == 0 else "6.0"
        notice = "0" if parsed["total_experience_years"] == 0 else "30"
        excl_remote = False
        report_email = parsed["email"]

    max_exp = max(2, int(round(float(parsed["total_experience_years"]) + 2)))
    work_models = ["On-site", "Hybrid"] if excl_remote else ["On-site", "Hybrid", "Remote"]

    user_profile = {
        "name": parsed["name"],
        "email": parsed["email"],
        "secondary_emails": [],
        "phone": parsed["phone"],
        "linkedin_url": parsed.get("linkedin_url", ""),
        "github_url": parsed.get("github_url", ""),
        "resume_path": resume_rel_path,
        "current_city": parsed["current_city"],
        "target_locations": parsed["target_locations"],
        "current_role": parsed["current_role"],
        "current_company": "",
        "total_experience_years": float(parsed["total_experience_years"]),
        "current_ctc_lpa": float(curr_ctc),
        "expected_ctc_lpa": float(exp_ctc),
        "notice_period_days": int(float(notice)),
        "fit_score_thresholds": {
            "strong_fit_auto_target_percent": 70,
            "minimum_apply_percent": 50,
        },
        "search_batch_limit": 15,
        "search_strategy": {
            "track": parsed["track"],
            "max_job_age_days": 1,
            "exclude_remote": excl_remote,
            "work_models": work_models,
            "distribution": {
                "naukri": 5,
                "linkedin": 5,
                "indeed": 5,
                "instahyre": 5,
                "cutshort": 5,
                "foundit": 5,
                "wellfound": 5,
            },
            "auto_apply_platforms": ["naukri", "linkedin"],
            "queue_only_platforms": ["indeed", "instahyre", "cutshort", "foundit", "wellfound"],
            "platforms": ["naukri", "linkedin", "indeed", "instahyre", "cutshort", "foundit", "wellfound"],
            "max_apply_per_execution": {
                "naukri": 30,
                "linkedin": 20,
                "indeed": 5,
                "instahyre": 20,
            },
            "target_roles": parsed["target_roles"],
            "keywords": parsed["keywords"],
        },
        "skills": parsed["skills"],
    }

    pipeline_cfg = json.loads(json.dumps(DEFAULT_PIPELINE_CONFIG))
    pipeline_cfg["candidate"] = {
        "report_owner_name": parsed["name"],
        "report_recipient": report_email,
        "gmail_sender": parsed["email"],
        "secondary_gmail": "",
    }
    pipeline_cfg["pipeline"]["default_track"] = parsed["track"]
    pipeline_cfg["search"]["exclude_remote"] = excl_remote
    pipeline_cfg["search"]["work_models"] = work_models
    pipeline_cfg["search"]["target_locations"] = parsed["target_locations"]
    pipeline_cfg["search"]["max_experience_years"] = max_exp

    # Remove conflicting_skills that the candidate actually knows!
    user_skills_lower = {s.lower() for s in parsed["skills"]}
    default_conflicts = [
        "php", "wordpress", "laravel", "codeigniter",
        "c#", ".net", "dot net", "asp.net", "ruby", "rails",
        "golang", "flutter", "android", "ios", "swift",
        "c++", "embedded", "device driver",
    ]
    pipeline_cfg["search"]["conflicting_skills"] = [
        cs for cs in default_conflicts if cs not in user_skills_lower
    ]

    return user_profile, pipeline_cfg


def main():
    parser = argparse.ArgumentParser(description="Parse resume in resource/ and generate project configuration files.")
    parser.add_argument("--file", default=None, help="Explicit path to a resume (.pdf, .docx, .txt)")
    parser.add_argument("--non-interactive", action="store_true", help="Accept extracted defaults without prompting")
    args = parser.parse_args()

    RESOURCE_DIR.mkdir(parents=True, exist_ok=True)
    resume_path = Path(args.file) if args.file else find_resume_file()

    if not resume_path or not resume_path.exists():
        print(f"\n[!] No resume found in '{RESOURCE_DIR}'.")
        print("    1. Copy your resume (.pdf, .docx, or .txt) into the 'resource/' folder.")
        print("    2. Re-run: python scripts/setup_resume.py\n")
        sys.exit(1)

    # Copy external --file resume into resource/ if it lives outside resource/
    if resume_path.resolve().parent != RESOURCE_DIR.resolve():
        dest = RESOURCE_DIR / resume_path.name
        shutil.copy2(resume_path, dest)
        resume_path = dest

    try:
        resume_rel = str(resume_path.resolve().relative_to(BASE_DIR.resolve())).replace("\\", "/")
    except ValueError:
        resume_rel = str(resume_path)

    print(f"\n[*] Reading resume: {resume_rel}")
    text = extract_resume_text(resume_path)
    if not text:
        print("[!] Could not extract readable text from the resume file.")
        sys.exit(1)

    parsed = parse_resume_locally(text)
    parsed = refine_with_llm_if_available(text, parsed)

    print(f"[+] Detected Name       : {parsed['name']}")
    print(f"[+] Detected Email      : {parsed['email']}")
    print(f"[+] Detected Phone      : {parsed['phone']}")
    print(f"[+] Detected City       : {parsed['current_city']}")
    print(f"[+] Detected Experience : {parsed['total_experience_years']} yrs")
    print(f"[+] Detected Track      : {parsed['track'].upper()}")
    print(f"[+] Detected Skills     : {', '.join(parsed['skills'][:12])}")

    user_profile, pipeline_cfg = build_configs(
        parsed, resume_rel, interactive=not args.non_interactive
    )

    PROFILE_PATH.write_text(json.dumps(user_profile, indent=2) + "\n", encoding="utf-8")
    PIPELINE_CONFIG_PATH.write_text(json.dumps(pipeline_cfg, indent=2) + "\n", encoding="utf-8")

    if not TRACKER_PATH.exists() and (BASE_DIR / "job_tracker.example.csv").exists():
        shutil.copy2(BASE_DIR / "job_tracker.example.csv", TRACKER_PATH)
    if not ENV_PATH.exists() and (BASE_DIR / ".env.example").exists():
        shutil.copy2(BASE_DIR / ".env.example", ENV_PATH)

    print("\n" + "=" * 60)
    print(" Configuration Generated Successfully!")
    print("=" * 60)
    print(f"  [+] {PROFILE_PATH.name}      -> Candidate profile & skills")
    print(f"  [+] {PIPELINE_CONFIG_PATH.name} -> Dynamic pipeline & search settings")
    print(f"  [+] {TRACKER_PATH.name}         -> Application tracker")
    print("\nNext step: Authenticate LinkedIn, Naukri, and Gmail:")
    print("    python scripts/setup_auth.py --platform all\n")


if __name__ == "__main__":
    main()
