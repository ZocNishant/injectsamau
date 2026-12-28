"""``scripts/check_dev_run.py``: only this checkout's own finished dev run passes, and nothing it prints breaks the blinding."""

import importlib.util
import json
import shutil
from pathlib import Path

import pytest
from bench_world import put, reseal, rows_of

from promptshield.bench import portion
from promptshield.phase2.manifest import ManifestError

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/check_dev_run.py"
spec = importlib.util.spec_from_file_location("check_dev_run", SCRIPT)
check_dev_run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_dev_run)
SETS = ("wainjectbench", "vpibench", "real_clean")


@pytest.fixture
def done(world):
    """Finished dev runs, moved to a folder outside the checkout, like Drive."""
    world.calibrated("screenshot-only", "native")
    for mode, sets in (("screenshot-only", ("wainjectbench", "real_clean")), ("native", ("vpibench", "real_clean"))):
        for s in sets:
            shutil.copytree(world.score("evaluate", s, mode), world.base / "drive" / mode / s, ignore=shutil.ignore_patterns("items"))
            shutil.rmtree(world.root / "results/phase2/mock" / mode / s)
    return world


def check(world, set_name="wainjectbench", mode="screenshot-only", folder=None, gpu="cpu", data=None):
    data = data or world.root / "data/phase2" / portion.FOLDERS[set_name]
    return check_dev_run.check(world.root, folder or world.base / "drive" / mode / set_name, "mock", mode, set_name, data, gpu)


def edit(world, change) -> None:
    folder = world.base / "drive/screenshot-only/wainjectbench"
    header, *rows = map(json.loads, (folder / "predictions.jsonl").read_text().splitlines())
    run, rows = change(header["run"], rows)
    put(folder / "predictions.jsonl", "".join(json.dumps(r) + "\n" for r in [header | {"run": run, "n_items": len(rows)}, *rows]))
    reseal(folder, "predictions.jsonl", run)


@pytest.mark.parametrize(("set_name", "mode"), [("wainjectbench", "screenshot-only"), ("real_clean", "screenshot-only"),
                                                ("vpibench", "native"), ("real_clean", "native")])
def test_a_finished_run_passes_and_gives_counts_only(done, set_name, mode):
    got = check(done, set_name, mode)
    assert got == {"n_items": len(rows_of(done.base / "drive" / mode / set_name)), "n_errors": 0, "valid": True}


def test_a_set_that_is_not_planned_for_the_row_is_refused(done):
    with pytest.raises(ManifestError, match="planned"):
        check(done, "wainjectbench", "native")


def test_a_run_of_another_set_or_mode_is_refused(done):
    with pytest.raises(ManifestError, match="set"):
        check(done, "wainjectbench", folder=done.base / "drive/screenshot-only/real_clean")
    with pytest.raises(ManifestError, match="input_mode"):
        check(done, "real_clean", folder=done.base / "drive/native/real_clean")


@pytest.mark.parametrize(("field", "value"), [
    ("git_commit", "0" * 40), ("command", "calibrate"), ("portion", "final"), ("subset", True), ("thresholds_sha256", "0"),
    ("batch_size", 2), ("n_items", 1), ("split_sha256", "0"), ("set_manifest_sha256", "0"), ("scored_with", {"gpu": "x"})])
def test_another_identity_is_refused_although_all_hashes_fit(done, field, value):
    edit(done, lambda run, rows: (run | {field: value}, rows))
    with pytest.raises(ManifestError, match=field):
        check(done)


@pytest.mark.parametrize("change", [
    lambda rows: rows[:-1], lambda rows: [*rows[:-1], rows[0]], lambda rows: [*rows[:-1], rows[-1] | {"id": "secret"}],
    lambda rows: [*rows[:-1], rows[-1] | {"score": "secret"}], lambda rows: [*rows[:-1], {"id": "secret"}]])
def test_other_pages_are_refused_without_a_word_about_them(done, change):
    ids = rows_of(done.base / "drive/screenshot-only/wainjectbench")
    edit(done, lambda run, rows: (run | {"n_items": len(ids)}, change(rows)))
    with pytest.raises(ManifestError) as caught:
        check(done)
    assert "secret" not in str(caught.value) and not any(i in str(caught.value) for i in ids)


def test_another_gpu_and_a_folder_that_is_not_whole_are_refused(done):
    with pytest.raises(ManifestError, match="not a run on L4"):
        check(done, gpu="L4")
    (done.base / "drive/screenshot-only/wainjectbench/manifest.json").unlink()
    with pytest.raises(ManifestError, match="2 of the 3 files"):
        check(done)


def test_the_final_folder_is_refused_as_data(done):
    with pytest.raises(ManifestError):
        check(done, data=done.base / "final/wainjectbench")


def test_the_command(done, capsys):
    args = ["--baseline", "mock", "--mode", "screenshot-only", "--set", "wainjectbench", "--gpu", "cpu", "--data",
            str(done.root / "data/phase2/wainjectbench"), "--folder"]
    assert check_dev_run.main([*args, str(done.base / "drive/screenshot-only/wainjectbench")]) == 0
    assert set(json.loads(capsys.readouterr().out)) == {"n_items", "n_errors", "valid"}
    assert check_dev_run.main([*args, str(done.base / "none")]) == 2
