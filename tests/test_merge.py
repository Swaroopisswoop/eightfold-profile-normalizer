import pytest
from src.merge import MergePolicy, merge_sources
from src.schema import RawFieldValue


def _rv(value, source, confidence=0.90):
    return RawFieldValue(value=value, source=source, method="structured_field", confidence=confidence)


def test_email_match_merges_sources_and_applies_confidence_bonus():
    """
    Two records sharing an email address must merge into ONE profile.
    A skill present in both sources gets the cross-source agreement bonus:
      combined = min(1.0, max(per-source confidences) + 0.10)
    """
    shared_email = "alice@example.com"
    ats = {
        "candidate_id": [_rv("ATS-X", "ats_json:ATS-X")],
        "emails":        [_rv(shared_email, "ats_json:ATS-X", 0.90)],
        "skills":        [_rv("Python",     "ats_json:ATS-X", 0.85)],
    }
    resume = {
        "emails": [_rv(shared_email, "resume:cv.txt", 0.85)],
        "skills": [_rv("Python",     "resume:cv.txt", 0.80)],
    }

    profiles = merge_sources({"ats_json": [ats], "resume": [resume]}, MergePolicy.default())

    assert len(profiles) == 1
    assert profiles[0].candidate_id == "ATS-X"

    python_skill = next(s for s in profiles[0].skills if s.name == "Python")
    assert python_skill.confidence == pytest.approx(0.95)   # max(0.85, 0.80) + 0.10
    assert "ats_json:ATS-X"   in python_skill.sources
    assert "resume:cv.txt"    in python_skill.sources


def test_no_match_produces_separate_profiles_and_prints_warning(capsys):
    """
    Records with no overlapping email, phone, or fuzzy name+company must NOT
    be merged. The pipeline should produce two separate profiles and print a
    visible WARNING to stderr naming the unmatched candidate.
    """
    ats = {
        "candidate_id": [_rv("ATS-X", "ats_json:ATS-X")],
        "emails":        [_rv("alice@example.com", "ats_json:ATS-X")],
        "full_name":     [_rv("Alice Smith",        "ats_json:ATS-X")],
    }
    resume = {
        "emails":    [_rv("bob@example.com", "resume:cv.txt", 0.85)],
        "full_name": [_rv("Bob Jones",       "resume:cv.txt", 0.70)],
    }

    profiles = merge_sources({"ats_json": [ats], "resume": [resume]}, MergePolicy.default())

    assert len(profiles) == 2

    captured = capsys.readouterr()
    assert "WARNING" in captured.err
    assert "Bob Jones" in captured.err   # unmatched candidate named in warning
