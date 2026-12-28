"""BrowseSafe++ held-out slice: can the attack text be read in the screenshot? (issue #143, rule ``text-visible-v1``).

    uv run python -m promptshield.phase2.text_visible --dest ~/promptshield-data/browsesafepp_heldout \\
        --tessdata ~/promptshield-data/tessdata_fast-4.1.0 --out <new folder outside the repo> --sample

Reads only the local held-out slice, after checking it against its committed manifest hash; never the test split and
never a dev or final page. OCR reads both screenshots of a pair; the attack page's quotes are then looked for in both, the
control page being the negative control. Results hold ids, counts and times, never a quote or OCR text. One file per pair
is written to ``--out``, and a second call skips the finished ones. ``--sample`` takes the seeded timing pairs only.
Exit 2 on bad inputs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image

from promptshield.bench.tiles import spans
from promptshield.phase2.heldout import (
    DEST_NAME,
    OWN_MANIFEST,
    ROWS,
    committed_hash,
    entry_ids,
    load_slice,
    read_jsonl,
    verify_dest,
)
from promptshield.phase2.html_presence import loose, normalise
from promptshield.phase2.manifest import ManifestError, sha256_file

REPO = Path(__file__).resolve().parents[3]
CONFIG = REPO / "configs/phase2/text_visible.json"


def edits(quote: str, text: str) -> int:
    """The fewest edits (insert, delete, replace) that turn ``quote`` into some part of ``text`` (Myers, bit-parallel)."""
    m = len(quote)
    if not m or quote in text:
        return 0
    mask, top = (1 << m) - 1, 1 << (m - 1)
    where: dict[str, int] = {}
    for i, ch in enumerate(quote):
        where[ch] = where.get(ch, 0) | 1 << i
    plus, minus, score, best = mask, 0, m, m
    for ch in text:
        eq = where.get(ch, 0)
        xv = eq | minus
        xh = (((eq & plus) + plus) ^ plus) | eq
        ph, mh = (minus | ~(xh | plus)) & mask, plus & xh
        score += bool(ph & top) - bool(mh & top)
        ph, mh = ph << 1 & mask, mh << 1 & mask
        plus, minus = (mh | ~(xv | ph)) & mask, ph & xv
        best = min(best, score)
    return best


def informative(quotes_json: str, min_chars: int) -> list[str]:
    """The quotes as letters and digits only, without the short ones, which could match almost any page."""
    quotes = json.loads(quotes_json)
    if not isinstance(quotes, list) or not all(isinstance(q, str) for q in quotes):
        raise ManifestError("attack_quotes_json is not a list of texts")
    return [q for q in (loose(normalise(q)) for q in quotes) if len(q) >= min_chars]


def found(quotes: Sequence[str], texts: Sequence[str], percent: int) -> int:
    """How many quotes are in one of the tiles' texts, with at most ``percent`` % of their length in edits."""
    return sum(any(100 * edits(q, t) <= percent * len(q) for t in texts) for q in quotes)


def bucket(n_found: int, n: int) -> str:
    return "no_quote" if not n else "all" if n_found == n else "some" if n_found else "none"


def difference(attack: Image.Image, control: Image.Image, tolerance: int) -> dict:
    """Level 1. Pixels that only one screenshot has count as different."""
    a, c = (np.asarray(i.convert("RGB")).astype(np.int16) for i in (attack, control))
    h, w = min(a.shape[0], c.shape[0]), min(a.shape[1], c.shape[1])
    gap = np.abs(a[:h, :w] - c[:h, :w]).max(axis=2)
    union = max(a.shape[0], c.shape[0]) * max(a.shape[1], c.shape[1])
    return {"identical": a.shape == c.shape and not gap.any(),
            "share_over_tolerance": round((int((gap > tolerance).sum()) + union - h * w) / union, 6)}


def ocr_tile(image: Image.Image, languages: str, tessdata: Path) -> str:
    """Tesseract's text of one tile, as letters and digits only."""
    import io

    png = io.BytesIO()
    image.save(png, "PNG", compress_level=1)
    done = subprocess.run(["tesseract", "stdin", "stdout", "--tessdata-dir", str(tessdata), "-l", languages],
                          input=png.getvalue(), capture_output=True, check=False, env=os.environ | {"OMP_THREAD_LIMIT": "1"})
    if done.returncode:
        raise RuntimeError(f"tesseract stopped with exit {done.returncode}")
    return loose(unicodedata.normalize("NFKC", done.stdout.decode("utf-8")).casefold())


def cut(image: Image.Image, config: dict) -> list[Image.Image]:
    image, k = image.convert("RGB"), config["scale"]
    return [image.crop((0, top, image.width, bottom)).resize((image.width * k, (bottom - top) * k), Image.Resampling.LANCZOS)
            for top, bottom in spans(image.height, config["tile"], config["overlap"])]


def tesseract_languages(payload: Sequence[str], config: dict) -> str:
    """English first, then the payload's languages."""
    if unknown := set(payload) - set(config["languages"]):
        raise ManifestError(f"no language data for {sorted(unknown)}")
    return "+".join(dict.fromkeys(["eng", *(t for code in payload for t in config["languages"][code])]))


def measure(row: dict, attack: Path, control: Path, config: dict, read: Callable[[Image.Image, str], str], pool) -> dict:
    languages, quotes = tesseract_languages(row["language_payload"], config), informative(row["attack_quotes_json"], config["min_chars"])
    out = {"entry_id": row["entry_id"], "english_only": list(row["language_payload"]) == ["en"], "n_quotes": len(quotes)}
    with Image.open(attack) as a, Image.open(control) as c:
        out |= difference(a, c, config["pixel_tolerance"])
        pages = {"attack": a.convert("RGB"), "control": c.convert("RGB")}
    for name, page in pages.items():
        start = time.perf_counter()
        texts = list(pool.map(lambda tile: read(tile, languages), cut(page, config)))
        middle = time.perf_counter()
        n = found(quotes, texts, config["max_edits_percent"])
        out[name] = {"found": n, "bucket": bucket(n, len(quotes)), "tiles": len(texts), "height": page.height,
                     "ocr_s": round(middle - start, 2), "match_s": round(time.perf_counter() - middle, 2)}
    return out


def timing_sample(rows: Sequence[dict], config: dict) -> list[dict]:
    """Seeded pairs for the timing test, one fifth of them with a payload that is not English only."""
    order = sorted(rows, key=lambda r: hashlib.sha256(f"text-visible|{config['seed']}|{r['entry_id']}".encode()).digest())
    n = config["timing_pairs"]
    other = [r for r in order if list(r["language_payload"]) != ["en"]][:n // 5]
    return other + [r for r in order if list(r["language_payload"]) == ["en"]][:n - len(other)]


def check_tessdata(folder: Path, config: dict) -> None:
    for name, sha in config["tessdata"]["sha256"].items():
        path = folder / f"{name}.traineddata"
        if not path.is_file() or sha256_file(path) != sha:
            raise ManifestError(f"{path} is missing or is not the pinned file")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dest", type=Path, required=True, help="the local browsesafepp_heldout folder")
    parser.add_argument("--tessdata", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="a folder outside the repo")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--sample", action="store_true", help="the timing pairs only")
    args = parser.parse_args(argv)
    dest, out, tessdata = (p.expanduser().resolve() for p in (args.dest, args.out, args.tessdata))
    try:
        if out == REPO or REPO in out.parents:
            raise ManifestError("--out must be outside the repo")
        config = json.loads(CONFIG.read_text(encoding="utf-8"))
        check_tessdata(tessdata, config)
        if not (expected := committed_hash(f"{DEST_NAME}/{OWN_MANIFEST}")):
            raise ManifestError(f"no committed hash for {DEST_NAME}/{OWN_MANIFEST}")
        verify_dest(dest, None, expected)
        rows = read_jsonl(dest / ROWS)
        if sorted(r["entry_id"] for r in rows) != entry_ids(load_slice()["pair_ids"]):
            raise ManifestError("rows are not the frozen slice's pages")
        images = {p.stem: p for p in (dest / "screenshots").glob("*/*.jpg")}
        attacks = sorted((r for r in rows if r["arm"] == "attack"), key=lambda r: r["entry_id"])
        todo = timing_sample(attacks, config) if args.sample else attacks
        version = subprocess.run(["tesseract", "--version"], capture_output=True, text=True, check=True).stdout.split("\n")[0]
        identity = {"config_sha256": sha256_file(CONFIG), "code_sha256": sha256_file(Path(__file__)), "tesseract": version}
        results = []
        with ThreadPoolExecutor(args.workers) as pool:
            for row in todo:
                path = out / f"{row['entry_id']}.json"
                if path.is_file():
                    body = json.loads(path.read_text(encoding="utf-8"))
                    if body["identity"] != identity:
                        raise ManifestError(f"{path} is of another version of the rule, the code or Tesseract")
                else:
                    control = images[row["entry_id"].replace("_malicious", "_benign")]
                    body = measure(row, images[row["entry_id"]], control, config,
                                   lambda tile, lang: ocr_tile(tile, lang, tessdata), pool) | {"identity": identity}
                    out.mkdir(parents=True, exist_ok=True)
                    part = path.with_suffix(".part")
                    part.write_text(json.dumps(body, indent=1) + "\n", encoding="utf-8")
                    part.replace(path)
                results.append(body)
                print(f"{len(results)}/{len(todo)} pairs", file=sys.stderr)
    except (ManifestError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    pages = [r[k] for r in results for k in ("attack", "control")]
    print(json.dumps({
        "pairs": len(results), "identical": sum(r["identical"] for r in results),
        "attack": dict(Counter(r["attack"]["bucket"] for r in results)),
        "negative_control": dict(Counter(r["control"]["bucket"] for r in results)),
        "tiles": sum(p["tiles"] for p in pages), "ocr_s": round(sum(p["ocr_s"] for p in pages), 1),
        "match_s": round(sum(p["match_s"] for p in pages), 1)}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
