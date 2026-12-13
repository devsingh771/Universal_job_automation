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

from scripts import config_loader, contact_extractor, linkedin_outreach, morning_pipeline


class TestConfigAndExtraction(unittest.TestCase):
    def test_default_pipeline_config_has_new_sections(self):
        cfg = config_loader.load_pipeline_config()
        self.assertIn("contact_extraction", cfg)
        self.assertIn("linkedin_outreach", cfg)
        templates = cfg["linkedin_outreach"]["templates"]
        for key in ("hr_connect_note", "employee_connect_note", "hr_message_template", "employee_message_template"):
            self.assertIn(key, templates)
            self.assertTrue(len(templates[key]) > 20)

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
                "scraped_jobs": [],
                "applied_jobs": [],
                "ready_jobs": [],
                "extracted_contacts": [
                    {
                        "Company": "Acme Corp",
                        "Contact Name": "Priya Sharma",
                        "Contact Category": "HR",
                        "Email": "priya@acmecorp.in",
                        "Phone": "+91-9876543210",
                        "Outreach Status": "Connection Sent",
                    }
                ],
            }
            with patch.object(morning_pipeline, "TRACKER_PATH", tracker_csv):
                text_rep, html_rep = morning_pipeline.generate_status_report(profile, cfg, "OK", "swe", run_activity)
                self.assertIn("Priya Sharma", text_rep)
                self.assertIn("priya@acmecorp.in", html_rep)
                self.assertIn("+91-9876543210", html_rep)


if __name__ == "__main__":
    unittest.main()
