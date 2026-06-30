"""
Post-projection validation.

Runs AFTER projection.py, on the final shaped output dict — not on the
internal CandidateProfile. This matters because projection can rename fields
and filter list items; validation must check what a downstream consumer
actually receives, not what was in the canonical representation.

The projection config is required as a second argument because it carries
the from→output key mapping that tells validation which type-specific
invariants apply to each output key (e.g. output key "tel" with from="phones"
must still be validated as E.164).

validate() always returns the FULL list of errors after examining every
field. It never short-circuits. The caller (cli.py) decides whether to treat
errors as fatal.

Invariants checked per canonical source field:
  candidate_id      — non-empty string
  emails            — each item matches a basic email pattern
  phones            — each item is E.164 (+<digits>, no spaces)
  location.country  — exactly 2 uppercase alpha characters (ISO alpha-2)
  overall_confidence— float in [0.0, 1.0]
  experience        — start <= end for every entry that has both, non-present
"""

import re
from typing import Any, NamedTuple, Optional

from src.projection import ProjectionConfig

# ---------------------------------------------------------------------------
# Public types
# ---------------------------------------------------------------------------

class ValidationError(NamedTuple):
    field: str     # output key (after projection rename), e.g. "tel" not "phones"
    message: str


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def validate(
    output: dict,
    config: ProjectionConfig,
) -> list[ValidationError]:
    """
    Return a list of ValidationErrors found in `output`.
    Empty list means the output is valid.

    `config` is used to resolve which canonical type each output key maps to,
    so type-specific invariants fire on the correct key regardless of renames.
    """
    errors: list[ValidationError] = []

    # Build output_key → from_field reverse map from the config.
    from_map: dict[str, str] = {
        spec.output_key: spec.from_field for spec in config.fields
    }

    for output_key, value in output.items():
        canonical = from_map.get(output_key)
        if canonical is None:
            # Structural metadata (provenance, overall_confidence) has no from_field;
            # handle those by output_key name directly.
            if output_key == "overall_confidence":
                _check_confidence(output_key, value, errors)
            continue

        _check_field(output_key, canonical, value, errors)

    return errors


# ---------------------------------------------------------------------------
# Per-field invariant checks
# ---------------------------------------------------------------------------

def _check_field(
    output_key: str,
    canonical: str,
    value: Any,
    errors: list[ValidationError],
) -> None:
    if canonical == "candidate_id":
        if not value:
            errors.append(ValidationError(output_key, "must be a non-empty string"))

    elif canonical == "emails":
        for item in _as_list(value):
            if not _valid_email(item):
                errors.append(ValidationError(output_key, f"invalid email address: {item!r}"))

    elif canonical == "phones":
        for item in _as_list(value):
            if not _valid_e164(item):
                errors.append(ValidationError(output_key, f"not E.164 format: {item!r}"))

    elif canonical == "location.country":
        if isinstance(value, str) and value:
            if not (len(value) == 2 and value.isupper() and value.isalpha()):
                errors.append(ValidationError(
                    output_key, f"expected ISO alpha-2 country code, got {value!r}"
                ))

    elif canonical == "location":
        # Projected as a dict; check country sub-field if present.
        if isinstance(value, dict):
            country = value.get("country")
            if country and not (len(country) == 2 and country.isupper() and country.isalpha()):
                errors.append(ValidationError(
                    f"{output_key}.country",
                    f"expected ISO alpha-2 country code, got {country!r}",
                ))

    elif canonical == "overall_confidence":
        _check_confidence(output_key, value, errors)

    elif canonical == "experience":
        for i, exp in enumerate(_as_list(value)):
            if not isinstance(exp, dict):
                continue
            start = exp.get("start")
            end   = exp.get("end")
            if start and end and end != "present":
                if start > end:
                    errors.append(ValidationError(
                        f"{output_key}[{i}]",
                        f"start {start!r} is after end {end!r}",
                    ))


def _check_confidence(key: str, value: Any, errors: list[ValidationError]) -> None:
    if isinstance(value, (int, float)):
        if not (0.0 <= float(value) <= 1.0):
            errors.append(ValidationError(key, f"confidence {value} is outside [0.0, 1.0]"))
    elif value is not None:
        errors.append(ValidationError(key, f"expected float, got {type(value).__name__}"))


# ---------------------------------------------------------------------------
# Pattern helpers
# ---------------------------------------------------------------------------

_EMAIL_RE = re.compile(r'^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$')
_E164_RE  = re.compile(r'^\+[1-9]\d{6,14}$')


def _valid_email(s: Any) -> bool:
    return isinstance(s, str) and bool(_EMAIL_RE.match(s))


def _valid_e164(s: Any) -> bool:
    return isinstance(s, str) and bool(_E164_RE.match(s))


def _as_list(value: Any) -> list:
    if isinstance(value, list):
        return value
    if value is None:
        return []
    return [value]
