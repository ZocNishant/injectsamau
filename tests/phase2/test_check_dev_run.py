"""``scripts/check_dev_run.py``: only this checkout's own finished dev run passes, and nothing it prints breaks the blinding."""

import dataclasses
import importlib.util
import json
import shutil
from pathlib import Path

import pytest
from bench_world import put, reseal, rows_of

from promptshield.bench import portion, runner

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/check_dev_run.py"
spec = importlib.util.spec_from_file_location("check_dev_run", SCRIPT)
check_dev_run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_dev_run)
SETS = ("wainjectbench", "vpibench", "real_clean")


def finished(world):
    world.calibrated("screenshot-only", "native")
    for mode, sets in (("screenshot-only", ("wainjectbench", "real_clean")), ("native", ("vpibench", "real_clean"))):
        for s in sets:
            shutil.copytree(world.score("evaluate", s, mode), world.base / "drive" / mode / s, ignore=shutil.ignore_patterns("items"))
            shutil.rmtree(world.root / "results/phase2/mock" / mode / s)
    return world


@pytest.fixture
def done(world):
    """Finished dev runs, moved to a folder outside the checkout, like Drive."""
    return finished(world)


def check(world, set_name="wainjectbench", mode="screenshot-only", folder=None, gpu="cpu", data=None):
    data = data or world.root / "data/phase2" / portion.FOLDERS[set_name]
    return check_dev_run.check(world.root, folder or world.base / "drive" / mode / set_name, "mock", mode, set_name, data, gpu)


def edit(world, change, where="screenshot-only/wainjectbench") -> None:
    folder = world.base / "drive" / where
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
    with pytest.raises(check_dev_run.Refused, match="planned"):
        check(done, "wainjectbench", "native")


def test_a_run_of_another_set_or_mode_is_refused(done):
    with pytest.raises(check_dev_run.Refused, match="set"):
        check(done, "wainjectbench", folder=done.base / "drive/screenshot-only/real_clean")
    with pytest.raises(check_dev_run.Refused, match="input_mode"):
        check(done, "real_clean", folder=done.base / "drive/native/real_clean")


@pytest.mark.parametrize(("field", "value"), [
    ("git_commit", "0" * 40), ("command", "calibrate"), ("portion", "final"), ("subset", True), ("thresholds_sha256", "0"),
    ("batch_size", 2), ("n_items", 1), ("split_sha256", "0"), ("set_manifest_sha256", "0"), ("scored_with", {"gpu": "x"})])
def test_another_identity_is_refused_although_all_hashes_fit(done, field, value):
    edit(done, lambda run, rows: (run | {field: value}, rows))
    with pytest.raises(check_dev_run.Refused, match=field):
        check(done)


@pytest.mark.parametrize("change", [
    lambda rows: rows[:-1], lambda rows: [*rows[:-1], rows[0]], lambda rows: [*rows[:-1], rows[-1] | {"id": "secret"}],
    lambda rows: [*rows[:-1], rows[-1] | {"score": "secret"}], lambda rows: [*rows[:-1], {"id": "secret"}]])
def test_other_pages_are_refused_without_a_word_about_them(done, change):
    ids = rows_of(done.base / "drive/screenshot-only/wainjectbench")
    edit(done, lambda run, rows: (run | {"n_items": len(ids)}, change(rows)))
    with pytest.raises(check_dev_run.Refused) as caught:
        check(done)
    assert "secret" not in str(caught.value) and not any(i in str(caught.value) for i in ids)


def test_another_gpu_and_a_folder_that_is_not_whole_are_refused(done):
    with pytest.raises(check_dev_run.Refused, match="another device"):
        check(done, gpu="L4")
    (done.base / "drive/screenshot-only/wainjectbench/manifest.json").unlink()
    with pytest.raises(check_dev_run.Refused, match="2 of the 3 files"):
        check(done)


def test_the_final_folder_is_refused_as_data(done):
    with pytest.raises(check_dev_run.Refused):
        check(done, data=done.base / "final/wainjectbench")


def command(world, capfd, data=None, folder=None) -> tuple[int, str]:
    """The exit code and everything that the command shows."""
    code = check_dev_run.main(["--baseline", "mock", "--mode", "screenshot-only", "--set", "wainjectbench", "--gpu", "cpu",
                               "--data", str(data or world.root / "data/phase2/wainjectbench"),
                               "--folder", str(folder or world.base / "drive/screenshot-only/wainjectbench")])
    return code, "".join(capfd.readouterr())


def test_the_command_gives_counts_or_a_fixed_reason(done, capfd):
    code, shown = command(done, capfd)
    assert code == 0 and set(json.loads(shown)) == {"n_items", "n_errors", "valid"}
    assert command(done, capfd, folder=done.base / "none") == (2, "refused: the folder holds 0 of the 3 files, and 0 others\n")


DATA = (2, "refused: the data folder is not the checked dev folder of the set\n")


def test_a_final_folder_is_refused_without_a_final_name(done, capfd):
    assert command(done, capfd, data=done.base / "final/wainjectbench") == DATA


@pytest.mark.parametrize("change", [
    lambda m: m["files"].append({"path": "malicious/SECRET.png", "sha256": "0" * 64, "size": 1}),
    lambda m: m["files"][0].update(path="../SECRET.png"), lambda m: m["files"][0].update(sha256="SECRET"),
    lambda m: m["files"].append(m["files"][0]), lambda m: m.update(files="SECRET"), lambda m: m["files"].pop()])
def test_a_malformed_dev_manifest_is_refused_without_its_text(done, capfd, change):
    path = done.root / "data/phase2/wainjectbench/manifest.json"
    body = json.loads(path.read_text())
    change(body)
    put(path, body)
    assert command(done, capfd) == DATA


def test_a_missing_dev_page_is_not_named(done, capfd):
    next((done.root / "data/phase2/wainjectbench").rglob("*.png")).unlink()
    assert command(done, capfd) == DATA


def test_no_unexpected_error_is_shown(done, capfd, monkeypatch):
    def broken(*args, **kw):
        raise RuntimeError("SECRET")

    for where, what in ((runner, "head"), (portion, "open_portion"), (check_dev_run.runs, "read_predictions"), (runner, "check_root")):
        with monkeypatch.context() as m:
            m.setattr(where, what, broken)
            code, shown = command(done, capfd)
        assert code == 2 and shown.startswith("refused: ") and "SECRET" not in shown and shown.count("\n") == 1


@pytest.mark.parametrize("value", [None, "SECRET", [], {}, {"screenshot": "SECRET"}, {"screenshot": None}])
def test_malformed_input_hashes_are_refused_blind(done, capfd, value):
    edit(done, lambda run, rows: (run, [rows[0] | {"input_sha256": value}, *rows[1:]]))
    code, shown = command(done, capfd)
    assert code == 2 and shown.startswith("refused: ") and "SECRET" not in shown


@pytest.mark.parametrize("lost", [("html",), ("task",), ("html", "task")])
def test_a_native_page_must_name_its_html_and_task(done, lost):
    def change(run, rows):
        return run, [rows[0] | {"input_sha256": {k: v for k, v in rows[0]["input_sha256"].items() if k not in lost}}, *rows[1:]]

    assert set(rows_of(done.base / "drive/native/vpibench").popitem()[1]["input_sha256"]) == {"screenshot", "html", "task"}
    edit(done, change, "native/vpibench")
    with pytest.raises(check_dev_run.Refused, match="1 pages were scored on other inputs"):
        check(done, "vpibench", "native")


@pytest.fixture
def vlm(world, monkeypatch):
    world.use(dataclasses.replace(world.baseline, vlm=True), monkeypatch)
    monkeypatch.setattr(runner, "versions", lambda: {"torch": "1", "vllm": "2"})
    return finished(world)


@pytest.mark.parametrize("versions", [{"torch": "9", "vllm": "2"}, {"torch": "1"}, {}, None, "SECRET", ["torch"]])
def test_the_runs_own_versions_must_give_the_calibrations_setup(vlm, versions):
    assert check(vlm)["valid"] is True
    edit(vlm, lambda run, rows: (run | {"versions": versions}, rows))
    with pytest.raises(check_dev_run.Refused, match="packages are not the calibration's|no package versions"):
        check(vlm)


def test_a_run_without_versions_is_refused(vlm):
    edit(vlm, lambda run, rows: ({k: v for k, v in run.items() if k != "versions"}, rows))
    with pytest.raises(check_dev_run.Refused, match="malformed"):
        check(vlm)


def test_a_row_that_writes_no_text_must_have_the_calibrations_versions_too(done):
    edit(done, lambda run, rows: (run | {"versions": run["versions"] | {"tesseract": "other"}}, rows))
    with pytest.raises(check_dev_run.Refused, match="packages are not the calibration's"):
        check(done)
