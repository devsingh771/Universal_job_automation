# Job Apply Automation (Portable Edition)

A clone-and-run, multi-platform job search, tracking, and automated application assistant.
Anyone can clone this repository, drop their resume into `resource/`, run a single setup script to generate all configs automatically, authenticate their own LinkedIn, Naukri, and Gmail accounts locally, and run the entire pipeline with **zero hardcoded personal details** and **no cron jobs**.

---

## Features

- **Automatic Resume Onboarding (`resource/` + `setup_resume.py`)**: Extracts name, email, phone, city, skills, experience years, and target roles from `.pdf`, `.docx`, or `.txt` resumes offline (with optional Gemini / Groq / OpenAI refinement if an API key is set in `.env`).
- **Dynamic Configuration (`pipeline_config.json` + `user_profile.json`)**: Every pipeline option—email report recipient/sender, target cities, experience range, tracks, daily caps, conflicting skills, custom queries, and Gmail watch keywords—is dynamically configured.
- **Multi-Platform Job Search (`multi_search.py`)**: Searches **Naukri, LinkedIn, Indeed, Instahyre, Cutshort, Foundit, and Wellfound**, scores job fitness against your profile skills, and syncs qualifying jobs into `job_tracker.csv`.
- **Automated & Review-Mode Applying (`apply_engine.py`)**: Fills forms, answers screening questions from `user_profile.json`, auto-attaches your resume from `resource/`, and saves screenshots in `applications/` on **LinkedIn (Easy Apply), Naukri, Indeed, and Instahyre**.
- **HR & Employee Contact Extraction (`contact_extractor.py`)**: Extracts HR/recruiter contacts, employee profiles, public email addresses, and phone numbers for target companies from job postings, LinkedIn company People pages, and official company websites into `company_contacts.csv` and `company_contacts.json`.
- **LinkedIn Connection & Message Automation (`linkedin_outreach.py`)**: Connects with extracted HR and employee contacts on LinkedIn with personalized connection notes and sends customizable message templates (in `review` preview mode or `auto` send mode).
- **Gmail & Portal Outcome Tracking (`check_gmail.py`)**: Checks Instahyre candidate activity/inbox and scans Gmail (via OAuth REST API or IMAP App Password) for replies from companies in your `job_tracker.csv`.
- **On-Demand Full Pipeline (`morning_pipeline.py`)**: Runs Search → Apply → Contact Extraction → Optional LinkedIn Outreach → Status Check → HTML & Text Email Report immediately when invoked (no cron/Task Scheduler required).
- **One-Click Chrome Tab Opener (`open_job.py`)**: Opens queued or external-ATS jobs directly in your Chrome profile.

---

## Project Structure

```text
Job_apply_automation_portable/
├── resource/                     # Drop your resume here (.pdf, .docx, or .txt)
├── scripts/
│   ├── config_loader.py          # Shared loader for user_profile.json, pipeline_config.json & resume
│   ├── setup_resume.py           # Parses resume in resource/ -> builds configs & tracker
│   ├── setup_auth.py             # Interactive browser login for LinkedIn, Naukri, Instahyre, Indeed & Gmail
│   ├── multi_search.py           # Profile-driven search across 7 portals + job_tracker.csv sync
│   ├── apply_engine.py           # Auto / review-mode apply engine + resume file attachment
│   ├── contact_extractor.py      # Extracts HR & employee contacts, emails, and phones for target companies
│   ├── linkedin_outreach.py      # LinkedIn connection requests & message template automation
│   ├── morning_pipeline.py       # On-demand end-to-end pipeline + email summary report
│   ├── check_gmail.py            # Instahyre portal & Gmail outcome scanner + pending queue
│   ├── gmail_client.py           # Gmail REST API (OAuth2 over HTTPS) helper
│   ├── open_job.py               # Cross-platform Chrome launcher for tracked jobs
│   └── scrape_naukri.py          # Standalone Naukri job scraper
├── .agents/skills/job-skill/     # Optional AI agent skill definition (SKILL.md)
├── .sessions/                    # Local browser cookies (created on login, gitignored)
├── applications/                 # Application & outreach screenshots (gitignored)
├── pipeline_config.example.json  # Template for all dynamic pipeline & search settings
├── user_profile.example.json     # Template for candidate profile & skills
├── job_tracker.example.csv       # Template for job application CSV tracker
├── company_contacts.example.csv  # Template for extracted HR/employee contacts & outreach status
├── .env.example                  # Template for Gmail App Password & optional LLM keys
└── requirements.txt              # Python dependencies
```

---

## 1. Prerequisites

- **Python 3.10+** (on Windows, check **"Add Python to PATH"** during installation)
- **Git**
- **Google Chrome** installed on your computer

---

## 2. Installation (After Cloning)

```bash
git clone <your-repo-url>
cd Job_apply_automation_portable
```

### Create & Activate Virtual Environment

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```
> If PowerShell blocks script execution, run once:
> ```powershell
> Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
> ```

**Windows (Command Prompt):**
```cmd
python -m venv .venv
.venv\Scripts\activate.bat
```

**macOS / Linux:**
```bash
python3 -m venv .venv
source .venv/bin/activate
```

### Install Dependencies & Playwright Browser
```bash
pip install --upgrade pip
pip install -r requirements.txt
python -m playwright install chromium
```

---

## 3. Resume Upload & Automatic Setup

1. **Copy your resume** (`.pdf`, `.docx`, or `.txt`) into the `resource/` folder.
2. **Run the resume configurator:**
   ```bash
   python scripts/setup_resume.py
   ```
   Useful flags:
   - `--file <path>`: Point to a resume outside `resource/` (automatically copies it into `resource/`).
   - `--non-interactive`: Skip prompts and accept all auto-detected defaults.

3. **What `setup_resume.py` generates automatically:**
   - `user_profile.json` — Candidate details, detected skills, roles, CTC, notice period, and target locations.
   - `pipeline_config.json` — Dynamic configuration for `morning_pipeline.py`, `multi_search.py`, `apply_engine.py`, and `check_gmail.py`.
   - `job_tracker.csv` — Application tracker (if not already present).
   - `.env` — Environment variables file (if not already present).

> **Optional AI Parsing Boost:** The local parser works completely offline using `pypdf` / `python-docx`. If you want AI-refined extraction, add `GEMINI_API_KEY`, `GROQ_API_KEY`, or `OPENAI_API_KEY` to `.env` before running `setup_resume.py`.

---

## 4. Authenticate LinkedIn, Naukri & Gmail

### A. Job Portals (`setup_auth.py`)
Log into each portal once so Playwright saves your browser cookies locally in `.sessions/`:

```bash
# Authenticate one platform at a time
python scripts/setup_auth.py --platform linkedin
python scripts/setup_auth.py --platform naukri
python scripts/setup_auth.py --platform instahyre
python scripts/setup_auth.py --platform indeed

# Or authenticate all portals + Gmail in sequence
python scripts/setup_auth.py --platform all
```

1. A real Chrome window opens to the platform's login page.
2. Sign in normally (including any OTP, 2FA, or CAPTCHA).
3. Once your dashboard/feed loads, return to the terminal and press **`Enter`**.

Check saved sessions anytime:
```bash
python scripts/setup_auth.py --platform status
```

### B. Gmail Setup (Choose Option 1 or Option 2)

#### Option 1: Gmail App Password in `.env` (Recommended — No Google Cloud Setup)
1. Enable **2-Step Verification** on your Google account.
2. Go to **Google Account → Security → App passwords** and generate a 16-character password.
3. Edit `.env`:
   ```env
   GMAIL_USER=your_email@gmail.com
   GMAIL_APP_PASSWORD=abcd efgh ijkl mnop
   ```
   *(Optionally add `GMAIL_USER_2` and `GMAIL_APP_PASSWORD_2` to scan a second inbox.)*

#### Option 2: Gmail REST API OAuth (`credentials.json`)
1. Create a **Desktop App** OAuth 2.0 Client ID in Google Cloud Console (with Gmail API enabled) and download `credentials.json` to the project root.
2. Run:
   ```bash
   python scripts/setup_auth.py --platform gmail
   ```
   This saves `token.json` locally for HTTPS Gmail sending and scanning.

---

## 5. Dynamic Configuration Reference (`pipeline_config.json`)

Edit `pipeline_config.json` anytime to control every aspect of the pipeline without touching any Python code:

| Section | Key | Description |
|---|---|---|
| `candidate` | `report_owner_name` | Name displayed in email reports |
| `candidate` | `report_recipient` | Destination email for pipeline summary reports |
| `candidate` | `gmail_sender` | Sender Gmail address |
| `candidate` | `secondary_gmail` | Optional secondary Gmail address for outcome scanning |
| `pipeline` | `default_track` | Default track: `"swe"`, `"testing"`, or `"all"` |
| `pipeline` | `apply_mode` | `"auto"` (submits) or `"review"` (captures preview screenshots only) |
| `pipeline` | `auto_apply_platforms` | Portals auto-applied by `morning_pipeline.py` (e.g. `["naukri", "linkedin"]`) |
| `pipeline` | `max_apply_per_execution` | Per-run safety caps per platform (`naukri`, `linkedin`, `indeed`, `instahyre`) |
| `pipeline` | `send_email_report` | `true` or `false` to enable/disable summary email after pipeline runs |
| `pipeline` | `delay_between_applications_seconds` | Wait time between applications (default `5`) |
| `pipeline` | `chrome_profile` | Chrome profile directory used by `open_job.py` (e.g. `"Default"`, `"Profile 1"`) |
| `search` | `max_job_age_days` | Freshness filter in days (default `1` = last 24h) |
| `search` | `exclude_remote` | `true` to skip remote roles, `false` to include remote |
| `search` | `target_locations` | List of preferred cities/regions (e.g. `["Bangalore", "Pune", "Remote"]`) |
| `search` | `max_experience_years` | Upper experience bound used to filter out senior roles |
| `search` | `minimum_fitness_score` | Minimum score (`0-100`) required to sync a job into `job_tracker.csv` |
| `search` | `conflicting_skills` | Skills/stacks to exclude automatically (e.g. `["php", "wordpress"]`) |
| `search` | `custom_queries` | Optional explicit search URLs for `naukri`, `linkedin`, `indeed` |
| `search` | `distribution` | Max jobs fetched per platform per run |
| `gmail_scanner` | `scan_from_tracker` | `true` to scan Gmail for company names in `job_tracker.csv` |
| `gmail_scanner` | `extra_watch_keywords` | Additional subject keywords to scan (e.g. `["Interview", "Shortlisted"]`) |
| `contact_extraction` | `enabled` | Enable HR & employee contact extraction during pipeline runs |
| `contact_extraction` | `max_companies_per_run` | Max target companies processed per run |
| `contact_extraction` | `crawl_company_website` | Crawl company website contact/careers/about pages for emails & phones |
| `contact_extraction` | `extract_linkedin_people` | Extract HR & employee profiles from LinkedIn company People pages |
| `linkedin_outreach` | `enabled` | Enable automated LinkedIn outreach in `morning_pipeline.py` (default `false`) |
| `linkedin_outreach` | `mode` | `"review"` (preview screenshots only) or `"auto"` (send invites/messages) |
| `linkedin_outreach` | `max_connect_per_run` | Max LinkedIn connection invitations per run |
| `linkedin_outreach` | `max_messages_per_run` | Max LinkedIn direct messages per run |
| `linkedin_outreach` | `templates` | Message & connection note templates (`hr_connect_note`, `employee_connect_note`, `hr_message_template`, `employee_message_template`) |

---

## 6. Usage & Commands

### Run the Full On-Demand Pipeline (`morning_pipeline.py`)
Runs Search → Auto-Apply → Status & Gmail Check → Email Report immediately (no cron required):
```bash
# Uses defaults from pipeline_config.json
python scripts/morning_pipeline.py

# Override track or mode via CLI
python scripts/morning_pipeline.py --track swe --mode auto
python scripts/morning_pipeline.py --track testing --mode auto
python scripts/morning_pipeline.py --track all --mode auto
```

### Run Individual Stages

**A. Search Jobs (`multi_search.py`):**
```bash
python scripts/multi_search.py --track swe
python scripts/multi_search.py --track testing
python scripts/multi_search.py --naukri-count 10 --linkedin-count 10 --indeed-count 5
```
*(Or standalone Naukri scraper: `python scripts/scrape_naukri.py` or `python scripts/scrape_naukri.py --headless`.)*

**B. Apply to Tracked Jobs (`apply_engine.py`):**
```bash
# Review mode (saves preview screenshots in applications/ without final submit)
python scripts/apply_engine.py --platform linkedin --mode review

# Auto mode
python scripts/apply_engine.py --platform naukri --mode auto --track swe
python scripts/apply_engine.py --platform linkedin --mode auto --track swe
python scripts/apply_engine.py --platform indeed --mode auto --track testing
python scripts/apply_engine.py --platform instahyre --mode auto --track all

# Apply to a single Job ID from job_tracker.csv
python scripts/apply_engine.py --platform linkedin --mode review --job-id LIN-123456-1
```

**C. Open Pending / External Jobs in Chrome (`open_job.py`):**
```bash
python scripts/open_job.py --list
python scripts/open_job.py 1
python scripts/open_job.py --id LIN-123456-1
python scripts/open_job.py --all --profile "Default"
```

**D. Check Status & Gmail Outcomes (`check_gmail.py`):**
```bash
python scripts/check_gmail.py
```

**E. Extract HR & Employee Contacts (`contact_extractor.py`):**
```bash
# Extract HR contacts, employee profiles, emails & phones for companies in search/tracker
python scripts/contact_extractor.py --source both

# Target a specific company or Job ID
python scripts/contact_extractor.py --company "Acme Corp"
python scripts/contact_extractor.py --job-id LIN-123456-1
```

**F. LinkedIn Connection & Message Outreach (`linkedin_outreach.py`):**
```bash
# Review mode (saves screenshots in applications/outreach/ without sending)
python scripts/linkedin_outreach.py --mode review --action all --limit 10 --visible

# Auto mode: send connection requests with personalized notes to HR contacts
python scripts/linkedin_outreach.py --mode auto --action connect --category hr --limit 10

# Auto mode: send follow-up message template to 1st-degree connections
python scripts/linkedin_outreach.py --mode auto --action message --company "Acme Corp"
```

### Optional: Use as an AI Agent Skill
If your AI coding assistant supports `.agents/skills/job-skill/SKILL.md`, you can run `/job-skill setup`, `/job-skill search`, `/job-skill apply`, `/job-skill status`, or `/job-skill pipeline`.

---

## 7. Troubleshooting

- **Unicode/emoji print errors on Windows CMD/PowerShell:**
  ```powershell
  $env:PYTHONUTF8=1
  ```
- **Playwright Chromium browser missing:**
  ```bash
  python -m playwright install chromium
  ```
- **Session expired (`linkedin` / `naukri` / `indeed` redirects to login):**
  Re-run authentication for that platform:
  ```bash
  python scripts/setup_auth.py --platform linkedin
  ```
- **Naukri or Indeed opens a visible browser window during `apply_engine.py`:**
  This is intentional (`headless=False`) to reduce bot/Cloudflare detection during form submission.

---

## 8. Privacy & Git Safety

All sensitive files and personal artifacts are excluded in `.gitignore`, so cloning/pushing never leaks your data:
- `resource/*.pdf`, `resource/*.docx`, `resource/*.doc`, `resource/*.txt`
- `user_profile.json`, `pipeline_config.json`, `job_tracker.csv`, `company_contacts.csv`, `company_contacts.json`
- `.env`, `credentials.json`, `token.json`
- `.sessions/`, `applications/`, `multi_platform_search.json`, `scraped_naukri_jobs.json`, `.venv/`
