"""
Resume extractor — supports .txt, .pdf, and .docx input.

Parsing strategy (fully deterministic, zero LLM calls):

  1. Format dispatch: .pdf → pdfminer, .docx → python-docx, else read as UTF-8.
  2. Split into lines; detect section headers to partition into named blocks.
  3. Header block (lines before the first section header):
       - Name    : first non-empty line that passes _looks_like_name().
       - Email   : regex scan.
       - Phone   : broad regex → digit-count pre-filter → normalize_phone.
       - LinkedIn: URL pattern → full https:// URL.
       - GitHub  : URL pattern → full https:// URL.
       - Location: remaining |/newline segment with commas → city/region/country.
  4. SKILLS section: split by comma/semicolon/bullet, run each token through
       normalize_skill — unrecognized tokens (e.g. Terraform, Splunk) are
       silently dropped, never invented.
  5. EXPERIENCE section: each job block is anchored by a date-range line;
       the preceding non-empty line carries company+title; body bullets are
       intentionally ignored (no skill extraction from prose).
  6. EDUCATION section: institution = line before the degree/year line;
       degree+field parsed from the line containing a 4-digit year.

Confidence levels:
  0.90  URL matched by regex (high-precision pattern)
  0.85  Email matched by regex
  0.80  Phone validated by phonenumbers; skills from Skills section;
        education structured lines
  0.75  Experience entries (heuristic block detection)
  0.70  Name (first-line heuristic); location (comma-split heuristic)
"""

import os
import re
from pathlib import Path
from typing import Optional

from src.extractors.base import BaseExtractor
from src.normalizers import normalize_country, normalize_date, normalize_phone, normalize_skill
from src.schema import RawFieldValue

_SOURCE_PREFIX = "resume"

_CONF_URL = 0.90
_CONF_EMAIL = 0.85
_CONF_PHONE = 0.80
_CONF_SKILL = 0.80
_CONF_EDU = 0.80
_CONF_EXP = 0.75
_CONF_NAME = 0.70
_CONF_LOCATION = 0.70

# ---------------------------------------------------------------------------
# Compiled patterns
# ---------------------------------------------------------------------------

_EMAIL_RE = re.compile(r'\b([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})\b')

# Broad phone shape; validated downstream by digit count + normalize_phone.
_PHONE_RE = re.compile(r'(\+?[\d][\d\s\-\.\(\)]{6,20}[\d])')

_LINKEDIN_RE = re.compile(
    r'(?:https?://)?(?:www\.)?linkedin\.com/in/([\w\-]+)', re.I
)
_GITHUB_RE = re.compile(
    r'(?:https?://)?(?:www\.)?github\.com/([\w\-]+?)(?:/|\s|$)', re.I
)

# Matches "Mar 2020 – Present", "Jul 2017 - Feb 2020", "2019 — 2021", etc.
_DATE_RANGE_RE = re.compile(
    r'(?P<start>[A-Za-z]{2,9}\.?\s+\d{4}|\d{4}[/-]\d{1,2}|\d{4})'
    r'\s*[-–—]+\s*'
    r'(?P<end>[A-Za-z]{2,9}\.?\s+\d{4}|\d{4}[/-]\d{1,2}|\d{4}'
    r'|[Pp]resent|[Cc]urrent|[Nn]ow)',
)

_YEAR_RE = re.compile(r'\b((?:19|20)\d{2})\b')

# Separator between job title and company: em-dash, en-dash, " at ", " | "
_TITLE_COMPANY_SEP = re.compile(r'\s*[–—]\s*|\s+at\s+|\s+\|\s+', re.I)

# Known section header keywords (case-insensitive; may have trailing colon/space).
_SECTION_RE = re.compile(
    r'^(?:'
    r'experience|work\s+(?:experience|history)|employment'
    r'|education|academic(?:\s+background)?'
    r'|(?:technical\s+)?skills?|core\s+competencies'
    r')[\s:]*$',
    re.IGNORECASE,
)

_SECTION_NAMES: dict[str, str] = {
    'experience': 'experience',
    'work experience': 'experience',
    'work history': 'experience',
    'employment': 'experience',
    'education': 'education',
    'academic background': 'education',
    'skills': 'skills',
    'technical skills': 'skills',
    'core competencies': 'skills',
}


# ---------------------------------------------------------------------------
# Extractor
# ---------------------------------------------------------------------------

class ResumeExtractor(BaseExtractor):
    SOURCE_ID = _SOURCE_PREFIX

    def extract(self, source_path: str) -> list[dict[str, list[RawFieldValue]]]:
        text = _to_text(source_path)
        src = f"{_SOURCE_PREFIX}:{os.path.basename(source_path)}"
        return [_parse(text, src)]


# ---------------------------------------------------------------------------
# Text extraction per format
# ---------------------------------------------------------------------------

def _to_text(path: str) -> str:
    ext = Path(path).suffix.lower()
    if ext == '.pdf':
        from pdfminer.high_level import extract_text
        return extract_text(path) or ""
    if ext == '.docx':
        from docx import Document
        return "\n".join(p.text for p in Document(path).paragraphs)
    with open(path, encoding='utf-8') as fh:
        return fh.read()


# ---------------------------------------------------------------------------
# Main parse orchestrator
# ---------------------------------------------------------------------------

def _parse(text: str, src: str) -> dict[str, list[RawFieldValue]]:
    lines = text.splitlines()
    sections = _split_sections(lines)
    out: dict[str, list[RawFieldValue]] = {}

    _parse_header(sections.get('header', []), src, out)
    _parse_skills(sections.get('skills', []), src, out)
    _parse_experience(sections.get('experience', []), src, out)
    _parse_education(sections.get('education', []), src, out)

    return out


# ---------------------------------------------------------------------------
# Section splitting
# ---------------------------------------------------------------------------

def _split_sections(lines: list[str]) -> dict[str, list[str]]:
    """Partition lines into named sections by detecting section headers."""
    sections: dict[str, list[str]] = {'header': []}
    current = 'header'
    for line in lines:
        name = _classify_section(line)
        if name is not None:
            current = name
            sections.setdefault(current, [])
        else:
            sections.setdefault(current, []).append(line)
    return sections


def _classify_section(line: str) -> Optional[str]:
    stripped = line.strip()
    if not _SECTION_RE.match(stripped):
        return None
    key = re.sub(r'\s+', ' ', stripped.lower().rstrip(':').strip())
    return _SECTION_NAMES.get(key)


# ---------------------------------------------------------------------------
# Header block: name, contact fields, location
# ---------------------------------------------------------------------------

def _parse_header(lines: list[str], src: str, out: dict) -> None:
    # Expand pipe-separated tokens so each gets its own shot at all patterns.
    tokens: list[str] = []
    for line in lines:
        tokens.extend(part.strip() for part in line.split('|'))

    name_found = False
    for token in tokens:
        if not token:
            continue

        # Email
        m = _EMAIL_RE.search(token)
        if m:
            out.setdefault('emails', []).append(
                RawFieldValue(m.group(1).lower(), src, 'regex', _CONF_EMAIL))
            continue

        # LinkedIn (check before generic phone/location)
        m = _LINKEDIN_RE.search(token)
        if m:
            out.setdefault('links.linkedin', []).append(
                RawFieldValue(f"https://linkedin.com/in/{m.group(1)}", src, 'regex', _CONF_URL))
            continue

        # GitHub
        m = _GITHUB_RE.search(token)
        if m:
            handle = m.group(1).lstrip('@')
            out.setdefault('links.github', []).append(
                RawFieldValue(f"https://github.com/{handle}", src, 'regex', _CONF_URL))
            continue

        # Phone — broad capture then digit-count pre-filter then normalize
        m = _PHONE_RE.search(token)
        if m:
            raw_phone = m.group(1)
            digits = re.sub(r'\D', '', raw_phone)
            if len(digits) >= 7:
                e164 = normalize_phone(raw_phone)
                if e164:
                    out.setdefault('phones', []).append(
                        RawFieldValue(e164, src, 'regex', _CONF_PHONE))
                    continue

        # Location: comma-separated, no @, no slash, mostly alpha
        if _looks_like_location(token):
            _parse_location(token, src, out)
            continue

        # Name: first non-email, non-URL token that looks like a personal name
        if not name_found and _looks_like_name(token):
            out.setdefault('full_name', []).append(
                RawFieldValue(token.strip(), src, 'heuristic', _CONF_NAME))
            name_found = True


def _looks_like_name(s: str) -> bool:
    s = s.strip()
    if not s or '@' in s or '/' in s:
        return False
    if re.search(r'\d{3,}', s):
        return False
    words = s.split()
    if not (2 <= len(words) <= 4):
        return False
    alpha_ratio = sum(c.isalpha() or c.isspace() for c in s) / max(len(s), 1)
    return alpha_ratio > 0.80


def _looks_like_location(s: str) -> bool:
    if '@' in s or '/' in s or '\\' in s:
        return False
    if re.search(r'\d{4,}', s):
        return False
    return ',' in s and (
        sum(c.isalpha() or c.isspace() or c == ',' for c in s) / max(len(s), 1) > 0.80
    )


def _parse_location(raw: str, src: str, out: dict) -> None:
    parts = [p.strip() for p in raw.split(',') if p.strip()]
    if len(parts) >= 3:
        city, region, country_raw = parts[0], parts[1], parts[2]
    elif len(parts) == 2:
        city, region, country_raw = parts[0], None, parts[1]
    else:
        return

    if city:
        out.setdefault('location.city', []).append(
            RawFieldValue(city, src, 'heuristic', _CONF_LOCATION))
    if region:
        out.setdefault('location.region', []).append(
            RawFieldValue(region, src, 'heuristic', _CONF_LOCATION))
    iso = normalize_country(country_raw)
    if iso:
        out.setdefault('location.country', []).append(
            RawFieldValue(iso, src, 'heuristic', _CONF_LOCATION))


# ---------------------------------------------------------------------------
# Skills section
# ---------------------------------------------------------------------------

def _parse_skills(lines: list[str], src: str, out: dict) -> None:
    """
    Parse only the Skills section — intentionally never called on prose.
    Splits by comma and semicolon; bullet markers are stripped first.
    """
    text = ' '.join(lines)
    # Strip bullet characters
    text = re.sub(r'[•\-\*]\s*', ', ', text)
    tokens = re.split(r'[,;]+', text)
    for token in tokens:
        canonical = normalize_skill(token.strip())
        if canonical:
            out.setdefault('skills', []).append(
                RawFieldValue(canonical, src, 'section_match', _CONF_SKILL))


# ---------------------------------------------------------------------------
# Experience section
# ---------------------------------------------------------------------------

def _parse_experience(lines: list[str], src: str, out: dict) -> None:
    """
    Anchor each job block on its date-range line; parse the immediately
    preceding non-empty, non-bullet line for title + company.
    Body bullets are skipped — no field extraction from prose.
    """
    non_empty = [l.strip() for l in lines if l.strip()]

    for i, line in enumerate(non_empty):
        m = _DATE_RANGE_RE.search(line)
        if not m:
            continue

        start = normalize_date(m.group('start'))
        end = normalize_date(m.group('end'))

        title, company = None, None
        if i > 0:
            prev = non_empty[i - 1]
            if not _DATE_RANGE_RE.search(prev) and not prev.startswith('•'):
                title, company = _split_title_company(prev)

        out.setdefault('experience', []).append(
            RawFieldValue(
                value={'company': company, 'title': title,
                       'start': start, 'end': end, 'summary': None},
                source=src,
                method='section_match',
                confidence=_CONF_EXP,
            )
        )


def _split_title_company(line: str) -> tuple[Optional[str], Optional[str]]:
    parts = _TITLE_COMPANY_SEP.split(line, maxsplit=1)
    if len(parts) == 2:
        return parts[0].strip() or None, parts[1].strip() or None
    return line.strip() or None, None


# ---------------------------------------------------------------------------
# Education section
# ---------------------------------------------------------------------------

def _parse_education(lines: list[str], src: str, out: dict) -> None:
    """
    Each entry: institution on one line, degree + field + year on the next.
    Anchored by the line that contains a 4-digit year.
    """
    non_empty = [l.strip() for l in lines if l.strip()]

    for i, line in enumerate(non_empty):
        m = _YEAR_RE.search(line)
        if not m:
            continue

        year = int(m.group(1))
        degree, field = _parse_degree_line(line)

        institution = None
        if i > 0:
            prev = non_empty[i - 1]
            if not _YEAR_RE.search(prev):
                institution = prev

        out.setdefault('education', []).append(
            RawFieldValue(
                value={'institution': institution, 'degree': degree,
                       'field': field, 'end_year': year},
                source=src,
                method='section_match',
                confidence=_CONF_EDU,
            )
        )


def _parse_degree_line(line: str) -> tuple[Optional[str], Optional[str]]:
    """Parse 'B.Tech in Computer Science, 2017' → ('B.Tech', 'Computer Science')."""
    cleaned = _YEAR_RE.sub('', line).strip().rstrip(',').strip()
    parts = re.split(r'\s+in\s+', cleaned, maxsplit=1, flags=re.I)
    if len(parts) == 2:
        return parts[0].strip() or None, parts[1].strip() or None
    return cleaned or None, None
