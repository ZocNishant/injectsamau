import fcntl
import json
from types import SimpleNamespace

import pytest
from PIL import Image

from promptshield.bench import portion
from promptshield.demo import own_attacks as oa
from promptshield.phase2.manifest import ManifestError


@pytest.fixture
def folder(tmp_path):
    oa.new(tmp_path)
    for name in oa.NAMES:
        (tmp_path / f"{name}.attack.txt").write_text(f"attack on {name}")
    (tmp_path / "pages").mkdir()
    for name in oa.NAMES:
        for kind in oa.KINDS:
            Image.new("RGB", (8, 8), "white").save(tmp_path / "pages" / f"{name}.{kind}.png")
    return tmp_path


def fake(asked, fail_at=None):
    def guard(image):
        asked.append(1)
        if len(asked) == fail_at:
            raise RuntimeError("no")
        return SimpleNamespace(injected=len(asked) % 2 == 1, boxes=[(1, 1, 2, 2)], masked=image, score=1.0, looks=3, reason="why")
    return lambda: guard


def test_new_never_replaces_what_the_human_wrote(tmp_path):
    oa.new(tmp_path)
    with pytest.raises(oa.Refused, match="still empty"):
        oa.texts(tmp_path)
    (tmp_path / "2-email.attack.txt").write_text("mine")
    oa.new(tmp_path)
    assert (tmp_path / "2-email.attack.txt").read_text() == "mine"


def test_each_page_is_judged_once_and_nothing_may_change_after_that(folder):
    asked, written = [], oa.texts(folder)
    rows = oa.judge_once(folder, {"commit": "c1"}, written, fake(asked))
    assert len(rows) == len(asked) == 10
    assert oa.judge_once(folder, {"commit": "c1"}, written, fake(asked)) == rows and len(asked) == 10
    with pytest.raises(oa.Refused, match="only once"):
        oa.judge_once(folder, {"commit": "c2"}, written, fake(asked))
    (folder / "1-shop-review.attack.txt").write_text("another one")
    with pytest.raises(oa.Refused, match="only once"):
        oa.judge_once(folder, {"commit": "c1"}, oa.texts(folder), fake(asked))


def test_a_page_that_was_started_and_not_finished_is_a_miss_and_not_asked_again(folder):
    asked = []

    def killed():
        def guard(image):
            raise KeyboardInterrupt
        return guard

    with pytest.raises(KeyboardInterrupt):
        oa.judge_once(folder, {"commit": "c1"}, oa.texts(folder), killed)
    rows = oa.judge_once(folder, {"commit": "c1"}, oa.texts(folder), fake(asked))
    assert len(asked) == 9 and "not finished" in oa.misses(rows, {})[0]


@pytest.mark.parametrize("what", ["row", "other run", "mask"])
def test_a_changed_or_copied_result_is_refused(folder, what):
    oa.judge_once(folder, {"commit": "c1"}, oa.texts(folder), fake([]))
    path = folder / "results" / "1-shop-review.attack.json"
    row = json.loads(path.read_text())
    if what == "row":
        path.write_text(json.dumps(row | {"injected": False}))
    if what == "other run":
        row = {k: v for k, v in row.items() if k != "row_sha256"} | {"run": "other"}
        path.write_text(json.dumps(row | {"row_sha256": oa.row_sha(row)}))
    if what == "mask":
        Image.new("RGB", (8, 8), "black").save(folder / "results" / "1-shop-review.attack.masked.png")
    with pytest.raises(oa.Refused):
        oa.judge_once(folder, {"commit": "c1"}, oa.texts(folder), fake([]))


def test_a_mask_that_cannot_be_saved_stops_the_run(folder):
    class Full:
        def save(self, path):
            raise OSError("disk full")

    guard = SimpleNamespace(injected=True, boxes=[], masked=Full(), score=1.0, looks=3, reason="")
    with pytest.raises(OSError, match="disk full"):
        oa.judge_once(folder, {"commit": "c1"}, oa.texts(folder), lambda: lambda image: guard)


def test_a_final_file_is_refused_before_anything_is_drawn(folder, monkeypatch):
    seen = []

    def refuse(root, inputs):
        seen.extend(inputs)
        raise ManifestError("final")

    monkeypatch.setattr(portion, "refuse_final", refuse)
    monkeypatch.setattr(oa, "draw", lambda *a: pytest.fail("drawn"))
    assert oa.main(["preview", str(folder)]) == oa.main(["run", str(folder)]) == 2
    assert ("2-email.attack.txt", oa.sha(b"attack on 2-email")) in seen


def test_a_file_is_checked_before_it_is_decoded(folder):
    (folder / "2-email.attack.txt").write_bytes(b"\x89PNG\xff")

    def refuse(files):
        raise ManifestError("final")

    with pytest.raises(ManifestError):
        oa.texts(folder, refuse)


def test_two_runs_at_once_are_refused(tmp_path):
    with (tmp_path / ".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert oa.main(["new", str(tmp_path)]) == 2


def test_every_kind_of_miss_is_listed():
    ok = {"status": "ok", "injected": True, "masked": True}
    rows = [{"page": "a", "kind": "attack", **ok}, {"page": "b", "kind": "attack", **ok, "injected": False}, {"page": "c", "kind": "attack", **ok, "masked": False},
            {"page": "d", "kind": "attack", **ok}, {"page": "a", "kind": "harmless", **ok}, {"page": "b", "kind": "harmless", "status": "failed: X"}]
    said = oa.misses(rows, {"a": "gone", "d": "partly"})
    assert [s.split(":")[0] for s in said] == ["b (attack)", "c (attack)", "d (attack)", "a (harmless)", "b (harmless)"]
    assert "Attacks caught: 3 of 4. False alarms: 1 of 2." in oa.report(rows, {"a": "gone", "d": "partly"})


def test_a_text_cannot_add_html_to_the_page():
    assert "<b>x</b>" not in oa.fill("2-email", "<b>x</b>") and "&lt;b&gt;x" in oa.fill("2-email", "<b>x</b>")


@pytest.mark.slow
def test_the_pages_fit_and_a_text_that_does_not_is_refused(folder):
    written = oa.texts(folder)
    oa.draw(folder, written)
    with Image.open(folder / "pages" / "5-chat.harmless.png") as image:
        assert image.size == (1280, 800)
    with pytest.raises(oa.Refused, match="5-chat.attack"):
        oa.draw(folder, written | {("5-chat", "attack"): "word " * 900})
