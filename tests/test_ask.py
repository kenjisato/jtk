"""足りないものを聞く道具。データはすべて架空。"""

from jtk.table import Table
from jtk.table.ask import command_line, guess_files_dir, url_columns

URL = (
    "https://example-my.sharepoint.com/personal/teacher_example_com/Documents/"
    "Apps/Microsoft%20Forms/06-2/Q2/%E6%9E%B6%E7%A9%BA.jpg"
)


def table(cells):
    return Table(["ID", "Q1", "Q2"], [[i + 1, "回答", c] for i, c in enumerate(cells)], [2, 3, 4])


def test_url_columns_needs_all_nonempty_cells_be_urls():
    assert url_columns(table([URL, None, URL])) == ["Q2"]
    assert url_columns(table([URL, "回答", URL])) == []
    assert url_columns(table([None, None, None])) == []


def test_guess_files_dir(tmp_path, monkeypatch):
    synced = tmp_path / "Apps" / "Microsoft Forms" / "06-2" / "Q2"
    synced.mkdir(parents=True)
    monkeypatch.setenv("OneDriveCommercial", str(tmp_path))
    assert guess_files_dir(table([None, URL, None]), "Q2") == synced


def test_guess_files_dir_none_when_missing_or_unsafe(tmp_path, monkeypatch):
    monkeypatch.setenv("OneDriveCommercial", str(tmp_path))
    assert guess_files_dir(table([URL]), "Q2") is None  # フォルダが無い
    (tmp_path / "x").mkdir()
    bad = "https://h/personal/u/Documents/x/../x/a.jpg"
    assert guess_files_dir(table([bad]), "Q2") is None
    monkeypatch.delenv("OneDriveCommercial")
    assert guess_files_dir(table([URL]), "Q2") is None


def test_command_line_quotes_for_powershell():
    line = command_line(["jtk", "table", "a b.xlsx", 'x"y', "$v", "06-2"])
    assert line == 'jtk table "a b.xlsx" "x`"y" "`$v" 06-2'
