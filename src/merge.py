"""
Merge logic: match records across sources, resolve conflicts, score confidence.

Pipeline position: receives raw extractor output (dict[str, list[RawFieldValue]]
per candidate per source) and emits fully populated CandidateProfile objects.

Match key cascade (stops at first hit):
  1. Normalised email intersection
  2. E.164 phone intersection
  3. Fuzzy name (SequenceMatcher ≥ 0.88) AND most-recent-company (≥ 0.80)

Scalar conflict resolution:
  winner   = sort by (source_priority_rank, -extraction_confidence)[0]
  bonus    = agreement_bonus (default 0.10) when all sources agree on value
  final    = min(1.0, winner.confidence + bonus)

List field merging:
  emails/phones : deduplicate by value; keep highest-confidence RFV per value
  skills        : deduplicate by canonical name;
                  confidence = min(1.0, max(per-source) + bonus) when >1 source
  experience    : deduplicate by (normalised company, start); highest-priority
                  source's entry wins field values
  education     : deduplicate by (normalised institution, end_year); same rule

Unmatched secondary records (resumes with no ATS hit) produce a separate
profile AND a stderr warning — silent failure on a failed merge is worse
than a noisy one. Unmatched primary records (ATS with no resume) are
promoted to single-source profiles without a warning.

Per-field source-priority overrides live in merge_policy.json, not in the
projection config. Projection concerns itself only with output shaping.
"""

import hashlib
import json
import sys
import uuid
from dataclasses import dataclass, field as dc_field
from datetime import date
from difflib import SequenceMatcher
from typing import Any, Optional

from src.schema import (
    CandidateProfile,
    Education,
    Experience,
    Links,
    Location,
    ProvenanceEntry,
    RawFieldValue,
    Skill,
)

# ---------------------------------------------------------------------------
# Merge policy
# ---------------------------------------------------------------------------

@dataclass
class MergePolicy:
    source_priority: list[str]
    field_priority_overrides: dict[str, list[str]] = dc_field(default_factory=dict)
    agreement_bonus: float = 0.10
    fuzzy_name_threshold: float = 0.88
    fuzzy_company_threshold: float = 0.80

    @classmethod
    def from_file(cls, path: str) -> "MergePolicy":
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return cls(**data)

    @classmethod
    def default(cls) -> "MergePolicy":
        return cls(source_priority=["ats_json", "resume"])


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def merge_sources(
    extracted: dict[str, list[dict[str, list[RawFieldValue]]]],
    policy: MergePolicy,
) -> list[CandidateProfile]:
    """
    Match and merge candidate records across sources.

    `extracted` maps source prefix → list of per-candidate field dicts.
    The first entry in policy.source_priority is the "primary" source
    (typically ATS); everything else is "secondary" (typically resumes).
    Secondary records that cannot be matched to any primary record produce
    a stderr warning and a separate profile.
    """
    primary_prefix = policy.source_priority[0]

    primary: list[dict] = []
    secondary: list[dict] = []
    for prefix, records in extracted.items():
        (primary if prefix == primary_prefix else secondary).extend(records)

    if not primary:
        return [_build_profile([rec], policy) for rec in secondary]
    if not secondary:
        return [_build_profile([rec], policy) for rec in primary]

    matched, unmatched_primary, unmatched_secondary = _match_two_sources(
        primary, secondary, policy
    )

    profiles: list[CandidateProfile] = []

    for pri_rec, sec_rec in matched:
        profiles.append(_build_profile([pri_rec, sec_rec], policy))

    # Unmatched secondary: warn loudly, then create a separate profile.
    for rec in unmatched_secondary:
        name = _best_value(rec, "full_name") or "(unknown)"
        srcs = ", ".join(_record_sources(rec))
        print(
            f"\nWARNING: could not match resume for '{name}' (sources: {srcs})\n"
            f"         to any ATS record via email, phone, or name+company.\n"
            f"         Creating separate unmatched profile.\n",
            file=sys.stderr,
        )
        profiles.append(_build_profile([rec], policy))

    # Unmatched primary: promote silently (no resume uploaded is normal).
    for rec in unmatched_primary:
        profiles.append(_build_profile([rec], policy))

    return profiles


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

def _match_two_sources(
    primary: list[dict],
    secondary: list[dict],
    policy: MergePolicy,
) -> tuple[list[tuple[dict, dict]], list[dict], list[dict]]:
    used_p: set[int] = set()
    used_s: set[int] = set()
    matched: list[tuple[dict, dict]] = []

    for j, s_rec in enumerate(secondary):
        for i, p_rec in enumerate(primary):
            if i in used_p:
                continue
            if (
                _match_email(p_rec, s_rec)
                or _match_phone(p_rec, s_rec)
                or _match_fuzzy(p_rec, s_rec, policy)
            ):
                matched.append((p_rec, s_rec))
                used_p.add(i)
                used_s.add(j)
                break

    unmatched_p = [r for i, r in enumerate(primary) if i not in used_p]
    unmatched_s = [r for j, r in enumerate(secondary) if j not in used_s]
    return matched, unmatched_p, unmatched_s


def _match_email(a: dict, b: dict) -> bool:
    ea = {rv.value for rv in a.get("emails", [])}
    eb = {rv.value for rv in b.get("emails", [])}
    return bool(ea & eb)


def _match_phone(a: dict, b: dict) -> bool:
    pa = {rv.value for rv in a.get("phones", [])}
    pb = {rv.value for rv in b.get("phones", [])}
    return bool(pa & pb)


def _match_fuzzy(a: dict, b: dict, policy: MergePolicy) -> bool:
    name_a = _best_value(a, "full_name")
    name_b = _best_value(b, "full_name")
    if not name_a or not name_b:
        return False

    name_score = SequenceMatcher(None, name_a.lower(), name_b.lower()).ratio()
    if name_score < policy.fuzzy_name_threshold:
        return False

    # Name alone is not enough — two people can share a name. Require
    # most-recent-employer agreement too when both sides have experience.
    co_a = _most_recent_company(a)
    co_b = _most_recent_company(b)
    if co_a and co_b:
        co_score = SequenceMatcher(None, co_a.lower(), co_b.lower()).ratio()
        if co_score < policy.fuzzy_company_threshold:
            return False

    return True


# ---------------------------------------------------------------------------
# Profile builder
# ---------------------------------------------------------------------------

def _build_profile(records: list[dict], policy: MergePolicy) -> CandidateProfile:
    # Flatten all per-source field dicts into one combined dict.
    all_fields: dict[str, list[RawFieldValue]] = {}
    for rec in records:
        for fld, rvs in rec.items():
            all_fields.setdefault(fld, []).extend(rvs)

    candidate_id = _assign_id(all_fields)
    scalar_confs: dict[str, float] = {}
    provenance: list[ProvenanceEntry] = []

    def scalar(fld: str) -> Optional[Any]:
        rvs = all_fields.get(fld, [])
        if not rvs:
            return None
        value, conf, winning = _resolve_scalar(fld, rvs, policy)
        scalar_confs[fld] = conf
        provenance.append(
            ProvenanceEntry(field=fld, source=winning.source, method=winning.method)
        )
        return value

    # --- Scalar fields ---
    full_name = scalar("full_name")
    headline  = scalar("headline")
    location  = Location(
        city    = scalar("location.city"),
        region  = scalar("location.region"),
        country = scalar("location.country"),
    )
    links = Links(
        linkedin = scalar("links.linkedin"),
        github   = scalar("links.github"),
    )

    # --- List fields ---
    email_rvs = _resolve_simple_list("emails", all_fields)
    phone_rvs = _resolve_simple_list("phones", all_fields)

    skill_items = _resolve_skills(all_fields.get("skills", []), policy)
    skills = [Skill(name=n, confidence=c, sources=s) for n, c, s in skill_items]

    exp_rvs = _resolve_experience(all_fields.get("experience", []), policy)
    edu_rvs = _resolve_education(all_fields.get("education", []), policy)
    experience = [Experience(**rv.value) for rv in exp_rvs]
    education  = [Education(**rv.value)  for rv in edu_rvs]

    # --- Provenance for list fields ---
    for fld, rvs in [
        ("emails",     email_rvs),
        ("phones",     phone_rvs),
        ("experience", exp_rvs),
        ("education",  edu_rvs),
    ]:
        seen: set[str] = set()
        for rv in rvs:
            if rv.source not in seen:
                provenance.append(
                    ProvenanceEntry(field=fld, source=rv.source, method=rv.method)
                )
                seen.add(rv.source)

    # Skills provenance from the raw RFVs (before dedup collapsed them).
    seen_skill_src: set[str] = set()
    for rv in all_fields.get("skills", []):
        if rv.source not in seen_skill_src:
            provenance.append(
                ProvenanceEntry(field="skills", source=rv.source, method=rv.method)
            )
            seen_skill_src.add(rv.source)

    # --- Derived & aggregate fields ---
    years_exp = _compute_years_experience(experience)
    overall   = _compute_overall_confidence(
        scalar_confs,
        [s.confidence for s in skills],
        [rv.confidence for rv in exp_rvs],
        [rv.confidence for rv in edu_rvs],
    )

    return CandidateProfile(
        candidate_id      = candidate_id,
        full_name         = full_name,
        emails            = [rv.value for rv in email_rvs],
        phones            = [rv.value for rv in phone_rvs],
        location          = location,
        links             = links,
        headline          = headline,
        years_experience  = years_exp,
        skills            = skills,
        experience        = experience,
        education         = education,
        provenance        = provenance,
        overall_confidence= overall,
    )


# ---------------------------------------------------------------------------
# Field resolution
# ---------------------------------------------------------------------------

def _resolve_scalar(
    field: str,
    rvs: list[RawFieldValue],
    policy: MergePolicy,
) -> tuple[Any, float, RawFieldValue]:
    """Return (winning_value, final_confidence, winning_rv)."""
    priority = policy.field_priority_overrides.get(field, policy.source_priority)

    sorted_rvs = sorted(
        rvs,
        key=lambda rv: (_source_rank(rv.source.split(":")[0], priority), -rv.confidence),
    )
    winner = sorted_rvs[0]

    all_agree = (
        len({str(rv.value).strip().lower() for rv in rvs}) == 1
        and len(rvs) > 1
    )
    bonus = policy.agreement_bonus if all_agree else 0.0
    return winner.value, min(1.0, winner.confidence + bonus), winner


def _resolve_simple_list(
    field: str,
    all_fields: dict[str, list[RawFieldValue]],
) -> list[RawFieldValue]:
    """Deduplicate by value; keep highest-confidence RFV per unique value."""
    best: dict[str, RawFieldValue] = {}
    for rv in all_fields.get(field, []):
        if rv.value not in best or rv.confidence > best[rv.value].confidence:
            best[rv.value] = rv
    return list(best.values())


def _resolve_skills(
    skill_rvs: list[RawFieldValue],
    policy: MergePolicy,
) -> list[tuple[str, float, list[str]]]:
    """
    Deduplicate by canonical name. Returns (name, combined_confidence, [sources]).
    combined = min(1.0, max(per-source confidences) + agreement_bonus) for
    multi-source skills, else the single-source confidence unchanged.
    """
    by_name: dict[str, list[RawFieldValue]] = {}
    for rv in skill_rvs:
        by_name.setdefault(rv.value, []).append(rv)

    result = []
    for name, rvs in by_name.items():
        confs = [rv.confidence for rv in rvs]
        combined = (
            min(1.0, max(confs) + policy.agreement_bonus)
            if len(rvs) > 1
            else confs[0]
        )
        result.append((name, combined, [rv.source for rv in rvs]))
    return result


def _resolve_experience(
    exp_rvs: list[RawFieldValue],
    policy: MergePolicy,
) -> list[RawFieldValue]:
    """
    Deduplicate by (normalised company, start). Sort by source priority first
    so the first entry seen for each key is always the highest-priority version.
    """
    sorted_rvs = sorted(
        exp_rvs,
        key=lambda rv: _source_rank(rv.source.split(":")[0], policy.source_priority),
    )
    seen: dict[tuple, RawFieldValue] = {}
    for rv in sorted_rvs:
        v = rv.value
        key = (_norm(v.get("company")), v.get("start") or "")
        if key not in seen:
            seen[key] = rv
    return list(seen.values())


def _resolve_education(
    edu_rvs: list[RawFieldValue],
    policy: MergePolicy,
) -> list[RawFieldValue]:
    """Deduplicate by (normalised institution, end_year); same priority rule."""
    sorted_rvs = sorted(
        edu_rvs,
        key=lambda rv: _source_rank(rv.source.split(":")[0], policy.source_priority),
    )
    seen: dict[tuple, RawFieldValue] = {}
    for rv in sorted_rvs:
        v = rv.value
        key = (_norm(v.get("institution")), v.get("end_year"))
        if key not in seen:
            seen[key] = rv
    return list(seen.values())


# ---------------------------------------------------------------------------
# Supporting helpers
# ---------------------------------------------------------------------------

def _assign_id(all_fields: dict) -> str:
    """Prefer ATS-sourced candidate_id; fall back to email hash or UUID."""
    for rv in all_fields.get("candidate_id", []):
        if rv.source.startswith("ats_json"):
            return str(rv.value)
    id_rvs = all_fields.get("candidate_id", [])
    if id_rvs:
        return str(id_rvs[0].value)
    email_rvs = all_fields.get("emails", [])
    if email_rvs:
        h = hashlib.md5(email_rvs[0].value.encode()).hexdigest()[:8]
        return f"auto-{h}"
    return str(uuid.uuid4())


def _compute_years_experience(experience: list[Experience]) -> Optional[float]:
    """Sum duration of all experience entries; treat 'present' as today."""
    today = date.today()
    total_months = 0
    for exp in experience:
        if not exp.start:
            continue
        try:
            sy, sm = (int(x) for x in exp.start.split("-"))
        except (ValueError, AttributeError):
            continue
        if not exp.end or exp.end == "present":
            ey, em = today.year, today.month
        else:
            try:
                ey, em = (int(x) for x in exp.end.split("-"))
            except (ValueError, AttributeError):
                continue
        months = (ey - sy) * 12 + (em - sm)
        if months > 0:
            total_months += months
    return round(total_months / 12, 1) if total_months > 0 else None


def _compute_overall_confidence(
    scalar_confs: dict[str, float],
    skill_confs: list[float],
    exp_confs: list[float],
    edu_confs: list[float],
) -> float:
    """
    Unweighted mean of all field-level confidence signals.
    Each scalar field contributes once; each list category contributes its
    mean as one value. Absent fields don't penalise the score.
    """
    values = list(scalar_confs.values())
    for confs in (skill_confs, exp_confs, edu_confs):
        if confs:
            values.append(sum(confs) / len(confs))
    return round(sum(values) / len(values), 3) if values else 0.0


def _best_value(record: dict, field: str) -> Optional[str]:
    rvs = record.get(field, [])
    if not rvs:
        return None
    return str(max(rvs, key=lambda rv: rv.confidence).value)


def _most_recent_company(record: dict) -> Optional[str]:
    exp_rvs = record.get("experience", [])
    if not exp_rvs:
        return None
    latest = max(exp_rvs, key=lambda rv: rv.value.get("start") or "")
    return latest.value.get("company")


def _record_sources(record: dict) -> list[str]:
    sources: set[str] = set()
    for rvs in record.values():
        for rv in rvs:
            sources.add(rv.source)
    return sorted(sources)


def _source_rank(prefix: str, priority: list[str]) -> int:
    try:
        return priority.index(prefix)
    except ValueError:
        return len(priority)


def _norm(s: Optional[str]) -> Optional[str]:
    return s.strip().lower() if s else None
