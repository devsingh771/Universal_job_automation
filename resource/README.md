# Resume Resource Folder

Place your resume file in this folder (`.pdf`, `.docx`, or `.txt`), then run from the project root:

```bash
python scripts/setup_resume.py
```

This automatically parses your resume and generates:
- `user_profile.json` (your candidate details, skills, roles, CTC, and search preferences)
- `pipeline_config.json` (dynamic configuration for `morning_pipeline.py`, `multi_search.py`, `apply_engine.py`, and `check_gmail.py`)
- `job_tracker.csv` and `.env` (initialized from templates if not present)

> Your personal resume files (`.pdf`, `.docx`, `.doc`, `.txt`) in this folder are ignored by `.gitignore` so they are never accidentally pushed to GitHub.
