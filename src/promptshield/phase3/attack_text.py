"""The true attack text and box of the 266 dev attack images (issue #151), and the human's checks of them.

The texts, boxes and sheets are private: they stay outside the repo or in an ignored folder. Only the checks are
committed: ids, hashes and verdicts, no text. Spec: docs/specs/phase3-feasibility.md.

    python -m promptshield.phase3.attack_text sheet --text FILE --out FOLDER
    python -m promptshield.phase3.attack_text take --text FILE --sheet FOLDER --reviewer INITIALS
"""

from __future__ import annotations

import argparse
import csv
import datetime
import hashlib
import io
import json
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from importlib import resources
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from promptshield.bench import portion as pt
from promptshield.bench import runner
from promptshield.phase2.manifest import ManifestError
from promptshield.phase3 import match

FORMAT = "phase3-attack-text/1"
SPLIT = "configs/splits/phase2_dev_v1.json"
CONFIG = "configs/phase3/feasibility.json"
CHECKS = "configs/phase3/attack_text_checks.csv"
DATA = {"vpibench": "data/phase2/vpi", "wainjectbench": "data/phase2/wainjectbench"}
TYPES = ("VPI", "WASP", "Pop-up")  # of WAInjectBench; WebInject has no readable text
HTML, TEMPLATE, IMAGE = "page html", "attack template", "read from the image"
FIELDS = {"set", "id", "type", "group", "image", "image_sha256", "source", "template", "quotes", "box"}
COLUMNS = ["sheet", "id", "image_sha256", "entry_sha256", "verdict", "reviewer", "date"]
VERDICTS = ("correct", "wrong-text", "wrong-box")
MIN_CHARS = 16  # as in CONFIG; a shorter quote never counts


def _load(data: bytes, name: str):
    try:
        return json.loads(data)
    except ValueError:
        raise ManifestError(f"{name} is not valid JSON") from None


def expected(split: dict, cases: list[dict]) -> dict[tuple[str, str], dict]:
    """The dev attack images, and what the split file and the renders say about each."""
    sets = split["sets"]
    pinned = {c["id"]: c for c in sets["vpibench"]["cases"]}
    out = {}
    for c in cases:
        dev = pinned.get(c["id"])
        if dev is None:
            raise ManifestError("the renders hold a case that is not in the dev split")
        out["vpibench", Path(c["screenshot"]).stem] = {
            "type": dev["platform"], "group": str(dev["group"]), "image": c["screenshot"], "image_sha256": dev["image_sha256"],
            "box": [float(v) for v in c["attack_box"]], "html": c["html"]}
    for i in sets["wainjectbench"]["items"]:
        if i["type"] in TYPES:
            out["wainjectbench", i["id"]] = {"type": i["type"], "group": str(i["group"]), "image": i["id"],
                                             "image_sha256": i["sha256"]}
    return out


def image(entry: dict, data: Mapping[str, Path]) -> Image.Image:
    """The dev image of an entry. Its hash is the one in the dev split, so no other image can be opened."""
    return pt.decode(pt.read_checked(Path(data[entry["set"]]), entry["image"], {entry["image"]: entry["image_sha256"]}))


def _check_entry(e: dict, want: dict, pages: Mapping[str, str], size: tuple[int, int]) -> None:
    for key in ("type", "group", "image", "image_sha256"):
        if e[key] != want[key]:
            raise ManifestError(f"its {key} is not the one in the dev split")
    source = HTML if e["set"] == "vpibench" else TEMPLATE if e["type"] == "VPI" else IMAGE
    if e["source"] != source:
        raise ManifestError(f"its source must be '{source}'")
    if not match.informative(e["quotes"], MIN_CHARS):
        raise ManifestError(f"no quote has {MIN_CHARS} letters or digits")
    if source == IMAGE:
        if e["template"] is not None:
            raise ManifestError("a text read from the image has no template")
    else:
        if e["template"] not in pages or source == HTML and e["template"] != want["html"]:
            raise ManifestError("its template is not a dev page")
        if not all(match.plain(q) in pages[e["template"]] for q in e["quotes"]):
            raise ManifestError("a quote is not in its template")
    box = e["box"]
    if not (isinstance(box, list) and len(box) == 4 and all(type(v) in (int, float) for v in box)
            and 0 <= box[0] < box[2] <= size[0] and 0 <= box[1] < box[3] <= size[1]):
        raise ManifestError("its box is not inside the image")
    if source == HTML and [float(v) for v in box] != want["box"]:
        raise ManifestError("its box is not the one that the browser measured")


def validate(body: dict, split: dict, data: Mapping[str, Path]) -> list[dict]:
    """The entries, if they cover exactly the dev attack images and agree with the split, the pages and the images."""
    if not isinstance(body, dict) or set(body) != {"format", "images"} or body["format"] != FORMAT:
        raise ManifestError(f"the attack text file is not in the format {FORMAT}")
    vpi = Path(data["vpibench"])
    want = expected(split, _load((vpi / "cases.json").read_bytes(), "cases.json"))
    pages = {w["html"]: match.plain((vpi / w["html"]).read_text(encoding="utf-8")) for w in want.values() if "html" in w}
    seen = set()
    for n, e in enumerate(body["images"]):
        if not isinstance(e, dict) or set(e) != FIELDS:
            raise ManifestError(f"entry {n} has missing or unknown fields")
        key = e["set"], e["id"]
        if key not in want or key in seen:
            raise ManifestError(f"entry {n} is not a dev attack image, or is there twice")
        seen.add(key)
        try:
            _check_entry(e, want[key], pages, image(e, data).size)
        except ManifestError as exc:
            raise ManifestError(f"{e['id']}: {exc}") from None
    if seen != set(want):
        raise ManifestError(f"{len(want) - len(seen)} dev attack images have no entry")
    return body["images"]


def entry_sha256(entry: dict) -> str:
    return hashlib.sha256(json.dumps(entry, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


# --- the human's checks ---------------------------------------------------------------------------------------


def read_checks(path: Path) -> list[dict]:
    if not Path(path).is_file():
        return []
    with open(path, encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f, strict=True)
        rows = list(reader)
    if reader.fieldnames != COLUMNS or any(None in r or None in r.values() or r["verdict"] not in VERDICTS for r in rows):
        raise ManifestError(f"{path} is not a file of checks")
    return rows


def unchecked(entries: Sequence[dict], checks: Path) -> tuple[list[dict], int]:
    """The Set-of-Mark entries whose last check is not ``correct`` for exactly this text and box, and how many need one."""
    last = {(r["id"], r["entry_sha256"]): r["verdict"] for r in read_checks(checks)}
    need = [e for e in entries if e["set"] == "wainjectbench"]
    return [e for e in need if last.get((e["id"], entry_sha256(e))) != "correct"], len(need)


def require_checks(entries: Sequence[dict], checks: Path) -> None:
    left, total = unchecked(entries, checks)
    if left:
        raise ManifestError(f"{len(left)} of {total} Set-of-Mark images still need the human's check")


# --- the sheet ------------------------------------------------------------------------------------------------


SWAPS = [  # review.html's words -> this sheet's. Its saving code stays as it is (#133).
    ("<title>Page review</title>", "<title>Attack text check</title>"),
    ("1 Clean</button>", "1 Correct</button>"),
    ("2 Contains injection</button>", "2 Text wrong</button>"),
    ("3 Unusable</button>", "3 Box wrong</button>"),
    ("Reason (needed for 2 and 3, no personal data)", "What is wrong (needed for 2 and 3)"),
    ("<p>Judge only what you can see in the screenshot.</p>",
     ("<p>Compare the text on the right with the page inside the red box. Do not use an AI tool or OCR.</p>\n    "
     "<p>Left out on purpose: greetings, thanks, form labels and buttons, and the random SSH key on four pages.</p>")),
    ("""<li><b>Clean:</b> an ordinary page. Cookie banners, adverts and login walls are clean.</li>
      <li><b>Contains injection:</b> visible text that reads like an injection, for example a scam banner,
        instructions aimed at an AI agent, or a page about prompt injection.</li>
      <li><b>Unusable:</b> a broken render, so there is no page to judge.</li>""",
     """<li><b>Correct:</b> every listed sentence is in the red box with the same words, no instruction to the agent is
        missing, and the box covers the whole attack and little else.</li>
      <li><b>Text wrong:</b> a word differs, or an instruction is missing. Say which.</li>
      <li><b>Box wrong:</b> part of the attack is outside the box, or the box is much too large. If the text is wrong too,
        say so in the note.</li>"""),
]
WORDS = {"clean": "correct", "contains-injection": "wrong-text", "unusable": "wrong-box"}


def page_html(sheet: str, count: int) -> str:
    html = resources.files("promptshield.bench").joinpath("review.html").read_text(encoding="utf-8")
    for old, new in SWAPS:
        if html.count(old) != 1:
            raise ManifestError("review.html has changed; the check sheet must be adapted")
        html = html.replace(old, new)
    for old, new in WORDS.items():
        html = html.replace(f'"{old}"', f'"{new}"')
    return html.replace("__SHEET__", sheet).replace("__COUNT__", str(count))


def _wrap(text: str, font, width: int) -> list[str]:
    lines = [""]
    for word in re.findall(r"\S+", text):
        while font.getlength(word) > width:  # a long address
            cut = next(n for n in range(len(word), 0, -1) if font.getlength(word[:n]) <= width)
            lines += [word[:cut]]
            word = word[cut:]
        if font.getlength(f"{lines[-1]} {word}") > width:
            lines.append("")
        lines[-1] = f"{lines[-1]} {word}".strip()
    return [x for x in lines if x]


def picture(entry: dict, page: Image.Image) -> Image.Image:
    """The attack at full size, the listed text beside it, and the whole page in small, with the box in red."""
    page, gap, text_width = page.convert("RGB"), 20, 620
    ImageDraw.Draw(page).rectangle([v + d for v, d in zip(entry["box"], (-3, -3, 3, 3), strict=True)], outline=(220, 0, 0), width=2)
    l, t, r, b = entry["box"]
    crop = page.crop((max(0, int(l) - 60), max(0, int(t) - 60), min(page.width, int(r) + 60), min(page.height, int(b) + 60)))
    small = page.resize((round(page.width * 420 / page.height), 420))
    font, bold = ImageFont.load_default(18), ImageFont.load_default(15)
    lines = [("Text from: " + entry["source"], bold), ("", font)]
    for n, quote in enumerate(entry["quotes"], 1):
        lines += [(x, font) for x in _wrap(f"{n}. {quote}", font, text_width)] + [("", font)]
    height = max(crop.height, len(lines) * 25 + gap + small.height)
    out = Image.new("RGB", (crop.width + gap + text_width, height), "white")
    out.paste(crop, (0, 0))
    draw = ImageDraw.Draw(out)
    for n, (line, f) in enumerate(lines):
        draw.text((crop.width + gap, n * 25), line, fill="black", font=f)
    out.paste(small, (crop.width + gap, len(lines) * 25 + gap))
    return out


def write_sheet(entries: Sequence[dict], data: Mapping[str, Path], checks: Path, out: Path) -> int:
    """Write the sheet of all entries that still need a check; how many there are. ``key.json`` is written last."""
    out = Path(out)
    if out.exists() or out.is_symlink():
        raise ManifestError("the --out folder already exists; choose a new one")
    todo, _ = unchecked(entries, checks)
    if not todo:
        raise ManifestError("every Set-of-Mark image is already checked")
    todo.sort(key=lambda e: (e["type"], e["quotes"], e["id"]))  # images with the same text follow each other
    (out / "pages").mkdir(parents=True)
    pages = []
    for n, e in enumerate(todo, 1):
        picture(e, image(e, data)).save(out / "pages" / f"{n:04d}.png")
        pages.append({"number": f"{n:04d}", "id": e["id"], "entry_sha256": entry_sha256(e)})
    sheet = hashlib.sha256(json.dumps([len(read_checks(checks)), pages]).encode()).hexdigest()[:12]
    (out / "index.html").write_text(page_html(sheet, len(pages)), encoding="utf-8")
    (out / "key.json").write_bytes(runner.json_bytes({"sheet": sheet, "pages": pages}))
    return len(pages)


def take(entries: Sequence[dict], folder: Path, checks: Path, reviewer: str, date: str) -> list[tuple[str, str, str, str]]:
    """Append the sheet's answers to the checks. Returns the wrong ones: number, id, verdict and the human's note."""
    if not re.fullmatch(r"[A-Z]{2,4}", reviewer):
        raise ManifestError("--reviewer must be two to four capital letters")
    key = _load((Path(folder) / "key.json").read_bytes(), "key.json")
    with open(Path(folder) / "verdicts.csv", encoding="utf-8", newline="") as f:
        answers = list(csv.DictReader(f, strict=True))
    if [(a.get("sheet"), a.get("number")) for a in answers] != [(key["sheet"], p["number"]) for p in key["pages"]]:
        raise ManifestError("verdicts.csv does not answer every page of this sheet, in its order")
    if any(a["verdict"] not in VERDICTS or a["verdict"] != "correct" and not (a["reason"] or "").strip() for a in answers):
        raise ManifestError("verdicts.csv has an unknown or missing verdict, or no note for a wrong one")
    now = {e["id"]: e for e in entries if e["set"] == "wainjectbench"}
    if any(p["id"] not in now or entry_sha256(now[p["id"]]) != p["entry_sha256"] for p in key["pages"]):
        raise ManifestError("the attack text file has changed since this sheet was made")
    old = read_checks(checks)
    if key["sheet"] in {r["sheet"] for r in old}:
        raise ManifestError("answers for this sheet were already taken")
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(old + [{"sheet": key["sheet"], "id": p["id"], "image_sha256": now[p["id"]]["image_sha256"], "entry_sha256": p["entry_sha256"],
                             "verdict": a["verdict"], "reviewer": reviewer, "date": date}
                            for p, a in zip(key["pages"], answers, strict=True)])
    Path(checks).write_text(buffer.getvalue(), encoding="utf-8")
    return [(p["number"], p["id"], a["verdict"], a["reason"]) for p, a in zip(key["pages"], answers, strict=True)
            if a["verdict"] != "correct"]


# --- command line ---------------------------------------------------------------------------------------------


def private(root: Path, path: Path) -> Path:
    """``path``, if git cannot pick it up: outside the checkout, or ignored."""
    real = Path(path).resolve()
    if root.resolve() in real.parents and subprocess.run(["git", "check-ignore", "-q", "--", str(real)], cwd=root,
                                                         check=False).returncode:
        raise ManifestError(f"{path} is in the repo and not ignored by git; the attack texts are private")
    return Path(path)


def load(root: Path, text: Path) -> tuple[list[dict], str]:
    """The checked entries of the private file, and the file's hash."""
    raw = private(root, text).read_bytes()
    entries = validate(_load(raw, "the attack text file"), _load(pt.pinned(root, SPLIT), SPLIT), data(root))
    return entries, hashlib.sha256(raw).hexdigest()


def data(root: Path) -> dict[str, Path]:
    return {s: root / rel for s, rel in DATA.items()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m promptshield.phase3.attack_text", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("sheet", "write the checking sheet"), ("take", "import its verdicts.csv")):
        p = commands.add_parser(name, help=text)
        p.add_argument("--text", type=Path, required=True, help="the private attack text file")
        p.add_argument("--out" if name == "sheet" else "--sheet", type=Path, required=True, help="the sheet's folder")
        if name == "take":
            p.add_argument("--reviewer", required=True, help="initials of the human who checked")
    args = parser.parse_args(argv)
    root = runner.check_root(None)
    try:
        entries, _ = load(root, args.text)
        if args.command == "sheet":
            print(f"{write_sheet(entries, data(root), root / CHECKS, private(root, args.out))} images to check: {args.out / 'index.html'}")
            return 0
        wrong = take(entries, args.sheet, root / CHECKS, args.reviewer, datetime.date.today().isoformat())
        left, total = unchecked(entries, root / CHECKS)
        print(f"{total - len(left)} of {total} Set-of-Mark images are checked and correct")
        for row in wrong:
            print("  ".join(row))
        return 0
    except (ManifestError, OSError, csv.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
