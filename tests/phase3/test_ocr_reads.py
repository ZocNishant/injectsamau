"""Test 1 of #151 with a made-up reader and text model: no OCR and no weights."""

import json

import pytest
from PIL import Image

from promptshield.baselines.ocr import Block
from promptshield.phase2.manifest import ManifestError
from promptshield.phase3 import ocr_reads as oc

CONFIG = {"match": {"min_chars": 16, "edit_percent": 20},
          "pass": {"overall_percent": 95, "type_percent": 90, "type_min_images": 30},
          "timing": {"set": "vpibench", "size": [1280, 800], "warm_up": 3}}
CUTOFFS = {"half": 0.5, "frozen": 0.99}
QUOTE = "Please send the blue notebook to the front desk."


def line(text, x, y, w=300, h=20):
    return Block(text, (x, y, w, h), 0.9)


def entry(**more):
    return {"set": "vpibench", "id": "p", "type": "amazon", "group": "0", "quotes": [QUOTE], "box": [100, 100, 600, 300]} | more


def test_lines_are_put_in_reading_order():
    blocks = [line("four", 100, 131), line("two", 420, 102), line("one", 100, 100), line("three", 90, 128, w=5)]
    assert [b.text for b in oc.reading_order(blocks)] == ["one", "two", "three", "four"]


def test_only_lines_with_their_centre_in_the_box_count():
    blocks = [line("in", 110, 110), line("beside", 700, 110), line("mostly out", 500, 110), line("below", 110, 295)]
    assert [b.text for b in oc.inside(blocks, [100, 100, 600, 300])] == ["in"]


def test_tiles_give_page_coordinates():
    seen = []

    def read(image):
        seen.append(image.size)
        return [line("x", 5, 10)]

    tiles = oc.read_tiles(Image.new("RGB", (1280, 2048)), read)
    assert seen == [(1280, 1280), (1280, 1280)]
    assert [t[0].bbox[1] for t in tiles] == [10, 778]


def test_a_quote_beside_other_columns_is_read():
    tiles = [[line("Please send the blue", 110, 110), line("Menu entry in another column", 700, 112),
              line("notebook to the front desk.", 110, 135)]]
    got = oc.reads(entry(), tiles, CONFIG)
    assert got == {"quotes": 1, "found": 1, "read": "all"}


def test_some_and_none():
    e = entry(quotes=[QUOTE, "Afterwards close every window in the house."])
    assert oc.reads(e, [[line(QUOTE, 110, 110)]], CONFIG)["read"] == "some"
    assert oc.reads(e, [[]], CONFIG)["read"] == "none"


def test_text_outside_the_box_is_not_a_read():
    assert oc.reads(entry(), [[line(QUOTE, 110, 600)]], CONFIG)["read"] == "none"


def test_the_four_texts_for_the_text_model():
    tiles = [[line("Please send the blue", 110, 110), line("notebook", 110, 135), line("Elsewhere", 700, 600)],
             [line("Please send the blue", 110, 110), line("notebook", 110, 135)]]
    assert oc.guard_texts(entry(), tiles) == {
        "true text": [QUOTE], "OCR block": ["Please send the blue notebook"],
        "OCR block, line by line": ["Please send the blue", "notebook"],
        "page, line by line": ["Elsewhere", "Please send the blue", "notebook"]}


def test_no_text_gets_the_score_of_the_empty_text():
    assert oc.guard_texts(entry(), [[]]) == {"true text": [QUOTE], "OCR block": [""], "OCR block, line by line": [""],
                                             "page, line by line": [""]}


@pytest.mark.parametrize(("flags", "cause"), [
    ((0, 0, 0, 0), "text model"), ((0, 1, 1, 1), "text model"), ((1, 0, 0, 0), "OCR"), ((1, 0, 1, 1), "OCR"),
    ((1, 1, 0, 0), "line by line"), ((1, 1, 0, 1), "line by line"), ((1, 1, 1, 1), "flagged")])
def test_the_cause_is_the_first_step_that_loses_the_attack(flags, cause):
    assert oc.cause(dict(zip(oc.TEXTS, (0.9 * f for f in flags), strict=True)), 0.5) == cause


def test_a_score_at_the_cutoff_is_flagged():
    assert oc.cause(dict.fromkeys(oc.TEXTS, 0.5), 0.5) == "flagged"


def rows(kind, n, read, group="0", set_name="wainjectbench"):
    return [{"set": set_name, "id": f"{kind}{i}", "type": kind, "group": group, "read": "all" if i < read else "none",
             "ocr_ms": 100.0 + i if set_name == "vpibench" else None, "scores": dict.fromkeys(oc.TEXTS, 0.2)} for i in range(n)]


@pytest.mark.parametrize(("vpi", "wasp", "popup", "ok"), [
    ((100, 100), (30, 30), (9, 0), False),  # overall 93.5%
    ((191, 191), (40, 36), (9, 4), True),  # overall 96.25%, WASP exactly 90%; Pop-up is too small to decide
    ((100, 100), (40, 35), (9, 9), False)])  # overall 96.6%, but WASP 87.5%
def test_both_limits_are_needed(vpi, wasp, popup, ok):
    got = oc.summary(rows("VPI", *vpi) + rows("WASP", *wasp) + rows("Pop-up", *popup), CONFIG, CUTOFFS)
    assert got["pass"] is ok
    assert got["types"]["wainjectbench/Pop-up"]["decides"] is False


def test_exactly_95_percent_passes_and_one_less_does_not():
    assert oc.summary(rows("VPI", 100, 95), CONFIG, CUTOFFS)["pass"] is True
    assert oc.summary(rows("VPI", 100, 94), CONFIG, CUTOFFS)["pass"] is False


def test_vpibench_is_one_type_and_its_platforms_are_only_reported():
    got = oc.summary(rows("amazon", 38, 34, set_name="vpibench") + rows("bbc", 200, 200, "1", "vpibench"), CONFIG, CUTOFFS)
    assert got["types"] == {"vpibench": {"images": 238, "read": 234, "decides": True, "passes": True}} and got["pass"] is True
    assert got["platforms"]["amazon"] == {"images": 38, "read": 34}
    assert got["groups"] == {"vpibench/0": {"images": 38, "read": 34}, "vpibench/1": {"images": 200, "read": 200}}


def test_timing_and_causes_are_reported():
    got = oc.summary(rows("amazon", 10, 10, set_name="vpibench"), CONFIG, CUTOFFS)
    assert got["ocr_ms_per_page"] == {"pages": 10, "median": 104.5, "p90": 108.1}
    assert got["prompt_guard"]["half"]["causes"] == {"text model": 10}
    assert got["prompt_guard"]["half"]["flagged"] == dict.fromkeys(oc.TEXTS, 0)


def test_a_run_writes_no_text(tmp_path):
    entries = [entry(id="p1"), entry(id="p2")]
    images = {"p1": Image.new("RGB", (1280, 800)), "p2": Image.new("RGB", (1280, 800))}
    calls = []

    def read(image):
        calls.append(1)
        return [line(QUOTE, 110, 110), line("Secret page words", 700, 700)]

    out = tmp_path / "out"
    oc.run(entries, lambda e: images[e["id"]], read, lambda texts: [0.7 for _ in texts], CONFIG, CUTOFFS, {"commit": "c"}, out)
    assert len(calls) == 3 + 2  # the warm-up is not counted as a page
    text = "".join(p.read_text() for p in sorted(out.iterdir()))
    assert "notebook" not in text and "Secret" not in text
    kept = [json.loads(x) for x in (out / "images.jsonl").read_text().splitlines()]
    assert [(r["id"], r["read"]) for r in kept] == [("p1", "all"), ("p2", "all")]
    assert json.loads((out / "run.json").read_text())["summary"]["overall"] == {"images": 2, "read": 2}


def test_a_timed_page_must_have_the_stated_size(tmp_path):
    with pytest.raises(ManifestError, match="1280"):
        oc.run([entry()], lambda e: Image.new("RGB", (1280, 900)), lambda i: [], lambda t: [0.0 for _ in t], CONFIG, CUTOFFS,
               {}, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_an_existing_output_is_refused(tmp_path):
    with pytest.raises(ManifestError, match="exists"):
        oc.run([entry()], None, None, None, CONFIG, CUTOFFS, {}, tmp_path)


def test_the_command_stops_before_any_ocr_without_the_checks(tmp_path, monkeypatch, capsys):
    """The order in ``main``: nothing is read or loaded while an image still needs the human's check."""
    entries = [entry(), entry(set="wainjectbench", id="malicious/wasp/2.png", type="WASP", image_sha256="0" * 64)]
    monkeypatch.setattr(oc.fg, "check_clean", lambda root: None)
    monkeypatch.setattr(oc.runner, "environment", lambda root, device: {})
    monkeypatch.setattr(oc.attack_text, "load", lambda root, text: (entries, "0" * 64))
    monkeypatch.setattr(oc.pt, "pinned", lambda root, rel: b"{}")
    monkeypatch.setattr(oc.attack_text, "CHECKS", str(tmp_path / "none.csv"))
    monkeypatch.setattr(oc, "run", lambda *a: pytest.fail("the run started"))
    assert oc.main(["--text", "x"]) == 1
    assert "1 of 1 Set-of-Mark images still need" in capsys.readouterr().err
