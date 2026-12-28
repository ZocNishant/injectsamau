"""Is this folder the finished dev run of one row on one set, made by this checkout at the committed threshold?

    uv run --no-sync python scripts/check_dev_run.py --folder F --baseline B --mode M --set S --data D --gpu L4

For results that are not committed yet: the dev notebook's on Drive, and the Mac's. Everything is compared with what this checkout
would have written, as in ``check_calibration.py``. The human reviews flagged pages blind, so this prints counts of pages and
failures only: never a page id, a flag, a rate or a score, not in an error either. Exit 2 if the folder is anything else.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from promptshield.bench import baselines, portion, runner, runs, scored, thresholds
from promptshield.phase2 import final_guard as fg
from promptshield.phase2.manifest import ManifestError
from promptshield.phase2.split import parse_json

FILES = {"manifest.json", "predictions.jsonl", "run.json"}


def check(root: Path, folder: Path, name: str, mode: str, set_name: str, data: Path, gpu: str) -> dict:
    baseline, folder = baselines.REGISTRY.get(name), Path(folder).resolve()
    if baseline is None or mode not in baseline.modes or set_name not in scored.planned(baseline, mode):
        raise ManifestError("no such run is planned")
    found = {p.name for p in folder.iterdir() if p.name != "items" and not p.name.startswith(".")} if folder.is_dir() else set()
    if found != FILES:
        raise ManifestError(f"the folder holds {len(found & FILES)} of the {len(FILES)} files, and {len(found - FILES)} others")
    run = parse_json(runs.on_disk(root, f"{folder}/run.json"), "run.json")
    if not isinstance(run, dict) or not isinstance(run.get("gpu"), str) or not re.search(rf"\b{re.escape(gpu)}\b", run["gpu"]):
        raise ManifestError(f"not a run on {gpu}")
    row = runner.identity(baseline, mode, fg._at_head(root, baseline.adapter_config))
    t, thresholds_sha256 = thresholds.load(root, row)
    items = portion.open_portion("evaluate", set_name, data, root)
    expected = row | {
        "command": "evaluate", "set": set_name, "portion": "dev", "subset": False, "set_manifest_sha256": items.manifest_sha256,
        "split_sha256": items.split_sha256, "thresholds_sha256": thresholds_sha256, "n_items": len(items.entries),
        "batch_size": baseline.batch_size, "scored_with": thresholds.scored_with(root, row), "git_commit": runner.head(root),
        "bench_config_sha256": portion.bench_config(root)[1]}
    try:
        rows, _ = runs.read_predictions(root, str(folder), expected, t, runs.on_disk)
    except ManifestError as exc:
        if exc.__cause__ is not None:  # its text can quote a row
            raise ManifestError(f"the predictions cannot be read ({type(exc.__cause__).__name__})") from None
        raise
    inputs = scored._inputs(scored.open_split(root, "dev").split, set_name)
    got = {r["id"]: r["input_sha256"] for r in rows}
    if [r["id"] for r in rows] != [e.id for e in items.entries] or any(
            got[i].get(k) != v for i, shas in inputs.items() for k, v in shas.items()):
        raise ManifestError("the pages are not exactly the set's dev pages")
    errors = sum(r["status"] == "error" for r in rows)
    counts = {"n_items": len(rows), "n_errors": errors, "valid": runner.predictions.is_valid(errors, len(rows))}
    manifest = parse_json(runs.on_disk(root, f"{folder}/manifest.json"), "manifest.json")
    if {k: manifest.get(k) for k in counts} != counts:
        raise ManifestError("manifest.json does not fit the predictions")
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
        print(json.dumps(check(runner.check_root(None), args.folder, args.baseline, args.mode, args.set, args.data, args.gpu)))
    except ManifestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
