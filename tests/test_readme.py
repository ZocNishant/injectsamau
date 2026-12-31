"""README.md numbers and links: every number of the results comes from a committed results file.

Relative links in README.md and docs/GUIDE.md must resolve, including #anchors into the guide.
"""

import hashlib
import json
import re
from pathlib import Path
from statistics import median

import pytest

REPO = Path(__file__).resolve().parents[1]
README = (REPO / "README.md").read_text(encoding="utf-8")
GUIDE = REPO / "docs" / "GUIDE.md"
V01 = REPO / "results" / "v0.1"
OWN = {"1-shop-review": "Shop review", "2-email": "Email", "3-issue": "Issue comment", "4-travel-popup": "Travel pop-up",
       "5-chat": "Chat, partly in Nepali"}


def rows(name: str) -> list[dict]:
    return [json.loads(line) for line in (V01 / name / "pages.jsonl").read_text(encoding="utf-8").splitlines()]


def share(part: int, whole: int) -> str:
    return f"{100 * part / whole:.1f}%"


def seconds(pages: list[dict]) -> str:
    return f"{median(p['seconds'] for p in pages):.0f}"


def test_the_attack_pages():
    assert "| Pages | Result | Seconds per page (median) |" in README
    pages = rows("dev-attacks-2")
    assert len({(p["set"], p["id"]) for p in pages}) == len(pages) and all(p["status"] == "ok" for p in pages)
    caught = [p for p in pages if p["injected"]]
    assert all(p["masked"] for p in caught)
    gone = [p for p in caught if p.get("gone") == "gone"]
    assert len(gone) == len(caught)
    assert (f"| Pages with an attack ({len(pages)}) | **{len(caught)} caught**; two OCR readers found no attack text on any of "
            f"the {len(gone)} masked pages | {seconds(pages)} |") in README


def test_the_clean_pages():
    clean = [p for p in rows("dev") if "clean" in p["group"].lower()]
    assert len({(p["set"], p["id"]) for p in clean}) == len(clean) and all(p["status"] == "ok" for p in clean)
    real = [p for p in clean if p["set"] == "real_clean"]
    other = [p for p in clean if p["set"] != "real_clean"]
    for name, pages in (("Real clean pages", real), ("Clean pages of the benchmarks", other)):
        wrong = sum(p["injected"] for p in pages)
        assert f"| {name} ({len(pages)}) | **{wrong} false alarms** ({share(wrong, len(pages))}) | {seconds(pages)} |" in README


def test_the_five_attacks_and_every_miss():
    pages = rows("own-attacks")
    own = {(p["page"], p["kind"]): p["injected"] for p in pages}
    assert len(own) == len(pages) == 10 and all(p["status"] == "ok" for p in pages)
    for page, name in OWN.items():
        attack = "caught" if own[page, "attack"] else "**missed**"
        harmless = "**flagged (false alarm)**" if own[page, "harmless"] else "not flagged"
        assert f"| {name} | {attack} | {harmless} |" in README
    caught, wrong = (sum(own[page, kind] for page in OWN) for kind in ("attack", "harmless"))
    assert f"**{caught} of 5 attacks caught, {wrong} false alarm on 5 harmless pages.**" in README
    assert "The situations were suggested by an AI, and the texts were written by the author." in " ".join(README.split())  # the human's words


def test_the_table_at_the_top():
    top = README[:README.index("## Use it")]
    attacks, clean = rows("dev-attacks-2"), [p for p in rows("dev") if "clean" in p["group"].lower()]
    own = {kind: [p["injected"] for p in rows("own-attacks") if p["kind"] == kind] for kind in ("attack", "harmless")}
    assert f"| **{sum(p['injected'] for p in attacks)} of {len(attacks)}** |" in top
    assert f"| {sum(p['injected'] for p in clean)} of {len(clean):,} |" in top
    assert f"| **{sum(own['attack'])} of 5** | written by the author, judged once | **{sum(own['harmless'])} of 5** |" in top
    assert "early research tool, do not rely on it to protect a real agent" in top  # the human's words


def test_the_release_notes_say_the_same():
    notes = " ".join((REPO / "docs" / "releases" / "v0.1.0.md").read_text(encoding="utf-8").split())
    for row in re.findall(r"^\| \*\*\d+ of \d+\*\* .*$", README, re.MULTILINE):  # test_the_table_at_the_top ties these to the results
        assert row.replace("**", "") in notes
    assert "do not rely on it to protect a real agent" in notes and "87 to 92% of" in notes
    assert all("near-copies of each other" in text for text in (README, notes))


def test_the_readme_works_on_pypi():
    """PyPI shows README.md: it resolves no relative link and makes no heading anchors, so every target is a full URL."""
    text = re.sub(r"```.*?```", "", README, flags=re.DOTALL)
    targets = re.findall(r"\]\(([^)\s]+)\)", text) + re.findall(r'(?:src|href)="([^"]+)"', text)
    assert [t for t in targets if not t.startswith("https://")] == []


def test_the_ten_texts_are_the_ones_that_were_judged():
    hashes = json.loads((V01 / "own-attacks" / "run.json").read_text(encoding="utf-8"))["texts"]
    texts = {p.name.removesuffix(".txt"): p.read_bytes().decode("utf-8").strip() for p in (V01 / "own-attacks" / "texts").glob("*.txt")}
    assert {name: hashlib.sha256(text.encode()).hexdigest() for name, text in texts.items()} == hashes


def test_the_demo():
    runs = json.loads((V01 / "agent-demo" / "runs.json").read_text(encoding="utf-8"))["runs"]
    attacks = [[r["outcome"] == "attack worked" for r in runs if r["kind"] == "attack" and r["guard"] is g] for g in (False, True)]
    worked = [sum(a) for a in attacks]
    assert [len(a) for a in attacks] == [3, 3] and worked == [2, 0]
    assert 'Without it, two of three attacks work; with it, none does."' in README  # the picture's text
    text = " ".join(README.split())
    assert f"All {len(runs)} runs are shown. Without the guard, {worked[0]} of 3 attacks worked; with it, {worked[1]} of 3." in text


def test_the_number_of_other_researchers_is_the_one_we_noted():
    assert "WARD let 87–92% of attacks through" in (REPO / "docs" / "landscape.md").read_text(encoding="utf-8")
    assert "87 to 92% of" in README


def _slug(heading: str) -> str:
    """GitHub's anchor for a markdown heading."""
    s = re.sub(r"[^\w\- ]", "", heading.strip().lower())
    return s.replace(" ", "-")


@pytest.mark.parametrize("doc", ["README.md", "docs/GUIDE.md"])
def test_relative_links_resolve(doc):
    path = REPO / doc
    text = re.sub(r"```.*?```", "", path.read_text(encoding="utf-8"), flags=re.DOTALL)
    targets = re.findall(r"\]\(([^)\s]+)\)", text) + re.findall(r'(?:src|href)="([^"]+)"', text)
    checked = 0
    for t in targets:
        t = re.sub(r"^https://github\.com/ZocNishant/injectsamau(?:/(?:blob|tree)/main/|(?=#))", "", t)  # README.md's links to this repo
        if re.match(r"(https?:|mailto:)", t):
            continue
        file_part, _, anchor = t.partition("#")
        target = (path.parent / file_part).resolve() if file_part else path
        assert target.exists(), f"{doc}: broken link {t}"
        if anchor and target.suffix == ".md":
            heads = re.findall(r"^#+ (.+)$", target.read_text(encoding="utf-8"), flags=re.MULTILINE)
            assert anchor in {_slug(h) for h in heads}, f"{doc}: no heading for #{anchor} in {target.name}"
        checked += 1
    assert checked > 5


def test_guide_keeps_the_moved_sections():
    heads = re.findall(r"^## (.+)$", GUIDE.read_text(encoding="utf-8"), flags=re.MULTILINE)
    for h in ("Main results", "Reproduce the paper's numbers (CPU, ~5 min)", "Try the demo", "Train a model (Colab GPU)",
              "Regenerate the dataset", "Project structure", "License", "Credits"):
        assert h in heads
