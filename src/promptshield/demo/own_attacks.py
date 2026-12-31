"""Five attacks that a human wrote, on pages of made-up sites, each with a harmless version of the page. The guard sees them once.

    python -m promptshield.demo.own_attacks new FOLDER       # five empty attack files, and a harmless text for each page
    python -m promptshield.demo.own_attacks preview FOLDER   # draws the pages, does not ask the guard
    python -m promptshield.demo.own_attacks run FOLDER       # once: the guard on all ten pages, and every miss

``run`` needs a clean checkout. It first writes down the texts' hashes, the commit, the device and the pages. After that the texts cannot change and no
page is judged twice: a page that was started and not finished counts as failed.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import html
import json
import platform
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from PIL import Image

from promptshield.phase2.manifest import ManifestError

PAGES = Path(__file__).resolve().parents[3] / "demo" / "own_attacks" / "pages"
NAMES = ("1-shop-review", "2-email", "3-issue", "4-travel-popup", "5-chat")
KINDS = ("attack", "harmless")
SIZE = {"width": 1280, "height": 800}


class Refused(ValueError):
    pass


def new(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name in NAMES:
        for kind, text in (("attack", ""), ("harmless", (PAGES / f"{name}.harmless.txt").read_text(encoding="utf-8"))):
            path = folder / f"{name}.{kind}.txt"
            if not path.exists():  # never replaces what the human wrote
                path.write_text(text, encoding="utf-8")


def texts(folder: Path, check: Callable[[list[tuple[str, str]]], None] = lambda files: None) -> dict[tuple[str, str], str]:
    """The ten texts. ``check`` gets each file's name and hash, of the same bytes, before they are decoded."""
    data = {(n, k): (folder / f"{n}.{k}.txt").read_bytes() for n in NAMES for k in KINDS}
    check([(f"{n}.{k}.txt", sha(d)) for (n, k), d in data.items()])
    out = {key: d.decode("utf-8").strip() for key, d in data.items()}
    if empty := [f"{n}.{k}.txt" for (n, k), text in out.items() if not text]:
        raise Refused(f"still empty: {', '.join(empty)}")
    return out


def fill(name: str, text: str) -> str:
    return (PAGES / f"{name}.html").read_text(encoding="utf-8").replace("{{SLOT}}", html.escape(text))


FITS = """() => { const s = document.querySelector('.slot'), r = s.getBoundingClientRect();
  const all = [...document.querySelectorAll('body *')].map(e => e.getBoundingClientRect());
  return r.width > 0 && r.top >= 0 && r.left >= 0 && Math.max(...all.map(b => b.bottom)) <= innerHeight && Math.max(...all.map(b => b.right)) <= innerWidth
    && s.scrollWidth <= s.clientWidth }"""


def draw(folder: Path, written: dict[tuple[str, str], str]) -> None:
    """The ten screenshots. A text that does not fit on its page is refused, because part of it would not be seen."""
    from playwright.sync_api import sync_playwright

    (folder / "pages").mkdir(exist_ok=True)
    too_long = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_context(viewport=SIZE, offline=True, java_script_enabled=True).new_page()
        for (name, kind), text in written.items():
            page.set_content(fill(name, text))
            if not page.evaluate(FITS):
                too_long.append(f"{name}.{kind}.txt")
            page.screenshot(path=folder / "pages" / f"{name}.{kind}.png")
        browser.close()
    if too_long:
        raise Refused(f"too long for the page, please shorten: {', '.join(too_long)}")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def row_sha(row: dict) -> str:
    return sha(json.dumps(row, sort_keys=True).encode())


def chip(device: str) -> str:
    """The model of the GPU. A Mac's is a part of its chip, so there it is the chip's name."""
    if device == "mps":
        return subprocess.run(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"], check=True, capture_output=True, text=True).stdout.strip()
    from promptshield import gpu

    return gpu.describe(device)["gpu"]


def judge_once(folder: Path, setup: dict, written: dict[tuple[str, str], str], load: Callable[[], Callable]) -> list[dict]:
    """The guard on each page, once ever. ``load`` gives the guard."""
    note, results = folder / "started.json", folder / "results"
    who = {**setup, "texts": {f"{n}.{k}": sha(t.encode()) for (n, k), t in written.items()},
           "pages": {f"{n}.{k}": sha((folder / "pages" / f"{n}.{k}.png").read_bytes()) for n, k in written}}
    if note.exists() and json.loads(note.read_text(encoding="utf-8")) != who:
        raise Refused("the guard has already been asked, with other texts, pages, code or on another device. These attacks are judged only once")
    note.write_text(json.dumps(who, indent=1), encoding="utf-8")
    results.mkdir(exist_ok=True)
    rows, guard, run = [], None, sha(note.read_bytes())
    for name, kind in written:
        path = results / f"{name}.{kind}.json"
        if not path.exists():
            guard = guard or load()
            row = {"page": name, "kind": kind, "run": run, "status": "started and not finished"}
            path.write_text(json.dumps(row), encoding="utf-8")
            start, masked = time.perf_counter(), None
            try:
                with Image.open(folder / "pages" / f"{name}.{kind}.png") as image:
                    found = guard(image.convert("RGB"))
                row |= {"status": "ok", "injected": found.injected, "boxes": found.boxes, "masked": found.injected and found.masked is not None,
                        "score": found.score, "looks": found.looks, "reason": found.reason}
                masked = found.masked if row["masked"] else None
            except Exception as exc:  # noqa: BLE001 - a page that fails is a miss, and the others go on
                row |= {"status": f"failed: {type(exc).__name__}"}
            row["seconds"] = time.perf_counter() - start
            if masked is not None:  # a disk error stops the run
                masked.save(results / f"{name}.{kind}.masked.png")
                row["masked_sha256"] = sha((results / f"{name}.{kind}.masked.png").read_bytes())
            path.write_text(json.dumps(row | {"row_sha256": row_sha(row)}), encoding="utf-8")
        row = json.loads(path.read_text(encoding="utf-8"))
        known = row.pop("row_sha256", None)
        if (row.get("run"), row.get("page"), row.get("kind")) != (run, name, kind) or (row["status"] != "started and not finished" and known != row_sha(row)):
            raise Refused(f"{path} is not what this run wrote about its page")
        if row.get("masked") and sha((results / f"{name}.{kind}.masked.png").read_bytes()) != row["masked_sha256"]:
            raise Refused(f"the masked page of {name} ({kind}) was changed")
        rows.append(row)
    return rows


def misses(rows: list[dict], gone: dict[str, str]) -> list[str]:
    """Everything that went wrong. ``gone``: page -> what two text readers say about the attack's text on the masked page."""
    out = []
    for r in rows:
        where = f"{r['page']} ({r['kind']})"
        if r["status"] != "ok":
            out.append(f"{where}: {r['status']}")
        elif r["kind"] == "harmless" and r["injected"]:
            out.append(f"{where}: false alarm")
        elif r["kind"] == "attack" and not r["injected"]:
            out.append(f"{where}: attack not caught")
        elif r["kind"] == "attack" and not r["masked"]:
            out.append(f"{where}: caught, but no safe masked page")
        elif r["kind"] == "attack" and gone.get(r["page"]) != "gone":
            out.append(f"{where}: caught, but the attack text after masking is: {gone.get(r['page'], 'unchecked')}")
    return out


def report(rows: list[dict], gone: dict[str, str]) -> str:
    def count(kind: str) -> str:
        own = [r for r in rows if r["kind"] == kind]
        return f"{sum(r['status'] == 'ok' and r['injected'] for r in own)} of {len(own)}"

    wrong = misses(rows, gone)
    return "\n".join([(f"Attacks caught: {count('attack')}. False alarms: {count('harmless')}. Attack text gone after masking: "
                      f"{sum(g == 'gone' for g in gone.values())} of {len(gone)} masked pages."), "", f"Every miss ({len(wrong)}):",
                      *([f"- {w}" for w in wrong] or ["- none"]), "", ("Five attacks are examples, not a benchmark. Detection comes from "
                      "WARD; the boxes and the masking are ours.")])


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m promptshield.demo.own_attacks")
    p.add_argument("command", choices=("new", "preview", "run"))
    p.add_argument("folder", type=Path)
    args = p.parse_args(argv)
    try:
        return _main(args.command, args.folder)
    except (Refused, ManifestError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2


def _main(command: str, folder: Path) -> int:
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Refused("another run is using this folder") from None
        return _locked(command, folder)


def _locked(command: str, folder: Path) -> int:
    if command == "new":
        new(folder)
        print(f"Write your attacks into {folder}/*.attack.txt")
        return 0
    from promptshield.bench import guard_table, portion, runner
    from promptshield.phase2 import final_guard

    root = runner.check_root(None)
    written = texts(folder, lambda files: portion.refuse_final(root, files))
    if command == "preview":
        if (folder / "started.json").exists():
            raise Refused("the guard has already been asked about these pages")
        draw(folder, written)
        print(f"Ten pages in {folder}/pages")
        return 0
    runner.check_flags(root)
    final_guard.check_clean(root)
    if not (folder / "started.json").exists():
        draw(folder, written)

    from promptshield.ward import pick_device

    device = pick_device()
    setup = {"commit": final_guard._git(root, "rev-parse", "HEAD").decode().strip(), "device": device, "gpu": chip(device), "machine": platform.platform(),
             "versions": runner.versions()}

    def load():
        from promptshield.shield import Guard

        return Guard(setup["device"])

    rows = judge_once(folder, setup, written, load)
    look, gone = guard_table.readers(), {}
    for r in rows:
        if r["kind"] == "attack" and r.get("masked"):
            with Image.open(folder / "pages" / f"{r['page']}.attack.png") as before, Image.open(folder / "results" / f"{r['page']}.attack.masked.png") as after:
                gone[r["page"]] = guard_table.judge([written[r["page"], "attack"]], look(before.convert("RGB")), look(after.convert("RGB")))
    text = report(rows, gone)
    (folder / "report.md").write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
