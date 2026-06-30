"""
ATS JSON extractor.

The ATS export uses non-standard field names and nests contact data under a
'contact' sub-object, so every field lookup goes through _get() for dot-path
traversal rather than plain dict access.

ATS field  →  canonical field
──────────────────────────────────────────────────────────────────────────────
candidate_uid              →  candidate_id
cand_full_nm               →  full_name
current_headline           →  headline
contact.primary_email      →  emails
contact.mobile_number      →  phones            (normalize → E.164)
contact.location_city      →  location.city
contact.location_region    →  location.region
contact.location_country   →  location.country  (normalize → ISO alpha-2)
contact.linkedin_url       →  links.linkedin
contact.github_handle      →  links.github      (bare handle → full URL)
tech_competencies[]        →  skills            (normalize → canonical name)
work_history[]             →  experience        (sub-fields below)
academic_records[]         →  education         (sub-fields below)

work_history sub-field map:
  employer      → company
  job_title     → title
  start_dt      → start   (normalize_date → YYYY-MM)
  end_dt        → end     (normalize_date → YYYY-MM | "present")
  role_summary  → summary

academic_records sub-field map:
  institution_nm → institution
  degree_type    → degree
  study_field    → field
  graduation_yr  → end_year

Confidence levels:
  0.90  structured field, value used as-is or cleanly normalized
  0.85  skill alias lookup — canonical but alias coverage is finite
  0.70  year-only date ("2021") — month defaulted to January by normalizer
"""

import json
from typing import Any, Optional

from src.extractors.base import BaseExtractor
from src.normalizers import normalize_country, normalize_date, normalize_phone, normalize_skill
from src.schema import RawFieldValue

_SOURCE_PREFIX = "ats_json"
_CONF_STRUCTURED = 0.90
_CONF_SKILL = 0.85
_CONF_YEAR_ONLY = 0.70


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get(record: dict, dot_path: str) -> Any:
    """Traverse a dot-separated key path; return None if any segment is missing."""
    obj = record
    for key in dot_path.split("."):
        if not isinstance(obj, dict):
            return None
        obj = obj.get(key)
        if obj is None:
            return None
    return obj


def _rv(value: Any, source: str, conf: float = _CONF_STRUCTURED) -> RawFieldValue:
    return RawFieldValue(value=value, source=source, method="structured_field", confidence=conf)


def _is_year_only(raw: str) -> bool:
    s = raw.strip()
    return s.isdigit() and len(s) == 4


# ---------------------------------------------------------------------------
# Extractor
# ---------------------------------------------------------------------------

class ATSJsonExtractor(BaseExtractor):
    SOURCE_ID = _SOURCE_PREFIX

    def extract(self, source_path: str) -> list[dict[str, list[RawFieldValue]]]:
        with open(source_path, encoding="utf-8") as fh:
            data = json.load(fh)
        return [self._extract_one(rec) for rec in data.get("candidates", [])]

    def _extract_one(self, rec: dict) -> dict[str, list[RawFieldValue]]:
        uid = rec.get("candidate_uid", "")
        src = f"{_SOURCE_PREFIX}:{uid}"
        out: dict[str, list[RawFieldValue]] = {}

        # candidate_id — used downstream as the deduplication / match key seed
        if uid:
            out["candidate_id"] = [_rv(uid, src)]

        # simple string scalars: (ats_dot_path, canonical_field)
        _SCALAR_MAP = [
            ("cand_full_nm",           "full_name"),
            ("current_headline",        "headline"),
            ("contact.location_city",   "location.city"),
            ("contact.location_region", "location.region"),
        ]
        for ats_path, canonical in _SCALAR_MAP:
            val = _get(rec, ats_path)
            if val is not None:
                out.setdefault(canonical, []).append(_rv(str(val).strip(), src))

        # country: always normalize to ISO alpha-2; skip if unrecognized
        raw_country = _get(rec, "contact.location_country")
        if raw_country:
            iso = normalize_country(raw_country)
            if iso:
                out.setdefault("location.country", []).append(_rv(iso, src))

        # email: lower-case and strip only — no further normalization needed
        email = _get(rec, "contact.primary_email")
        if email:
            out.setdefault("emails", []).append(_rv(email.strip().lower(), src))

        # phone: normalize to E.164 or drop silently — never store a garbage string
        raw_phone = _get(rec, "contact.mobile_number")
        if raw_phone:
            e164 = normalize_phone(str(raw_phone))
            if e164:
                out.setdefault("phones", []).append(_rv(e164, src))

        # LinkedIn — full URL is already present in the ATS export
        linkedin = _get(rec, "contact.linkedin_url")
        if linkedin:
            out.setdefault("links.linkedin", []).append(_rv(linkedin.strip(), src))

        # GitHub — ATS stores a bare handle; convert to full URL
        handle = _get(rec, "contact.github_handle")
        if handle:
            url = f"https://github.com/{handle.lstrip('@').strip()}"
            out.setdefault("links.github", []).append(_rv(url, src))

        # skills — unrecognized aliases return None and are silently dropped
        for raw_skill in rec.get("tech_competencies", []):
            canonical = normalize_skill(str(raw_skill))
            if canonical:
                out.setdefault("skills", []).append(_rv(canonical, src, conf=_CONF_SKILL))

        # experience
        for entry in rec.get("work_history", []):
            rfv = self._experience_entry(entry, src)
            if rfv is not None:
                out.setdefault("experience", []).append(rfv)

        # education
        for entry in rec.get("academic_records", []):
            rfv = self._education_entry(entry, src)
            if rfv is not None:
                out.setdefault("education", []).append(rfv)

        return out

    def _experience_entry(self, entry: dict, src: str) -> Optional[RawFieldValue]:
        company = entry.get("employer")
        title = entry.get("job_title")
        if not company and not title:
            return None

        raw_start = entry.get("start_dt") or ""
        raw_end = entry.get("end_dt") or ""
        start = normalize_date(raw_start) if raw_start else None
        end = normalize_date(raw_end) if raw_end else None

        # year-only dates lose month precision; reflect that in confidence
        conf = _CONF_STRUCTURED
        if (raw_start and _is_year_only(raw_start)) or (raw_end and _is_year_only(raw_end)):
            conf = _CONF_YEAR_ONLY

        return RawFieldValue(
            value={
                "company": company,
                "title": title,
                "start": start,
                "end": end,
                "summary": entry.get("role_summary") or None,
            },
            source=src,
            method="structured_field",
            confidence=conf,
        )

    def _education_entry(self, entry: dict, src: str) -> Optional[RawFieldValue]:
        institution = entry.get("institution_nm")
        if not institution:
            return None

        return RawFieldValue(
            value={
                "institution": institution,
                "degree": entry.get("degree_type"),
                "field": entry.get("study_field"),
                "end_year": entry.get("graduation_yr"),
            },
            source=src,
            method="structured_field",
            confidence=_CONF_STRUCTURED,
        )
