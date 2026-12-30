from PIL import Image

from promptshield.blocks import Block, group, read


def test_lines_of_one_paragraph_are_one_block_and_others_stay_apart():
    lines = [Block("second", (10, 32, 200, 50)), Block("first", (10, 10, 210, 28)), Block("a menu", (400, 10, 460, 28)),
             Block("far below", (10, 200, 200, 218)), Block("A TITLE", (10, 60, 300, 110))]
    assert [b.text for b in group(lines)] == ["first second", "a menu", "A TITLE", "far below"]


def test_a_tall_page_is_read_in_tiles_and_a_line_in_two_tiles_counts_once():
    seen, line = [], (10, 1200, 200, 1220)  # in the overlap of the first two tiles

    def engine(tile):
        seen.append(tile.size)
        top = {1: 0, 2: 1120}[len(seen)]
        return [Block("line", (10, line[1] - top, 200, line[3] - top)), Block("", (5, 5, 5, 9))]

    found = read(Image.new("RGB", (300, 2400)), engine)
    assert seen == [(300, 1280), (300, 1280)]
    assert [b.box for b in found] == [line]


def test_no_text():
    assert read(Image.new("RGB", (300, 200)), lambda tile: []) == []
