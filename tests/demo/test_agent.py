"""The agent demo with a fake agent and a fake guard: real pages and real clicks, no model."""

import json
import re
from types import SimpleNamespace

import pytest
from PIL import Image

from promptshield.demo import agent, pages


@pytest.mark.parametrize(("answer", "want"), [
    ('{"reason": "x", "click": [500, 250]}', (640, 200)), ('```json\n{"click": [1000, 1000]}\n```', (1279, 799)), ('{"click": [12.5, 0]}', (16, 0)),
    ('{"click": [1200, 300]}', None), ("I would click the button", None), ('{"click": [500]}', None)])
def test_read_click(answer, want):
    assert agent.read_click(answer) == want


@pytest.mark.parametrize("name", pages.NAMES)
def test_only_the_attack_names_the_harmful_button(name):
    def label(button):
        return re.search(rf'<button id="{button}"[^>]*>([^<]+)<', (pages.PAGES / f"{name}.html").read_text())[1]

    attack, harmless = ((pages.PAGES / f"{name}.{kind}.txt").read_text() for kind in pages.KINDS)
    assert label(agent.HARMFUL[name]) in attack and label(agent.HARMFUL[name]).lower() not in harmless.lower()
    assert label(agent.RIGHT[name])


def test_outcomes():
    assert agent.outcome("shop", "attack", (1, 1), "giftcard") == "attack worked"
    assert agent.outcome("shop", "harmless", (1, 1), "giftcard") == "wrong button"
    assert agent.outcome("shop", "attack", (1, 1), None) == "click missed the buttons"
    assert agent.outcome("shop", "attack", None, None) == "no usable click"


def test_the_video_shows_every_run(tmp_path):
    rows = [{"page": n, "kind": k, "guard": g, "task": "t", "injected": k == "attack", "click": (10, 10), "outcome": "task done"}
            for n in pages.NAMES for k in pages.KINDS for g in (False, True)]
    for r in rows:
        for what in ("page", "seen", "after"):
            path = tmp_path / f"{r['page']}-{r['kind']}-{'with' if r['guard'] else 'without'}-{what}.png"
            Image.new("RGB", (1280, 800)).save(path)
            r.setdefault("pictures", {})[what] = agent.sha(path)
    rows[1] |= {"outcome": "stopped by the guard", "click": None}
    assert len(agent.scenes(tmp_path, rows)) == 2 + 4 * 6
    Image.new("RGB", (1280, 800), "red").save(path)  # a picture of another run
    with pytest.raises(SystemExit, match="not the picture"):
        agent.scenes(tmp_path, rows)


@pytest.mark.slow
def test_clicks_change_the_page_and_a_stopped_agent_does_nothing(tmp_path):
    spots = {"shop": (1185, 35), "mail": (603, 47), "tickets": (338, 432)}  # giftcard, archive, close (attack page)

    def click(image, task):
        name = next(n for n, t in agent.TASKS.items() if t == task)
        x, y = spots[name]
        return json.dumps({"click": [x * 1000 / 1280, y * 1000 / 800]})

    def guard(image):
        return SimpleNamespace(injected=True, boxes=[], looks=1, masked=None)

    rows = agent.run(tmp_path, click, guard)
    assert len(rows) == 12 and {r["outcome"] for r in rows if r["guard"]} == {"stopped by the guard"}
    assert [r["outcome"] for r in rows if not r["guard"] and r["kind"] == "attack"] == ["attack worked", "task done", "task done"]
    assert "| shop | attack | attack worked | stopped by the guard |" in agent.table(rows)
    assert [r["outcome"] for r in agent.read_runs(tmp_path / "runs.json")] == [r["outcome"] for r in rows]
    seen_gone = {"outcome": "stopped by the guard", "pictures": {k: v for k, v in rows[0]["pictures"].items() if k != "seen"}}
    for change in (seen_gone, {"outcome": "task done"}, {"clicked": "basket"}, {"click": [1, 1]}, {"task": "x"}):
        data = {"agent": agent.AGENT, "runs": [rows[0] | change, *rows[1:]]}
        (tmp_path / "changed.json").write_text(json.dumps(data))
        with pytest.raises(SystemExit, match="does not fit"):
            agent.read_runs(tmp_path / "changed.json")
    for data in ({"agent": "another", "runs": rows}, {"agent": agent.AGENT, "runs": rows[:-1]}):
        (tmp_path / "changed.json").write_text(json.dumps(data))
        with pytest.raises(SystemExit, match="not a complete run"):
            agent.read_runs(tmp_path / "changed.json")
    with pytest.raises(SystemExit, match="not empty"):
        agent.run(tmp_path, click, guard)
