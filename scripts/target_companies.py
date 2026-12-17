#!/usr/bin/env python3
"""
target_companies.py - Loads and matches companies listed in delhi_ncr_qa_companies.md.
Used by multi_search.py, contact_extractor.py, and morning_pipeline.py to highlight
target Delhi NCR QA companies and prioritize HR contact extraction for their job posts.
"""

import re
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
TARGET_COMPANIES_MD_PATH = BASE_DIR / "delhi_ncr_qa_companies.md"

_LEGAL_SUFFIX_RE = re.compile(
    r"\b(pvt\.?|private|ltd\.?|limited|inc\.?|incorporated|corp\.?|corporation|"
    r"llc|llp|plc|co\.?|company|india|services|solutions|technologies|technology|"
    r"software|systems|digital|labs?|group)\b",
    re.I,
)

# Supplemental aliases for entries whose real-world job-board names vary from the markdown label.
_EXTRA_ALIASES: dict[str, list[str]] = {
    "qa infotech": ["qa infotech", "qainfotech", "qualitest"],
    "info edge": ["info edge", "infoedge", "naukri", "99acres", "jeevansathi"],
    "paytm": ["paytm", "one97", "one97 communications"],
    "policybazaar": ["policybazaar", "policy bazaar", "pb fintech"],
    "physicswallah": ["physicswallah", "physics wallah"],
    "tata 1mg": ["tata 1mg", "1mg"],
    "hcltech": ["hcltech", "hcl technologies", "hcl tech", "hcl"],
    "tcs": ["tcs", "tata consultancy services"],
    "epam systems": ["epam systems", "epam"],
    "exl service": ["exl service", "exl"],
    "kellton": ["kellton", "kellton tech", "kellton tech solutions"],
    "r systems": ["r systems", "r systems international"],
    "to the new": ["to the new", "tothenew"],
    "sparxit": ["sparxit", "sparx it", "sparx it solutions"],
    "testingxperts": ["testingxperts", "testing xperts"],
    "testriq qa lab": ["testriq", "testriq qa lab"],
    "qss technosoft": ["qss technosoft", "qss"],
    "euphoric thought technologies": ["euphoric thought"],
    "nextgenvision technology": ["nextgenvision", "next gen vision"],
    "arcmart technologies": ["arcmart"],
    "amantya technologies": ["amantya"],
    "nucleus software": ["nucleus software", "nucleus software exports"],
    "newgen software": ["newgen software", "newgen"],
    "posist technologies": ["posist", "restroworks"],
    "publicis sapient": ["publicis sapient"],
    "sytools software": ["sytools"],
    "yoctel solution": ["yoctel"],
    "cling info tech works": ["cling info tech", "cling infotech"],
    "thursday technology": ["thursday technology"],
}

# Short aliases (<=2 chars) are skipped for substring matching to avoid false positives like "PW".
_MIN_ALIAS_LEN = 3


def normalize_company_name(name: str, strip_suffixes: bool = True) -> str:
    txt = (name or "").strip().lower()
    if not txt:
        return ""
    txt = re.sub(r"[&/]+", " ", txt)
    txt = re.sub(r"[^a-z0-9\s]", " ", txt)
    if strip_suffixes:
        txt = _LEGAL_SUFFIX_RE.sub(" ", txt)
    return re.sub(r"\s+", " ", txt).strip()


def _split_compound_company_label(raw_label: str) -> list[tuple[str, list[str]]]:
    """Parse a markdown bold company label (which may contain parenthetical aliases or lists)."""
    cleaned = re.sub(r"\s+", " ", (raw_label or "").strip()).strip(": ")
    if not cleaned:
        return []

    # Handle bullet lines like "TCS, Accenture, Cognizant, Capgemini, Wipro, Tech Mahindra, Deloitte (Noida / Gurugram)"
    # or "Publicis Sapient (Gurugram / Noida) & EPAM Systems (Gurugram)"
    # First remove trailing city/hub parentheticals like "(Noida / Gurugram)" or "(Sector 62)"
    location_paren_re = re.compile(
        r"\((?=[^)]*(?:noida|gurugram|gurgaon|delhi|ncr|sec\s*\d+|sector\s*\d+|okhla|saket|faridabad|nehru place))[^)]*\)",
        re.I,
    )
    cleaned_no_loc = location_paren_re.sub("", cleaned).strip()

    # Check if there are multiple companies separated by "," or "&" outside parentheses
    if "," in cleaned_no_loc or " & " in cleaned_no_loc:
        parts = [p.strip() for p in re.split(r",|\s+&\s+", cleaned_no_loc) if p.strip()]
        entries = []
        for part in parts:
            entries.extend(_split_compound_company_label(part))
        return entries

    # Extract any remaining parenthetical alias like "Paytm (One97 Communications)" or "QA InfoTech (A Qualitest Company)"
    aliases: list[str] = []
    paren_matches = re.findall(r"\(([^)]+)\)", cleaned_no_loc)
    base_name = re.sub(r"\([^)]*\)", "", cleaned_no_loc).strip()
    if base_name:
        aliases.append(base_name)
    for pm in paren_matches:
        pm_clean = pm.strip()
        # Strip leading "A ... Company" descriptor -> keep "Qualitest" if "A Qualitest Company"
        m_a_comp = re.match(r"^a\s+(.+?)\s+company$", pm_clean, re.I)
        if m_a_comp:
            aliases.append(m_a_comp.group(1).strip())
        else:
            for sub in re.split(r",|/", pm_clean):
                sub = sub.strip()
                if sub:
                    aliases.append(sub)

    canonical = base_name or (aliases[0] if aliases else cleaned_no_loc)
    key = canonical.lower()
    for extra in _EXTRA_ALIASES.get(key, []):
        if extra not in [a.lower() for a in aliases]:
            aliases.append(extra)

    return [(canonical, aliases)]


def load_target_companies(md_path: Path | None = None) -> list[dict]:
    """Parse target Delhi NCR QA companies and aliases from delhi_ncr_qa_companies.md."""
    path = md_path or TARGET_COMPANIES_MD_PATH
    if not path.exists():
        return []

    text = path.read_text(encoding="utf-8", errors="replace")
    entries: list[dict] = []
    seen_canonical: set[str] = set()
    current_section = ""

    def _add_entry(canonical: str, aliases: list[str], section: str):
        canon_clean = canonical.strip()
        if not canon_clean:
            return
        ck = canon_clean.lower()
        if ck in seen_canonical:
            return
        seen_canonical.add(ck)

        norm_aliases: list[str] = []
        raw_aliases: list[str] = []
        for al in [canon_clean, *aliases]:
            al_s = al.strip()
            if not al_s:
                continue
            if al_s.lower() not in [r.lower() for r in raw_aliases]:
                raw_aliases.append(al_s)
            norm_full = normalize_company_name(al_s, strip_suffixes=False)
            norm_stripped = normalize_company_name(al_s, strip_suffixes=True)
            for cand in (norm_full, norm_stripped):
                if cand and len(cand) >= _MIN_ALIAS_LEN and cand not in norm_aliases:
                    norm_aliases.append(cand)

        if norm_aliases:
            entries.append({
                "name": canon_clean,
                "section": section,
                "raw_aliases": raw_aliases,
                "norm_aliases": norm_aliases,
            })

    for line in text.splitlines():
        s = line.strip()
        if s.startswith("## "):
            current_section = re.sub(r"^#+\s*", "", s).strip()
            continue

        # 1. Markdown table rows: | **Company** | ... |
        if s.startswith("|") and not s.startswith("| ---") and not s.startswith("|:---"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            if not cells:
                continue
            first_cell = cells[0]
            if first_cell.lower() == "company" or not first_cell or set(first_cell) <= {"-", ":"}:
                continue
            # Extract bold primary text + any italic parenthetical aliases like *(Naukri, 99acres, Jeevansathi)*
            bold_parts = re.findall(r"\*\*([^*]+)\*\*", first_cell)
            italic_parts = re.findall(r"\*([^*]+)\*", re.sub(r"\*\*[^*]+\*\*", "", first_cell))
            extra_from_italics: list[str] = []
            for ip in italic_parts:
                ip_clean = ip.strip().strip("()")
                for sub in ip_clean.split(","):
                    if sub.strip():
                        extra_from_italics.append(sub.strip())

            if bold_parts:
                for bp in bold_parts:
                    for canonical, aliases in _split_compound_company_label(bp):
                        _add_entry(canonical, aliases + extra_from_italics, current_section)
            continue

        # 2. Bullet list items containing bold company names (Sections 4 & 5)
        if s.startswith(("-", "*")) and "**" in s:
            # Skip checklist bullets in the final section
            if "practical job-hunting checklist" in current_section.lower():
                continue
            bold_parts = re.findall(r"\*\*([^*]+)\*\*", s)
            for bp in bold_parts:
                # Ignore generic non-company bold labels
                if bp.strip().rstrip(":").lower() in {
                    "search filters", "baseline technical stack expected in ncr",
                    "manual", "api & database", "automation proof",
                    "nehru place (new delhi)", "okhla & saket (new delhi)",
                    "faridabad (mathura road / it parks)",
                }:
                    continue
                # Strip prefix like "Nehru Place (New Delhi):" if any slipped through
                bp_clean = bp.strip().rstrip(":")
                if re.match(r"^(Nehru Place|Okhla|Faridabad)\b", bp_clean, re.I):
                    continue
                for canonical, aliases in _split_compound_company_label(bp_clean):
                    _add_entry(canonical, aliases, current_section)

    return entries


def match_target_company(
    company_name: str,
    target_entries: list[dict] | None = None,
    md_path: Path | None = None,
) -> dict | None:
    """Return matching target company info if company_name belongs to delhi_ncr_qa_companies.md."""
    raw = (company_name or "").strip()
    if not raw:
        return None

    entries = target_entries if target_entries is not None else load_target_companies(md_path)
    if not entries:
        return None

    comp_full = normalize_company_name(raw, strip_suffixes=False)
    comp_stripped = normalize_company_name(raw, strip_suffixes=True)
    if not comp_full and not comp_stripped:
        return None

    # Pass 1: exact normalized match against full or suffix-stripped names
    for entry in entries:
        for alias in entry["norm_aliases"]:
            if comp_full == alias or (comp_stripped and comp_stripped == alias):
                return {
                    "matched_name": entry["name"],
                    "matched_alias": alias,
                    "section": entry["section"],
                }

    # Pass 2: whole-word boundary containment (e.g. "Info Edge India" matches "info edge", "Kellton Tech" matches "kellton")
    for entry in entries:
        for alias in entry["norm_aliases"]:
            if len(alias) < 4 and alias not in {"tcs", "exl", "1mg"}:
                continue
            pattern = rf"(?:^|\s){re.escape(alias)}(?:$|\s)"
            if re.search(pattern, comp_full) or (comp_stripped and re.search(pattern, comp_stripped)):
                return {
                    "matched_name": entry["name"],
                    "matched_alias": alias,
                    "section": entry["section"],
                }

    return None
