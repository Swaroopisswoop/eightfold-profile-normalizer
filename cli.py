"""
CLI entrypoint for the candidate profile normalization pipeline.

Usage examples:
  # Both sources (full merge):
  python cli.py --ats data/export.json --resume data/cv.pdf --output out.json

  # ATS only (single source, no resume):
  python cli.py --ats data/export.json

  # Resume only (single source, debug mode):
  python cli.py --resume data/cv.pdf

  # Custom projection config:
  python cli.py --ats data/export.json --config config/projection_compact.json

  # With post-projection validation:
  python cli.py --ats data/export.json --resume data/cv.pdf --validate

Exit codes:
  0  All profiles projected (and validated, if --validate) without errors.
  1  One or more projection errors, validation failures, or source failures.
     Every error is printed before exit — never fails on the first one.
"""

import argparse
import json
import sys

from src.pipeline import run as pipeline_run
from src.projection import ProjectionConfig, ProjectionError, project
from src.validation import validate


def main() -> None:
    args = _parse_args()

    if not args.ats and not args.resume:
        print(
            "ERROR: at least one of --ats or --resume must be provided.",
            file=sys.stderr,
        )
        sys.exit(1)

    # --- Extract + merge ---
    try:
        profiles = pipeline_run(
            ats_path          = args.ats,
            resume_path       = args.resume,
            merge_policy_path = args.merge_policy,
        )
    except RuntimeError as exc:
        print(f"FATAL: {exc}", file=sys.stderr)
        sys.exit(1)

    # --- Load projection config ---
    try:
        config = ProjectionConfig.from_file(args.config)
    except (FileNotFoundError, KeyError, json.JSONDecodeError) as exc:
        print(f"FATAL: could not load projection config {args.config!r}: {exc}", file=sys.stderr)
        sys.exit(1)

    # --- Project each profile; collect all errors before deciding exit code ---
    results: list[dict] = []
    exit_code = 0

    for profile in profiles:
        try:
            output = project(profile, config)
        except ProjectionError as exc:
            for msg in exc.errors:
                print(f"ERROR [{profile.candidate_id}] projection: {msg}", file=sys.stderr)
            exit_code = 1
            continue

        if args.validate:
            val_errors = validate(output, config)
            if val_errors:
                for ve in val_errors:
                    print(
                        f"VALIDATION [{profile.candidate_id}] [{ve.field}]: {ve.message}",
                        file=sys.stderr,
                    )
                exit_code = 1

        results.append(output)

    # --- Write output ---
    payload = json.dumps(results, indent=2, default=str)

    if args.output:
        try:
            with open(args.output, "w", encoding="utf-8") as fh:
                fh.write(payload)
            print(
                f"Wrote {len(results)} profile(s) to {args.output}",
                file=sys.stderr,
            )
        except OSError as exc:
            print(f"FATAL: could not write output to {args.output!r}: {exc}", file=sys.stderr)
            sys.exit(1)
    else:
        print(payload)

    sys.exit(exit_code)


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Normalise candidate profiles from ATS JSON and/or resume files.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--ats",          metavar="PATH", help="ATS JSON export file")
    p.add_argument("--resume",       metavar="PATH", help="Resume file (.txt, .pdf, .docx)")
    p.add_argument(
        "--config",
        metavar="PATH",
        default="config/projection.json",
        help="Projection config (default: config/projection.json)",
    )
    p.add_argument(
        "--merge-policy",
        metavar="PATH",
        default="config/merge_policy.json",
        dest="merge_policy",
        help="Merge policy config (default: config/merge_policy.json)",
    )
    p.add_argument(
        "--output", "-o",
        metavar="PATH",
        help="Output file path (default: stdout)",
    )
    p.add_argument(
        "--validate",
        action="store_true",
        help="Run post-projection validation; exit 1 if any errors found",
    )
    return p.parse_args()


if __name__ == "__main__":
    main()
