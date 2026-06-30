from src.pipeline import run


def test_missing_ats_file_does_not_crash_and_continues_with_resume(capsys):
    """
    A FileNotFoundError on the ATS source must be logged and skipped, not
    raised. The pipeline must continue and return a valid resume-only profile.
    """
    profiles = run(
        ats_path    = "this_file_does_not_exist.json",
        resume_path = "tests/fixtures/resume_sample.txt",
    )

    assert len(profiles) == 1
    assert profiles[0].full_name == "Priya Sharma"

    captured = capsys.readouterr()
    assert "ERROR" in captured.err
    assert "this_file_does_not_exist.json" in captured.err
