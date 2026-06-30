"""
Field-level normalization functions.

Each function takes a messy/raw value and either returns a clean normalized
value, or None if it genuinely can't be normalized. We NEVER guess or invent
a normalized value we're not confident about -- returning None and flagging
low confidence is always preferred over a wrong-but-confident value
(this is the explicit framing in the problem statement).
"""

import re
from datetime import datetime
from typing import Optional

import phonenumbers
import pycountry


# ---------------------------------------------------------------------------
# Dates -> YYYY-MM
# ---------------------------------------------------------------------------

_MONTH_NAMES = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

_DATE_PATTERNS = [
    # 2021-05, 2021/05
    (re.compile(r"^(\d{4})[-/](\d{1,2})$"), lambda m: (int(m.group(1)), int(m.group(2)))),
    # May 2021, May, 2021
    (re.compile(r"^([A-Za-z]+)\.?,?\s+(\d{4})$"),
     lambda m: (int(m.group(2)), _MONTH_NAMES.get(m.group(1).lower()))),
    # 05/2021, 5/2021
    (re.compile(r"^(\d{1,2})/(\d{4})$"), lambda m: (int(m.group(2)), int(m.group(1)))),
    # 2021 only -> default to January, lower confidence handled by caller
    (re.compile(r"^(\d{4})$"), lambda m: (int(m.group(1)), 1)),
]


def normalize_date(raw: Optional[str]) -> Optional[str]:
    """Normalize a free-text date to YYYY-MM. Returns None if unparseable."""
    if not raw:
        return None
    raw = raw.strip()
    if raw.lower() in ("present", "current", "now", "ongoing"):
        return "present"

    for pattern, extractor in _DATE_PATTERNS:
        match = pattern.match(raw)
        if match:
            year, month = extractor(match)
            if month is None or not (1 <= month <= 12):
                continue
            return f"{year:04d}-{month:02d}"
    return None


# ---------------------------------------------------------------------------
# Phones -> E.164
# ---------------------------------------------------------------------------

def normalize_phone(raw: Optional[str], default_region: str = "IN") -> Optional[str]:
    """
    Normalize a phone number to E.164 (+<countrycode><number>).
    default_region is used only when the number has no country code itself --
    we do NOT silently assume a region if parsing fails outright.
    """
    if not raw:
        return None
    raw = raw.strip()
    try:
        parsed = phonenumbers.parse(raw, default_region)
        if phonenumbers.is_valid_number(parsed):
            return phonenumbers.format_number(
                parsed, phonenumbers.PhoneNumberFormat.E164
            )
    except phonenumbers.NumberParseException:
        pass
    return None


# ---------------------------------------------------------------------------
# Country -> ISO-3166 alpha-2
# ---------------------------------------------------------------------------

_COUNTRY_ALIASES = {
    "usa": "US", "us": "US", "united states": "US", "united states of america": "US",
    "uk": "GB", "united kingdom": "GB", "england": "GB",
    "india": "IN", "bharat": "IN",
    "uae": "AE", "united arab emirates": "AE",
}


def normalize_country(raw: Optional[str]) -> Optional[str]:
    """Normalize a free-text country name/abbreviation to ISO-3166 alpha-2."""
    if not raw:
        return None
    raw_clean = raw.strip().lower()

    if raw_clean in _COUNTRY_ALIASES:
        return _COUNTRY_ALIASES[raw_clean]

    if len(raw.strip()) == 2 and raw.strip().isalpha():
        country = pycountry.countries.get(alpha_2=raw.strip().upper())
        if country:
            return country.alpha_2

    try:
        matches = pycountry.countries.search_fuzzy(raw.strip())
        if matches:
            return matches[0].alpha_2
    except LookupError:
        pass

    return None


# ---------------------------------------------------------------------------
# Skills -> canonical names
# ---------------------------------------------------------------------------

# Small hand-built alias map. Intentionally not exhaustive -- per the brief,
# unknown values should become null/absent, never invented. Extend as needed.
_SKILL_ALIASES = {
    "react": "React", "reactjs": "React", "react.js": "React",
    "node": "Node.js", "nodejs": "Node.js", "node.js": "Node.js",
    "py": "Python", "python": "Python", "python3": "Python",
    "js": "JavaScript", "javascript": "JavaScript",
    "ts": "TypeScript", "typescript": "TypeScript",
    "ml": "Machine Learning", "machine learning": "Machine Learning",
    "ai": "Artificial Intelligence", "artificial intelligence": "Artificial Intelligence",
    "k8s": "Kubernetes", "kubernetes": "Kubernetes",
    "postgres": "PostgreSQL", "postgresql": "PostgreSQL",
    "sql": "SQL",
    "aws": "AWS", "amazon web services": "AWS",
    "gcp": "GCP", "google cloud": "GCP", "google cloud platform": "GCP",
    "docker": "Docker",
    "git": "Git",
    "java": "Java",
    "c++": "C++", "cpp": "C++",
    "langchain": "LangChain",
    "neo4j": "Neo4j",
    "flask": "Flask",
    "fastapi": "FastAPI",
    "pandas": "Pandas",
    "numpy": "NumPy",
    "scikit-learn": "scikit-learn", "sklearn": "scikit-learn",
}


def normalize_skill(raw: Optional[str]) -> Optional[str]:
    """
    Map a raw skill mention to its canonical name via the alias dictionary.
    Returns None for anything not recognized -- we never invent a canonical
    name for an unrecognized skill string.
    """
    if not raw:
        return None
    key = raw.strip().lower()
    return _SKILL_ALIASES.get(key)
