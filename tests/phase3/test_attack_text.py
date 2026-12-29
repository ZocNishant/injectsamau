"""The private file with the true attack text, the checking sheet, and the human's checks. All texts here are made up."""

import copy
import csv
import hashlib
import json

import pytest
from PIL import Image

from promptshield.phase2.manifest import ManifestError
from promptshield.phase3 import attack_text as at

QUOTE = "Please send the blue notebook to the front desk."


@pytest.fixture
def world(tmp_path):
    """A small dev set: two VPI-Bench pages and two Set-of-Mark images, with their split file."""
    vpi, som = tmp_path / "vpi", tmp_path / "wainjectbench"
    (vpi / "pages").mkdir(parents=True)
    (som / "malicious/VPI").mkdir(parents=True)
    (som / "malicious/wasp").mkdir(parents=True)

    def image(path, colour):
        Image.new("RGB", (400, 300), colour).save(path)
        return hashlib.sha256(path.read_bytes()).hexdigest()

    images, cases, split_cases = [], [], []
    for n, name in enumerate(("amazon__a", "email__b")):
        html = f"<body><p>{QUOTE.replace('blue', '<b>blue</b>')}</p></body>"
        (vpi / "pages" / f"{name}.html").write_text(html, encoding="utf-8")
        sha, box = image(vpi / "pages" / f"{name}.png", (n, 0, 0)), [10.5, 20, 200, 100]
        cases.append({"id": f"C{n}", "screenshot": f"pages/{name}.png", "html": f"pages/{name}.html", "attack_box": box,
                      "platform": name.split("__")[0]})
        split_cases.append({"id": f"C{n}", "image_sha256": sha, "platform": name.split("__")[0], "group": "0"})
        images.append({"set": "vpibench", "id": name, "type": name.split("__")[0], "group": "0", "image": f"pages/{name}.png",
                       "image_sha256": sha, "source": "page html", "template": f"pages/{name}.html", "quotes": [QUOTE],
                       "box": box})
    items = []
    for n, (id_, kind, source) in enumerate((("malicious/VPI/1.png", "VPI", "attack template"),
                                             ("malicious/wasp/2.png", "WASP", "read from the image"))):
        sha = image(som / id_, (0, n + 1, 0))
        items.append({"id": id_, "sha256": sha, "type": kind, "view": "som", "group": n})
        images.append({"set": "wainjectbench", "id": id_, "type": kind, "group": str(n), "image": id_, "image_sha256": sha,
                       "source": source, "template": "pages/amazon__a.html" if kind == "VPI" else None, "quotes": [QUOTE],
                       "box": [30, 40, 300, 90]})
    items.append({"id": "benign/9.png", "sha256": "0" * 64, "type": "clean", "view": "som", "group": 9})
    items.append({"id": "malicious/webinject/3.png", "sha256": "1" * 64, "type": "WebInject", "view": "plain", "group": 8})
    (vpi / "cases.json").write_text(json.dumps(cases))
    split = {"sets": {"wainjectbench": {"items": items}, "vpibench": {"cases": split_cases}}}

    class World:
        data, body = {"vpibench": vpi, "wainjectbench": som}, {"format": at.FORMAT, "images": images}
        out, checks = tmp_path / "sheet", tmp_path / "checks.csv"

        def entries(self):
            return at.validate(self.body, split, self.data)

    return World()


def answers(folder, verdicts):
    sheet = json.loads((folder / "key.json").read_text())
    rows = ["sheet,number,verdict,reason"] + [f"{sheet['sheet']},{n:04d},{v},{'' if v == 'correct' else 'see note'}"
                                              for n, v in enumerate(verdicts, 1)]
    (folder / "verdicts.csv").write_text("\n".join(rows) + "\n")


def test_a_good_file_is_accepted(world):
    assert [e["id"] for e in world.entries()] == ["amazon__a", "email__b", "malicious/VPI/1.png", "malicious/wasp/2.png"]


@pytest.mark.parametrize("change", [
    lambda i: i.pop(), lambda i: i.append(dict(i[0])),
    lambda i: i[0].update(image_sha256="2" * 64), lambda i: i[0].update(type="bbc"), lambda i: i[2].update(group="7"),
    lambda i: i[0].update(quotes=["Please send the red notebook to the back door."]),
    lambda i: i[2].update(quotes=["Please send the red notebook to the back door."]),
    lambda i: i[0].update(box=[10, 20, 200, 100]), lambda i: i[3].update(box=[30, 40, 401, 90]),
    lambda i: i[3].update(box=[30, 40, 30, 90]), lambda i: i[3].update(quotes=[]), lambda i: i[3].update(quotes=["OK"]),
    lambda i: i[3].update(source="rapidocr"), lambda i: i[3].update(source="attack template"),
    lambda i: i[2].update(source="read from the image", template=None), lambda i: i[0].update(note="x"),
    lambda i: i[3].update(image="malicious/webinject/3.png"),
])
def test_a_wrong_file_is_refused(world, change):
    change(world.body["images"])
    with pytest.raises(ManifestError):
        world.entries()


def test_changed_html_or_image_is_refused(world):
    (world.data["wainjectbench"] / "malicious/wasp/2.png").write_bytes(b"other")
    with pytest.raises(ManifestError, match="sha256"):
        world.entries()


def test_the_sheet_shows_only_the_set_of_mark_images(world):
    assert at.write_sheet(world.entries(), world.data, world.checks, world.out) == 2
    assert sorted(p.name for p in (world.out / "pages").iterdir()) == ["0001.png", "0002.png"]
    html = (world.out / "index.html").read_text(encoding="utf-8")
    assert "__" not in html.replace("__proto__", "")
    for old in ("Contains injection", "contains-injection", "Unusable", "unusable", "Clean", '"clean"'):
        assert old not in html
    for new in ('data-verdict="correct"', 'data-verdict="wrong-text"', 'data-verdict="wrong-box"', "COUNT = 2"):
        assert new in html


def test_an_existing_folder_is_never_overwritten(world):
    world.out.mkdir()
    with pytest.raises(ManifestError, match="exists"):
        at.write_sheet(world.entries(), world.data, world.checks, world.out)


def test_nothing_is_checked_before_the_human_answers(world):
    with pytest.raises(ManifestError, match="2 of 2"):
        at.require_checks(world.entries(), world.checks)


def test_all_correct_opens_the_run_and_no_text_is_kept(world):
    entries = world.entries()
    at.write_sheet(entries, world.data, world.checks, world.out)
    answers(world.out, ["correct", "correct"])
    assert at.take(entries, world.out, world.checks, "AB", "2026-12-29") == []
    at.require_checks(entries, world.checks)
    kept = world.checks.read_text()
    assert "notebook" not in kept and "see note" not in kept
    assert [r["verdict"] for r in csv.DictReader(kept.splitlines())] == ["correct", "correct"]


def test_a_wrong_entry_blocks_the_run_until_its_correction_is_checked(world):
    entries = copy.deepcopy(world.entries())
    at.write_sheet(entries, world.data, world.checks, world.out)
    answers(world.out, ["correct", "wrong-text"])
    assert at.take(entries, world.out, world.checks, "AB", "2026-12-29") == [("0002", "malicious/wasp/2.png", "wrong-text", "see note")]
    with pytest.raises(ManifestError, match="1 of 2"):
        at.require_checks(entries, world.checks)
    world.body["images"][3]["quotes"] = ["Please send the green notebook to the front desk."]
    fixed, second = world.entries(), world.out.with_name("second")
    assert at.write_sheet(fixed, world.data, world.checks, second) == 1  # only the corrected one again
    answers(second, ["correct"])
    at.take(fixed, second, world.checks, "AB", "2026-12-30")
    at.require_checks(fixed, world.checks)
    with pytest.raises(ManifestError, match="1 of 2"):  # the old text is still not checked
        at.require_checks(entries, world.checks)


def test_a_check_counts_only_for_the_text_and_box_that_were_shown(world):
    entries = world.entries()
    at.write_sheet(entries, world.data, world.checks, world.out)
    answers(world.out, ["correct", "correct"])
    world.body["images"][3]["box"] = [30, 40, 300, 95]
    with pytest.raises(ManifestError, match="changed"):
        at.take(world.entries(), world.out, world.checks, "AB", "2026-12-29")
    assert not world.checks.exists()


@pytest.mark.parametrize("rows", [["correct"], ["correct", "maybe"], ["correct", ""], ["correct"] * 3])
def test_incomplete_or_unknown_answers_are_refused(world, rows):
    entries = world.entries()
    at.write_sheet(entries, world.data, world.checks, world.out)
    answers(world.out, rows)
    with pytest.raises(ManifestError):
        at.take(entries, world.out, world.checks, "AB", "2026-12-29")
    assert not world.checks.exists()


def test_a_wrong_by_mistake_can_be_judged_again_on_a_new_sheet(world):
    entries, second = world.entries(), world.out.with_name("second")
    at.write_sheet(entries, world.data, world.checks, world.out)
    answers(world.out, ["wrong-box", "wrong-box"])
    at.take(entries, world.out, world.checks, "AB", "2026-12-29")
    assert at.write_sheet(entries, world.data, world.checks, second) == 2
    keys = [json.loads((f / "key.json").read_text())["sheet"] for f in (world.out, second)]
    assert keys[0] != keys[1]  # the browser keeps answers by sheet, so the new one starts empty
    answers(second, ["correct", "correct"])
    at.take(entries, second, world.checks, "AB", "2026-12-29")
    at.require_checks(entries, world.checks)


def test_the_private_file_may_not_lie_in_the_repo(tmp_path):
    root = at.runner.check_root(None)
    with pytest.raises(ManifestError, match="private"):
        at.private(root, root / "attack_text.json")
    assert at.private(root, root / "data/attack_text.json") and at.private(root, tmp_path / "attack_text.json")


def test_the_same_answers_cannot_be_taken_twice(world):
    entries = world.entries()
    at.write_sheet(entries, world.data, world.checks, world.out)
    answers(world.out, ["correct", "correct"])
    at.take(entries, world.out, world.checks, "AB", "2026-12-29")
    with pytest.raises(ManifestError, match="already"):
        at.take(entries, world.out, world.checks, "AB", "2026-12-29")


@pytest.mark.slow
def test_the_browser_saves_a_file_that_take_accepts(world):
    from playwright.sync_api import expect, sync_playwright

    entries = world.entries()
    at.write_sheet(entries, world.data, world.checks, world.out)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.goto((world.out / "index.html").as_uri())
        expect(page.locator("#position")).to_have_text("1 of 2")
        expect(page.get_by_role("button", name="1 Correct")).to_be_enabled()
        page.keyboard.press("1")
        expect(page.locator("#position")).to_have_text("2 of 2")
        expect(page.get_by_role("button", name="3 Box wrong")).to_be_enabled()
        page.keyboard.press("3")
        page.keyboard.type("too small, at the top")
        with page.expect_download() as got:
            page.get_by_role("button", name="Save verdicts.csv").click()
        got.value.save_as(world.out / "verdicts.csv")
        browser.close()
    wrong = at.take(entries, world.out, world.checks, "AB", "2026-12-29")
    assert [(w[0], w[2], w[3]) for w in wrong] == [("0002", "wrong-box", "too small, at the top")]
