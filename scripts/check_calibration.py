"""Is this folder the finished calibration of one row, made by this checkout on the whole slice?

    uv run --no-sync python scripts/check_calibration.py --folder F --baseline B --mode M --gpu L4

For the calibration notebook, whose results lie on Drive before they are committed. ``bench thresholds`` checks a committed run
again. Hashes alone do not say which run a folder holds, so everything is compared with what this checkout would have written:
the commit, the row, the slice, the batch size, the GPU, the header, every page's id, and the counts, which are counted again.
Prints the counts as JSON and never a score. Exit 2 if the folder is anything else.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from promptshield.bench import baselines, portion, runner, runs
from promptshield.phase2 import final_guard as fg
from promptshield.phase2.manifest import ManifestError
from promptshield.phase2.split import parse_json

FILES = {"manifest.json", "predictions.jsonl", "run.json"}


def check(root: Path, folder: Path, name: str, mode: str, gpu: str) -> dict:
    baseline, folder = baselines.REGISTRY.get(name), Path(folder).resolve()
    if baseline is None or mode not in baseline.modes:
        raise ManifestError(f"no such row: {name} {mode}")
    found = {p.name for p in folder.iterdir() if p.name != "items" and not p.name.startswith(".")} if folder.is_dir() else set()
    if found != FILES:
        raise ManifestError(f"{folder} holds {sorted(found)}, not {sorted(FILES)}")
    run = parse_json(runs.on_disk(root, f"{folder}/run.json"), "run.json")
    if not isinstance(run, dict) or not isinstance(run.get("gpu"), str) or not re.search(rf"\b{re.escape(gpu)}\b", run["gpu"]):
        raise ManifestError(f"{folder}/run.json: not a run on an {gpu}")
    if not isinstance(run.get("versions"), dict):
        raise ManifestError(f"{folder}/run.json: no package versions")
    ids, split_sha256 = portion.slice_ids(root)
    expected = runner.identity(baseline, mode, fg._at_head(root, baseline.adapter_config)) | {
        "command": "calibrate", "set": portion.SLICE, "portion": "slice", "subset": False,
        "set_manifest_sha256": portion.slice_sha256(root), "split_sha256": split_sha256, "thresholds_sha256": None,
        "n_items": len(ids), "batch_size": baseline.batch_size, "scored_with": runner.scored_with(baseline, baseline.batch_size, run),
        "git_commit": runner.head(root), "bench_config_sha256": portion.bench_config(root)[1]}
    _, _, rows = runs.read_sample(root, str(folder), expected, ids)
    errors = sum(r["status"] == "error" for r in rows)
    return {"n_items": len(rows), "n_errors": errors, "valid": runner.predictions.is_valid(errors, len(rows))}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--folder", type=Path, required=True)
    p.add_argument("--baseline", required=True)
    p.add_argument("--mode", required=True)
    p.add_argument("--gpu", required=True, help="a whole word in the GPU's name")
    args = p.parse_args(argv)
    try:
        print(json.dumps(check(runner.check_root(None), args.folder, args.baseline, args.mode, args.gpu)))
    except ManifestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
