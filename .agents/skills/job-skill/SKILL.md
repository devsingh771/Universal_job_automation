---
name: job-skill
description: >
  Portable AI-powered job search and automated application assistant. Reads candidate profile
  from resource/ + user_profile.json + pipeline_config.json, searches multiple job boards,
  scores match dynamically against the candidate's own skills and locations, auto-applies on
  LinkedIn, Naukri, Indeed, and Instahyre, tracks applications in job_tracker.csv, and checks
  application outcomes via Gmail.
  Commands: /job-skill help | /job-skill setup | /job-skill search | /job-skill apply | /job-skill contacts | /job-skill outreach | /job-skill status | /job-skill pipeline
---

# Job Search Assistant (Portable Edition)

## First-Run Setup
If `user_profile.json` or `pipeline_config.json` does not exist yet:
1. Ask the user to place their resume (`.pdf`, `.docx`, or `.txt`) inside `resource/` (or pass it in chat and save it to `resource/`).
2. Run `python scripts/setup_resume.py` to generate `user_profile.json`, `pipeline_config.json`, `job_tracker.csv`, and `.env`.
3. Guide the user to run `python scripts/setup_auth.py --platform all` (or individual platforms: `linkedin`, `naukri`, `instahyre`, `indeed`, `gmail`) to authenticate locally.

## Commands

- `/job-skill setup`: Parse resume in `resource/` using `scripts/setup_resume.py` and verify `pipeline_config.json`.
- `/job-skill search [--track swe|testing|all]`: Run `python scripts/multi_search.py --track <track>` using the candidate's dynamic profile & `pipeline_config.json`.
- `/job-skill apply [--platform linkedin|naukri|indeed|instahyre] [--mode review|auto] [--track swe|testing|all]`: Run `python scripts/apply_engine.py`.
- `/job-skill contacts [--company "..."] [--source search|tracker|both]`: Extract HR contacts, employee profiles, emails, and phone numbers for target companies using `python scripts/contact_extractor.py`.
- `/job-skill outreach [--mode review|auto] [--action connect|message|all] [--category all|hr|employee]`: Connect on LinkedIn and send message templates using `python scripts/linkedin_outreach.py`.
- `/job-skill status`: Run `python scripts/check_gmail.py` to inspect Instahyre activity, Gmail responses, and the pending queue.
- `/job-skill pipeline [--track swe|testing|all] [--mode auto|review]`: Run `python scripts/morning_pipeline.py` on demand (no cron setup needed).

## Privacy & Safety
- Never commit or share `.sessions/`, `credentials.json`, `token.json`, `.env`, `user_profile.json`, `pipeline_config.json`, `company_contacts.csv`, `company_contacts.json`, or resumes in `resource/`.
- Always read configuration dynamically from `user_profile.json` and `pipeline_config.json`.
