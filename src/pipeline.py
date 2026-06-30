"""
Pipeline orchestrator: detect → extract → merge → return CandidateProfiles.

Projection and validation are NOT done here; they live in cli.py so the
pipeline can be used programmatically without touching output shaping.

Failure policy:
  - A single source failing (FileNotFoundError, parse error, etc.) logs a
    clear stderr message and is skipped. The pipeline continues with whatever
    sources DID succeed.
  - If ALL sources fail, RuntimeError is raised so the CLI can exit cleanly
    with a meaningful message rather than producing empty output silently.
"""

import sys
from typing import Optional

from src.extractors.ats_json import ATSJsonExtractor
from src.extractors.resume import ResumeExtractor
from src.merge import MergePolicy, merge_sources
from src.schema import CandidateProfile


def run(
    ats_path: Optional[str] = None,
    resume_path: Optional[str] = None,
    merge_policy_path: str = "config/merge_policy.json",
) -> list[CandidateProfile]:
    """
    Extract from all provided sources, merge, and return CandidateProfiles.

    At least one of ats_path / resume_path must be non-None. Callers are
    responsible for projection and validation of the returned profiles.
    """
    extracted: dict[str, list[dict]] = {}

    if ats_path:
        records = _safe_extract(ATSJsonExtractor(), ats_path, "ats_json")
        if records is not None:
            extracted["ats_json"] = records

    if resume_path:
        records = _safe_extract(ResumeExtractor(), resume_path, "resume")
        if records is not None:
            extracted["resume"] = records

    if not extracted:
        raise RuntimeError(
            "All sources failed to load. Check the errors above and verify your file paths."
        )

    policy = MergePolicy.from_file(merge_policy_path)
    return merge_sources(extracted, policy)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _safe_extract(
    extractor,
    path: str,
    source_name: str,
) -> Optional[list[dict]]:
    """
    Call extractor.extract(path), returning None and printing a stderr error
    on any failure instead of propagating the exception.

    Distinguishes FileNotFoundError (user typo / wrong path) from parse errors
    (file exists but is unreadable / corrupt) in the log message.
    """
    try:
        records = extractor.extract(path)
        if not records:
            print(
                f"WARNING [{source_name}]: {path!r} parsed successfully but "
                f"contained no candidate records.",
                file=sys.stderr,
            )
        return records
    except FileNotFoundError:
        print(
            f"ERROR [{source_name}]: file not found: {path!r}",
            file=sys.stderr,
        )
        return None
    except Exception as exc:
        print(
            f"ERROR [{source_name}]: failed to parse {path!r}: {exc}",
            file=sys.stderr,
        )
        return None
