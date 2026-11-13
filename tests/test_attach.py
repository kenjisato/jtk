import pytest

from jtk.errors import JtkError
from jtk.table import Table
from jtk.table.attach import (
    basename_from_url,
    check_prefix,
    output_names,
    plan_attachments,
)

BASE = "https://x.sharepoint.com/personal/p/Documents/Apps/Microsoft%20Forms/F/Q/"


def make(rows, headers=("ID", "Q2")):
    return Table(list(headers), [list(r) for r in rows], list(range(2, 2 + len(rows))))


def put(tmp_path, *names):
    for n in names:
        (tmp_path / n).write_bytes(b"x")


def test_basename_decodes_and_drops_query():
    u = BASE + "%E5%9B%B3%201+a_%E6%9E%B6%E7%A9%BA.jpg?web=1#x"
    assert basename_from_url(u) == "図 1+a_架空.jpg"


def test_plan_matches_flat_dir_and_pads(tmp_path):
    put(tmp_path, "a_架空.jpg", "c.png")
    t = make([(1, BASE + "a_%E6%9E%B6%E7%A9%BA.jpg"), (2, ""), (10.0, BASE + "c.png")])
    plans = plan_attachments(t, "Q2", tmp_path)
    assert [(p.index, p.row, p.number, p.source.name) for p in plans] == [
        (0, 2, "01", "a_架空.jpg"),
        (2, 4, "10", "c.png"),
    ]


def test_string_ids_from_csv_accepted(tmp_path):
    put(tmp_path, "a.jpg")
    t = make([("3", BASE + "a.jpg")])
    assert plan_attachments(t, "Q2", tmp_path)[0].number == "3"


def test_subdirectory_not_searched(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.jpg").write_bytes(b"x")
    with pytest.raises(JtkError, match="Row 2"):
        plan_attachments(make([(1, BASE + "a.jpg")]), "Q2", tmp_path)


def test_missing_file_message_has_row_only(tmp_path):
    t = make([(1, BASE + "%E6%9E%B6%E7%A9%BA.jpg")])
    with pytest.raises(JtkError) as e:
        plan_attachments(t, "Q2", tmp_path)
    msg = str(e.value)
    assert "Row 2" in msg and "架空" not in msg and "http" not in msg


@pytest.mark.parametrize("sep", [";", "\n"])
def test_two_urls_in_cell_rejected(tmp_path, sep):
    put(tmp_path, "a.jpg", "b.jpg")
    t = make([(1, BASE + "a.jpg" + sep + BASE + "b.jpg")])
    with pytest.raises(JtkError) as e:
        plan_attachments(t, "Q2", tmp_path)
    assert "Row 2" in str(e.value) and "http" not in str(e.value)


@pytest.mark.parametrize("bad", ["../a.jpg", "..%2Fa.jpg", "x%5Ca.jpg", "%2E%2E", "%2E", "", "C%3Afoo.jpg", "%3A"])
def test_unsafe_basename_rejected(tmp_path, bad):
    t = make([(1, BASE + bad if bad else BASE)])
    with pytest.raises(JtkError) as e:
        plan_attachments(t, "Q2", tmp_path)
    assert "Row 2" in str(e.value) and "http" not in str(e.value)


@pytest.mark.parametrize(
    "ids,row",
    [([None], 2), ([""], 2), (["abc"], 2), ([1.5], 2), ([True], 2), ([1, 1], 3)],
)
def test_id_blank_noninteger_duplicate_rejected(tmp_path, ids, row):
    put(tmp_path, "a.jpg")
    t = make([(i, BASE + "a.jpg") for i in ids])
    with pytest.raises(JtkError, match=f"Row {row}"):
        plan_attachments(t, "Q2", tmp_path)


def test_files_column_or_id_column_missing(tmp_path):
    t = make([(1, BASE + "a.jpg")])
    with pytest.raises(JtkError, match="Zzz"):
        plan_attachments(t, "Zzz", tmp_path)
    t2 = make([(1, BASE + "a.jpg")], headers=("番号", "Q2"))
    with pytest.raises(JtkError, match="ID"):
        plan_attachments(t2, "Q2", tmp_path)


def test_id_column_can_be_chosen(tmp_path):
    put(tmp_path, "a.jpg")
    t = make([(7, BASE + "a.jpg")], headers=("番号", "Q2"))
    assert plan_attachments(t, "Q2", tmp_path, id_col="番号")[0].number == "7"
    with pytest.raises(JtkError, match="学籍"):
        plan_attachments(t, "Q2", tmp_path, id_col="学籍")
    bad = make([("x", BASE + "a.jpg")], headers=("番号", "Q2"))
    with pytest.raises(JtkError, match="Row 2: 番号 is not an integer"):
        plan_attachments(bad, "Q2", tmp_path, id_col="番号")


@pytest.mark.parametrize("p", ["a/b", "a\\b", "a:b", "", "a.", "a ", "a\x01", 'a"b', "a|b"])
def test_check_prefix_rejects_bad_chars(p):
    with pytest.raises(JtkError):
        check_prefix(p)


def test_check_prefix_accepts_plain():
    check_prefix("提出-課題1")


def test_output_names(tmp_path):
    put(tmp_path, "a.jpg", "c.png")
    t = make([(1, BASE + "a.jpg"), (2, ""), (10, BASE + "c.png")])
    plans = plan_attachments(t, "Q2", tmp_path)
    assert output_names("p", plans, {0: "jpg", 2: "png"}) == {0: "p-01.jpg", 2: "p-10.png"}


def test_check_prefix_rejects_real_backslash():
    with pytest.raises(JtkError):
        check_prefix("a" + chr(92) + "b")
