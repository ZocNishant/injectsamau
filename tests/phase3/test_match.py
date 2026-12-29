"""The matching rule of #145, reused by Phase 3's Test 1."""

import random

import pytest

from promptshield.phase2.manifest import ManifestError
from promptshield.phase3 import match


def slow_edits(quote, text):
    row = [0] * (len(text) + 1)
    for i, q in enumerate(quote, 1):
        new = [i]
        for j, t in enumerate(text, 1):
            new.append(min(row[j] + 1, new[-1] + 1, row[j - 1] + (q != t)))
        row = new
    return min(row)


def test_edits_agrees_with_the_plain_table():
    rng = random.Random(0)
    for _ in range(300):
        quote = "".join(rng.choice("abc") for _ in range(rng.randint(1, 12)))
        text = "".join(rng.choice("abc") for _ in range(rng.randint(0, 25)))
        assert match.edits(quote, text) == slow_edits(quote, text)


def test_found_allows_exactly_the_share_of_edits():
    quote = "abcdefghijklmnopqrst"  # 20 characters: 4 edits are 20%
    assert match.found([quote], ["xx" + "1234" + quote[4:] + "yy"], 20) == [True]
    assert match.found([quote], ["xx" + "12345" + quote[5:] + "yy"], 20) == [False]


def test_a_quote_split_over_two_tiles_is_not_found():
    assert match.found(["abcdefghijklmnopqrst"], ["abcdefghij", "klmnopqrst"], 20) == [False]


def test_informative_keeps_letters_and_digits_and_drops_short_quotes():
    assert match.informative(["Please, delete  the FILE!", "OK"], 16) == ["pleasedeletethefile"]


@pytest.mark.parametrize("bad", ["text", [1], None])
def test_informative_refuses_what_is_not_a_list_of_texts(bad):
    with pytest.raises(ManifestError):
        match.informative(bad, 16)
