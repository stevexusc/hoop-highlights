"""Step definitions for dataset_capture.feature."""
import json

import pytest
from pytest_bdd import given, scenarios, then, when

scenarios("dataset_capture.feature")


# ---------------------------------------------------------------------------
# When steps
# ---------------------------------------------------------------------------

@when("I confirm keeping clip 1 capturing to a dataset dir")
def when_confirm_with_dataset(ctx, invoke, tmp_path):
    dataset_dir = tmp_path / "dataset_out"
    ctx["dataset_dir"] = dataset_dir
    argv = [
        "confirm",
        "--workdir", ctx["workdir"],
        "--keep", "1",
        "--dataset", dataset_dir,
    ]
    code, out, err = invoke(argv)
    ctx["results"]["confirm"] = (code, out, err)
    ctx["last"] = (code, out, err)


@when("I confirm keeping clip 1 with --no-dataset")
def when_confirm_no_dataset(ctx, invoke, tmp_path):
    # Point --dataset at a real capture location so asserting manifest.jsonl is
    # absent genuinely proves --no-dataset suppressed the write (rather than
    # passing trivially because nothing could ever write there).
    dataset_dir = tmp_path / "dataset_out"
    ctx["dataset_dir"] = dataset_dir
    argv = [
        "confirm",
        "--workdir", ctx["workdir"],
        "--keep", "1",
        "--dataset", dataset_dir,
        "--no-dataset",
    ]
    code, out, err = invoke(argv)
    ctx["results"]["confirm"] = (code, out, err)
    ctx["last"] = (code, out, err)


# ---------------------------------------------------------------------------
# Then steps
# ---------------------------------------------------------------------------

@then("the manifest has 1 make and 1 non_make row")
def then_manifest_rows(ctx):
    code, out, err = ctx["results"]["confirm"]
    assert code == 0, f"confirm exited {code}; stderr: {err}"

    manifest = ctx["dataset_dir"] / "manifest.jsonl"
    assert manifest.exists(), f"manifest.jsonl not found at {manifest}"

    rows = [json.loads(line) for line in manifest.read_text().splitlines() if line.strip()]
    makes = [r for r in rows if r["label"] == "make"]
    non_makes = [r for r in rows if r["label"] == "non_make"]
    assert len(makes) == 1, f"expected 1 make row, got {len(makes)}: {rows}"
    assert len(non_makes) == 1, f"expected 1 non_make row, got {len(non_makes)}: {rows}"


@then("at least one crop PNG exists under the dataset dir")
def then_crop_png_exists(ctx):
    pngs = list(ctx["dataset_dir"].rglob("*.png"))
    assert pngs, f"no PNG crops found under {ctx['dataset_dir']}"


@then("no manifest exists under the dataset dir")
def then_no_manifest(ctx):
    manifest = ctx["dataset_dir"] / "manifest.jsonl"
    assert not manifest.exists(), f"manifest.jsonl should not exist but was found at {manifest}"
