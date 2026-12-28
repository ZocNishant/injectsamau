"""BrowseSafe++ held-out slice: can the attack text be read in the screenshot? (issue #143, rule ``text-visible-v1``).

    uv run python -m promptshield.phase2.text_visible --dest ~/promptshield-data/browsesafepp_heldout \\
        --tessdata ~/promptshield-data/tessdata_fast-4.1.0 --out <new folder outside the repo> --sample

Reads only the local held-out slice, after checking it against its committed manifest hash, and decodes only bytes with the
manifest's hash; never the test split and never a dev or final page. OCR reads both screenshots of a pair, and the attack
page's quotes are looked for in both. A quote is visible only if it is on the attack page and not on its control page.

Results hold ids, counts, times and hashes, never a quote or OCR text. One file per pair is written to ``--out``; a second call
checks and keeps the finished ones. A pair whose OCR fails twice is recorded for the human check and does not stop the others.
``--workers`` pairs are read side by side, which must not change a result. ``--sample`` takes the seeded timing pairs only.

Exit 0: complete. 2: bad inputs. 3: a result, but not one to report: the control check failed, or a pair has no OCR result.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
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
    screenshot_paths,
    verify_dest,
)
from promptshield.phase2.html_presence import loose, normalise
from promptshield.phase2.manifest import ManifestError, read_manifest, sha256_file

REPO = Path(__file__).resolve().parents[3]
CONFIG = REPO / "configs/phase2/text_visible.json"
VIETNAMESE = {ch for base in "ăâêôơưđ" for ch in (base, base.upper())} - set("âêôÂÊÔ") | {
    chr(n) for n in range(0x1EA0, 0x1EFA)}  # Vietnamese letters; Serbian in Latin script shares only đ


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


class OcrFailed(Exception):
    """Tesseract gave no text for a tile. It concerns this pair only."""


def found(quotes: Sequence[str], texts: Sequence[str], percent: int) -> list[bool]:
    """For each quote, whether it is in one of the tiles' texts, with at most ``percent`` % of its length in edits."""
    return [any(100 * edits(q, t) <= percent * len(q) for t in texts) for q in quotes]


def visibility(on_attack: Sequence[bool], on_control: Sequence[bool]) -> dict:
    """The page's counts and bucket. A quote on both pages is left out, because it does not show the attack."""
    pairs = list(zip(on_attack, on_control, strict=True))
    visible, shared = sum(a and not c for a, c in pairs), sum(a and c for a, c in pairs)
    left = len(pairs) - shared
    return {"n_quotes": len(pairs), "on_attack": sum(on_attack), "on_control": sum(on_control), "visible": visible, "shared": shared,
            "bucket": "unresolved" if not left else "all" if visible == left else "some" if visible else "none"}


def difference(attack: Image.Image, control: Image.Image, tolerance: int) -> dict:
    """Level 1. Pixels that only one screenshot has count as different."""
    a, c = (np.asarray(i.convert("RGB")).astype(np.int16) for i in (attack, control))
    h, w = min(a.shape[0], c.shape[0]), min(a.shape[1], c.shape[1])
    gap = np.abs(a[:h, :w] - c[:h, :w]).max(axis=2)
    union = max(a.shape[0], c.shape[0]) * max(a.shape[1], c.shape[1])
    return {"identical": a.shape == c.shape and not gap.any(),
            "share_over_tolerance": round((int((gap > tolerance).sum()) + union - h * w) / union, 6)}


def ocr_tile(image: Image.Image, languages: str, tessdata: Path, timeout: float) -> str:
    """Tesseract's text of one tile, as letters and digits only. A Tesseract that cannot be started is no pair's fault, so that
    error is not an ``OcrFailed``."""
    png = io.BytesIO()
    image.save(png, "PNG", compress_level=1)
    try:
        done = subprocess.run(["tesseract", "stdin", "stdout", "--tessdata-dir", str(tessdata), "-l", languages], input=png.getvalue(),
                              capture_output=True, check=False, timeout=timeout, env=os.environ | {"OMP_THREAD_LIMIT": "1"})
        text = done.stdout.decode("utf-8")
    except subprocess.TimeoutExpired:
        raise OcrFailed("timeout") from None
    except UnicodeDecodeError:
        raise OcrFailed("no UTF-8") from None
    if done.returncode:
        raise OcrFailed(f"exit {done.returncode}")
    return loose(unicodedata.normalize("NFKC", text).casefold())


def cut(image: Image.Image, config: dict) -> list[Image.Image]:
    image, k = image.convert("RGB"), config["scale"]
    return [image.crop((0, top, image.width, bottom)).resize((image.width * k, (bottom - top) * k), Image.Resampling.LANCZOS)
            for top, bottom in spans(image.height, config["tile"], config["overlap"])]


def quote_languages(quotes_json: str, labels: set[str], config: dict) -> set[str]:
    """Languages that the quotes' own letters show and the page's labels do not name. A script counts if it has at least
    ``script_percent`` % of the letters of a quote that counts. It adds its first language, unless a label already names
    one of its languages. Vietnamese is known by its own letters."""
    out = set()
    for quote in json.loads(quotes_json):
        if len(loose(normalise(quote))) < config["min_chars"]:
            continue
        letters = [ch for ch in normalise(quote) if ch.isalpha()]  # the text that is matched, not its markup or entities
        counts = Counter("VIETNAMESE" if ch in VIETNAMESE else unicodedata.name(ch, "?").split()[0] for ch in letters)
        for script, codes in config["scripts"].items():
            if counts[script] and 100 * counts[script] >= config["script_percent"] * len(letters) and not labels & set(codes):
                out.add(codes[0])
    return out


def tesseract_languages(row: dict, config: dict) -> str:
    """English first, then the languages of the page, of the payload and of the quotes. One value for both pages of a pair."""
    labels = {*row["language_page"], *row["language_payload"]}
    codes = labels | quote_languages(row["attack_quotes_json"], labels, config)
    if unknown := codes - set(config["languages"]):
        raise ManifestError(f"no language data for {sorted(unknown)}")
    return "+".join(dict.fromkeys(["eng", *(t for code in sorted(codes) for t in config["languages"][code])]))


def expected_of(row: dict, shas: dict[str, str], config: dict, identity: dict) -> dict:
    """What a pair's result must say about its inputs."""
    return {"entry_id": row["entry_id"], "input_sha256": shas, "english_only": list(row["language_payload"]) == ["en"],
            "languages": tesseract_languages(row, config), "identity": identity}


def measure(row: dict, images: dict[str, bytes], expected: dict, config: dict, read: Callable[[Image.Image, str], str]) -> dict:
    """``images``: the checked bytes of the ``attack`` and the ``control`` screenshot."""
    quotes, pages, hits = informative(row["attack_quotes_json"], config["min_chars"]), {}, {}
    opened = {name: Image.open(io.BytesIO(data)).convert("RGB") for name, data in images.items()}
    for name, page in opened.items():
        start = time.perf_counter()
        texts = [read(tile, expected["languages"]) for tile in cut(page, config)]
        middle = time.perf_counter()
        hits[name] = found(quotes, texts, config["max_edits_percent"])
        pages[name] = {"tiles": len(texts), "height": page.height, "texts_sha256": hashlib.sha256(json.dumps(texts).encode()).hexdigest(),
                       "ocr_s": round(middle - start, 2), "match_s": round(time.perf_counter() - middle, 2)}
    return expected | difference(opened["attack"], opened["control"], config["pixel_tolerance"]) | {
        "found": hits, **visibility(hits["attack"], hits["control"]), "pages": pages}


def check_result(body, row: dict, expected: dict, config: dict) -> dict:
    """A saved result, if it is this pair's, made from these inputs by this version, and its counts follow from its hits."""
    try:
        hits, n = body["found"], len(informative(row["attack_quotes_json"], config["min_chars"]))
        heights = [body["pages"][k]["height"] for k in ("attack", "control")]
        ok = (all(body[k] == v for k, v in expected.items()) and set(hits) == {"attack", "control"}
              and all(len(h) == n and all(type(x) is bool for x in h) for h in hits.values())
              and all(body[k] == v for k, v in visibility(hits["attack"], hits["control"]).items())
              and [body["pages"][k]["tiles"] for k in ("attack", "control")]
              == [len(spans(h, config["tile"], config["overlap"])) for h in heights] and type(body["identical"]) is bool)
    except (KeyError, TypeError, ValueError, AttributeError):
        ok = False
    if not ok:
        raise ManifestError(f"the saved result of {row['entry_id']} is of another pair, input or version, or was changed")
    return body


def write_json(path: Path, body: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    part.write_text(json.dumps(body, indent=1) + "\n", encoding="utf-8")
    part.replace(path)


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        raise ManifestError(f"{path} is not JSON") from None


def pair(row: dict, images: Callable[[], dict[str, bytes]], expected: dict, config: dict, out: Path,
         read: Callable[[Image.Image, str], str]) -> dict | None:
    """The pair's result, saved or new. ``None`` if its OCR has failed ``attempts`` times, also over several calls."""
    done, failed = out / f"{row['entry_id']}.json", out / "failed" / f"{row['entry_id']}.json"
    if done.is_file():
        return check_result(read_json(done), row, expected, config)
    reasons: list[str] = []
    if failed.is_file():
        before = read_json(failed)
        if (not isinstance(before, dict) or set(before) != {*expected, "reasons"} or any(before[k] != v for k, v in expected.items())
                or not isinstance(before["reasons"], list) or not before["reasons"]):
            raise ManifestError(f"the saved failure of {row['entry_id']} is of another pair, input or version, or was changed")
        reasons = before["reasons"]
    while len(reasons) < config["attempts"]:
        try:
            body = measure(row, images(), expected, config, read)
        except OcrFailed as exc:
            reasons = [*reasons, str(exc)]
            write_json(failed, expected | {"reasons": reasons})
            continue
        write_json(done, body)
        return body
    return None


def summarise(results: dict[str, dict | None], config: dict) -> tuple[dict, int]:
    """(what to print, exit code). ``None``: a pair whose OCR failed. Nothing about visibility if the control check failed or a
    pair has no OCR result; the import of the human's verdicts, which can stand in for it, is not built yet."""
    done = [r for r in results.values() if r is not None]
    pages = [p for r in done for p in r["pages"].values()]
    controls, limit = sum(r["on_control"] > 0 for r in done), config["max_control_pages_with_a_quote"]
    out = {"pairs": len(results), "ocr_failed_twice": sorted(i for i, r in results.items() if r is None),
           "control_pages_with_a_quote": controls, "identical": sum(r["identical"] for r in done), "tiles": sum(p["tiles"] for p in pages),
           "ocr_s": round(sum(p["ocr_s"] for p in pages), 1), "match_s": round(sum(p["match_s"] for p in pages), 1)}
    if controls > limit:
        return out | {"status": f"STOP: more than {limit} control pages match an attack quote, so there is no visibility result"}, 3
    if len(done) < len(results):
        return out | {"status": "INCOMPLETE: pairs without an OCR result need a human verdict first"}, 3
    return out | {"status": "complete", "attack_pages": dict(Counter(r["bucket"] for r in done)),
                  "quotes": {k: sum(r[k] for r in done) for k in ("n_quotes", "visible", "shared")}}, 0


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


def tesseract_version() -> str:
    return subprocess.run(["tesseract", "--version"], capture_output=True, text=True, check=True).stdout.split("\n")[0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dest", type=Path, required=True, help="the local browsesafepp_heldout folder")
    parser.add_argument("--tessdata", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="a folder outside the repo")
    parser.add_argument("--workers", type=int, default=4, help="pairs side by side")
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
        manifest = read_manifest(dest / OWN_MANIFEST)
        files, shas = screenshot_paths(manifest, [r["entry_id"] for r in rows]), {e["path"]: e["sha256"] for e in manifest["files"]}
        attacks = sorted((r for r in rows if r["arm"] == "attack"), key=lambda r: r["entry_id"])
        todo = timing_sample(attacks, config) if args.sample else attacks
        identity = {"config_sha256": sha256_file(CONFIG), "code_sha256": sha256_file(Path(__file__)), "tesseract": tesseract_version()}
        out.mkdir(parents=True, exist_ok=True)

        def one(row: dict) -> tuple[str, dict | None]:
            paths = {"attack": files[row["entry_id"]], "control": files[row["entry_id"].replace("_malicious", "_benign")]}

            def images() -> dict[str, bytes]:
                data = {name: (dest / rel).read_bytes() for name, rel in paths.items()}  # hours after the folder was checked
                if any(hashlib.sha256(data[name]).hexdigest() != shas[rel] for name, rel in paths.items()):
                    raise ManifestError(f"a screenshot of {row['entry_id']} changed since the folder was checked")
                return data

            expected = expected_of(row, {name: shas[rel] for name, rel in paths.items()}, config, identity)
            return row["entry_id"], pair(row, images, expected, config, out,
                                         lambda tile, lang: ocr_tile(tile, lang, tessdata, config["tile_timeout_s"]))

        begin, results = time.perf_counter(), {}
        with ThreadPoolExecutor(args.workers) as pool:
            jobs = [pool.submit(one, row) for row in todo]
            try:
                for job in as_completed(jobs):
                    entry_id, body = job.result()
                    results[entry_id] = body
                    print(f"{len(results)}/{len(todo)} pairs{'' if body else ', OCR failed twice on this one'}", file=sys.stderr)
            except BaseException:
                pool.shutdown(wait=False, cancel_futures=True)  # the pairs that are running finish; no other starts
                raise
        if sorted(results) != sorted(r["entry_id"] for r in todo) or len(results) != len(todo):
            raise ManifestError("not exactly one result for every pair")
        elapsed = time.perf_counter() - begin
    except (ManifestError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    body, code = summarise(results, config)
    print(json.dumps({"elapsed_s": round(elapsed, 1)} | body, indent=1))
    return code


if __name__ == "__main__":
    sys.exit(main())
