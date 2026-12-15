#!/usr/bin/env python3
"""
Publish a locally-computed analysis artifact to Supabase.

Analyses are computed locally (compute_impacts.py --reform-json ... --output ...)
because the microsimulation is heavy, but the Supabase service key only lives
in CI — so the artifact is committed under analyses/ and this script uploads
it from the publish-analysis workflow.

Artifact shape:
{
  "research": { ...research table row... },        # optional
  "reform_impacts": { ...reform_impacts row... }   # required
}

Usage:
    export SUPABASE_URL=... SUPABASE_KEY=...
    python scripts/publish_analysis.py analyses/us-hr904.json [--dry-run] [--allow-dataset-change]

A stored score keeps the dataset it was computed on (the 2026 scores stay on
the 2026 files). The upload therefore refuses to replace a reform_impacts row
whose stored dataset differs from the artifact's, unless
--allow-dataset-change says the change is intended. publish-reform.yml passes
it when its state_dataset input is set; publish-analysis.yml when its
allow_dataset_change input is.
"""

import argparse
import json
import os
import sys

# Datasets whose stored version records only the installed data package, not
# a pinned build. A rescore on one of these compares by name alone.
UNPINNED_DATASETS = {"policyengine-us-data", "populace-us"}


def dataset_change(stored: dict | None, impacts: dict) -> str | None:
    """How replacing the stored row would move its score to another dataset,
    or None when it would not (no stored score, or the same dataset)."""
    if not stored or not stored.get("computed"):
        return None
    old_name, old_version = stored.get("dataset_name"), stored.get("dataset_version")
    new_name, new_version = impacts.get("dataset_name"), impacts.get("dataset_version")
    if old_name == new_name and (old_name in UNPINNED_DATASETS or old_version == new_version):
        return None

    def describe(name, version):
        return " ".join(str(v) for v in (name, version) if v) or "no recorded dataset"

    return (
        f"its stored score is on {describe(old_name, old_version)}, "
        f"and this artifact is on {describe(new_name, new_version)}"
    )


class UploadRefused(Exception):
    """The artifact can't be uploaded; the message says why."""


def check_artifact(artifact: dict) -> tuple[dict, dict | None]:
    """The artifact's reform_impacts and research rows, or UploadRefused."""
    impacts = artifact.get("reform_impacts")
    if not impacts or "id" not in impacts:
        raise UploadRefused("artifact must contain reform_impacts with an id")

    research = artifact.get("research")
    if research and research.get("id") != impacts["id"]:
        raise UploadRefused(
            f"research id {research.get('id')!r} != reform_impacts id {impacts['id']!r}"
        )
    if research and research.get("status") == "published":
        # 'published' is reserved for the publish-bill workflow on PR merge.
        raise UploadRefused(
            "research.status may not be 'published' at upload time; use 'in_review'"
        )
    return impacts, research


def upload(supabase, artifact: dict, allow_dataset_change: bool = False) -> None:
    """Upsert the artifact's research row (if any) and reform_impacts row.
    Raises UploadRefused, before writing anything, when the artifact fails
    check_artifact or would move a stored score to another dataset without
    allow_dataset_change. scripts/publish_encoding.py calls it too."""
    impacts, research = check_artifact(artifact)
    stored = (
        supabase.table("reform_impacts")
        .select("computed,dataset_name,dataset_version")
        .eq("id", impacts["id"])
        .execute()
        .data
    )
    change = dataset_change(stored[0] if stored else None, impacts)
    if change and not allow_dataset_change:
        raise UploadRefused(
            f"not replacing reform_impacts row {impacts['id']}: {change}. "
            "A stored score keeps the dataset it was computed on. To rescore it on "
            "purpose, rerun publish-reform with its state_dataset input set (or "
            "publish-analysis with allow_dataset_change), which passes "
            "--allow-dataset-change."
        )
    if change:
        print(f"Replacing a stored score on another dataset, as asked: {change}")

    if research:
        supabase.table("research").upsert(research).execute()
        print(f"Upserted research row {research['id']} (status={research.get('status')})")

    supabase.table("reform_impacts").upsert(impacts).execute()
    print(f"Upserted reform_impacts row {impacts['id']}")


def main():
    parser = argparse.ArgumentParser(description="Upload an analysis artifact to Supabase")
    parser.add_argument("artifact", help="Path to the analysis JSON")
    parser.add_argument("--dry-run", action="store_true", help="Validate and print without writing")
    parser.add_argument(
        "--allow-dataset-change",
        action="store_true",
        help="Replace a stored score even when it was computed on another dataset",
    )
    args = parser.parse_args()

    with open(args.artifact) as f:
        artifact = json.load(f)

    try:
        impacts, research = check_artifact(artifact)
    except UploadRefused as e:
        print(f"Error: {e}")
        return 1

    print(f"Artifact: {args.artifact}")
    print(f"Reform:   {impacts['id']}")
    print(f"Research row: {'yes' if research else 'no'}")
    print(f"Dataset:  {impacts.get('dataset_name')} {impacts.get('dataset_version') or ''}".rstrip())
    if args.dry_run:
        print("Dry run — nothing written (the stored-dataset check runs at upload).")
        return 0

    url = os.environ.get("SUPABASE_URL")
    key = os.environ.get("SUPABASE_KEY")
    if not url or not key:
        print("Error: SUPABASE_URL and SUPABASE_KEY required")
        return 1
    from supabase import create_client

    supabase = create_client(url, key)
    try:
        upload(supabase, artifact, args.allow_dataset_change)
    except UploadRefused as e:
        print(f"Error: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
