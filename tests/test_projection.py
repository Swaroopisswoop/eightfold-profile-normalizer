import pytest
from src.projection import FieldSpec, ProjectionConfig, ProjectionError, project
from src.schema import CandidateProfile


def test_error_mode_collects_all_missing_fields_before_raising():
    """
    When multiple fields have missing="error" and all are absent, ProjectionError
    must carry ALL missing-field messages, not just the first one encountered.
    """
    config = ProjectionConfig(
        fields=[
            FieldSpec(output_key="id",     from_field="candidate_id", missing="error"),
            FieldSpec(output_key="name",   from_field="full_name",     missing="error"),
            FieldSpec(output_key="emails", from_field="emails",        missing="error"),
        ],
        include_provenance=False,
        include_overall_confidence=False,
    )
    empty = CandidateProfile(candidate_id="")   # all fields absent / empty

    with pytest.raises(ProjectionError) as exc_info:
        project(empty, config)

    assert len(exc_info.value.errors) == 3      # all three collected, not just the first
