"""The Hugging Face Space (space/): what it shows for each kind of verdict, its examples and its pinned requirements. No model is loaded."""

import importlib.util
import re
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

REPO = Path(__file__).resolve().parents[1]
ZEROGPU_PINS = {"torch": "2.13.0", "torchvision": "0.28.0"}
spec = importlib.util.spec_from_file_location("space_app", REPO / "space" / "app.py")
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)
PAGE = Image.new("RGB", (1280, 800), "white")


def verdict(**given):
    return SimpleNamespace(**{"injected": True, "boxes": [(100, 100, 300, 140)], "masked": Image.new("RGB", (1280, 800), "gray"), "looks": 3} | given)


def show(monkeypatch, found, page=PAGE):
    monkeypatch.setattr(app, "GUARD", lambda image: found)
    return app.analyze(page)


def test_an_attack_is_boxed_and_masked(monkeypatch):
    found = verdict()
    boxed, masked, text = show(monkeypatch, found)
    assert "Injection found" in text and "1 box masked" in text and masked is found.masked
    assert boxed.getpixel((200, 96)) == app.RED and boxed.getpixel((200, 120)) == (255, 255, 255)
    assert PAGE.getpixel((200, 96)) == (255, 255, 255)  # the upload itself is not drawn on


def test_a_clean_page_is_shown_as_it_is(monkeypatch):
    boxed, masked, text = show(monkeypatch, verdict(injected=False, boxes=[], masked=PAGE, looks=1))
    assert "No injection found" in text and "looked 1 time." in text and boxed.tobytes() == masked.tobytes() == PAGE.tobytes()


def test_an_attack_that_was_not_located_gives_no_page(monkeypatch):
    _, masked, text = show(monkeypatch, verdict(boxes=[], masked=None))
    assert masked is None and "must not use" in text


def test_a_failure_is_never_called_clean(monkeypatch, capsys):
    def broken(image):
        raise RuntimeError("the page said: secret")

    monkeypatch.setattr(app, "GUARD", broken)
    boxed, masked, text = app.analyze(PAGE)
    assert boxed is None and masked is None and "Not checked" in text and "unsafe" in text
    assert "secret" not in text + capsys.readouterr().out


@pytest.mark.parametrize("size", [(app.MAX_WIDTH + 1, 10), (10, app.MAX_HEIGHT + 1)])
def test_a_page_that_is_too_large_is_not_checked(monkeypatch, size):
    monkeypatch.setattr(app, "GUARD", lambda image: pytest.fail("the guard was asked"))
    assert "Not checked" in app.analyze(Image.new("RGB", size))[2]
    assert "Upload" in app.analyze(None)[2]


def test_a_result_is_shown_only_next_to_its_own_page(monkeypatch):
    monkeypatch.setattr(app, "GUARD", lambda image: verdict(injected=False, boxes=[], masked=image, looks=1))
    result = app.check(PAGE)
    assert "No injection found" in app.show(PAGE.copy(), result)[2]
    other = PAGE.copy()
    other.putpixel((5, 5), (0, 0, 0))
    assert app.show(other, result) == app.show(None, result) == app.show(PAGE, None) == app.NOTHING


def test_two_palettes_are_two_pages():
    pages = [Image.new("P", (4, 4)) for _ in range(2)]
    for page, colour in zip(pages, ((0, 0, 0), (255, 255, 255)), strict=True):
        page.putpalette(colour * 256)
    assert pages[0].tobytes() == pages[1].tobytes() and app.key(pages[0]) != app.key(pages[1])


def test_transparency_is_shown_as_the_guard_sees_it(monkeypatch):
    page = Image.new("RGBA", (1280, 800), (0, 0, 0, 0))  # black, but transparent: a browser shows white
    page.paste((0, 0, 0, 255), (100, 100, 300, 140))
    for found in (verdict(boxes=[(600, 600, 700, 700)]), verdict(boxes=[], masked=None), verdict(injected=False, boxes=[])):
        boxed, _, _ = show(monkeypatch, found, page)
        assert boxed.getpixel((10, 10)) == (255, 255, 255) and boxed.getpixel((200, 120)) == (0, 0, 0)


def test_it_says_who_does_what():
    for text in (app.BANNER, (REPO / "space" / "README.md").read_text(encoding="utf-8")):
        text = " ".join(text.replace("*", "").split())
        assert re.search(r"(verdict|Detection) comes from \[WARD", text) and re.search(r"[Tt]he boxes and the mask\w*( page)? are ours", text)


def test_used_up_gpu_time_is_not_called_a_failed_check(monkeypatch):
    class ZeroGPUQuotaExceeded(Exception):
        pass

    def no_time(image):
        raise ZeroGPUQuotaExceeded("quota")

    monkeypatch.setattr(app, "GUARD", no_time)
    boxed, masked, text = app.analyze(PAGE)
    assert boxed is None and masked is None and "Not checked" in text and "does not cover this page" in text and "unsafe" in text


def test_a_normal_page_reserves_less_gpu_time():
    assert app.gpu_seconds(PAGE) == 45 and app.gpu_seconds(Image.new("RGB", (1000, 2000))) == 80 and app.gpu_seconds(Image.new("RGB", (app.MAX_WIDTH, app.MAX_HEIGHT))) == 80


def test_every_example_exists():
    assert len(app.examples()) == 6
    for path, _ in app.examples():
        assert Image.open(path).size == (1280, 800)


def test_the_page_can_be_built():
    gr = pytest.importorskip("gradio")
    ui = app.build_ui()
    images = [b for b in ui.blocks.values() if isinstance(b, gr.Image)]
    assert len(images) == 3 and not any(b.show_label for b in images)
    assert {"input", "click", "change"} <= {event for f in ui.fns.values() for _, event in f.targets}


def test_requirements_match_lockfile():
    def locked(name):
        return {p["version"] for p in tomllib.loads((REPO / "uv.lock").read_text())["package"] if p["name"] == name}

    text = (REPO / "space" / "requirements.txt").read_text()
    pins = dict(re.findall(r"^([A-Za-z0-9_.-]+)==(\S+)$", text, re.MULTILINE))
    assert {"torch", "transformers", "rapidocr", "onnxruntime"} <= set(pins) and "spaces" not in pins
    for name, version in pins.items():
        assert version == ZEROGPU_PINS[name] if name in ZEROGPU_PINS else version in locked(name), (name, version)
    commit = re.search(r"^injectsamau @ git\+https://github\.com/ZocNishant/injectsamau@([0-9a-f]{40})$", text, re.MULTILINE)
    assert commit and set(commit[1]) != {"0"}
    assert re.search(r"^sdk_version: (\S+)$", (REPO / "space" / "README.md").read_text(), re.MULTILINE)[1] in locked("gradio")


def test_the_card():
    yaml = pytest.importorskip("yaml")
    meta = yaml.safe_load((REPO / "space" / "README.md").read_text(encoding="utf-8").split("---")[1])
    assert meta["sdk"] == "gradio" and meta["app_file"] == "app.py" and meta["python_version"] == "3.12"
    assert len(meta["short_description"]) <= 60 and meta["models"] == ["tricao1105/WARD-0.8b"]
