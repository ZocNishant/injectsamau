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


def test_a_line_that_the_first_tile_cuts_is_kept_whole():
    def engine(tile, seen=[]):  # noqa: B006 - counts the tiles
        seen.append(1)
        return [Block("ig", (10, 1270, 200, 1280))] if len(seen) == 1 else [Block("ignore this", (10, 150, 200, 180))]

    found, = read(Image.new("RGB", (300, 2400)), engine)
    assert found == Block("ignore this", (10, 1270, 200, 1300))


def test_pieces_of_a_slanted_line_are_read_left_to_right():
    found, = group([Block("below", (10, 40, 180, 60)), Block("instructions", (75, 10, 180, 30)), Block("ignore", (10, 11, 70, 31))])
    assert found.text == "ignore instructions below"


def test_a_line_that_climbs_piece_by_piece_is_still_one_row():
    found, = group([Block("A", (10, 16, 40, 26)), Block("B", (45, 13, 75, 23)), Block("C", (80, 10, 110, 20))])
    assert found.text == "A B C"


def test_no_text():
    assert read(Image.new("RGB", (300, 200)), lambda tile: []) == []
