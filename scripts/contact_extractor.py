#!/usr/bin/env python3
"""
contact_extractor.py - Extracts HR contacts, employee profiles, email addresses,
and phone numbers for target companies from extracted job openings.

Sources:
1. Job posting pages (LinkedIn "Meet the hiring team", Naukri/Indeed/Instahyre descriptions)
2. Company LinkedIn pages (/company/<slug>/about/ and /people/) via saved LinkedIn session
3. Official company websites (/contact, /careers, /about, /team) via HTTP + HTMLParser

Outputs deduplicated contacts to company_contacts.csv and company_contacts.json.
"""

import argparse
import csv
import json
import re
import socket
import sys
import time
import urllib.parse
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path

import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.config_loader import (
    CONTACTS_CSV_PATH,
    CONTACTS_JSON_PATH,
    SESSIONS_DIR,
    TRACKER_PATH,
    load_pipeline_config,
)
from scripts.target_companies import load_target_companies, match_target_company

SEARCH_CACHE_PATH = BASE_DIR / "multi_platform_search.json"

CONTACTS_FIELDNAMES = [
    "Date Extracted",
    "Company",
    "Company Domain",
    "Job Role",
    "Job URL",
    "Contact Name",
    "Contact Category",
    "Contact Title",
    "Email",
    "Email Source",
    "Phone",
    "Phone Source",
    "LinkedIn URL",
    "Connection Degree",
    "Outreach Status",
    "Last Action Date",
    "Message Used",
    "Notes",
]

GENERIC_COMPANY_NAMES = {
    "",
    "company",
    "employer",
    "unknown",
    "naukri employer",
    "instahyre employer",
    "foundit employer",
    "cutshort startup",
    "wellfound startup",
}

IGNORED_EMAIL_EXTENSIONS = (
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico",
    ".css", ".js", ".woff", ".woff2", ".ttf", ".eot", ".mp4", ".pdf",
)

IGNORED_EMAIL_DOMAINS = {
    "example.com", "example.org", "example.net", "test.com",
    "sentry.io", "sentry-next.wixpress.com", "wixpress.com", "wix.com",
    "w3.org", "schema.org", "googletagmanager.com", "google-analytics.com",
    "cloudflare.com", "cloudfront.net", "amazonaws.com",
    "linkedin.com", "naukri.com", "indeed.com", "instahyre.com",
    "foundit.in", "cutshort.io", "wellfound.com", "glassdoor.com",
}

IGNORED_EMAIL_PREFIXES = (
    "noreply", "no-reply", "donotreply", "do-not-reply",
    "mailer-daemon", "postmaster", "webmaster", "abuse", "bounce",
)

HR_EMAIL_PREFIXES = (
    "hr", "career", "careers", "job", "jobs", "talent", "recruit",
    "recruiting", "recruitment", "hiring", "people", "peopleops",
    "campus", "internship", "internships", "join", "workwithus",
)

AGGREGATOR_DOMAINS = {
    "linkedin.com", "naukri.com", "indeed.com", "instahyre.com", "foundit.in",
    "cutshort.io", "wellfound.com", "glassdoor.com", "glassdoor.co.in",
    "ambitionbox.com", "crunchbase.com", "wikipedia.org", "facebook.com",
    "instagram.com", "twitter.com", "x.com", "youtube.com", "github.com",
    "duckduckgo.com", "bing.com", "google.com", "microsoft.com",
}

HR_TITLE_TERMS = (
    "hr", "human resource", "human resources", "recruiter", "recruiting",
    "recruitment", "talent acquisition", "talent partner", "people operations",
    "people ops", "staffing", "sourcer", "campus hiring", "head of people",
)

HIRING_MANAGER_TERMS = (
    "hiring manager", "engineering manager", "tech lead", "team lead",
    "vp engineering", "head of engineering", "cto", "founder", "co-founder",
    "director of engineering",
)

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,15}\b")
PHONE_CANDIDATE_RE = re.compile(
    r"(?:(?:\+|00)\d{1,3}[\s.\-]?)?(?:\(?\d{2,5}\)?[\s.\-]?)?\d{3,5}[\s.\-]?\d{4,6}"
)
PHONE_CONTEXT_RE = re.compile(
    r"\b(?:phone|ph|tel|telephone|mobile|mob|cell|call|contact|whatsapp|reach\s+us|hr)\b",
    re.I,
)


def is_generic_company_name(name: str) -> bool:
    return (name or "").strip().lower() in GENERIC_COMPANY_NAMES


def normalize_domain(url_or_domain: str) -> str:
    raw = (url_or_domain or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urllib.parse.urlparse(raw)
    host = (parsed.netloc or "").lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    return host


def is_aggregator_domain(domain: str) -> bool:
    d = (domain or "").lower()
    return any(d == agg or d.endswith("." + agg) for agg in AGGREGATOR_DOMAINS)


def classify_email_category(email: str) -> str:
    local = email.split("@")[0].lower()
    if any(local == p or local.startswith(p + ".") or local.startswith(p + "_") or local.startswith(p + "-") for p in HR_EMAIL_PREFIXES):
        return "HR"
    return "Company Contact"


def extract_emails_from_text(text: str, company_domain: str = "") -> list[str]:
    """Extract and deduplicate valid, non-noise email addresses from text."""
    if not text:
        return []
    found = []
    seen = set()
    for match in EMAIL_RE.findall(text):
        email = match.strip().strip(".,;:)>]\"'").lower()
        if not email or "@" not in email:
            continue
        local, domain = email.split("@", 1)
        if not local or "." not in domain:
            continue
        if any(email.endswith(ext) for ext in IGNORED_EMAIL_EXTENSIONS):
            continue
        if local.startswith(IGNORED_EMAIL_PREFIXES):
            continue
        if domain in IGNORED_EMAIL_DOMAINS and domain != company_domain:
            continue
        if email not in seen:
            seen.add(email)
            found.append(email)

    # Sort HR-specific emails first, then domain-matching emails
    def _sort_key(em: str):
        is_hr = 0 if classify_email_category(em) == "HR" else 1
        same_dom = 0 if company_domain and em.endswith("@" + company_domain) else 1
        return (is_hr, same_dom, em)

    return sorted(found, key=_sort_key)


def _normalize_phone(raw: str) -> str:
    stripped = raw.strip()
    cleaned = re.sub(r"[^\d+]", "", stripped)
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    digits = re.sub(r"\D", "", cleaned)
    # Do not mislabel US/CA toll-free numbers (800/888/877/866/855/844/833) as +91
    is_us_toll_free = len(digits) == 10 and digits[:3] in {"800", "888", "877", "866", "855", "844", "833"}
    if len(digits) == 10 and digits[0] in "6789" and not is_us_toll_free and not stripped.startswith("+1"):
        return f"+91-{digits}"
    if len(digits) == 12 and digits.startswith("91") and digits[2] in "6789":
        return f"+91-{digits[2:]}"
    if cleaned.startswith("+") and 10 <= len(digits) <= 15:
        return cleaned
    if 10 <= len(digits) <= 13:
        return stripped
    return ""


def _is_valid_phone_candidate(raw: str, full_text: str, start_idx: int, end_idx: int, from_tel_link: bool = False) -> bool:
    digits = re.sub(r"\D", "", raw)
    if len(digits) < 10 or len(digits) > 13:
        return False
    if len(set(digits)) <= 2:
        return False
    if digits in ("1234567890", "0123456789", "9876543210"):
        return False
    # Reject ISO-like dates or pure unbroken numeric tokens without context (like timestamps/IDs)
    if re.match(r"^(?:19|20)\d{2}[-./]\d{2}[-./]\d{2}$", raw.strip()):
        return False

    if from_tel_link:
        return True

    has_intl_prefix = raw.strip().startswith("+")
    has_separators = any(ch in raw for ch in (" ", "-", "(", ")"))
    is_indian_mobile = (
        (len(digits) == 10 and digits[0] in "6789")
        or (len(digits) == 12 and digits.startswith("91") and digits[2] in "6789")
    )

    window = full_text[max(0, start_idx - 50):min(len(full_text), end_idx + 30)]
    has_context = bool(PHONE_CONTEXT_RE.search(window))

    if has_intl_prefix and (has_separators or is_indian_mobile or has_context):
        return True
    if is_indian_mobile and (has_separators or has_context):
        return True
    if has_context and has_separators:
        return True
    return False


def extract_phones_from_text(text: str, tel_links: list[str] | None = None) -> list[str]:
    """Extract and validate phone numbers from text and tel: links."""
    found = []
    seen_digits = set()

    for link in tel_links or []:
        raw = link.replace("tel:", "").strip()
        digits = re.sub(r"\D", "", raw)
        if _is_valid_phone_candidate(raw, raw, 0, len(raw), from_tel_link=True):
            norm = _normalize_phone(raw)
            if norm and digits[-10:] not in seen_digits:
                seen_digits.add(digits[-10:])
                found.append(norm)

    if text:
        for m in PHONE_CANDIDATE_RE.finditer(text):
            raw = m.group(0).strip()
            if not _is_valid_phone_candidate(raw, text, m.start(), m.end(), from_tel_link=False):
                continue
            digits = re.sub(r"\D", "", raw)
            norm = _normalize_phone(raw)
            if norm and digits[-10:] not in seen_digits:
                seen_digits.add(digits[-10:])
                found.append(norm)

    return found


class _ContactHTMLParser(HTMLParser):
    """Lightweight stdlib HTML parser extracting visible text and anchor hrefs while skipping scripts/styles."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self.text_parts = []
        self.hrefs = []
        self.result_hrefs = []

    def handle_starttag(self, tag, attrs):
        tag_l = tag.lower()
        if tag_l in ("script", "style", "noscript"):
            self._skip_depth += 1
            return
        if tag_l == "a":
            attr_map = dict(attrs)
            href = (attr_map.get("href") or "").strip()
            cls = (attr_map.get("class") or "").lower()
            if href:
                self.hrefs.append(href)
                if "result__url" in cls or "result__a" in cls:
                    self.result_hrefs.append(href)

    def handle_endtag(self, tag):
        if tag.lower() in ("script", "style", "noscript") and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data):
        if self._skip_depth == 0 and data:
            self.text_parts.append(data)


def extract_emails_and_phones_from_html(html_text: str, company_domain: str = "") -> tuple[list[str], list[str]]:
    """Parse HTML cleanly (ignoring script/style tags) and extract mailto/tel links and visible text contacts."""
    if not html_text:
        return [], []
    mailto_emails = []
    tel_links = []
    visible_text = ""
    try:
        parser = _ContactHTMLParser()
        parser.feed(html_text)
        parser.close()
        for href in parser.hrefs:
            low = href.lower()
            if low.startswith("mailto:"):
                mailto_emails.append(href[7:].split("?")[0].strip())
            elif low.startswith("tel:"):
                tel_links.append(href[4:].strip())
        visible_text = " ".join(parser.text_parts)
    except Exception:
        visible_text = html_text

    combined_email_text = " ".join(mailto_emails) + "\n" + visible_text
    emails = extract_emails_from_text(combined_email_text, company_domain=company_domain)
    phones = extract_phones_from_text(visible_text, tel_links=tel_links)
    return emails, phones


def classify_contact_category(title: str, default: str = "Employee") -> str:
    low = (title or "").lower()
    if any(t in low for t in HR_TITLE_TERMS):
        return "HR"
    if any(t in low for t in HIRING_MANAGER_TERMS):
        return "Hiring Manager"
    return default


def match_email_to_person(person_name: str, emails: list[str]) -> str:
    """Match an extracted email address to a specific employee/HR name if clearly corresponding."""
    if not person_name or not emails:
        return ""
    tokens = [re.sub(r"[^a-z]", "", p.lower()) for p in person_name.split()]
    tokens = [t for t in tokens if len(t) >= 3]
    if not tokens:
        return ""
    first = tokens[0]
    last = tokens[-1] if len(tokens) > 1 else ""
    for em in emails:
        local = em.split("@")[0].lower()
        if first in local and (not last or last in local or local.startswith(first)):
            return em
    return ""


_CLEARBIT_SUFFIX_RE = re.compile(
    r"\b(inc\.?|incorporated|pvt\.?|private|ltd\.?|limited|llc|llp|corp\.?|corporation|"
    r"co\.?|company|technologies|technology|solutions|solution|services|service|india|group)\b",
    re.I,
)


def _domain_resolves(domain: str) -> bool:
    if not domain:
        return False
    try:
        socket.getaddrinfo(domain, None)
        return True
    except OSError:
        return False


def discover_company_website_via_search(company_name: str) -> str:
    """Best-effort discovery of a company's official website via Clearbit suggest + DDG HTML."""
    if not company_name or is_generic_company_name(company_name):
        return ""

    norm_raw = re.sub(r"[^a-z0-9]", "", company_name.lower())
    norm_base = re.sub(r"[^a-z0-9]", "", _CLEARBIT_SUFFIX_RE.sub(" ", company_name).lower()) or norm_raw

    for attempt in range(2):
        try:
            cb = requests.get(
                "https://autocomplete.clearbit.com/v1/companies/suggest",
                params={"query": company_name},
                headers=HTTP_HEADERS,
                timeout=10,
            )
            if cb.status_code == 200:
                items = cb.json() or []
                scored: list[tuple[int, str]] = []
                for item in items:
                    dom = normalize_domain(item.get("domain") or "")
                    raw_item_name = (item.get("name") or "").strip()
                    if not dom or is_aggregator_domain(dom) or not raw_item_name:
                        continue
                    item_raw = re.sub(r"[^a-z0-9]", "", raw_item_name.lower())
                    item_base = re.sub(
                        r"[^a-z0-9]", "", _CLEARBIT_SUFFIX_RE.sub(" ", raw_item_name).lower()
                    ) or item_raw

                    score = None
                    if item_raw == norm_raw or item_base == norm_base:
                        score = 0
                    elif item_base.startswith(norm_base) or norm_base.startswith(item_base):
                        score = 1
                    elif item_raw.startswith(norm_raw) or norm_raw in item_raw:
                        score = 2

                    if score is not None:
                        scored.append((score, dom))

                scored.sort(key=lambda pair: pair[0])
                for _, dom in scored:
                    if _domain_resolves(dom):
                        return f"https://www.{dom}" if not dom.startswith("www.") else f"https://{dom}"
            break
        except Exception:
            if attempt == 0:
                time.sleep(1)
            continue

    try:
        query = urllib.parse.quote(f"{company_name} official website")
        resp = requests.get(
            f"https://html.duckduckgo.com/html/?q={query}",
            headers=HTTP_HEADERS,
            timeout=10,
        )
        if resp.status_code != 200:
            return ""
        parser = _ContactHTMLParser()
        parser.feed(resp.text)
        parser.close()
        for href in (parser.result_hrefs or parser.hrefs):
            candidate = href
            if "uddg=" in href:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
                candidate = qs.get("uddg", [""])[0]
            if not candidate.startswith("http"):
                continue
            dom = normalize_domain(candidate)
            if dom and not is_aggregator_domain(dom):
                parsed = urllib.parse.urlparse(candidate)
                return f"{parsed.scheme}://{parsed.netloc}"
    except Exception:
        pass
    return ""


def crawl_company_website_contacts(website_url: str, page=None) -> dict:
    """Crawl company homepage and public contact/career/about pages for emails and phones."""
    result = {"domain": "", "emails": [], "phones": [], "email_sources": {}, "phone_sources": {}}
    if not website_url:
        return result
    if not website_url.startswith("http"):
        website_url = "https://" + website_url

    parsed = urllib.parse.urlparse(website_url)
    base_url = f"{parsed.scheme}://{parsed.netloc}"
    domain = normalize_domain(base_url)
    if not domain or is_aggregator_domain(domain):
        return result
    result["domain"] = domain

    candidate_paths = ["/", "/contact", "/contact-us", "/careers", "/jobs", "/about", "/about-us"]
    seen_urls = set()
    for path in candidate_paths:
        target = urllib.parse.urljoin(base_url, path)
        if target in seen_urls:
            continue
        seen_urls.add(target)
        try:
            resp = requests.get(target, headers=HTTP_HEADERS, timeout=8, allow_redirects=True)
            if resp.status_code != 200 or "text/html" not in resp.headers.get("Content-Type", ""):
                continue
            emails, phones = extract_emails_and_phones_from_html(resp.text, company_domain=domain)
            for em in emails:
                if em not in result["emails"]:
                    result["emails"].append(em)
                    result["email_sources"][em] = f"company_website ({path})"
            for ph in phones:
                if ph not in result["phones"]:
                    result["phones"].append(ph)
                    result["phone_sources"][ph] = f"company_website ({path})"
            if len(result["emails"]) >= 5 and len(result["phones"]) >= 3:
                break
        except Exception:
            continue

    # Playwright fallback if static HTTP yielded nothing (JS-rendered / Cloudflare-protected sites)
    if page and not result["emails"] and not result["phones"]:
        for path in ("/contact", "/contact-us", "/"):
            target = urllib.parse.urljoin(base_url, path)
            try:
                page.goto(target, wait_until="domcontentloaded", timeout=20000)
                page.wait_for_timeout(1500)
                emails, phones = extract_emails_and_phones_from_html(page.content(), company_domain=domain)
                for em in emails:
                    if em not in result["emails"]:
                        result["emails"].append(em)
                        result["email_sources"][em] = f"company_website ({path})"
                for ph in phones:
                    if ph not in result["phones"]:
                        result["phones"].append(ph)
                        result["phone_sources"][ph] = f"company_website ({path})"
                if result["emails"] or result["phones"]:
                    break
            except Exception:
                continue

    return result


def _clean_linkedin_profile_url(href: str) -> str:
    if not href or "/in/" not in href:
        return ""
    if href.startswith("/"):
        href = "https://www.linkedin.com" + href
    parsed = urllib.parse.urlparse(href)
    clean_path = parsed.path.rstrip("/") + "/"
    if not clean_path.startswith("/in/"):
        return ""
    return f"https://www.linkedin.com{clean_path}"


def _clean_linkedin_company_url(href: str) -> str:
    if not href or "/company/" not in href:
        return ""
    if href.startswith("/"):
        href = "https://www.linkedin.com" + href
    m = re.search(r"(https?://(?:www\.)?linkedin\.com/company/[^/?#]+)", href)
    return m.group(1).rstrip("/") + "/" if m else ""


def _extract_company_from_title(title_text: str) -> str:
    """Parse company name from job page titles like 'Role at Company — City | LinkedIn Jobs'."""
    if not title_text:
        return ""
    m = re.search(r"\bat\s+(.+?)\s*(?:—|\||–|-\s+[A-Z])", title_text)
    if m:
        cand = m.group(1).strip()
        if cand and not is_generic_company_name(cand):
            return cand
    return ""


def _unwrap_linkedin_redirect(href: str) -> str:
    if not href:
        return ""
    if "linkedin.com/redir/redirect" in href:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
        target = (qs.get("url") or [""])[0]
        if target:
            return target.split("?")[0]
    return href


def inspect_job_posting_page(page, job_url: str, platform: str) -> dict:
    """Visit a job posting URL to extract real company name, website, hiring team, and inline contacts."""
    info = {
        "company_name": "",
        "company_linkedin_url": "",
        "company_website": "",
        "hiring_team": [],
        "emails": [],
        "phones": [],
        "linkedin_guest_mode": False,
    }
    if not job_url:
        return info

    target_url = job_url
    if "linkedin.com" in job_url.lower():
        m_id = re.search(r"currentJobId=(\d{9,})", job_url)
        if m_id:
            target_url = f"https://www.linkedin.com/jobs/view/{m_id.group(1)}/"

    try:
        page.goto(target_url, wait_until="domcontentloaded", timeout=35000)
        page.wait_for_timeout(2000)
    except Exception:
        return info

    plat_l = (platform or "").lower()
    if plat_l == "linkedin" or "linkedin.com" in target_url.lower():
        if any(p in page.url.lower() for p in ["/login", "/authwall", "/checkpoint"]):
            info["linkedin_guest_mode"] = True
            return info

        try:
            if page.locator("a:has-text('Sign in'), a:has-text('Join now')").count() > 0:
                info["linkedin_guest_mode"] = True
        except Exception:
            pass

        # Extract company name & LinkedIn company URL (skipping empty logo anchors)
        for sel in [
            "a.topcard__org-name-link",
            "a[href*='topcard-org-name']",
            ".job-details-jobs-unified-top-card__company-name a",
            ".jobs-unified-top-card__company-name a",
            "a[href*='/company/']",
        ]:
            for loc in page.locator(sel).all()[:10]:
                try:
                    txt = (loc.inner_text() or "").strip()
                    href = loc.get_attribute("href") or ""
                    comp_li = _clean_linkedin_company_url(href)
                    if comp_li and not info["company_linkedin_url"]:
                        info["company_linkedin_url"] = comp_li
                    if txt and not is_generic_company_name(txt) and not info["company_name"]:
                        info["company_name"] = txt
                    if info["company_name"] and info["company_linkedin_url"]:
                        break
                except Exception:
                    continue
            if info["company_name"] and info["company_linkedin_url"]:
                break

        if not info["company_name"]:
            try:
                info["company_name"] = _extract_company_from_title(page.title())
            except Exception:
                pass

        # Extract "Meet the hiring team" cards if visible
        try:
            hiring_cards = page.locator(".hirer-card__hirer-information, .jobs-poster__details").all()
            for hc in hiring_cards:
                link = hc.locator("a[href*='/in/']").first
                if link.count() == 0:
                    continue
                li_url = _clean_linkedin_profile_url(link.get_attribute("href") or "")
                raw_lines = [l.strip() for l in hc.inner_text().splitlines() if l.strip()]
                name = raw_lines[0] if raw_lines else ""
                title = raw_lines[1] if len(raw_lines) > 1 else "Hiring Team"
                if li_url and name:
                    info["hiring_team"].append({
                        "name": name,
                        "title": title,
                        "category": classify_contact_category(title, default="Hiring Manager"),
                        "linkedin_url": li_url,
                        "degree": "",
                    })
        except Exception:
            pass
    elif plat_l == "naukri" or "naukri.com" in target_url.lower():
        for sel in ["a.comp-name", ".jd-header-comp-name a", ".styles_jd-header-comp-name__MvqAI a"]:
            loc = page.locator(sel).first
            if loc.count() > 0:
                txt = (loc.inner_text() or "").strip()
                if txt and not is_generic_company_name(txt):
                    info["company_name"] = txt
                    break

    try:
        html_content = page.content()
        # Check JSON-LD JobPosting metadata for company name / website
        for m in re.findall(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', html_content, re.S | re.I):
            try:
                data = json.loads(m)
                org = data.get("hiringOrganization") if isinstance(data, dict) else None
                if isinstance(org, dict):
                    if not info["company_name"] and org.get("name") and not is_generic_company_name(org["name"]):
                        info["company_name"] = org["name"].strip()
                    same_as = org.get("sameAs") or org.get("url") or ""
                    if same_as and not info["company_website"]:
                        dom = normalize_domain(same_as)
                        if dom and not is_aggregator_domain(dom):
                            info["company_website"] = same_as
            except Exception:
                continue

        emails, phones = extract_emails_and_phones_from_html(html_content)
        info["emails"] = emails
        info["phones"] = phones
    except Exception:
        pass

    return info


def _is_linkedin_login_wall(url: str) -> bool:
    low = (url or "").lower()
    return any(p in low for p in ["/login", "/uas/login", "/authwall", "/checkpoint"])


def _find_linkedin_company_url(page, company_name: str) -> str:
    if not company_name or is_generic_company_name(company_name):
        return ""
    search_url = f"https://www.linkedin.com/search/results/companies/?keywords={urllib.parse.quote(company_name)}"
    try:
        page.goto(search_url, wait_until="domcontentloaded", timeout=35000)
        page.wait_for_timeout(2000)
        if _is_linkedin_login_wall(page.url):
            return ""
        for a in page.locator("a[href*='/company/']").all():
            li_url = _clean_linkedin_company_url(a.get_attribute("href") or "")
            if li_url:
                return li_url
    except Exception:
        pass
    return ""


def _extract_company_website_from_linkedin_about(page, company_linkedin_url: str) -> str:
    if not company_linkedin_url:
        return ""
    for suffix in ("/about/", "/"):
        target = company_linkedin_url.rstrip("/") + suffix
        try:
            page.goto(target, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1500)
            if _is_linkedin_login_wall(page.url):
                continue
            for a in page.locator(
                "a[data-tracking-control-name*='website'], "
                "a[href*='redir/redirect'], "
                "section a[href^='http'], "
                ".org-page-details-module__card-spacing a[href^='http']"
            ).all():
                href = _unwrap_linkedin_redirect((a.get_attribute("href") or "").strip())
                dom = normalize_domain(href)
                if dom and not is_aggregator_domain(dom):
                    return href
        except Exception:
            continue
    return ""


def _parse_linkedin_person_cards(page, limit: int, default_category: str) -> list[dict]:
    people = []
    seen_urls = set()
    anchors = page.locator("a[href*='/in/']").all()
    for a in anchors:
        if len(people) >= limit:
            break
        try:
            li_url = _clean_linkedin_profile_url(a.get_attribute("href") or "")
            if not li_url or li_url in seen_urls:
                continue
            card = a.locator("xpath=ancestor::li[1]")
            card_text = card.first.inner_text().strip() if card.count() > 0 else a.inner_text().strip()
            lines = [l.strip() for l in card_text.splitlines() if l.strip()]
            if not lines:
                continue

            # Clean common LinkedIn card prefixes/noise
            name = ""
            for ln in lines:
                if "linkedin member" in ln.lower():
                    name = ""
                    break
                if re.match(r"^(•\s*)?(1st|2nd|3rd\+?)$", ln, re.I):
                    continue
                if ln.lower() in ("view", "connect", "message", "follow", "pending"):
                    continue
                name = re.sub(r"\s*•\s*(1st|2nd|3rd\+?)$", "", ln, flags=re.I).strip()
                break

            if not name or len(name) < 2:
                continue

            degree = ""
            deg_m = re.search(r"\b(1st|2nd|3rd\+?)\b", card_text)
            if deg_m:
                degree = deg_m.group(1)

            title = ""
            for ln in lines[1:]:
                if re.match(r"^(•\s*)?(1st|2nd|3rd\+?)$", ln, re.I):
                    continue
                if ln.lower() in ("connect", "message", "follow", "pending", "view profile"):
                    continue
                if ln != name:
                    title = ln
                    break

            seen_urls.add(li_url)
            people.append({
                "name": name,
                "title": title,
                "category": classify_contact_category(title, default=default_category),
                "linkedin_url": li_url,
                "degree": degree,
            })
        except Exception:
            continue
    return people


def extract_linkedin_people_for_company(
    page,
    company_name: str,
    company_linkedin_url: str,
    extract_cfg: dict,
) -> list[dict]:
    """Search LinkedIn company People tab / People search for HR and employees."""
    max_hr = int(extract_cfg.get("max_hr_per_company", 5))
    max_emp = int(extract_cfg.get("max_employees_per_company", 5))
    hr_keywords = extract_cfg.get("hr_search_keywords") or ["HR", "Recruiter", "Talent Acquisition"]
    emp_keywords = extract_cfg.get("employee_search_keywords") or ["Software Engineer", "Tech Lead"]

    collected = []
    seen_urls = set()

    def _collect_from_url(url: str, cap: int, default_cat: str):
        nonlocal collected
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=35000)
            page.wait_for_timeout(2000)
            if any(p in page.url.lower() for p in ["/login", "/authwall", "/checkpoint"]):
                return
            page.mouse.wheel(0, 1200)
            page.wait_for_timeout(1000)
            for person in _parse_linkedin_person_cards(page, cap * 2, default_cat):
                if person["linkedin_url"] in seen_urls:
                    continue
                seen_urls.add(person["linkedin_url"])
                collected.append(person)
        except Exception:
            pass

    if company_linkedin_url:
        base_people = company_linkedin_url.rstrip("/") + "/people/"
        hr_query = urllib.parse.quote(" OR ".join(hr_keywords[:3]))
        _collect_from_url(f"{base_people}?keywords={hr_query}", max_hr, "HR")

        emp_query = urllib.parse.quote(" OR ".join(emp_keywords[:3]))
        _collect_from_url(f"{base_people}?keywords={emp_query}", max_emp, "Employee")
    elif company_name and not is_generic_company_name(company_name):
        for kw in hr_keywords[:2]:
            q = urllib.parse.quote(f"{company_name} {kw}")
            _collect_from_url(f"https://www.linkedin.com/search/results/people/?keywords={q}", max_hr, "HR")
        for kw in emp_keywords[:2]:
            q = urllib.parse.quote(f"{company_name} {kw}")
            _collect_from_url(f"https://www.linkedin.com/search/results/people/?keywords={q}", max_emp, "Employee")

    hr_list = [p for p in collected if p["category"] in ("HR", "Hiring Manager")][:max_hr]
    emp_list = [p for p in collected if p["category"] == "Employee"][:max_emp]
    return hr_list + emp_list


def extract_linkedin_profile_contact_info(page, profile_url: str, company_domain: str = "") -> dict:
    """Inspect a LinkedIn profile's About bio and Contact Info overlay for email/phone."""
    result = {"email": "", "email_source": "", "phone": "", "phone_source": "", "degree": ""}
    if not profile_url:
        return result
    try:
        page.goto(profile_url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(1800)
        if any(p in page.url.lower() for p in ["/login", "/authwall", "/checkpoint"]):
            return result

        body_text = page.locator("body").inner_text()
        deg_m = re.search(r"\b(1st|2nd|3rd\+?)\b", body_text[:1500])
        if deg_m:
            result["degree"] = deg_m.group(1)

        bio_emails = extract_emails_from_text(body_text, company_domain=company_domain)
        bio_phones = extract_phones_from_text(body_text)
        if bio_emails:
            result["email"] = bio_emails[0]
            result["email_source"] = "linkedin_bio"
        if bio_phones:
            result["phone"] = bio_phones[0]
            result["phone_source"] = "linkedin_bio"

        overlay_url = profile_url.rstrip("/") + "/overlay/contact-info/"
        page.goto(overlay_url, wait_until="domcontentloaded", timeout=25000)
        page.wait_for_timeout(1500)
        modal = page.locator("div[role='dialog'], .artdeco-modal").first
        modal_html = modal.inner_html() if modal.count() > 0 else page.content()
        c_emails, c_phones = extract_emails_and_phones_from_html(modal_html, company_domain=company_domain)
        if c_emails:
            result["email"] = c_emails[0]
            result["email_source"] = "linkedin_contact_info"
        if c_phones:
            result["phone"] = c_phones[0]
            result["phone_source"] = "linkedin_contact_info"
    except Exception:
        pass
    return result


def load_target_jobs(source: str = "both", target_company: str | None = None, target_job_id: str | None = None, max_companies: int = 10) -> list[dict]:
    """Load extracted job openings from multi_platform_search.json and/or job_tracker.csv."""
    jobs = []
    seen_keys = set()

    if target_company:
        return [{
            "company": target_company.strip(),
            "role": "",
            "url": "",
            "platform": "",
            "job_id": "",
        }]

    if source in ("search", "both") and SEARCH_CACHE_PATH.exists():
        try:
            cached = json.loads(SEARCH_CACHE_PATH.read_text(encoding="utf-8"))
            for item in cached:
                url = (item.get("url") or "").strip()
                comp = (item.get("company") or "").strip()
                role = (item.get("role") or "").strip()
                key = url or f"{comp.lower()}|{role.lower()}"
                if key not in seen_keys:
                    seen_keys.add(key)
                    jobs.append({
                        "company": comp,
                        "role": role,
                        "url": url,
                        "platform": item.get("platform", ""),
                        "job_id": "",
                        "is_target_company": bool(item.get("is_target_company", False)),
                        "target_company_match": item.get("target_company_match", ""),
                    })
        except Exception:
            pass

    if source in ("tracker", "both") and TRACKER_PATH.exists():
        with open(TRACKER_PATH, "r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                jid = (r.get("Job ID") or "").strip()
                if target_job_id and jid != target_job_id:
                    continue
                url = (r.get("Job URL") or r.get("URL") or "").strip()
                comp = (r.get("Company") or "").strip()
                role = (r.get("Role") or "").strip()
                key = url or f"{comp.lower()}|{role.lower()}"
                if key not in seen_keys:
                    seen_keys.add(key)
                    jobs.append({
                        "company": comp,
                        "role": role,
                        "url": url,
                        "platform": r.get("Platform", ""),
                        "job_id": jid,
                    })

    if target_job_id:
        return [j for j in jobs if j.get("job_id") == target_job_id or target_job_id in (j.get("url") or "")]

    # Deduplicate by company, prioritizing target delhi_ncr_qa_companies.md matches
    target_entries = load_target_companies()
    priority_deduped = []
    other_deduped = []
    seen_companies = set()
    for j in jobs:
        comp_l = (j.get("company") or "").strip().lower()
        comp_key = j.get("url") if is_generic_company_name(comp_l) else comp_l
        if not comp_key or comp_key in seen_companies:
            continue
        seen_companies.add(comp_key)
        is_target = bool(j.get("is_target_company")) or bool(match_target_company(j.get("company", ""), target_entries))
        if is_target:
            priority_deduped.append(j)
        else:
            other_deduped.append(j)

    limit = max(max_companies, len(priority_deduped))
    return (priority_deduped + other_deduped)[:limit]


def load_existing_contacts() -> list[dict]:
    if CONTACTS_CSV_PATH.exists():
        with open(CONTACTS_CSV_PATH, "r", encoding="utf-8") as f:
            return [{k: row.get(k, "") for k in CONTACTS_FIELDNAMES} for row in csv.DictReader(f)]
    return []


def save_contacts(records: list[dict]) -> tuple[int, int]:
    """Merge new contact records into company_contacts.csv & company_contacts.json preserving outreach history."""
    existing = load_existing_contacts()
    merged = list(existing)

    def _identity(rec: dict) -> tuple:
        comp = (rec.get("Company") or "").strip().lower()
        li = (rec.get("LinkedIn URL") or "").strip().lower().rstrip("/")
        if li:
            return ("li", comp, li)
        em = (rec.get("Email") or "").strip().lower()
        ph = re.sub(r"\D", "", rec.get("Phone") or "")[-10:]
        name = (rec.get("Contact Name") or "").strip().lower()
        return ("contact", comp, name, em, ph)

    index_map = {_identity(r): idx for idx, r in enumerate(merged)}
    added = 0
    updated = 0

    for rec in records:
        clean = {k: rec.get(k, "") for k in CONTACTS_FIELDNAMES}
        ident = _identity(clean)
        if ident in index_map:
            idx = index_map[ident]
            prev = merged[idx]
            changed = False
            for fld in ("Company Domain", "Job Role", "Job URL", "Contact Title", "Email", "Email Source", "Phone", "Phone Source", "Connection Degree", "Notes"):
                if not prev.get(fld) and clean.get(fld):
                    prev[fld] = clean[fld]
                    changed = True
            if changed:
                updated += 1
        else:
            index_map[ident] = len(merged)
            merged.append(clean)
            added += 1

    with open(CONTACTS_CSV_PATH, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CONTACTS_FIELDNAMES)
        writer.writeheader()
        writer.writerows(merged)

    CONTACTS_JSON_PATH.write_text(json.dumps(merged, indent=2), encoding="utf-8")
    return added, updated


def extract_contacts(
    source: str = "both",
    target_company: str | None = None,
    target_job_id: str | None = None,
    max_companies: int | None = None,
    headless: bool = True,
) -> list[dict]:
    """Main extraction workflow across job postings, company LinkedIn pages, and company websites."""
    cfg = load_pipeline_config()
    extract_cfg = cfg.get("contact_extraction", {})
    limit = max_companies or int(extract_cfg.get("max_companies_per_run", 10))

    targets = load_target_jobs(
        source=source,
        target_company=target_company,
        target_job_id=target_job_id,
        max_companies=limit,
    )
    if not targets:
        print("[i] No target companies/jobs found to extract contacts for.")
        return []

    print(f"\n{'='*60}")
    print(f" HR & Employee Contact Extractor ({len(targets)} target(s))")
    print(f"{'='*60}")

    linkedin_session = SESSIONS_DIR / "linkedin_state.json"
    has_linkedin_session = linkedin_session.exists()
    if not has_linkedin_session:
        print("[i] LinkedIn session not found (.sessions/linkedin_state.json). Skipping LinkedIn people lookup; using job pages & company websites.")

    new_records = []
    today_str = datetime.now().strftime("%Y-%m-%d")

    playwright_sync = None
    try:
        from playwright.sync_api import sync_playwright
        playwright_sync = sync_playwright
    except ImportError:
        print("[!] Playwright not installed; running HTTP-only website contact extraction.")

    browser = None
    li_page = None
    if playwright_sync:
        with playwright_sync() as p:
            launch_args = ["--disable-blink-features=AutomationControlled", "--no-sandbox"]
            try:
                browser = p.chromium.launch(channel="chrome", headless=headless, args=launch_args)
            except Exception:
                browser = p.chromium.launch(headless=headless, args=launch_args)

            storage_state = None
            if has_linkedin_session:
                try:
                    storage_state = json.loads(linkedin_session.read_text(encoding="utf-8"))
                except Exception:
                    storage_state = None

            context = browser.new_context(
                storage_state=storage_state,
                user_agent=HTTP_HEADERS["User-Agent"],
                viewport={"width": 1280, "height": 800},
            )
            context.add_init_script("""
                Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
                window.chrome = { runtime: {} };
                Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
                Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
            """)
            li_page = context.new_page()

            total_added = 0
            total_updated = 0
            for idx, target in enumerate(targets, 1):
                records_for_co = _process_single_target(
                    target=target,
                    extract_cfg=extract_cfg,
                    page=li_page,
                    has_linkedin_session=has_linkedin_session and storage_state is not None,
                    today_str=today_str,
                    idx=idx,
                    total=len(targets),
                )
                if records_for_co:
                    a_cnt, u_cnt = save_contacts(records_for_co)
                    total_added += a_cnt
                    total_updated += u_cnt
                    new_records.extend(records_for_co)
                time.sleep(1.5)

            browser.close()
    else:
        total_added = 0
        total_updated = 0
        for idx, target in enumerate(targets, 1):
            records_for_co = _process_single_target(
                target=target,
                extract_cfg=extract_cfg,
                page=None,
                has_linkedin_session=False,
                today_str=today_str,
                idx=idx,
                total=len(targets),
            )
            if records_for_co:
                a_cnt, u_cnt = save_contacts(records_for_co)
                total_added += a_cnt
                total_updated += u_cnt
                new_records.extend(records_for_co)

    if not new_records:
        total_added, total_updated = save_contacts([])
    print(f"\n[+] Contact extraction complete: {total_added} new contact(s) added, {total_updated} updated.")
    print(f"    Saved CSV  : {CONTACTS_CSV_PATH}")
    print(f"    Saved JSON : {CONTACTS_JSON_PATH}")
    return new_records


def _update_tracker_company_if_generic(job_url: str, resolved_company: str) -> None:
    if not TRACKER_PATH.exists() or not job_url or not resolved_company or is_generic_company_name(resolved_company):
        return
    try:
        rows = []
        changed = False
        with open(TRACKER_PATH, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            fieldnames = reader.fieldnames
            for r in reader:
                u = (r.get("Job URL") or r.get("URL") or "").strip()
                if u == job_url and is_generic_company_name(r.get("Company", "")):
                    r["Company"] = resolved_company
                    changed = True
                rows.append(r)
        if changed and fieldnames:
            with open(TRACKER_PATH, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(rows)
    except Exception:
        pass


def _process_single_target(
    target: dict,
    extract_cfg: dict,
    page,
    has_linkedin_session: bool,
    today_str: str,
    idx: int,
    total: int,
) -> list[dict]:
    company = (target.get("company") or "").strip()
    role = (target.get("role") or "").strip()
    job_url = (target.get("url") or "").strip()
    platform = (target.get("platform") or "").strip()

    print(f"\n[{idx}/{total}] Extracting contacts for: {company or 'Unknown'} | {role or 'Target Company'}")

    posting_info = {
        "company_name": "",
        "company_linkedin_url": "",
        "company_website": "",
        "hiring_team": [],
        "emails": [],
        "phones": [],
        "linkedin_guest_mode": False,
    }
    if page and job_url:
        posting_info = inspect_job_posting_page(page, job_url, platform)
        if posting_info["company_name"] and is_generic_company_name(company):
            company = posting_info["company_name"]
            _update_tracker_company_if_generic(job_url, company)
            print(f"    [+] Resolved company name from posting: {company}")

    if not company or is_generic_company_name(company):
        print("    [!] Could not resolve a specific company name; skipping.")
        return []

    li_authenticated = has_linkedin_session and not posting_info.get("linkedin_guest_mode", False)
    if posting_info.get("linkedin_guest_mode") and has_linkedin_session:
        print("    [i] LinkedIn session appears expired (guest view). Re-run: python scripts/setup_auth.py --platform linkedin")

    company_linkedin_url = posting_info.get("company_linkedin_url", "")
    if page and li_authenticated and not company_linkedin_url:
        company_linkedin_url = _find_linkedin_company_url(page, company)
        if _is_linkedin_login_wall(getattr(page, "url", "")):
            li_authenticated = False
            print("    [i] LinkedIn session expired (redirected to login). Re-run: python scripts/setup_auth.py --platform linkedin")

    company_website = posting_info.get("company_website", "")
    if page and li_authenticated and company_linkedin_url and not company_website:
        company_website = _extract_company_website_from_linkedin_about(page, company_linkedin_url)

    if not company_website and extract_cfg.get("crawl_company_website", True):
        company_website = discover_company_website_via_search(company)

    if company_website:
        print(f"    [*] Website target: {company_website}")
    elif extract_cfg.get("crawl_company_website", True):
        print(f"    [i] No official website found for {company} (Clearbit/DDG returned no reachable site).")

    site_contacts = {"domain": "", "emails": [], "phones": [], "email_sources": {}, "phone_sources": {}}
    if company_website and extract_cfg.get("crawl_company_website", True):
        site_contacts = crawl_company_website_contacts(company_website, page=page)

    domain = site_contacts["domain"] or normalize_domain(company_website)
    all_emails = list(posting_info["emails"])
    email_sources = {em: "job_posting" for em in posting_info["emails"]}
    for em in site_contacts["emails"]:
        if em not in all_emails:
            all_emails.append(em)
            email_sources[em] = site_contacts["email_sources"].get(em, "company_website")

    all_phones = list(posting_info["phones"])
    phone_sources = {ph: "job_posting" for ph in posting_info["phones"]}
    for ph in site_contacts["phones"]:
        if ph not in all_phones:
            all_phones.append(ph)
            phone_sources[ph] = site_contacts["phone_sources"].get(ph, "company_website")

    people = list(posting_info["hiring_team"])
    if page and li_authenticated and extract_cfg.get("extract_linkedin_people", True):
        li_people = extract_linkedin_people_for_company(page, company, company_linkedin_url, extract_cfg)
        seen_li = {p["linkedin_url"] for p in people}
        for lp in li_people:
            if lp["linkedin_url"] not in seen_li:
                seen_li.add(lp["linkedin_url"])
                people.append(lp)

    records = []
    matched_emails = set()

    for person in people:
        p_email = ""
        p_email_src = ""
        p_phone = ""
        p_phone_src = ""
        p_degree = person.get("degree", "")

        if page and li_authenticated and extract_cfg.get("extract_linkedin_contact_info", True):
            cinfo = extract_linkedin_profile_contact_info(page, person["linkedin_url"], company_domain=domain)
            p_email = cinfo["email"]
            p_email_src = cinfo["email_source"]
            p_phone = cinfo["phone"]
            p_phone_src = cinfo["phone_source"]
            if cinfo["degree"]:
                p_degree = cinfo["degree"]

        if not p_email:
            matched = match_email_to_person(person["name"], all_emails)
            if matched:
                p_email = matched
                p_email_src = email_sources.get(matched, "company_website")
                matched_emails.add(matched)

        records.append({
            "Date Extracted": today_str,
            "Company": company,
            "Company Domain": domain,
            "Job Role": role,
            "Job URL": job_url,
            "Contact Name": person["name"],
            "Contact Category": person["category"],
            "Contact Title": person.get("title", ""),
            "Email": p_email,
            "Email Source": p_email_src,
            "Phone": p_phone,
            "Phone Source": p_phone_src,
            "LinkedIn URL": person["linkedin_url"],
            "Connection Degree": p_degree,
            "Outreach Status": "Extracted",
            "Last Action Date": "",
            "Message Used": "",
            "Notes": f"Company LinkedIn: {company_linkedin_url}" if company_linkedin_url else "",
        })

    # Add remaining company-wide HR/general emails and phone numbers
    unmatched_emails = [em for em in all_emails if em not in matched_emails]
    max_pairs = max(len(unmatched_emails), len(all_phones))
    for i in range(max_pairs):
        em = unmatched_emails[i] if i < len(unmatched_emails) else ""
        ph = all_phones[i] if i < len(all_phones) else ""
        if not em and not ph:
            continue
        cat = classify_email_category(em) if em else "Company Contact"
        label = f"{company} {cat}" if cat == "HR" else f"{company} Contact"
        records.append({
            "Date Extracted": today_str,
            "Company": company,
            "Company Domain": domain,
            "Job Role": role,
            "Job URL": job_url,
            "Contact Name": label,
            "Contact Category": cat,
            "Contact Title": "Extracted Company Contact",
            "Email": em,
            "Email Source": email_sources.get(em, "") if em else "",
            "Phone": ph,
            "Phone Source": phone_sources.get(ph, "") if ph else "",
            "LinkedIn URL": "",
            "Connection Degree": "",
            "Outreach Status": "Extracted",
            "Last Action Date": "",
            "Message Used": "",
            "Notes": f"Website: {company_website}" if company_website else "",
        })

    print(
        f"    [+] Found {len(people)} LinkedIn contact(s), "
        f"{len(all_emails)} email(s), {len(all_phones)} phone(s) for {company}."
    )
    return records


def main():
    parser = argparse.ArgumentParser(
        description="Extract HR contacts, employees, emails, and phone numbers for target companies."
    )
    parser.add_argument(
        "--source",
        choices=["search", "tracker", "both"],
        default="both",
        help="Where to read target job openings from (default: both)",
    )
    parser.add_argument("--company", default=None, help="Extract contacts for a specific company name")
    parser.add_argument("--job-id", default=None, help="Extract contacts for a specific Job ID from job_tracker.csv")
    parser.add_argument("--max-companies", type=int, default=None, help="Maximum number of companies to process")
    parser.add_argument("--visible", action="store_true", help="Launch visible Chrome window instead of headless")
    args = parser.parse_args()

    extract_contacts(
        source=args.source,
        target_company=args.company,
        target_job_id=args.job_id,
        max_companies=args.max_companies,
        headless=not args.visible,
    )


if __name__ == "__main__":
    main()
