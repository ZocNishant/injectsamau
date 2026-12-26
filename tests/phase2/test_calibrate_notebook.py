"""The calibration notebook (issue #137): what it runs, and that a lost, slow or broken run is never taken for a finished one."""

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from promptshield.bench.baselines import REGISTRY

REPO = Path(__file__).resolve().parents[2]
NAME = "notebooks/phase2_calibrate_colab.ipynb"
WARD = "ward-0.8b/native"
RUN = f"results/phase2/{WARD}/browsesafepp_heldout"

# stands for `bench calibrate`: scores up to `stop_at` pages like the runner does, then finishes, crashes or hangs
FAKE = """
import hashlib, json, os, sys, time
from pathlib import Path
pages, stop_at, delay, end = int(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3]), sys.argv[4]
b, m = (sys.argv[sys.argv.index(x) + 1] for x in ("--baseline", "--mode"))
out = Path("results/phase2") / b / m / "browsesafepp_heldout"
(out / "items").mkdir(parents=True, exist_ok=True)
if not (out / "run.json").exists():
    (out / "run.json").write_text("{}")
print("model loaded", flush=True)
rows, new = [], 0
for i in range(pages):
    path = out / "items" / (hashlib.sha256(f"p{i}".encode()).hexdigest()[:32] + ".json")
    if not path.exists():
        if new == stop_at:
            break
        time.sleep(delay)
        path.with_name("." + path.name).write_text(json.dumps({"id": f"p{i}"}) + "\\n")
        os.replace(path.with_name("." + path.name), path)
        new += 1
    rows.append(path.read_text())
Path("new.txt").write_text(str(new))
if end == "crash":
    raise RuntimeError("no memory")
if end == "hang":
    time.sleep(60)
(out / "predictions.jsonl").write_text("".join(rows))
files = [{"path": n, "sha256": hashlib.sha256((out / n).read_bytes()).hexdigest()} for n in ("predictions.jsonl", "run.json")]
(out / "manifest.json").write_text(json.dumps({"files": files, "n_items": len(rows), "n_errors": 0, "valid": True}))
"""


def _cells() -> list[str]:
    body = json.loads((REPO / NAME).read_text(encoding="utf-8"))
    return ["".join(c["source"]) for c in body["cells"] if c["cell_type"] == "code"]


def _cell(text: str) -> str:
    cell, = [c for c in _cells() if text in c]
    return cell


def test_the_notebook_is_pinned_has_no_outputs_and_compiles():
    body = json.loads((REPO / NAME).read_text(encoding="utf-8"))
    assert NAME in json.loads((REPO / "configs/notebook_pins.json").read_text(encoding="utf-8"))
    assert all(not c.get("outputs") for c in body["cells"])
    compile("\n".join(_cells()), NAME, "exec")


def first_cell(session: str, commit: str = "c" * 40) -> dict:
    space = {}
    text = _cell("SESSION = ''").replace("SESSION = ''", f"SESSION = {session!r}").replace("COMMIT = ''", f"COMMIT = {commit!r}")
    exec(text, space)  # noqa: S102 - the notebook's own code
    return space


def test_the_sessions_calibrate_every_generative_row_that_is_not_deferred_and_nothing_else():
    space = first_cell("ward")
    planned = [(b, m) for runs in space["RUNS"].values() for b, m, _ in runs]
    assert sorted(planned) == sorted((n, m) for n, row in REGISTRY.items() if row.vlm and not row.deferred for m in row.modes)
    assert space["RUNS"].keys() == space["GPUS"].keys() and space["GPUS"] == {"ward": "L4", "qwen-check": "RTX PRO 6000", "qwen": "L4"}
    code = "\n".join(_cells())
    assert code.count("'calibrate', '--baseline'") == 1
    for forbidden in ("'evaluate'", "'thresholds'", "--subset", "--batch-size", "--final", "phase2-final", "rmtree", "dirs_exist_ok", '"score"'):
        assert forbidden not in code, forbidden


@pytest.mark.parametrize(("session", "commit"), [("", "c" * 40), ("WARD", "c" * 40), ("ward", ""), ("ward", "main")])
def test_a_session_or_commit_that_is_not_set_stops_at_once(session, commit):
    with pytest.raises(SystemExit, match="set"):
        first_cell(session, commit)


@pytest.fixture
def space(tmp_path, monkeypatch):
    """The names of the notebook, on an empty VM with an empty Drive, small and fast."""
    vm = tmp_path / "vm"
    vm.mkdir()
    monkeypatch.chdir(vm)
    (tmp_path / "fake.py").write_text(FAKE)
    names = {"json": json, "os": os, "re": re, "subprocess": subprocess, "time": time, "COMMIT": "c" * 40, "SESSION": "ward", "name": "GPU",
             "OUT": str(tmp_path / "drive"), "CHECK": str(tmp_path / "drive/qwen-check.json"), "DRIVE": "drive", "LOCAL": "slice",
             "START": time.time(), "RUNS": {"ward": [("ward-0.8b", "native", 5.0)]}}
    exec(_cell("def qwen_check("), names)  # noqa: S102
    # its logs go to /content on Colab
    exec(_cell("def calibrate(").replace("/content/logs", str(tmp_path / "logs")), names)  # noqa: S102
    names |= {"PAGES": 6, "FIRST": 3, "POLL": 0.02, "SHOW": 0.05, "SAVE": 0.05, "STOP": 5}
    return names


def go(space, stop_at=99, delay=0.0, end="finish", limit=5.0):
    space["PY"] = [sys.executable, str(Path(space["OUT"]).parent / "fake.py"), str(space["PAGES"]), str(stop_at), str(delay), end]
    return space["calibrate"]("ward-0.8b", "native", limit, 2.73)


def new_vm(space, monkeypatch) -> None:
    vm = Path(space["OUT"]).parent / f"vm-{time.time_ns()}"
    vm.mkdir()
    monkeypatch.chdir(vm)


def kept(space) -> Path:
    return Path(space["OUT"]) / "runs" / WARD / "browsesafepp_heldout"


def test_a_finished_run_is_on_drive_whole_and_is_not_run_again(space, capsys):
    assert go(space) is None
    assert sorted(p.name for p in kept(space).iterdir()) == ["manifest.json", "predictions.jsonl", "run.json"]
    Path("new.txt").unlink()
    assert go(space) is None and not Path("new.txt").exists()
    assert "finished earlier" in capsys.readouterr().out


def test_a_crash_keeps_its_pages_and_a_new_runtime_scores_only_the_others(space, monkeypatch, capsys):
    assert "exit 1: ward-0.8b native" in go(space, stop_at=4, end="crash")
    assert "RuntimeError: no memory" in capsys.readouterr().out and not kept(space).exists()
    new_vm(space, monkeypatch)
    assert go(space) is None
    assert Path("new.txt").read_text() == "2" and "4 of 6 pages from an earlier runtime" in capsys.readouterr().out
    assert len((kept(space) / "predictions.jsonl").read_text().splitlines()) == 6


def test_pages_are_saved_while_the_run_goes_on(space, monkeypatch):
    sizes, save = [], space["save"]
    monkeypatch.setitem(space, "save", lambda folder, partial, saved, log: (save(folder, partial, saved, log), sizes.append(len(saved))))
    assert go(space, delay=0.15) is None
    assert any(0 < n < 6 for n in sizes) and sizes[-1] == 6


def test_a_run_that_is_too_slow_is_stopped_and_its_pages_are_kept(space, monkeypatch):
    problem = go(space, delay=0.1, limit=0.01)
    assert "over the limit of 0.01" in problem and not kept(space).exists()
    new_vm(space, monkeypatch)
    assert len(space["restore"](f"{space['OUT']}/partial/{WARD}", RUN)) >= 3


def test_a_cell_that_is_stopped_by_hand_stops_the_run_and_saves(space, monkeypatch):
    started, popen, sleep = [], subprocess.Popen, time.sleep
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: started.append(popen(*a, **k)) or started[-1])

    def interrupt(seconds):
        if len(space["scored"](RUN)) == 6:
            monkeypatch.setattr(time, "sleep", sleep)  # once: waiting for the stopped process sleeps too
            raise KeyboardInterrupt
        sleep(seconds)

    monkeypatch.setattr(time, "sleep", interrupt)
    with pytest.raises(KeyboardInterrupt):
        go(space, end="hang")
    monkeypatch.undo()
    assert started[0].poll() is not None
    assert len(list(Path(space["OUT"], "partial", WARD).glob("items-*.jsonl"))) >= 1


def test_a_failed_save_is_tried_again_and_does_not_stop_the_run(space, monkeypatch, capsys):
    calls, write_new = [], space["write_new"]

    def flaky(path, data):
        calls.append(path)
        if len(calls) == 1:
            raise OSError("Drive is away")
        write_new(path, data)

    monkeypatch.setitem(space, "write_new", flaky)
    assert go(space, delay=0.15) is None
    assert "NOT saved to Drive this time" in capsys.readouterr().out
    new_vm(space, monkeypatch)
    assert len(space["restore"](f"{space['OUT']}/partial/{WARD}", RUN)) == 6


@pytest.mark.parametrize("how", ["a changed file", "a missing file", "too few pages"])
def test_a_run_on_drive_that_is_not_whole_is_never_taken_for_finished(space, how):
    assert go(space) is None
    if how == "a changed file":
        (kept(space) / "predictions.jsonl").write_text("other")
    elif how == "a missing file":
        (kept(space) / "run.json").unlink()
    else:
        space["PAGES"] = 7
    with pytest.raises(SystemExit, match="partial or changed"):
        go(space)


# --- the status ---


def status(space, capsys) -> str:
    exec(_cell("status = list(problems)"), space)  # noqa: S102
    return capsys.readouterr().out


def test_complete_needs_every_run_of_the_session(space, capsys):
    assert "NOT COMPLETE:\nno finished run: ward-0.8b native" in status(space, capsys)
    go(space)
    out = status(space, capsys)
    assert "\nCOMPLETE: session ward" in out and "NOT COMPLETE" not in out and "6 pages, 0 failed" in out


def test_a_run_with_too_many_failed_pages_is_named(space, capsys):
    go(space)
    path = kept(space) / "manifest.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | {"n_errors": 1, "valid": False}))
    assert "NO THRESHOLD" in status(space, capsys)


# --- the Qwen check ---


def check(space, monkeypatch, code: int, output: str) -> list[str]:
    Path("data/generated/v1/images").mkdir(parents=True, exist_ok=True)
    done = subprocess.CompletedProcess([], code, output, "")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: done)
    space["PY"] = ["python", "-m"]
    space["qwen_check"]()
    monkeypatch.undo()
    return space["problems"]


def test_the_check_that_it_names_exists():
    text = (REPO / "tests/phase2/test_bench_adapters.py").read_text(encoding="utf-8")
    assert "def test_the_real_judge_gives_v1s_committed_scores(" in text
    assert "'the_real_judge_gives_v1s_committed_scores'" in _cell("def qwen_check(")


@pytest.mark.parametrize(("code", "output", "recorded", "says"), [
    (0, "1 passed, 60 deselected in 90s", True, None),
    (1, "FAILED tests/x.py::t - AssertionError: assert 0.1 == 0.2\n1 failed", False, "does NOT give"),
    (0, "SKIPPED [1] tests/x.py: needs the v1 dataset\n1 skipped, 60 deselected", None, "did not run to its end"),
    (1, "FAILED tests/x.py::t - torch.OutOfMemoryError: CUDA\n1 failed", None, "did not run to its end"),
    (5, "61 deselected", None, "did not run to its end"),
])
def test_only_a_test_that_passed_counts_as_a_pass(space, monkeypatch, code, output, recorded, says):
    problems = check(space, monkeypatch, code, output)
    path = Path(space["CHECK"])
    assert (json.loads(path.read_text())["passed"] if path.exists() else None) is recorded
    assert problems == [] if says is None else says in problems[0]


def test_a_recorded_failure_stays_a_failure(space, monkeypatch):
    check(space, monkeypatch, 1, "FAILED tests/x.py::t - assert 0.1 == 0.2\n1 failed")
    space["problems"].clear()
    assert "does NOT give" in check(space, monkeypatch, 0, "1 passed")[0]


@pytest.mark.parametrize(("body", "starts"), [('{"passed": true}', True), ('{"passed": false}', False), (None, False), ("{", False)])
def test_the_qwen_session_starts_only_after_a_passed_check(tmp_path, body, starts):
    if body:
        (tmp_path / "c.json").write_text(body)
    text = re.search(r"^if SESSION == 'qwen':.*?(?=^os\.makedirs)", _cell("needed ="), re.DOTALL | re.MULTILINE)[0]
    names = {"SESSION": "qwen", "CHECK": str(tmp_path / "c.json"), "json": json}
    if starts:
        exec(text, names)  # noqa: S102
    else:
        with pytest.raises(SystemExit, match="has not passed"):
            exec(text, names)  # noqa: S102


def test_the_page_file_name_is_the_runners(space, monkeypatch):
    from promptshield.bench import runner

    go(space, stop_at=2, end="crash")
    new_vm(space, monkeypatch)
    names = space["restore"](f"{space['OUT']}/partial/{WARD}", RUN)
    assert names == {runner.item_path(Path(), f"p{i}").name for i in range(2)}
    assert hashlib.sha256(b"p0").hexdigest()[:32] + ".json" in names
