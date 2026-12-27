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
    (out / "run.json").write_text(json.dumps({"mode": m}))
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


def _gate() -> str:
    return re.search(r"^def read_check\(.*?(?=^os\.makedirs)", _cell("needed ="), re.DOTALL | re.MULTILINE)[0]


def test_the_notebook_is_pinned_has_no_outputs_and_compiles():
    body = json.loads((REPO / NAME).read_text(encoding="utf-8"))
    assert NAME in json.loads((REPO / "configs/notebook_pins.json").read_text(encoding="utf-8"))
    assert all(not c.get("outputs") for c in body["cells"])
    compile("\n".join(_cells()), NAME, "exec")


def counts_of(folder, pages: int) -> dict:
    """Stands for ``scripts/check_calibration.py``, which has its own tests."""
    folder = Path(folder)
    try:
        body = json.loads((folder / "manifest.json").read_text())
        ok = body["n_items"] == pages and all(hashlib.sha256((folder / f["path"]).read_bytes()).hexdigest() == f["sha256"]
                                             for f in body["files"])
    except OSError:
        ok = False
    if not ok:
        raise SystemExit(f"not a finished run: {folder}")
    return {k: body[k] for k in ("n_items", "n_errors", "valid")}


def first_cell(session: str, commit: str = "c" * 40) -> dict:
    space = {}
    text = _cell("SESSION = ''").replace("SESSION = ''", f"SESSION = {session!r}").replace("COMMIT = ''", f"COMMIT = {commit!r}")
    exec(text, space)  # noqa: S102 - the notebook's own code
    return space


def test_the_sessions_calibrate_every_generative_row_that_is_not_deferred_and_nothing_else():
    space = first_cell("ward")
    planned = [(b, m) for runs in space["RUNS"].values() for b, m, _ in runs]
    assert sorted(planned) == sorted((n, m) for n, row in REGISTRY.items() if row.vlm and not row.deferred for m in row.modes)
    assert space["RUNS"].keys() == space["GPUS"].keys() and space["GPUS"] == {"ward": "L4", "qwen-check": "L4", "qwen": "L4"}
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
    names["GPUS"] = {"ward": "L4", "qwen-check": "L4", "qwen": "L4"}
    exec(_gate(), names)  # noqa: S102
    exec(_cell("def qwen_check("), names)  # noqa: S102
    # its logs go to /content on Colab
    exec(_cell("def calibrate(").replace("/content/logs", str(tmp_path / "logs")), names)  # noqa: S102
    names["check_run"] = lambda folder, baseline, mode: counts_of(folder, names["PAGES"])
    names |= {"STARTUP": 30, "STALL": 30, "PAGES": 6, "FIRST": 3, "POLL": 0.02, "SHOW": 0.05, "SAVE": 0.05, "STOP": 5}
    return names


def fake(space, stop_at=99, delay=0.0, end="finish") -> None:
    space["PY"] = [sys.executable, str(Path(space["OUT"]).parent / "fake.py"), str(space["PAGES"]), str(stop_at), str(delay), end]


def go(space, stop_at=99, delay=0.0, end="finish", limit=5.0):
    fake(space, stop_at, delay, end)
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
    monkeypatch.setitem(space, "save", lambda label, folder, partial, saved, log: (save(label, folder, partial, saved, log), sizes.append(len(saved))))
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
    assert "NOT saved to Drive: " in capsys.readouterr().out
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
    with pytest.raises(SystemExit, match="not a finished run"):
        go(space)


# --- the status ---


def status(space, capsys) -> str:
    exec(_cell("status, only_here ="), space)  # noqa: S102
    return capsys.readouterr().out


def last_line(out: str) -> str:
    return out.strip().splitlines()[-1]


def run_cell(space, **kw) -> None:
    """The notebook's own cell that starts the runs, with the fake runner."""
    fake(space, **kw)
    Path("configs/phase2").mkdir(parents=True, exist_ok=True)
    Path("configs/phase2/bench.json").write_text('{"units_per_hour": {"L4": 2.73}}')
    exec(_cell("L4_RATE ="), space)  # noqa: S102


@pytest.mark.parametrize("retry", ["section 4", "sections 3 and 4"])
def test_a_failed_copy_of_a_finished_run_is_retried_and_then_forgotten(space, monkeypatch, capsys, retry):
    rename = os.rename

    def broken(a, b):
        if "/runs/" in str(b):
            raise OSError("Drive is away")
        rename(a, b)

    monkeypatch.setattr(os, "rename", broken)
    run_cell(space)
    out = status(space, capsys)
    assert out.count("NOT copied to Drive") == 1 and "NOT COMPLETE" in out
    assert last_line(out).startswith("DO NOT end the session") and "disconnect the runtime" not in out
    monkeypatch.setattr(os, "rename", rename)
    if retry != "section 4":
        run_cell(space)
    out = status(space, capsys)
    assert "\nCOMPLETE: session ward" in out and "NOT" not in out and last_line(out).endswith("disconnect the runtime.")


def test_a_crash_is_forgotten_once_the_run_is_finished(space, capsys):
    run_cell(space, stop_at=4, end="crash")
    out = status(space, capsys)
    assert "NOT COMPLETE:\nexit 1: ward-0.8b native" in out and last_line(out).endswith("disconnect the runtime.")
    run_cell(space)
    out = status(space, capsys)
    assert "\nCOMPLETE: session ward" in out and "exit 1" not in out


def test_the_qwen_problem_and_an_unsaved_page_survive_a_new_start_of_the_runs(space, monkeypatch, capsys):
    space["problems"].append("from section 2")
    monkeypatch.setitem(space, "save_log", lambda *a: (_ for _ in ()).throw(OSError("no")))
    run_cell(space)
    run_cell(space)
    out = status(space, capsys)
    assert "from section 2" in out and "NOT on Drive: the log of ward-0.8b native" in out
    assert last_line(out).startswith("DO NOT end the session")


def test_running_the_cell_of_functions_again_forgets_nothing(space):
    space["pending"]["x"], space["started"]["x"], space["failed"]["x"] = 1, 2, 3
    exec(_cell("def calibrate("), space)  # noqa: S102
    assert (space["pending"], space["started"], space["failed"]) == ({"x": 1}, {"x": 2}, {"x": 3})


def test_a_save_that_was_interrupted_is_made_up_for_by_the_status(space, monkeypatch, capsys):
    def interrupted(*args):
        raise KeyboardInterrupt

    save = space["save"]
    space["save"] = interrupted
    with pytest.raises(KeyboardInterrupt):
        go(space, stop_at=4, end="crash")
    space["save"] = save
    assert "4 pages and the log are on Drive" in status(space, capsys)


def test_the_qwen_check_session_is_complete_only_with_a_recorded_pass(space, capsys):
    space |= {"SESSION": "qwen-check", "RUNS": {"qwen-check": []}}
    assert "NOT COMPLETE:\nno recorded pass" in status(space, capsys)
    Path(space["OUT"]).mkdir(parents=True, exist_ok=True)
    Path(space["CHECK"]).write_text(json.dumps(PASS))
    assert status(space, capsys).startswith("COMPLETE: session qwen-check\n")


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


# --- the Qwen check, with a real pytest run of a small test in place of the adapter's ---

PASS = {"passed": True, "commit": "c" * 40, "gpu": "NVIDIA L4", "exit": 0, "tests": 1, "failures": 0,
        "errors": 0, "skipped": 0}
HEAD = "import pytest\ndef test_x():\n    "


def check(space, body: str) -> list[str]:
    Path("data/generated/v1/images").mkdir(parents=True, exist_ok=True)
    Path("test_x.py").write_text(body)
    space |= {"PY": [sys.executable, "-m"], "TEST": ["test_x.py"], "name": PASS["gpu"]}
    space["qwen_check"]()
    return space["problems"]


def test_the_check_that_it_names_exists():
    text = (REPO / "tests/phase2/test_bench_adapters.py").read_text(encoding="utf-8")
    assert "def test_the_real_judge_gives_v1s_committed_scores(" in text
    assert "'the_real_judge_gives_v1s_committed_scores'" in _cell("def qwen_check(")


def test_the_qwen_check_runs_what_the_calibration_runs():
    space = first_cell("qwen-check")
    assert space["GPUS"]["qwen-check"] == space["GPUS"]["qwen"]
    assert "run('uv', 'sync', '--locked', '--group', 'agent')" in _cell("'uv', 'sync'")
    # `agent` has no timm, so a test marked `ml` would be skipped there, and the check would never pass
    text = (REPO / "tests/phase2/test_bench_adapters.py").read_text(encoding="utf-8")
    marks = text.split("def test_the_real_judge_gives_v1s_committed_scores(")[0].rsplit("\n\n", 1)[1]
    assert "mark.slow" in marks and "mark.ml" not in marks


@pytest.mark.parametrize(("body", "recorded", "says"), [
    (HEAD + "assert 0.12345 == pytest.approx(0.12345, abs=1e-4)", True, None),
    (HEAD + "assert 0.12345 == pytest.approx(0.67891, abs=1e-4)", False, "does NOT give"),
    (HEAD + "verdict = 'different'\n    assert verdict == 'same'", False, "does NOT give"),
    (HEAD + "pytest.skip('needs the v1 dataset')", None, "needs the v1 dataset"),
    (HEAD + "raise RuntimeError('memory 0.12345 0.67891')", None, "crash: RuntimeError"),
    (HEAD + "assert None, 'loading 0.12345'", None, "crash: AssertionError"),
    ("raise RuntimeError('0.12345')", None, "did not run to its end"),
    ("x = 1", None, "did not run to its end"),
])
def test_only_a_test_that_passed_counts_and_no_score_is_shown_or_saved(space, capfd, body, recorded, says):
    problems = check(space, body)
    path = Path(space["CHECK"])
    saved = path.read_text() if path.exists() else ""
    assert (json.loads(saved)["passed"] if saved else None) is recorded
    assert problems == [] if says is None else says in problems[0]
    shown = "".join(capfd.readouterr()) + saved + "".join(problems)
    assert "0.12345" not in shown and "0.67891" not in shown


def test_a_recorded_failure_stays_a_failure(space):
    check(space, HEAD + "assert 0.1 == pytest.approx(0.2)")
    space["problems"].clear()
    assert "does NOT give" in check(space, HEAD + "pass")[0]


@pytest.mark.parametrize("change", [
    {}, {"commit": "other"}, {"commit": None}, {"gpu": "NVIDIA A100-SXM4-80GB"}, {"tests": 0}, {"tests": 2}, {"skipped": 1}, {"exit": 1}, {"tests": True},
    {"passed": 1}, {"passed": False}, {"passed": "yes"}, {"more": 1}])
def test_both_uses_of_a_recorded_check_take_only_this_commits_own_pass(space, change):
    text = _gate()
    path = Path(space["CHECK"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({k: v for k, v in (PASS | change).items() if v is not None}))
    for session in ("qwen", "qwen-check"):
        names = {"SESSION": session, "CHECK": str(path), "COMMIT": "c" * 40, "json": json, "os": os, "re": re,
                 "GPUS": {"qwen-check": "L4"}}
        if not change:
            exec(text, names)  # noqa: S102
            assert names["read_check"]() is True
        else:
            with pytest.raises(SystemExit, match="not a valid check"):
                exec(text + "\nread_check()", names)  # noqa: S102


def test_the_qwen_session_does_not_start_without_a_check_or_after_a_failed_one(tmp_path):
    text = _gate()
    names = {"SESSION": "qwen", "CHECK": str(tmp_path / "c.json"), "COMMIT": "c" * 40, "json": json, "os": os, "re": re,
             "GPUS": {"qwen-check": "L4"}}
    with pytest.raises(SystemExit, match="has not passed"):
        exec(text, names)  # noqa: S102
    (tmp_path / "c.json").write_text(json.dumps(PASS | {"passed": False, "exit": 1, "failures": 1}))
    with pytest.raises(SystemExit, match="has not passed"):
        exec(text, names)  # noqa: S102


# --- saved pages belong to one run ---


@pytest.fixture
def crashed(space, monkeypatch):
    """Four saved pages of WARD native, and a new VM. Gives the folder on Drive."""
    go(space, stop_at=4, end="crash")
    new_vm(space, monkeypatch)
    return Path(space["OUT"], "partial", WARD)


def refused(space, folder: Path, match: str) -> None:
    before = {p: p.read_bytes() for p in Path().rglob("*") if p.is_file()}
    with pytest.raises(SystemExit, match=match):
        space["restore"](str(folder), RUN)
    assert {p: p.read_bytes() for p in Path().rglob("*") if p.is_file()} == before


def test_pages_of_another_run_are_not_restored_into_a_local_one(space, crashed):
    Path(RUN).mkdir(parents=True)
    Path(RUN, "run.json").write_text('{"mode": "screenshot-only"}')
    refused(space, crashed, "two different runs")


@pytest.mark.parametrize("how", ["of another run", "changed", "cut"])
def test_a_file_of_saved_pages_that_is_not_this_runs_or_was_changed_is_refused(space, crashed, how):
    chunk = next(crashed.glob("items-*.jsonl"))
    if how == "of another run":  # both modes have the same page names, so only the header tells
        (crashed / "run.json").write_text('{"mode": "screenshot-only"}')
    elif how == "changed":
        chunk.write_bytes(chunk.read_bytes().replace(b"p0", b"p9"))
    else:
        chunk.write_bytes(chunk.read_bytes()[:-5])
    refused(space, crashed, "of another run, or changed")


@pytest.mark.parametrize("where", ["on Drive", "here"])
def test_two_different_results_of_one_page_are_refused(space, crashed, where):
    line = b'{"id": "p0", "other": 1}\n'
    if where == "on Drive":
        first = {"run_sha256": hashlib.sha256((crashed / "run.json").read_bytes()).hexdigest(), "sha256": hashlib.sha256(line).hexdigest()}
        (crashed / "items-1.jsonl").write_bytes(json.dumps(first).encode() + b"\n" + line)
    else:
        space["restore"](str(crashed), RUN)
        Path(RUN, "items", hashlib.sha256(b"p0").hexdigest()[:32] + ".json").write_bytes(line)
    refused(space, crashed, "two different results")


def test_saved_pages_without_their_run_are_refused(space, crashed):
    (crashed / "run.json").unlink()
    refused(space, crashed, "without a run.json")


def test_pages_are_not_saved_beside_those_of_another_run(space, crashed, capsys):
    before = sorted(crashed.iterdir())
    folder = Path(RUN)
    (folder / "items").mkdir(parents=True)
    (folder / "run.json").write_text('{"mode": "screenshot-only"}')
    (folder / "items/a.json").write_text('{"id": "a"}\n')
    log = Path("x.log")
    log.write_text("")
    assert "1 pages NOT on Drive" in space["save"]("x", RUN, str(crashed), set(), str(log))
    assert [p for p in sorted(crashed.iterdir()) if p.name != "x.log"] == before and "x" in space["pending"]


# --- a save that keeps failing, and a run that hangs ---


def test_a_log_that_cannot_be_copied_does_not_keep_the_pages_from_drive(space, monkeypatch, capsys):
    def broken(*args):
        raise OSError("no")

    monkeypatch.setitem(space, "save_log", broken)
    go(space, stop_at=4, end="crash")
    assert "the log NOT on Drive" in capsys.readouterr().out
    assert len(space["restore"](f"{space['OUT']}/partial/{WARD}", RUN)) == 4


@pytest.mark.parametrize("why", ["slow", "crash"])
def test_a_save_that_still_fails_at_the_stop_is_said_and_can_be_tried_again(space, monkeypatch, capsys, why):
    write_new = space["write_new"]

    def broken(path, data):
        raise OSError("Drive is away")

    space["write_new"] = broken
    problem = go(space, delay=0.1, limit=0.01) if why == "slow" else go(space, stop_at=4, end="crash")
    space["failed"]["ward-0.8b native"] = problem
    out = capsys.readouterr().out
    assert "NOT on Drive: do not disconnect" in out and "are on Drive" not in out + problem
    out = status(space, capsys)
    assert "NOT on Drive: " in out and last_line(out).startswith("DO NOT end the session") and "disconnect the runtime" not in out
    space["write_new"] = write_new
    out = status(space, capsys)
    assert "NOT on Drive" not in out and "pages and the log are on Drive" in out and problem in out[out.index("NOT COMPLETE"):]
    assert last_line(out).endswith("disconnect the runtime.")
    assert len(space["restore"](f"{space['OUT']}/partial/{WARD}", RUN)) == len(space["scored"](RUN)) >= 3


def test_a_finished_run_that_cannot_be_copied_is_said_and_copied_later(space, monkeypatch):
    rename = os.rename

    def broken(a, b):
        if "/runs/" in str(b):
            raise OSError("Drive is away")
        rename(a, b)

    monkeypatch.setattr(os, "rename", broken)
    assert "NOT copied to Drive" in go(space)
    monkeypatch.setattr(os, "rename", rename)
    Path("new.txt").unlink()
    assert go(space) is None and not Path("new.txt").exists() and kept(space).is_dir()


@pytest.mark.parametrize(("pages", "limits"), [(0, {"STARTUP": 1.0}), (2, {"STALL": 1.0})])
def test_a_run_that_hangs_before_its_speed_is_known_is_stopped_and_saved(space, monkeypatch, pages, limits):
    started, popen = [], subprocess.Popen
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: started.append(popen(*a, **k)) or started[-1])
    space |= limits
    assert "stopped, no new page for" in go(space, stop_at=pages, end="hang")
    assert started[0].poll() is not None and not kept(space).exists()
    new_vm(space, monkeypatch)
    assert len(space["restore"](f"{space['OUT']}/partial/{WARD}", RUN)) == pages


def test_the_real_limits_leave_room_for_loading_and_long_answers():
    text = _cell("def calibrate(")
    assert "STARTUP, STALL = 1800, 600" in text  # the slowest load in the pilots took 344 s


def test_the_notebook_asks_the_script_and_stops_if_it_refuses(space, monkeypatch, tmp_path):
    names = {}
    text = re.search(r"^def check_run\(.*?(?=^def keep_run)", _cell("def calibrate("), re.DOTALL | re.MULTILINE)[0]
    names |= {"subprocess": subprocess, "os": os, "json": json, "PY": [sys.executable, "-m"], "GPUS": {"ward": "L4"}, "SESSION": "ward"}
    exec(text, names)  # noqa: S102
    monkeypatch.chdir(REPO)
    with pytest.raises(SystemExit, match=r"(?s)not a finished run of ward-0.8b native.*holds \[\]"):
        names["check_run"](str(tmp_path / "none"), "ward-0.8b", "native")


def test_the_page_file_name_is_the_runners(space, monkeypatch):
    from promptshield.bench import runner

    go(space, stop_at=2, end="crash")
    new_vm(space, monkeypatch)
    names = space["restore"](f"{space['OUT']}/partial/{WARD}", RUN)
    assert names == {runner.item_path(Path(), f"p{i}").name for i in range(2)}
    assert hashlib.sha256(b"p0").hexdigest()[:32] + ".json" in names
