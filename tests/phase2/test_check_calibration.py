"""``scripts/check_calibration.py``: only this checkout's own finished calibration of the named row passes."""

import dataclasses
import importlib.util
import json
import shutil
from pathlib import Path

import pytest
from bench_world import put, reseal, rows_of

from promptshield.bench import runner
from promptshield.phase2.manifest import ManifestError

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/check_calibration.py"
spec = importlib.util.spec_from_file_location("check_calibration", SCRIPT)
check_calibration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_calibration)

VERSIONS = {"torch": "1", "vllm": "2"}


@pytest.fixture
def done(world, monkeypatch):
    """A finished calibration of both modes of a generative row, moved to a folder outside the checkout, like Drive."""
    world.use(dataclasses.replace(world.baseline, vlm=True), monkeypatch)
    monkeypatch.setattr(runner, "versions", lambda: VERSIONS)
    for mode in ("native", "screenshot-only"):
        shutil.copytree(world.score("calibrate", mode=mode), world.base / "drive" / mode, ignore=shutil.ignore_patterns("items"))
    return world


def check(world, mode="native", folder=None, gpu="cpu"):
    return check_calibration.check(world.root, folder or world.base / "drive" / mode, "mock", mode, gpu)


def edit(world, change) -> None:
    """``change`` the run and the rows, and make every hash and the header fit again."""
    folder = world.base / "drive/native"
    header, *rows = map(json.loads, (folder / "predictions.jsonl").read_text().splitlines())
    run, rows = change(header["run"], rows)
    put(folder / "predictions.jsonl", "".join(json.dumps(r) + "\n" for r in [header | {"run": run, "n_items": len(rows)}, *rows]))
    reseal(folder, "predictions.jsonl", run)


def test_a_finished_run_passes_and_only_counts_are_given(done):
    assert check(done) == check(done, "screenshot-only") == {"n_items": 12, "n_errors": 0, "valid": True}
    edit(done, lambda run, rows: (run, rows))
    assert check(done)["n_items"] == 12


def test_the_run_of_the_other_mode_is_refused(done):
    with pytest.raises(ManifestError, match="input_mode"):
        check(done, "native", done.base / "drive/screenshot-only")


@pytest.mark.parametrize(("field", "value"), [
    ("git_commit", "0" * 40), ("baseline", "other"), ("input_mode", "screenshot-only"), ("model_revision", "r0"), ("subset", True),
    ("batch_size", 2), ("n_items", 11), ("command", "evaluate"), ("adapter_config_sha256", "0"), ("split_sha256", "0"),
    ("set_manifest_sha256", "0"), ("bench_config_sha256", "0"), ("scored_with", None)])
def test_another_identity_is_refused_although_all_hashes_fit(done, field, value):
    edit(done, lambda run, rows: (run | {field: value}, rows))
    with pytest.raises(ManifestError, match=field):
        check(done)


def test_another_gpu_is_refused(done):
    with pytest.raises(ManifestError, match="not a run on an L4"):
        check(done, gpu="L4")


@pytest.mark.parametrize("change", [
    lambda rows: rows[:-1], lambda rows: [{}], lambda rows: [*rows[:-1], rows[0]], lambda rows: [*rows[:-1], rows[-1] | {"id": "x"}]])
def test_other_pages_are_refused(done, change):
    edit(done, lambda run, rows: (run, change(rows)))
    with pytest.raises(ManifestError):
        check(done)


@pytest.mark.parametrize("claim", [{"n_errors": 1}, {"n_items": 2000}, {"valid": False}])
def test_counts_that_do_not_fit_the_rows_are_refused(done, claim):
    path = done.base / "drive/native/manifest.json"
    put(path, json.loads(path.read_text()) | claim)
    with pytest.raises(ManifestError, match="does not fit"):
        check(done)


@pytest.mark.parametrize("how", ["changed", "missing", "extra", "no folder"])
def test_files_that_are_not_the_finished_ones_are_refused(done, how):
    folder = done.base / "drive/native"
    if how == "changed":
        put(folder / "predictions.jsonl", (folder / "predictions.jsonl").read_text() + "\n")
    elif how == "missing":
        (folder / "manifest.json").unlink()
    elif how == "extra":
        put(folder / "more.json", "{}")
    else:
        shutil.rmtree(folder)
    with pytest.raises(ManifestError):
        check(done)


def test_the_command_prints_counts_only_and_refuses_with_2(done, capsys):
    args = ["--baseline", "mock", "--mode", "native", "--gpu", "cpu", "--folder"]
    assert check_calibration.main([*args, str(done.base / "drive/native")]) == 0
    assert json.loads(capsys.readouterr().out) == {"n_items": 12, "n_errors": 0, "valid": True}
    assert check_calibration.main([*args, str(done.base / "drive/screenshot-only")]) == 2
    assert "input_mode" in capsys.readouterr().err
    assert len(rows_of(done.base / "drive/native")) == 12
