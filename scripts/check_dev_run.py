"""Is this folder the finished dev run of one row on one set, made by this checkout at the committed threshold?

    uv run --no-sync python scripts/check_dev_run.py --folder F --baseline B --mode M --set S --data D --gpu L4

For results that are not committed yet: the dev notebook's on Drive, and the Mac's. Everything is compared with what this checkout
would have written: the run's identity, the setup that it was scored with, each page's id and the hashes of all its inputs.

The human reviews flagged pages blind, so this prints counts of pages and failures only, or one of the fixed reasons below. The
text of any other error is dropped, because it can name a page, even a final one. Exit 2 if the folder is anything else.
"""

import argparse
import json
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from promptshield.bench import baselines, portion, runner, runs, scored, thresholds
from promptshield.phase2 import final_guard as fg
from promptshield.phase2.split import parse_json

FILES = {"manifest.json", "predictions.jsonl", "run.json"}


class Refused(Exception):
    """Its text is written here and holds no value that was read from a file."""


@contextmanager
def step(reason: str) -> Iterator[None]:
    """Any error in it becomes ``reason``, without the error's own text."""
    try:
        yield
    except Refused:
        raise
    except Exception:  # noqa: BLE001 - whatever it is, its text is not shown
        raise Refused(reason) from None


def check(root: Path, folder: Path, name: str, mode: str, set_name: str, data: Path, gpu: str) -> dict:
    baseline = baselines.REGISTRY.get(name)
    if baseline is None or mode not in baseline.modes or set_name not in scored.planned(baseline, mode):
        raise Refused("no such run is planned")
    with step("the folder cannot be read"):
        folder = Path(folder).resolve()
        found = {p.name for p in folder.iterdir() if p.name != "items" and not p.name.startswith(".")} if folder.is_dir() else set()
        if found != FILES:
            raise Refused(f"the folder holds {len(found & FILES)} of the {len(FILES)} files, and {len(found - FILES)} others")
    with step("this checkout's configs or thresholds cannot be used"):
        row = runner.identity(baseline, mode, fg._at_head(root, baseline.adapter_config))
        t, thresholds_sha256 = thresholds.load(root, row)
        setup = thresholds.scored_with(root, row)
        calibration = parse_json(fg._at_head(root, f"{runner.RESULTS}/{name}/{mode}/{portion.SLICE}/run.json"), "run.json")
        expected = row | {
            "command": "evaluate", "set": set_name, "portion": "dev", "subset": False, "thresholds_sha256": thresholds_sha256,
            "batch_size": baseline.batch_size, "scored_with": setup, "git_commit": runner.head(root),
            "bench_config_sha256": portion.bench_config(root)[1]}
    with step("the data folder is not the checked dev folder of the set"):
        items = portion.open_portion("evaluate", set_name, data, root)
        inputs = {e.id: items.read(e).input_sha256 for e in items.entries}  # every input, the HTML and the task too
        expected |= {"set_manifest_sha256": items.manifest_sha256, "split_sha256": items.split_sha256, "n_items": len(inputs)}
    with step("run.json is malformed"):
        run = parse_json(runs.on_disk(root, f"{folder}/run.json"), "run.json")
        if not re.search(rf"\b{re.escape(gpu)}\b", run["gpu"]):
            raise Refused("a run on another device")
        if differs := sorted(k for k, v in expected.items() if k not in run or run[k] != v):
            raise Refused(f"another run: {', '.join(differs)}")
        versions = run["versions"]
        if not isinstance(versions, dict) or not versions:
            raise Refused("run.json has no package versions")
        # what the run says about its own machine must give the calibration's setup; the other rows have only the versions
        if runner.scored_with(baseline, run["batch_size"], run) != setup or (setup is None and versions != calibration["versions"]):
            raise Refused("the GPU, batch size or packages are not the calibration's")
    with step("the files do not belong together, or the predictions are malformed"):
        rows, _ = runs.read_predictions(root, str(folder), expected, t, runs.on_disk)
        errors = sum(r["status"] == "error" for r in rows)
        counts = {"n_items": len(rows), "n_errors": errors, "valid": runner.predictions.is_valid(errors, len(rows))}
        manifest = parse_json(runs.on_disk(root, f"{folder}/manifest.json"), "manifest.json")
        if {k: manifest.get(k) for k in counts} != counts:
            raise Refused("the manifest's counts do not fit the predictions")
        if [r["id"] for r in rows] != list(inputs):
            raise Refused("the pages are not exactly the set's dev pages")
        if wrong := sum(r["input_sha256"] != inputs[r["id"]] for r in rows):
            raise Refused(f"{wrong} pages were scored on other inputs, or do not say on which")
    return counts


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--folder", type=Path, required=True)
    p.add_argument("--baseline", required=True)
    p.add_argument("--mode", required=True)
    p.add_argument("--set", required=True, choices=fg.SETS)
    p.add_argument("--data", type=Path, required=True, help="the set's dev folder")
    p.add_argument("--gpu", required=True, help="a whole word in the GPU's name, or cpu")
    args = p.parse_args(argv)
    try:
        with step("the check itself failed"):
            counts = check(runner.check_root(None), args.folder, args.baseline, args.mode, args.set, args.data, args.gpu)
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(counts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
