"""
Canonical candidate profile schema.

This is the ONE fixed internal representation every source gets mapped into,
regardless of how many sources we add later. Nothing outside the merge step
should ever see source-specific field names.
"""

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Location:
    city: Optional[str] = None
    region: Optional[str] = None
    country: Optional[str] = None  # ISO-3166 alpha-2


@dataclass
class Links:
    linkedin: Optional[str] = None
    github: Optional[str] = None
    portfolio: Optional[str] = None
    other: list = field(default_factory=list)


@dataclass
class Skill:
    name: str               # canonical skill name
    confidence: float
    sources: list = field(default_factory=list)  # which source ids contributed this


@dataclass
class Experience:
    company: Optional[str] = None
    title: Optional[str] = None
    start: Optional[str] = None   # YYYY-MM
    end: Optional[str] = None     # YYYY-MM or "present"
    summary: Optional[str] = None


@dataclass
class Education:
    institution: Optional[str] = None
    degree: Optional[str] = None
    field: Optional[str] = None
    end_year: Optional[int] = None


@dataclass
class ProvenanceEntry:
    field: str        # canonical field path, e.g. "full_name" or "emails[0]"
    source: str        # source id, e.g. "ats_json" or "resume:john_doe.pdf"
    method: str          # "structured_field", "regex", "heuristic", "section_match"


@dataclass
class CandidateProfile:
    candidate_id: str
    full_name: Optional[str] = None
    emails: list = field(default_factory=list)
    phones: list = field(default_factory=list)
    location: Location = field(default_factory=Location)
    links: Links = field(default_factory=Links)
    headline: Optional[str] = None
    years_experience: Optional[float] = None
    skills: list = field(default_factory=list)        # list[Skill]
    experience: list = field(default_factory=list)      # list[Experience]
    education: list = field(default_factory=list)        # list[Education]
    provenance: list = field(default_factory=list)         # list[ProvenanceEntry]
    overall_confidence: float = 0.0


@dataclass
class RawFieldValue:
    """
    Intermediate representation produced by EACH extractor before merge.
    Every value extracted from any source carries its own provenance and
    a per-field confidence BEFORE cross-source merging happens.
    This is what makes the merge step explainable: it never has to guess
    where a value came from, because that's attached at extraction time.
    """
    value: object
    source: str
    method: str
    confidence: float
