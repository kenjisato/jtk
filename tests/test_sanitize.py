from datetime import datetime

from jtk.table import Table
from jtk.table.sanitize import Cleaned, strip_invisible


def table_with(*cells):
    return Table(
        headers=["Q%d" % (i + 1) for i in range(len(cells))],
        rows=[list(cells)],
        row_numbers=[2],
    )


def test_removes_zero_width_bidi_tag_and_control():
    s = "図\u200bは\u202e増加\U000E0041\U000E0042\x07です\n改行\tタブ"
    out, cleaned = strip_invisible(table_with(s))
    assert out.rows[0][0] == "図は増加です\n改行\tタブ"
    assert cleaned == [Cleaned(row=2, column="Q1", count=5)]


def test_crlf_survives():
    out, cleaned = strip_invisible(table_with("a\r\nb"))
    assert out.rows[0][0] == "a\r\nb"
    assert cleaned == []


def test_range_boundaries():
    removed = [
        "\u200b", "\u200d", "\u2060", "\u2064", "\ufeff", "\u202a", "\u202e",
        "\u2066", "\u2069", "\u200e", "\u200f", "\u061c", "\U000e0000",
        "\U000e007f", "\x00", "\x1f", "\x7f", "\x9f",
        "\u00ad", "\u034f", "\u180e", "\u206a", "\u206f", "\ufff9", "\ufffb",
        "\u115f", "\u1160", "\u3164", "\uffa0",
        "\ufe00", "\ufe0f", "\U000e0100", "\U000e01ef",
    ]
    for ch in removed:
        out, cleaned = strip_invisible(table_with("a" + ch + "b"))
        assert out.rows[0][0] == "ab", hex(ord(ch))
        assert cleaned[0].count == 1
    kept = ["\u200a", "\u2065", "\u00a0", "\u3000", "\U000e0080", "\u00ac", "\u2070",
            "\ufff8", "\ufffc", "\u1161", "\u3165", "\ufdff", "\ufe10", "\U000e00ff",
            "\U000e01f0"]
    for ch in kept:
        out, cleaned = strip_invisible(table_with("a" + ch + "b"))
        assert out.rows[0][0] == "a" + ch + "b", hex(ord(ch))
        assert cleaned == []


def test_visible_text_and_non_strings_untouched():
    dt = datetime(2026, 1, 2, 3, 4)
    cells = ["ＡＢＣ１２３\u3000全角", "😀🎉", 42, 3.5, dt, None]
    out, cleaned = strip_invisible(table_with(*cells))
    assert out.rows[0] == cells
    assert cleaned == []


def test_cleaned_per_cell_in_row_column_order_with_row_numbers():
    t = Table(
        headers=["A", "B"],
        rows=[["x\u200b", "y"], ["p\u200b\u200b", "q\x07"]],
        row_numbers=[5, 9],
    )
    out, cleaned = strip_invisible(t)
    assert cleaned == [
        Cleaned(row=5, column="A", count=1),
        Cleaned(row=9, column="A", count=2),
        Cleaned(row=9, column="B", count=1),
    ]
    assert out.headers == ["A", "B"]
    assert out.row_numbers == [5, 9]


def test_input_table_not_mutated():
    t = table_with("a\u200bb")
    out, _ = strip_invisible(t)
    assert t.rows[0][0] == "a\u200bb"
    assert out is not t
    assert out.rows is not t.rows
    assert out.rows[0] is not t.rows[0]
