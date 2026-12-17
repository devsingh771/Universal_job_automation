import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts import config_loader, contact_extractor, email_outreach, linkedin_outreach, morning_pipeline, multi_search


class TestConfigAndExtraction(unittest.TestCase):
    def test_default_pipeline_config_has_new_sections(self):
        cfg = config_loader.load_pipeline_config()
        self.assertIn("contact_extraction", cfg)
        self.assertIn("linkedin_outreach", cfg)
        self.assertIn("email_outreach", cfg)
        templates = cfg["linkedin_outreach"]["templates"]
        for key in ("hr_connect_note", "employee_connect_note", "hr_message_template", "employee_message_template"):
            self.assertIn(key, templates)
            self.assertTrue(len(templates[key]) > 20)
        email_templates = cfg["email_outreach"]["templates"]
        for key in ("hr_email_subject", "hr_email_body", "employee_email_subject", "employee_email_body", "company_email_subject", "company_email_body"):
            self.assertIn(key, email_templates)
            self.assertTrue(len(email_templates[key]) > 15)

    def test_extract_emails_filters_noise_and_prioritizes_hr(self):
        text = """
        Contact our team at info@acmecorp.in or careers@acmecorp.in.
        Ignore logo@2x.png, noreply@acmecorp.in, error@sentry.io, demo@example.com.
        Recruiter direct: priya.sharma@acmecorp.in
        """
        emails = contact_extractor.extract_emails_from_text(text, company_domain="acmecorp.in")
        self.assertEqual(emails[0], "careers@acmecorp.in")
        self.assertIn("priya.sharma@acmecorp.in", emails)
        self.assertIn("info@acmecorp.in", emails)
        self.assertNotIn("logo@2x.png", emails)
        self.assertNotIn("noreply@acmecorp.in", emails)
        self.assertNotIn("error@sentry.io", emails)
        self.assertNotIn("demo@example.com", emails)

    def test_extract_phones_and_html_ignores_scripts_and_dates(self):
        html = """
        <html>
          <head><script>var ts = 1797099353; var fake = "9999999999"; var dt = "2026-12-13";</script></head>
          <body>
            <p>Posted on 2026-12-13. Job ID 1797099353.</p>
            <p>Call HR at +91 98765 43210 or <a href="tel:+91-9811122334">Call Office</a>.</p>
            <a href="mailto:talent@acmecorp.in">Email Talent</a>
          </body>
        </html>
        """
        emails, phones = contact_extractor.extract_emails_and_phones_from_html(html, company_domain="acmecorp.in")
        self.assertEqual(emails, ["talent@acmecorp.in"])
        self.assertEqual(phones, ["+91-9811122334", "+91-9876543210"])

        # US toll-free numbers must not be mislabeled as +91
        self.assertEqual(contact_extractor._normalize_phone("+1-800-435-4000"), "+18004354000")
        self.assertEqual(contact_extractor._normalize_phone("800-435-4000"), "800-435-4000")
        self.assertEqual(
            contact_extractor._extract_company_from_title(
                "Forward Deployed Engineer (Python + AI) - Remote - USA at FullStack — Lansing, MI | LinkedIn Jobs"
            ),
            "FullStack",
        )

    def test_classify_and_match_person_email(self):
        self.assertEqual(contact_extractor.classify_contact_category("Senior Technical Recruiter"), "HR")
        self.assertEqual(contact_extractor.classify_contact_category("Engineering Manager"), "Hiring Manager")
        self.assertEqual(contact_extractor.classify_contact_category("Backend Software Engineer"), "Employee")

        matched = contact_extractor.match_email_to_person(
            "Priya Sharma",
            ["careers@acmecorp.in", "priya.sharma@acmecorp.in", "rahul@acmecorp.in"],
        )
        self.assertEqual(matched, "priya.sharma@acmecorp.in")

    def test_save_contacts_deduplicates_and_preserves_outreach_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            csv_path = tmp_dir / "company_contacts.csv"
            json_path = tmp_dir / "company_contacts.json"

            with patch.object(contact_extractor, "CONTACTS_CSV_PATH", csv_path), \
                 patch.object(contact_extractor, "CONTACTS_JSON_PATH", json_path):
                first_batch = [{
                    "Date Extracted": "2026-12-13",
                    "Company": "Acme Corp",
                    "Company Domain": "acmecorp.in",
                    "Job Role": "Backend Engineer",
                    "Job URL": "https://example.com/job/1",
                    "Contact Name": "Priya Sharma",
                    "Contact Category": "HR",
                    "Contact Title": "Talent Acquisition Lead",
                    "Email": "",
                    "Email Source": "",
                    "Phone": "",
                    "Phone Source": "",
                    "LinkedIn URL": "https://www.linkedin.com/in/priya-sharma/",
                    "Connection Degree": "2nd",
                    "Outreach Status": "Extracted",
                    "Last Action Date": "",
                    "Message Used": "",
                    "Notes": "",
                }]
                added, updated = contact_extractor.save_contacts(first_batch)
                self.assertEqual((added, updated), (1, 0))

                # Simulate outreach update in CSV
                rows = contact_extractor.load_existing_contacts()
                rows[0]["Outreach Status"] = "Connection Sent"
                with open(csv_path, "w", newline="", encoding="utf-8") as f:
                    w = csv.DictWriter(f, fieldnames=contact_extractor.CONTACTS_FIELDNAMES)
                    w.writeheader()
                    w.writerows(rows)

                # Re-run extraction with newly discovered email for the same LinkedIn person
                second_batch = [{
                    **first_batch[0],
                    "Email": "priya.sharma@acmecorp.in",
                    "Email Source": "company_website",
                    "Outreach Status": "Extracted",
                }]
                added2, updated2 = contact_extractor.save_contacts(second_batch)
                self.assertEqual((added2, updated2), (0, 1))

                final_rows = contact_extractor.load_existing_contacts()
                self.assertEqual(len(final_rows), 1)
                self.assertEqual(final_rows[0]["Outreach Status"], "Connection Sent")
                self.assertEqual(final_rows[0]["Email"], "priya.sharma@acmecorp.in")

                json_data = json.loads(json_path.read_text(encoding="utf-8"))
                self.assertEqual(len(json_data), 1)


class TestLinkedInOutreachTemplates(unittest.TestCase):
    def test_render_message_template_and_truncation(self):
        profile = {
            "name": "Alex Verma",
            "current_role": "Backend Engineer",
            "total_experience_years": 2,
            "skills": ["Python", "FastAPI", "PostgreSQL", "Docker"],
            "email": "alex@example.com",
            "phone": "+91-9876543210",
        }
        contact = {
            "Company": "Acme Corp",
            "Job Role": "Python Backend Developer",
            "Job URL": "https://www.linkedin.com/jobs/view/123456789/",
            "Contact Name": "Neha Kapoor",
            "Contact Category": "HR",
            "Contact Title": "Technical Recruiter",
        }
        cfg = config_loader.load_pipeline_config()["linkedin_outreach"]

        hr_note_tmpl = linkedin_outreach._select_template(contact, "connect", cfg)
        note = linkedin_outreach.render_message_template(hr_note_tmpl, contact, profile, max_chars=280)
        self.assertIn("Neha", note)
        self.assertIn("Acme Corp", note)
        self.assertIn("Python Backend Developer", note)
        self.assertLessEqual(len(note), 280)

        emp_contact = {**contact, "Contact Category": "Employee", "Contact Name": "Rohit Mehta"}
        emp_msg_tmpl = linkedin_outreach._select_template(emp_contact, "message", cfg)
        msg = linkedin_outreach.render_message_template(emp_msg_tmpl, emp_contact, profile)
        self.assertIn("Hi Rohit,", msg)
        self.assertIn("referral", msg.lower())
        self.assertIn("Alex Verma", msg)

    def test_truncate_note_preserves_word_boundary(self):
        long_text = "word " * 80
        truncated = linkedin_outreach.truncate_note(long_text, max_chars=50)
        self.assertLessEqual(len(truncated), 50)
        self.assertTrue(truncated.endswith("..."))
        self.assertEqual(truncated, "word word word word word word word word word...")

    def test_load_target_jobs_and_pipeline_report_include_contacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            search_json = tmp_dir / "multi_platform_search.json"
            tracker_csv = tmp_dir / "job_tracker.csv"
            search_json.write_text(
                json.dumps([
                    {"platform": "LinkedIn", "company": "Acme Corp", "role": "Python Developer", "url": "https://linkedin.com/jobs/view/1"},
                    {"platform": "Naukri", "company": "Acme Corp", "role": "SDE 1", "url": "https://naukri.com/job/2"},
                ]),
                encoding="utf-8",
            )
            tracker_csv.write_text(
                "Date Found,Company,Role,Job ID,Platform,Location,Posted Date,Job URL,Fitness Score,Resume Generated,Cover Letter,Status,Date Applied,Response Date,Outcome,Interview Stage,Notes\n"
                "2026-12-13,Beta Systems,QA Engineer,NAU-1,Naukri,Bangalore,Today,https://naukri.com/job/3,75% Fit,,,Ready to Apply,,,,,\n",
                encoding="utf-8",
            )

            with patch.object(contact_extractor, "SEARCH_CACHE_PATH", search_json), \
                 patch.object(contact_extractor, "TRACKER_PATH", tracker_csv):
                targets = contact_extractor.load_target_jobs(source="both", max_companies=10)
                self.assertEqual(len(targets), 2)
                self.assertEqual([t["company"] for t in targets], ["Acme Corp", "Beta Systems"])

            profile = {"name": "Alex", "total_experience_years": 2, "current_ctc_lpa": 5, "expected_ctc_lpa": 8, "notice_period_days": 30}
            cfg = config_loader.load_pipeline_config()
            run_activity = {
                "scraped_jobs": [{"company": "Acme & Co", "role": "SDET"}],
                "applied_jobs": [{"Company": "Beta <Labs>", "Role": "QA Engineer", "Platform": "Naukri"}],
                "ready_jobs": [
                    {
                        "company": "Acme & Co",
                        "role": "Test Engineer <Python>",
                        "platform": "Instahyre",
                        "location": "Gurgaon",
                        "fitness": "90% Fit",
                        "url": "https://www.instahyre.com/job-1/",
                        "status": "Ready to Apply",
                    }
                ],
                "extracted_contacts": [
                    {
                        "Company": "Acme Corp",
                        "Contact Name": "Priya Sharma",
                        "Contact Category": "HR",
                        "Contact Title": "Senior Technical Recruiter",
                        "Email": "priya@acmecorp.in",
                        "Phone": "+91-9876543210",
                        "LinkedIn URL": "https://www.linkedin.com/in/priya-sharma/",
                        "Outreach Status": "Connection Sent",
                    }
                ],
            }
            with patch.object(morning_pipeline, "TRACKER_PATH", tracker_csv):
                text_rep, html_rep = morning_pipeline.generate_status_report(
                    profile, cfg, "[+] Checked Instahyre: 1 viewed", "swe", run_activity
                )
                self.assertIn("Priya Sharma", text_rep)
                self.assertIn("priya@acmecorp.in", html_rep)
                self.assertIn("mailto:priya@acmecorp.in", html_rep)
                self.assertIn("tel:+919876543210", html_rep)
                self.assertIn("https://www.linkedin.com/in/priya-sharma/", html_rep)
                self.assertIn("Apply &rarr;", html_rep)
                self.assertIn("Beta &lt;Labs&gt;", html_rep)
                self.assertIn("Checked Instahyre: 1 viewed", html_rep)


class TestEmailOutreachAndPipeline(unittest.TestCase):
    def test_email_outreach_auto_sends_deduplicates_and_preserves_connection_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            csv_path = tmp_dir / "company_contacts.csv"
            json_path = tmp_dir / "company_contacts.json"
            outreach_dir = tmp_dir / "outreach"
            resume_file = tmp_dir / "resume.pdf"
            resume_file.write_bytes(b"%PDF-1.4 mock")

            rows = [
                {
                    "Date Extracted": "2026-12-13",
                    "Company": "Acme Corp",
                    "Company Domain": "acmecorp.in",
                    "Job Role": "QA Engineer",
                    "Job URL": "https://example.com/job/1",
                    "Contact Name": "Priya Sharma",
                    "Contact Category": "HR",
                    "Contact Title": "Recruiter",
                    "Email": "priya@acmecorp.in",
                    "Email Source": "linkedin_bio",
                    "Phone": "",
                    "Phone Source": "",
                    "LinkedIn URL": "https://www.linkedin.com/in/priya-sharma/",
                    "Connection Degree": "2nd",
                    "Outreach Status": "Connection Sent",
                    "Last Action Date": "2026-12-13",
                    "Message Used": "",
                    "Notes": "",
                },
                {
                    "Date Extracted": "2026-12-13",
                    "Company": "Acme Corp",
                    "Company Domain": "acmecorp.in",
                    "Job Role": "QA Engineer",
                    "Job URL": "https://example.com/job/1",
                    "Contact Name": "Duplicate Priya",
                    "Contact Category": "HR",
                    "Contact Title": "Recruiter",
                    "Email": "priya@acmecorp.in",
                    "Email Source": "company_website",
                    "Phone": "",
                    "Phone Source": "",
                    "LinkedIn URL": "",
                    "Connection Degree": "",
                    "Outreach Status": "Extracted",
                    "Last Action Date": "",
                    "Message Used": "",
                    "Notes": "",
                },
                {
                    "Date Extracted": "2026-12-13",
                    "Company": "Acme Corp",
                    "Company Domain": "acmecorp.in",
                    "Job Role": "QA Engineer",
                    "Job URL": "https://example.com/job/1",
                    "Contact Name": "NoReply Bot",
                    "Contact Category": "Company Contact",
                    "Contact Title": "",
                    "Email": "noreply@acmecorp.in",
                    "Email Source": "company_website",
                    "Phone": "",
                    "Phone Source": "",
                    "LinkedIn URL": "",
                    "Connection Degree": "",
                    "Outreach Status": "Extracted",
                    "Last Action Date": "",
                    "Message Used": "",
                    "Notes": "",
                },
            ]
            with open(csv_path, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=contact_extractor.CONTACTS_FIELDNAMES)
                w.writeheader()
                w.writerows(rows)

            profile = {
                "name": "Alex Verma",
                "current_role": "QA Engineer",
                "total_experience_years": 2,
                "skills": ["Python", "Selenium", "Playwright"],
                "email": "alex@gmail.com",
                "phone": "+91-9876543210",
            }
            cfg = config_loader.load_pipeline_config()
            cfg["email_outreach"]["delay_between_emails_seconds"] = 0

            dispatched = []

            def fake_dispatch(cfg, profile, to_email, subject, text_body, attachments=None):
                dispatched.append((to_email, subject, [p.name for p in (attachments or [])]))
                return True

            with patch.object(linkedin_outreach, "CONTACTS_CSV_PATH", csv_path), \
                 patch.object(linkedin_outreach, "CONTACTS_JSON_PATH", json_path), \
                 patch.object(email_outreach, "CONTACTS_CSV_PATH", csv_path), \
                 patch.object(email_outreach, "OUTREACH_DIR", outreach_dir), \
                 patch.object(email_outreach, "load_profile", return_value=profile), \
                 patch.object(email_outreach, "load_pipeline_config", return_value=cfg), \
                 patch.object(email_outreach, "find_resume_file", return_value=resume_file), \
                 patch.object(email_outreach, "_resolve_gmail_sender", return_value=("alex@gmail.com", "app-pw")), \
                 patch.object(email_outreach, "_dispatch_email", side_effect=fake_dispatch):
                stats = email_outreach.run_email_outreach(mode="auto")
                self.assertEqual(stats["sent"], 1)
                self.assertEqual(len(dispatched), 1)
                self.assertEqual(dispatched[0][0], "priya@acmecorp.in")
                self.assertEqual(dispatched[0][2], ["resume.pdf"])

                updated = linkedin_outreach._load_contacts_rows()
                self.assertEqual(updated[0]["Outreach Status"], "Connection Sent + Email Sent")
                self.assertIn("Email Sent: priya@acmecorp.in", updated[0]["Notes"])

                # Second run should skip Priya since she was already emailed
                stats2 = email_outreach.run_email_outreach(mode="auto")
                self.assertEqual(stats2["sent"], 0)
                self.assertEqual(len(dispatched), 1)

    def test_morning_pipeline_runs_extract_email_and_linkedin_in_same_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            sessions_dir = tmp_dir / ".sessions"
            sessions_dir.mkdir()
            (sessions_dir / "linkedin_state.json").write_text("{}", encoding="utf-8")

            cfg = config_loader.load_pipeline_config()
            cfg["pipeline"]["auto_apply_platforms"] = []
            cfg["pipeline"]["send_email_report"] = False
            cfg["contact_extraction"]["enabled"] = True
            cfg["email_outreach"]["enabled"] = True
            cfg["email_outreach"]["mode"] = "auto"
            cfg["linkedin_outreach"]["enabled"] = True
            cfg["linkedin_outreach"]["mode"] = "auto"

            ran_cmds = []

            def fake_run_logged(cmd, desc):
                ran_cmds.append(cmd)
                return "OK"

            with patch.object(morning_pipeline, "SESSIONS_DIR", sessions_dir), \
                 patch.object(morning_pipeline, "TRACKER_PATH", tmp_dir / "tracker.csv"), \
                 patch.object(morning_pipeline, "CONTACTS_CSV_PATH", tmp_dir / "contacts.csv"), \
                 patch.object(morning_pipeline, "SEARCH_CACHE_PATH", tmp_dir / "search.json"), \
                 patch.object(morning_pipeline, "load_profile", return_value={"name": "Alex"}), \
                 patch.object(morning_pipeline, "load_pipeline_config", return_value=cfg), \
                 patch.object(morning_pipeline, "wait_for_internet", return_value=True), \
                 patch.object(morning_pipeline, "run_command_logged", side_effect=fake_run_logged):
                morning_pipeline.run_pipeline(track="testing", mode="review")

            scripts_called = [cmd[1] for cmd in ran_cmds]
            self.assertIn("scripts/contact_extractor.py", scripts_called)
            self.assertIn("scripts/email_outreach.py", scripts_called)
            self.assertIn("scripts/linkedin_outreach.py", scripts_called)

            extract_cmd = next(cmd for cmd in ran_cmds if cmd[1] == "scripts/contact_extractor.py")
            email_cmd = next(cmd for cmd in ran_cmds if cmd[1] == "scripts/email_outreach.py")
            li_cmd = next(cmd for cmd in ran_cmds if cmd[1] == "scripts/linkedin_outreach.py")
            self.assertEqual(extract_cmd[extract_cmd.index("--source") + 1], "search")
            self.assertIn("--mode", email_cmd)
            self.assertEqual(email_cmd[email_cmd.index("--mode") + 1], "auto")
            self.assertIn("--mode", li_cmd)
            self.assertEqual(li_cmd[li_cmd.index("--mode") + 1], "auto")

    def test_linkedin_outreach_skips_non_first_degree_after_connect_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            sessions_dir = tmp_dir / ".sessions"
            sessions_dir.mkdir()
            (sessions_dir / "linkedin_state.json").write_text("{}", encoding="utf-8")
            csv_path = tmp_dir / "company_contacts.csv"
            json_path = tmp_dir / "company_contacts.json"

            rows = [
                {
                    "Date Extracted": "2026-12-13",
                    "Company": "Acme",
                    "Company Domain": "acme.com",
                    "Job Role": "QA",
                    "Job URL": "https://example.com/1",
                    "Contact Name": "C1",
                    "Contact Category": "HR",
                    "Contact Title": "Recruiter",
                    "Email": "",
                    "Email Source": "",
                    "Phone": "",
                    "Phone Source": "",
                    "LinkedIn URL": "https://www.linkedin.com/in/c1/",
                    "Connection Degree": "2nd",
                    "Outreach Status": "Extracted",
                    "Last Action Date": "",
                    "Message Used": "",
                    "Notes": "",
                },
                {
                    "Date Extracted": "2026-12-13",
                    "Company": "Acme",
                    "Company Domain": "acme.com",
                    "Job Role": "QA",
                    "Job URL": "https://example.com/1",
                    "Contact Name": "C2",
                    "Contact Category": "HR",
                    "Contact Title": "Recruiter",
                    "Email": "",
                    "Email Source": "",
                    "Phone": "",
                    "Phone Source": "",
                    "LinkedIn URL": "https://www.linkedin.com/in/c2/",
                    "Connection Degree": "2nd",
                    "Outreach Status": "Extracted",
                    "Last Action Date": "",
                    "Message Used": "",
                    "Notes": "",
                },
                {
                    "Date Extracted": "2026-12-13",
                    "Company": "Acme",
                    "Company Domain": "acme.com",
                    "Job Role": "QA",
                    "Job URL": "https://example.com/1",
                    "Contact Name": "C3",
                    "Contact Category": "Employee",
                    "Contact Title": "SDET",
                    "Email": "",
                    "Email Source": "",
                    "Phone": "",
                    "Phone Source": "",
                    "LinkedIn URL": "https://www.linkedin.com/in/c3/",
                    "Connection Degree": "3rd",
                    "Outreach Status": "Extracted",
                    "Last Action Date": "",
                    "Message Used": "",
                    "Notes": "",
                },
                {
                    "Date Extracted": "2026-12-13",
                    "Company": "Acme",
                    "Company Domain": "acme.com",
                    "Job Role": "QA",
                    "Job URL": "https://example.com/1",
                    "Contact Name": "C4",
                    "Contact Category": "HR",
                    "Contact Title": "Recruiter",
                    "Email": "",
                    "Email Source": "",
                    "Phone": "",
                    "Phone Source": "",
                    "LinkedIn URL": "https://www.linkedin.com/in/c4/",
                    "Connection Degree": "1st",
                    "Outreach Status": "Extracted",
                    "Last Action Date": "",
                    "Message Used": "",
                    "Notes": "",
                },
                {
                    "Date Extracted": "2026-12-13",
                    "Company": "Acme",
                    "Company Domain": "acme.com",
                    "Job Role": "QA",
                    "Job URL": "https://example.com/1",
                    "Contact Name": "C5",
                    "Contact Category": "Employee",
                    "Contact Title": "Engineer",
                    "Email": "",
                    "Email Source": "",
                    "Phone": "",
                    "Phone Source": "",
                    "LinkedIn URL": "https://www.linkedin.com/in/c5/",
                    "Connection Degree": "2nd",
                    "Outreach Status": "Extracted",
                    "Last Action Date": "",
                    "Message Used": "",
                    "Notes": "",
                },
            ]
            with open(csv_path, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=contact_extractor.CONTACTS_FIELDNAMES)
                w.writeheader()
                w.writerows(rows)

            visited_urls = []

            class FakeLocator:
                def __init__(self, text=""):
                    self._text = text

                @property
                def first(self):
                    return self

                def count(self):
                    return 1

                def inner_text(self):
                    return self._text

            class FakePage:
                url = "https://www.linkedin.com/in/c1/"

                def goto(self, url, **kwargs):
                    visited_urls.append(url)
                    self.url = url

                def wait_for_timeout(self, ms):
                    pass

                def locator(self, sel):
                    if self.url.endswith("/c4/"):
                        return FakeLocator("C4\n1st degree connection")
                    return FakeLocator("C1\n2nd degree connection")

            class FakeContext:
                def add_init_script(self, s):
                    pass

                def new_page(self):
                    return FakePage()

                def storage_state(self, path):
                    pass

            class FakeBrowser:
                def new_context(self, **kwargs):
                    return FakeContext()

                def close(self):
                    pass

            class FakeChromium:
                def launch(self, **kwargs):
                    return FakeBrowser()

            class FakePW:
                chromium = FakeChromium()

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    pass

            cfg = config_loader.load_pipeline_config()
            cfg["linkedin_outreach"]["delay_between_actions_seconds"] = 0
            profile = {"name": "Alex", "total_experience_years": 2, "skills": ["Python"]}

            with patch.object(linkedin_outreach, "SESSIONS_DIR", sessions_dir), \
                 patch.object(linkedin_outreach, "CONTACTS_CSV_PATH", csv_path), \
                 patch.object(linkedin_outreach, "CONTACTS_JSON_PATH", json_path), \
                 patch.object(linkedin_outreach, "load_profile", return_value=profile), \
                 patch.object(linkedin_outreach, "load_pipeline_config", return_value=cfg), \
                 patch.object(linkedin_outreach, "_send_linkedin_connection", return_value="Connection Sent"), \
                 patch.object(linkedin_outreach, "_send_linkedin_message", return_value="Message Sent"), \
                 patch("playwright.sync_api.sync_playwright", return_value=FakePW()):
                stats = linkedin_outreach.run_outreach(mode="auto", action="all", limit=1)

            self.assertEqual(visited_urls, [
                "https://www.linkedin.com/in/c1/",
                "https://www.linkedin.com/in/c4/",
            ])
            self.assertEqual(stats["connected"], 1)
            self.assertEqual(stats["messaged"], 1)
            self.assertEqual(stats["skipped"], 2)

    def test_remote_jobs_excluded_by_location_and_fitness_filters(self):
        cfg = config_loader.load_pipeline_config()
        search_cfg = dict(cfg["search"])
        search_cfg["exclude_remote"] = True
        profile = {"skills": ["Python", "Selenium", "Playwright"], "search_strategy": {}}

        self.assertEqual(
            multi_search.calculate_fitness("SDET Remote Python Selenium", "testing", profile, search_cfg),
            0,
        )
        self.assertEqual(
            multi_search.calculate_fitness("QA Engineer Work-from-Home Gurgaon", "testing", profile, search_cfg),
            0,
        )
        self.assertGreater(
            multi_search.calculate_fitness("SDET Hybrid Gurgaon Python Selenium", "testing", profile, search_cfg),
            0,
        )
        self.assertFalse(
            multi_search._matches_location("Remote, Gurgaon", "SDET Remote", ["gurgaon", "noida"], allow_remote=False)
        )
        self.assertFalse(
            multi_search._matches_location("San Francisco, CA", "SDET", ["gurgaon", "noida"], allow_remote=False)
        )
        self.assertTrue(
            multi_search._matches_location("Gurgaon", "SDET Hybrid Gurgaon", ["gurgaon", "noida"], allow_remote=False)
        )

    def test_experience_filter_rejects_over_two_years(self):
        cfg = config_loader.load_pipeline_config()
        search_cfg = dict(cfg["search"])
        search_cfg["max_experience_years"] = 2
        profile = {"skills": ["Python", "Selenium", "Playwright"], "search_strategy": {}}

        # Instahyre & Wellfound >2 yrs formats must be rejected
        self.assertEqual(
            multi_search.calculate_fitness("Test Engineer (Playwright & Selenium) Gurgaon 3-7 Years", "testing", profile, search_cfg),
            0,
        )
        self.assertEqual(
            multi_search.calculate_fitness("SDET In office Gurgaon 3 years of exp", "testing", profile, search_cfg),
            0,
        )
        self.assertEqual(
            multi_search.calculate_fitness("SDET In office Noida 6 years of exp", "testing", profile, search_cfg),
            0,
        )
        # Body text mentioning "not for freshers" must not bypass experience filter
        self.assertEqual(
            multi_search.calculate_fitness("QA Engineer Gurgaon 4+ years experience (not for freshers)", "testing", profile, search_cfg),
            0,
        )
        # 0-2 and 1-3 years should pass
        self.assertGreater(
            multi_search.calculate_fitness("QA Engineer Gurgaon 1-3 Years Python Selenium", "testing", profile, search_cfg),
            0,
        )
        self.assertGreater(
            multi_search.calculate_fitness("SDET Noida 0-2 years of exp Playwright", "testing", profile, search_cfg),
            0,
        )


class TestDelhiNcrTargetCompanyHighlighting(unittest.TestCase):
    def test_target_companies_parser_and_matching(self):
        from scripts import target_companies

        entries = target_companies.load_target_companies()
        self.assertGreaterEqual(len(entries), 70)
        self.assertEqual(target_companies.match_target_company("Info Edge India Ltd", entries)["matched_name"], "Info Edge")
        self.assertEqual(target_companies.match_target_company("One97 Communications", entries)["matched_name"], "Paytm")
        self.assertEqual(target_companies.match_target_company("QA InfoTech Pvt. Ltd.", entries)["matched_name"], "QA InfoTech")
        self.assertEqual(target_companies.match_target_company("HCL Technologies", entries)["matched_name"], "HCLTech")
        self.assertEqual(target_companies.match_target_company("To The New Pvt Ltd", entries)["matched_name"], "To The New")
        self.assertIsNone(target_companies.match_target_company("PW", entries))
        self.assertIsNone(target_companies.match_target_company("Unknown Random Labs", entries))

    def test_contact_extractor_prioritizes_target_companies(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            search_json = tmp_dir / "multi_platform_search.json"
            tracker_csv = tmp_dir / "job_tracker.csv"
            search_json.write_text(
                json.dumps([
                    {"platform": "Naukri", "company": "Random Alpha Pvt Ltd", "role": "QA", "url": "https://naukri.com/1"},
                    {"platform": "Naukri", "company": "Random Beta Pvt Ltd", "role": "QA", "url": "https://naukri.com/2"},
                    {"platform": "LinkedIn", "company": "To The New", "role": "QA Engineer", "url": "https://linkedin.com/jobs/view/3"},
                ]),
                encoding="utf-8",
            )
            with patch.object(contact_extractor, "SEARCH_CACHE_PATH", search_json), \
                 patch.object(contact_extractor, "TRACKER_PATH", tracker_csv):
                targets = contact_extractor.load_target_jobs(source="search", max_companies=2)
                self.assertEqual(len(targets), 2)
                self.assertEqual(targets[0]["company"], "To The New")

    def test_morning_pipeline_highlights_target_company_and_hr_contact(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            tracker_csv = tmp_dir / "job_tracker.csv"
            contacts_csv = tmp_dir / "company_contacts.csv"
            search_json = tmp_dir / "multi_platform_search.json"
            sessions_dir = tmp_dir / ".sessions"
            sessions_dir.mkdir()

            search_payload = [
                {
                    "platform": "Naukri",
                    "company": "Info Edge India Ltd",
                    "role": "QA Engineer (Manual + Selenium)",
                    "location": "Noida",
                    "fitness": "92% Fit",
                    "url": "https://www.naukri.com/job-listings-info-edge-1",
                },
                {
                    "platform": "Indeed",
                    "company": "Other Tech Corp",
                    "role": "Software Tester",
                    "location": "Gurugram",
                    "fitness": "70% Fit",
                    "url": "https://in.indeed.com/viewjob?jk=2",
                },
            ]
            tracker_csv.write_text(
                "Date Found,Company,Role,Job ID,Platform,Location,Posted Date,Job URL,Fitness Score,Resume Generated,Cover Letter,Status,Date Applied,Response Date,Outcome,Interview Stage,Notes\n"
                "2026-12-14,Info Edge India Ltd,QA Engineer (Manual + Selenium),NAU-1,Naukri,Noida,Today,https://www.naukri.com/job-listings-info-edge-1,92% Fit,,,Ready to Apply,,,,,\n",
                encoding="utf-8",
            )
            contacts_csv.write_text(
                ",".join(contact_extractor.CONTACTS_FIELDNAMES) + "\n"
                "2026-12-14,Info Edge,infoedge.com,QA Engineer (Manual + Selenium),https://www.naukri.com/job-listings-info-edge-1,Neha Gupta,HR,Talent Acquisition Lead,neha.gupta@infoedge.com,job_posting,+91-9811001122,job_posting,https://www.linkedin.com/in/neha-gupta-hr/,2nd,Extracted,,,\n"
                "2026-12-14,Info Edge,infoedge.com,QA Engineer (Manual + Selenium),https://www.naukri.com/job-listings-info-edge-1,Rohan Dev,Employee,QA Engineer,,, , ,https://www.linkedin.com/in/rohan-dev/,2nd,Extracted,,,\n",
                encoding="utf-8",
            )

            cfg = config_loader.load_pipeline_config()
            cfg["pipeline"]["auto_apply_platforms"] = []
            cfg["pipeline"]["send_email_report"] = True
            cfg["contact_extraction"]["enabled"] = False
            cfg["email_outreach"]["enabled"] = False
            cfg["linkedin_outreach"]["enabled"] = False

            captured_reports = []

            def fake_run_logged(cmd, desc):
                if cmd[1] == "scripts/multi_search.py":
                    search_json.write_text(json.dumps(search_payload), encoding="utf-8")
                return "OK"

            def fake_send_email(cfg_arg, text_rep, html_rep, track_arg):
                captured_reports.append((text_rep, html_rep))
                return True

            with patch.object(morning_pipeline, "SESSIONS_DIR", sessions_dir), \
                 patch.object(morning_pipeline, "TRACKER_PATH", tracker_csv), \
                 patch.object(morning_pipeline, "CONTACTS_CSV_PATH", contacts_csv), \
                 patch.object(morning_pipeline, "SEARCH_CACHE_PATH", search_json), \
                 patch.object(morning_pipeline, "load_profile", return_value={"name": "Deepanshu", "total_experience_years": 1}), \
                 patch.object(morning_pipeline, "load_pipeline_config", return_value=cfg), \
                 patch.object(morning_pipeline, "wait_for_internet", return_value=True), \
                 patch.object(morning_pipeline, "run_command_logged", side_effect=fake_run_logged), \
                 patch.object(morning_pipeline, "send_email_report", side_effect=fake_send_email):
                morning_pipeline.run_pipeline(track="testing", mode="review")

            self.assertEqual(len(captured_reports), 1)
            text_rep, html_rep = captured_reports[0]
            self.assertIn("Info Edge India Ltd", text_rep)
            self.assertIn("Neha Gupta", text_rep)
            self.assertIn("neha.gupta@infoedge.com", text_rep)
            self.assertIn("+91-9811001122", text_rep)
            self.assertIn("https://www.linkedin.com/in/neha-gupta-hr/", text_rep)
            self.assertNotIn("Rohan Dev", text_rep.split("Applied in This Run:")[0])

            self.assertIn("Highlighted Delhi NCR QA Companies", html_rep)
            self.assertIn("★ NCR QA List", html_rep)
            self.assertIn("neha.gupta@infoedge.com", html_rep)
            self.assertIn("tel:+919811001122", html_rep)

    def test_clearbit_website_discovery_prefers_exact_resolvable_domain(self):
        class FakeResp:
            status_code = 200

            def json(self):
                return [
                    {"name": "iShare Incubator Pty", "domain": "ishareincubator.com.au"},
                    {"name": "iShareInc", "domain": "ishareinc.com"},
                ]

        with patch.object(contact_extractor.requests, "get", return_value=FakeResp()), \
             patch.object(contact_extractor, "_domain_resolves", side_effect=lambda d: d == "ishareinc.com"):
            url = contact_extractor.discover_company_website_via_search("iShare Inc.")
            self.assertEqual(url, "https://www.ishareinc.com")

        self.assertTrue(contact_extractor._is_linkedin_login_wall("https://www.linkedin.com/uas/login?session_redirect=..."))
        self.assertFalse(contact_extractor._is_linkedin_login_wall("https://www.linkedin.com/company/ishareinc/"))


if __name__ == "__main__":
    unittest.main()
