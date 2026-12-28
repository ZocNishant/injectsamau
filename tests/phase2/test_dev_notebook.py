"""The dev notebook (issue #146): what it runs, that it stops when it should, and that it never says anything about a page.

Its functions for saving and restoring are the calibration notebook's, word for word; ``test_calibrate_notebook.py`` tests them.
"""

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

from promptshield.bench import scored
from promptshield.bench.baselines import REGISTRY
from promptshield.bench.portion import FOLDERS

REPO = Path(__file__).resolve().parents[2]
NAME = "notebooks/phase2_dev_colab.ipynb"
ROW = ("ward-0.8b", "native", "vpibench")
RUN = "results/phase2/" + "/".join(ROW)

# stands for `bench evaluate`; every row holds a page id and a flag, which must never be shown
FAKE = """
import hashlib, json, os, sys, time
from pathlib import Path
pages, stop_at, delay, end = int(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3]), sys.argv[4]
b, m, s = (sys.argv[sys.argv.index(x) + 1] for x in ("--baseline", "--mode", "--set"))
out = Path("results/phase2") / b / m / s
(out / "items").mkdir(parents=True, exist_ok=True)
(out / "run.json").write_text(json.dumps({"mode": m, "set": s}))
for i in range(min(pages, stop_at)):
    path = out / "items" / (hashlib.sha256(f"SECRET{i}".encode()).hexdigest()[:32] + ".json")
    if not path.exists():
        time.sleep(delay)
        path.with_name("." + path.name).write_text(json.dumps({"id": f"SECRET{i}", "injected": True}) + "\\n")
        os.replace(path.with_name("." + path.name), path)
print("batch SECRET1 flagged")
if end == "crash":
    raise RuntimeError("SECRET1 has no memory")
if end == "refused":
    sys.exit("error: the threshold of SECRET was scored with another gpu")
(out / "predictions.jsonl").write_text("SECRET1 injected")
(out / "manifest.json").write_text(json.dumps({"n_items": pages, "n_errors": 2 if end == "failures" else 0, "valid": end != "failures"}))
"""


def _cells(name: str = NAME) -> list[str]:
    body = json.loads((REPO / name).read_text(encoding="utf-8"))
    return ["".join(c["source"]) for c in body["cells"] if c["cell_type"] == "code"]


def _cell(text: str) -> str:
    cell, = [c for c in _cells() if text in c]
    return cell


def _functions(name: str) -> dict[str, str]:
    return {f.name: ast.get_source_segment(c, f) for c in _cells(name) for f in ast.parse(c).body if isinstance(f, ast.FunctionDef)}


def test_the_notebook_is_pinned_has_no_outputs_and_compiles():
    body = json.loads((REPO / NAME).read_text(encoding="utf-8"))
    assert NAME in json.loads((REPO / "configs/notebook_pins.json").read_text(encoding="utf-8"))
    assert all(not c.get("outputs") for c in body["cells"])
    compile("\n".join(_cells()), NAME, "exec")


def test_saving_and_restoring_are_the_tested_functions_of_the_calibration_notebook():
    mine, tested = _functions(NAME), _functions("notebooks/phase2_calibrate_colab.ipynb")
    for f in ("write_new", "digest", "scored", "read", "same_run", "restore", "save_pages", "save_log", "save", "stop"):
        assert mine[f] == tested[f], f


def first_cell(clock: Path, commit: str = "c" * 40) -> dict:
    names = {}
    text = _cell("COMMIT = ''").replace("COMMIT = ''", f"COMMIT = {commit!r}").replace("/content/phase2-dev-started", str(clock))
    exec(text, names)  # noqa: S102 - the notebook's own code
    return names


def test_it_runs_every_planned_set_of_every_generative_row_that_is_not_deferred_and_nothing_else(tmp_path):
    names = first_cell(tmp_path / "clock")
    want = {(b, m, s) for b, row in REGISTRY.items() if row.vlm and not row.deferred for m in row.modes for s in scored.planned(row, m)}
    assert {tuple(r[:3]) for r in names["RUNS"]} == want and len(names["RUNS"]) == len(want) == 7
    dev = json.loads((REPO / "configs/splits/phase2_dev_v1.json").read_text())["sets"]
    assert names["PAGES"] == {s: len(b.get("items") or b["cases"]) for s, b in dev.items()}
    assert {s: z[2] for s, z in names["ZIPS"].items()} == FOLDERS
    assert names["GPU"] == "L4" and names["MAX_UNITS"] == 14 and names["GO_ON_AFTER_FAILURES"] is False
    code = "\n".join(_cells())
    assert code.count("'evaluate', '--baseline'") == 1
    for forbidden in ("'calibrate'", "--subset", "--batch-size", "--final", "phase2-final", "rmtree", "dirs_exist_ok", '"score"', "injected"):
        assert forbidden not in code, forbidden


@pytest.mark.parametrize("commit", ["", "main"])
def test_a_commit_that_is_not_set_stops_at_once(commit, tmp_path):
    with pytest.raises(SystemExit, match="COMMIT"):
        first_cell(tmp_path / "clock", commit)


@pytest.fixture
def space(tmp_path, monkeypatch):
    """The names of the notebook, on an empty VM with an empty Drive, small and fast."""
    vm = tmp_path / "vm"
    (vm / "configs/phase2").mkdir(parents=True)
    (vm / "configs/phase2/bench.json").write_text('{"units_per_hour": {"L4": 2.73}}')
    monkeypatch.chdir(vm)
    (tmp_path / "fake.py").write_text(FAKE)
    names = first_cell(tmp_path / "clock") | {"json": json, "os": os, "subprocess": subprocess, "sys": sys, "OUT": str(tmp_path / "drive"), "DATA": str(tmp_path / "data")}
    exec(_cell("def evaluate(").replace("/content/logs", str(tmp_path / "logs")), names)  # noqa: S102

    def check_run(folder, *row):
        path = Path(folder) / "manifest.json"
        if not path.is_file():
            raise SystemExit("not a finished run")
        return json.loads(path.read_text())

    names["check_run"] = check_run
    names |= {"RUNS": [(*ROW, 5.0), ("ward-0.8b", "native", "real_clean", 5.0)], "PAGES": {"vpibench": 6, "real_clean": 6}, "FIRST": 3,
              "POLL": 0.02, "SHOW": 0.05, "SAVE": 0.05, "STOP": 5}
    return names


def run_all(space, capsys, stop_at=99, delay=0.0, end="finish") -> tuple[str, str]:
    """What sections 3 and 4 print."""
    space["PY"] = [sys.executable, str(Path(space["OUT"]).parent / "fake.py"), "6", str(stop_at), str(delay), end]
    exec(_cell("L4_RATE ="), space)  # noqa: S102
    runs = capsys.readouterr().out
    exec(_cell("status, only_here ="), space)  # noqa: S102
    status = capsys.readouterr().out
    assert "SECRET" not in runs + status and "injected" not in runs + status
    return runs, status


def test_all_runs_finish_and_are_not_run_again(space, capsys):
    _, status = run_all(space, capsys)
    assert "COMPLETE: all seven dev runs" in status and "NOT COMPLETE" not in status
    for s in ("vpibench", "real_clean"):
        assert sorted(p.name for p in Path(space["OUT"], "runs/ward-0.8b/native", s).iterdir()) == ["manifest.json", "predictions.jsonl", "run.json"]
    assert run_all(space, capsys, end="crash")[0].count("finished earlier") == 2


def test_a_crash_gives_its_kind_and_counts_only_stops_the_session_and_can_be_resumed(space, capsys, monkeypatch, tmp_path):
    runs, status = run_all(space, capsys, stop_at=4, end="crash")
    assert "STOPPED: exit 1 (RuntimeError): ward-0.8b native vpibench, 4 of 6 pages scored" in runs and "real_clean" not in runs
    assert "NOT COMPLETE" in status and "exit 1 (RuntimeError)" in status
    new = tmp_path / "vm2"
    (new / "configs/phase2").mkdir(parents=True)
    (new / "configs/phase2/bench.json").write_text('{"units_per_hour": {"L4": 2.73}}')
    monkeypatch.chdir(new)
    runs, status = run_all(space, capsys)
    assert "vpibench: 4 of 6 pages from an earlier runtime" in runs and "\nCOMPLETE" in status


def test_a_run_of_another_setup_than_the_calibration_says_so(space, capsys):
    assert "was scored with another" in (REPO / "src/promptshield/bench/runner.py").read_text()
    assert "(the GPU, batch size or packages differ from the calibration)" in run_all(space, capsys, stop_at=0, end="refused")[0]


def test_too_many_failed_pages_stop_the_session_until_the_human_decides(space, capsys):
    runs, status = run_all(space, capsys, end="failures")
    assert "STOPPED: more than 1% of the pages failed (2 of 6): ward-0.8b native vpibench" in runs and "real_clean" not in runs
    assert "NOT COMPLETE:\nmore than 1%" in status
    assert run_all(space, capsys)[0].count("STOPPED: more than 1%") == 1  # a rerun does not go past it
    space["GO_ON_AFTER_FAILURES"] = True
    assert "\nCOMPLETE" in run_all(space, capsys)[1]


@pytest.mark.parametrize(("change", "says"), [({"RUNS": [(*ROW, 0.01)]}, "over the limit of 0.01")])
def test_a_session_that_is_too_expensive_or_too_slow_is_stopped(space, capsys, change, says):
    space |= change
    runs, status = run_all(space, capsys, delay=0.1)
    assert says in runs and "NOT COMPLETE" in status and "real_clean:" not in runs


def test_the_budget_goes_on_when_the_first_cell_runs_again(tmp_path):
    clock = tmp_path / "clock"
    clock.write_text(str(time.time() - 6 * 3600))
    for _ in range(2):  # a new set of names each time, as after a restart of the kernel
        names = first_cell(clock)
        exec(_functions(NAME)["used_units"], names)  # noqa: S102
        assert 16.3 < names["used_units"](2.73) < 16.5


def test_no_run_starts_once_the_budget_is_used(space, capsys, monkeypatch):
    space["START"] = time.time() - 6 * 3600
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("a run was started"))
    runs, status = run_all(space, capsys)
    assert "STOPPED: not started, this runtime has used about 16.4 units, more than 14: ward-0.8b native vpibench" in runs
    assert "NOT COMPLETE:\nnot started" in status


def test_a_session_that_passes_its_budget_during_a_run_is_stopped(space, capsys):
    space["START"], space["MAX_UNITS"] = time.time(), 0.0001  # about 0.13 s at the L4's rate
    runs, _ = run_all(space, capsys, delay=0.2)
    assert "STOPPED: stopped, this runtime has used about" in runs and "of 6 pages scored" in runs


def test_each_zip_is_checked_and_a_wrong_one_is_not_unpacked(tmp_path, monkeypatch):
    archive, data = tmp_path / "dev-vpi.zip", tmp_path / "data"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("vpi/manifest.json", "{}")
    monkeypatch.chdir(REPO)
    names = {"os": os, "sys": sys, "time": time, "subprocess": subprocess, "DATA": str(data)}
    exec(re.search(r"^def run\(.*?(?=^if not)", _cell("def unpack("), re.DOTALL | re.MULTILINE)[0], names)  # noqa: S102
    exec(re.search(r"^def unpack\(.*?(?=^for )", _cell("def unpack("), re.DOTALL | re.MULTILINE)[0], names)  # noqa: S102
    with pytest.raises(SystemExit, match=r"dev-vpi\.zip: its SHA-256 is not the pinned one"):
        names["unpack"](str(archive), "0" * 64, "vpi")
    assert not data.exists()
    for _ in range(2):  # the second time it is there already
        names["unpack"](str(archive), hashlib.sha256(archive.read_bytes()).hexdigest(), "vpi")
    assert (data / "vpi/manifest.json").read_text() == "{}"


def test_a_failed_extraction_does_not_name_a_page(tmp_path, monkeypatch, capfd):
    archive = tmp_path / "dev-vpi.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("vpi/SECRET.example.png", "page " * 50)
    whole = archive.read_bytes()
    archive.write_bytes(whole.replace(b"page page", b"pxge page", 1))  # the CRC no longer fits, so it fails while unpacking
    monkeypatch.chdir(REPO)
    names = {"os": os, "sys": sys, "time": time, "subprocess": subprocess, "DATA": str(tmp_path / "data")}
    exec(_functions(NAME)["unpack"], names)  # noqa: S102
    with pytest.raises(SystemExit) as caught:
        names["unpack"](str(archive), hashlib.sha256(archive.read_bytes()).hexdigest(), "vpi")
    assert "SECRET" not in str(caught.value) + "".join(capfd.readouterr())
    assert str(caught.value) == f"{archive}: unpacking failed with exit 1" and not (tmp_path / "data/vpi").exists()


def test_the_notebook_asks_the_script_and_shows_nothing_of_its_answer(tmp_path, monkeypatch):
    names = first_cell(tmp_path / "clock") | {"subprocess": subprocess, "os": os, "json": json, "PY": [sys.executable, "-m"], "DATA": str(tmp_path)}
    exec(_functions(NAME)["check_run"], names)  # noqa: S102
    monkeypatch.chdir(REPO)
    with pytest.raises(SystemExit, match="Do not open it; tell the agent$"):
        names["check_run"](str(tmp_path / "none"), *ROW)
