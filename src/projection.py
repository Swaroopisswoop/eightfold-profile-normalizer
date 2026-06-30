"""
Projection layer: transform a CandidateProfile into a shaped output dict.

Concerns here: output key naming, field subsetting, missing-value policy,
per-field normalization overrides (rounding, confidence filtering), and
toggling structural metadata (provenance, overall_confidence).

NOT a concern here: which source wins during conflict resolution. That lives
in merge_policy.json and merge.py, which run before this step.

Config schema (projection.json):
  fields[]
    output_key   str   Key in the final output dict.
    from         str   Canonical field path on CandidateProfile to read.
    missing      str?  "null" | "omit" | "error". Overrides default_missing.
    min_confidence float? Filter list items below this threshold (skills only
                          in the default config; works for any list-of-dicts
                          with a "confidence" key).
    round_digits int?  Round a float value to N decimal places before output.
  include_provenance         bool  Append the full provenance list to output.
  include_overall_confidence bool  Append overall_confidence float to output.
  default_missing            str   Fallback missing-value policy.

Missing-value modes:
  "null"  — write the key with a JSON null.
  "omit"  — exclude the key from the output dict entirely.
  "error" — collect a message; after ALL fields are checked, raise
            ProjectionError(errors) with the full list. Never raises on the
            first missing field — always accumulates everything first.
"""

import dataclasses
import json
from dataclasses import dataclass, field as dc_field
from typing import Any, Optional

from src.schema import CandidateProfile


# ---------------------------------------------------------------------------
# Config dataclasses
# ---------------------------------------------------------------------------

@dataclass
class FieldSpec:
    output_key: str
    from_field: str          # populated from JSON key "from"
    missing: Optional[str] = None
    min_confidence: Optional[float] = None
    round_digits: Optional[int] = None


@dataclass
class ProjectionConfig:
    fields: list[FieldSpec]
    include_provenance: bool = True
    include_overall_confidence: bool = True
    default_missing: str = "null"

    @classmethod
    def from_file(cls, path: str) -> "ProjectionConfig":
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        field_specs = [
            FieldSpec(
                output_key     = f["output_key"],
                from_field     = f["from"],
                missing        = f.get("missing"),
                min_confidence = f.get("min_confidence"),
                round_digits   = f.get("round_digits"),
            )
            for f in raw["fields"]
        ]
        return cls(
            fields                     = field_specs,
            include_provenance         = raw.get("include_provenance", True),
            include_overall_confidence = raw.get("include_overall_confidence", True),
            default_missing            = raw.get("default_missing", "null"),
        )

    @classmethod
    def default(cls) -> "ProjectionConfig":
        return cls.from_file("config/projection.json")


# ---------------------------------------------------------------------------
# Exception carrying ALL collected errors from a single project() call
# ---------------------------------------------------------------------------

class ProjectionError(Exception):
    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__(f"{len(errors)} projection error(s):\n" + "\n".join(errors))


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def project(profile: CandidateProfile, config: ProjectionConfig) -> dict:
    """
    Map a CandidateProfile to a plain dict shaped by config.

    Raises ProjectionError (with ALL collected messages) when one or more
    fields marked missing="error" are absent or empty — never on the first
    error, always after examining every field.
    """
    output: dict[str, Any] = {}
    missing_errors: list[str] = []

    for spec in config.fields:
        effective_missing = spec.missing or config.default_missing
        raw = _read_field(profile, spec)

        if _is_empty(raw):
            if effective_missing == "error":
                missing_errors.append(
                    f"Required field '{spec.output_key}' "
                    f"(from='{spec.from_field}') is missing or empty."
                )
            elif effective_missing == "null":
                output[spec.output_key] = None
            # "omit" → do nothing
        else:
            output[spec.output_key] = raw

    if config.include_provenance:
        output["provenance"] = [dataclasses.asdict(pe) for pe in profile.provenance]

    if config.include_overall_confidence:
        output["overall_confidence"] = profile.overall_confidence

    if missing_errors:
        raise ProjectionError(missing_errors)

    return output


# ---------------------------------------------------------------------------
# Field reading and serialisation
# ---------------------------------------------------------------------------

def _read_field(profile: CandidateProfile, spec: FieldSpec) -> Any:
    """Extract the value for spec.from_field, apply any per-field overrides."""
    value = _access(profile, spec.from_field)

    if value is None:
        return None

    # min_confidence: filter list items that carry a "confidence" key
    if spec.min_confidence is not None and isinstance(value, list):
        value = [item for item in value if _item_confidence(item) >= spec.min_confidence]

    # round_digits: round floats
    if spec.round_digits is not None and isinstance(value, (int, float)):
        value = round(float(value), spec.round_digits)

    return _serialise(value)


def _access(profile: CandidateProfile, from_field: str) -> Any:
    """
    Return the raw Python object for a canonical field path.
    Dot-path fields (location.city, links.linkedin) are resolved explicitly.
    """
    _MAP = {
        "candidate_id":     lambda p: p.candidate_id,
        "full_name":        lambda p: p.full_name,
        "emails":           lambda p: p.emails,
        "phones":           lambda p: p.phones,
        "location":         lambda p: p.location,
        "location.city":    lambda p: p.location.city,
        "location.region":  lambda p: p.location.region,
        "location.country": lambda p: p.location.country,
        "links":            lambda p: p.links,
        "links.linkedin":   lambda p: p.links.linkedin,
        "links.github":     lambda p: p.links.github,
        "headline":         lambda p: p.headline,
        "years_experience": lambda p: p.years_experience,
        "skills":           lambda p: p.skills,
        "experience":       lambda p: p.experience,
        "education":        lambda p: p.education,
        "provenance":       lambda p: p.provenance,
        "overall_confidence": lambda p: p.overall_confidence,
    }
    accessor = _MAP.get(from_field)
    return accessor(profile) if accessor else None


def _serialise(value: Any) -> Any:
    """Recursively convert dataclass instances to plain dicts/lists."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if isinstance(value, list):
        return [_serialise(item) for item in value]
    return value


def _item_confidence(item: Any) -> float:
    """Return item.confidence for dataclass objects or dicts; 1.0 if absent."""
    if dataclasses.is_dataclass(item) and hasattr(item, "confidence"):
        return item.confidence
    if isinstance(item, dict):
        return item.get("confidence", 1.0)
    return 1.0


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    if isinstance(value, (list, dict)) and len(value) == 0:
        return True
    return False
