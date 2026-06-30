# Eightfold Profile Normalizer

Ingests candidate data from multiple sources (ATS JSON + resume), normalizes it
into a canonical schema, merges conflicting values with provenance and confidence
tracking, and supports a runtime-configurable output projection.

## Setup

```bash
pip install -r requirements.txt
```

## Run

```bash
# Both sources — full merge
python cli.py --ats tests/fixtures/ats_sample.json --resume tests/fixtures/resume_sample.txt

# ATS only (produces one profile per ATS record)
python cli.py --ats tests/fixtures/ats_sample.json

# Resume only
python cli.py --resume tests/fixtures/resume_sample.txt

# Write to file and validate output
python cli.py \
  --ats tests/fixtures/ats_sample.json \
  --resume tests/fixtures/resume_sample.txt \
  --output out.json \
  --validate

# Custom projection config (rename fields, strip metadata, filter low-confidence skills)
python cli.py \
  --ats tests/fixtures/ats_sample.json \
  --resume tests/fixtures/resume_sample.txt \
  --config config/projection_compact.json
```

## CLI flags

| Flag | Default | Description |
|---|---|---|
| `--ats PATH` | — | ATS JSON export file |
| `--resume PATH` | — | Resume file (.txt, .pdf, .docx) |
| `--config PATH` | `config/projection.json` | Output projection config |
| `--merge-policy PATH` | `config/merge_policy.json` | Source priority and conflict resolution |
| `--output PATH` | stdout | Write JSON output to file instead of stdout |
| `--validate` | off | Run post-projection invariant checks; exit 1 on failure |

At least one of `--ats` or `--resume` is required. If a source file is missing
or unparseable, the pipeline logs an error and continues with the remaining
sources rather than crashing.

## Tests

```bash
python -m pytest tests/ -v
```

## Project layout

```
cli.py                        Argparse entrypoint
src/
  schema.py                   Canonical dataclasses (CandidateProfile, RawFieldValue, …)
  normalizers.py              Date→YYYY-MM, phone→E.164, country→ISO alpha-2, skill→canonical
  extractors/
    base.py                   BaseExtractor ABC
    ats_json.py               ATS extractor — dot-path field map, non-matching names
    resume.py                 Resume extractor — .txt/.pdf/.docx, regex/heuristics, no LLM
  merge.py                    Match cascade + conflict resolution + confidence scoring
  projection.py               Runtime output shaping (rename, subset, missing-value policy)
  validation.py               Post-projection invariant checks on the shaped output dict
  pipeline.py                 Orchestrator: extract → merge → return CandidateProfiles
config/
  merge_policy.json           Source priority order and per-field overrides
  projection.json             Default output projection
  projection_compact.json     Example: renamed keys, no metadata, min_confidence filter
tests/
  fixtures/
    ats_sample.json           3 ATS candidates; ATS-003 has missing field, bad phone, free-text date
    resume_sample.txt         Resume for ATS-001 (Priya Sharma); Terraform/Splunk test unrecognised skills
  test_normalizers.py
  test_merge.py
  test_projection.py
  test_pipeline.py
```

## Pipeline stages

| Stage | Module | What it does |
|---|---|---|
| Extract | `extractors/ats_json.py`, `extractors/resume.py` | Produces `dict[str, list[RawFieldValue]]` per candidate per source |
| Merge | `merge.py` | Email → phone → fuzzy name+company match; scalar conflict resolution by source priority; list dedup with cross-source confidence bonus |
| Project | `projection.py` | Applies field subset, renames, missing-value policy, and metadata toggles from config |
| Validate | `validation.py` | Checks invariants on the final shaped dict: E.164 phones, ISO country codes, `start ≤ end` in experience, confidence in `[0, 1]` |

## Confidence scoring

- Structured ATS field: **0.90** base
- Resume regex match: **0.85** (email, phone, links)
- Resume section match: **0.80** (skills, experience, education)
- Resume heuristic: **0.70** (name, location)
- Cross-source agreement bonus: **+0.10**, capped at 1.0
- Skills only from one source get no bonus; corroborated skills reach **0.95**

## Projection config schema

```json
{
  "fields": [
    {
      "output_key": "id",
      "from": "candidate_id",
      "missing": "error",
      "min_confidence": 0.6,
      "round_digits": 1
    }
  ],
  "include_provenance": true,
  "include_overall_confidence": true,
  "default_missing": "null"
}
```

`missing` per field (or `default_missing` globally): `"null"` writes the key as
JSON null; `"omit"` excludes the key entirely; `"error"` collects all missing
required fields and raises after checking every field (never on the first error).
