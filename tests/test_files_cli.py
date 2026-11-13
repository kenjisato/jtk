"""`pii drop / hash --files`：Forms の提出ファイルを連番で書き出す。データはすべて架空。"""

import os
from datetime import datetime
from io import BytesIO
from urllib.parse import quote

import pytest
from openpyxl import load_workbook
from PIL import Image
from pypdf import PdfReader, PdfWriter
from typer.testing import CliRunner

from jtk import prompt
from jtk.cli import app
from jtk.table import Table, secure_io
from jtk.table.io import read_table

runner = CliRunner()
SCOPE = "2026後期/経済数学I"
HEADERS = ["ID", "開始時刻", "完了時刻", "メール", "名前", "Q1", "Q2"]
JPG = "架空_太郎.jpg"
PDF = "架空_次郎.pdf"
HEIC = "架空_花子.heic"
SECRETS = ("架空", "sharepoint", "example.com", ".heic")


def run(*args):
    return runner.invoke(app, ["table", "pii", *map(str, args)])


def url(name):
    return (
        "https://example-my.sharepoint.com/personal/teacher_example_com/Documents/"
        "Apps/Microsoft%20Forms/06-2/Q2/" + quote(name)
    )


def jpeg_bytes():
    img = Image.new("RGB", (8, 6), (200, 30, 30))
    exif = Image.Exif()
    exif[0x010F] = "架空カメラ"  # Make
    buf = BytesIO()
    img.save(buf, "JPEG", exif=exif)
    return buf.getvalue()


def pdf_bytes():
    w = PdfWriter()
    w.add_blank_page(72, 72)
    w.add_metadata({"/Author": "架空 次郎"})
    buf = BytesIO()
    w.write(buf)
    return buf.getvalue()


def rows(q1=("回答A", "回答B", "回答C"), q2=(JPG, None, PDF)):
    t = datetime(2026, 10, 1, 9, 0, 0)
    people = [
        (1, "taro@example.com", "架空 太郎"),
        (2, "hanako@example.com", "架空 花子"),
        (3, "jiro@example.com", "架空 次郎"),
    ]
    return [
        [i, t, t, mail, name, a, url(f) if f else None]
        for (i, mail, name), a, f in zip(people, q1, q2)
    ]


@pytest.fixture
def src(tmp_path):
    d = tmp_path / "sync"
    d.mkdir()
    (d / JPG).write_bytes(jpeg_bytes())
    (d / PDF).write_bytes(pdf_bytes())
    (d / HEIC).write_bytes(b"\x00\x00\x00\x18ftypheic" + b"\x00" * 32)
    return d


@pytest.fixture
def xlsx(forms_xlsx):
    def make(**kw):
        return forms_xlsx(rows=rows(**kw), headers=HEADERS)

    return make


def files_args(inp, src, out, mode="drop"):
    return (mode, inp, "--preset", "msforms", "--files", "Q2",
            "--files-dir", src, "--prefix", "06-2", "--out", out)


def all_cells(path):
    wb = load_workbook(path)
    try:
        return [c for row in wb.active.iter_rows(values_only=True) for c in row]
    finally:
        wb.close()


def assert_nothing_written(out):
    assert not out.exists() or list(out.iterdir()) == []


def assert_no_secrets(text):
    for s in SECRETS:
        assert s not in text


def test_writes_prefix_xlsx_and_numbered_files(xlsx, src, tmp_path):
    out = tmp_path / "out"
    r = run(*files_args(xlsx(), src, out))
    assert r.exit_code == 0, r.output
    assert sorted(p.name for p in out.iterdir()) == ["06-2-1.jpg", "06-2-3.pdf", "06-2.xlsx"]
    t = read_table(out / "06-2.xlsx")[0]
    assert "名前" not in t.headers and "メール" not in t.headers and "ID" in t.headers
    q2 = t.headers.index("Q2")
    assert t.rows[0][q2] == "06-2-1.jpg"
    assert t.rows[1][q2] in (None, "")
    assert t.rows[2][q2] == "06-2-3.pdf"
    assert_no_secrets(r.output)
    assert_no_secrets(" ".join(str(c) for c in all_cells(out / "06-2.xlsx")))
    assert "Files written: 2" in r.output
    # 撮影情報・文書情報が消えている
    with Image.open(out / "06-2-1.jpg") as img:
        assert len(img.getexif()) == 0
    assert PdfReader(out / "06-2-3.pdf").metadata is None


def test_originals_unchanged_bytewise(xlsx, src, tmp_path):
    inp = xlsx()
    before = {p: p.read_bytes() for p in [inp, *src.iterdir()]}
    r = run(*files_args(inp, src, tmp_path / "out"))
    assert r.exit_code == 0, r.output
    assert sorted(src.iterdir()) == sorted(p for p in before if p != inp)
    for p, data in before.items():
        assert p.read_bytes() == data


def test_hash_mode_adds_hash_column_keeps_numbered_names(master_key, xlsx, src, tmp_path):
    out = tmp_path / "out"
    r = run(*files_args(xlsx(), src, out, mode="hash"), "--scope", SCOPE)
    assert r.exit_code == 0, r.output
    t = read_table(out / "06-2.xlsx")[0]
    assert "hash" in t.headers and "メール" not in t.headers and "名前" not in t.headers
    assert all(len(r_[t.headers.index("hash")]) == 16 for r_ in t.rows)
    assert t.rows[0][t.headers.index("Q2")] == "06-2-1.jpg"
    assert sorted(p.name for p in out.iterdir()) == ["06-2-1.jpg", "06-2-3.pdf", "06-2.xlsx"]
    assert SCOPE in r.output and "Key fingerprint" in r.output
    assert_no_secrets(r.output)


def test_invisible_chars_reported(xlsx, src, tmp_path):
    out = tmp_path / "out"
    r = run(*files_args(xlsx(q1=("回答\u200bA", "回答B", "回答C")), src, out))
    assert r.exit_code == 0, r.output
    t = read_table(out / "06-2.xlsx")[0]
    assert t.rows[0][t.headers.index("Q1")] == "回答A"
    assert "row 2 / column Q1 / 1 characters" in r.output
    assert "\u200b" not in r.output


@pytest.mark.parametrize(
    "mode,extra",
    [
        ("drop", ["--encrypt"]),
        ("drop", ["--move-original", "MOVED"]),
        ("hash", ["--scope", SCOPE, "--keep-pii", "--encrypt"]),
        ("hash", ["--scope", SCOPE, "--index", "INDEX"]),
        ("drop", ["--omit", "ID"]),
        ("drop", ["--prefix", "06/2"]),
    ],
)
def test_conflicting_options_rejected(mode, extra, master_key, xlsx, src, tmp_path):
    inp = xlsx()
    out = tmp_path / "out"
    extra = [str(tmp_path / "x.xlsx") if e in ("MOVED", "INDEX") else e for e in extra]
    r = run(*files_args(inp, src, out, mode=mode), *extra)
    assert r.exit_code == 1, r.output
    assert_nothing_written(out)
    assert inp.exists() and not (tmp_path / "x.xlsx").exists()


def test_csv_input_rejected(forms_csv, src, tmp_path):
    out = tmp_path / "out"
    r = run(*files_args(forms_csv(), src, out))
    assert r.exit_code == 1
    assert ".xlsx" in r.output
    assert_nothing_written(out)


@pytest.mark.parametrize("missing", ["--files-dir", "--prefix", "--out"])
def test_files_needs_dir_prefix_out(missing, xlsx, src, tmp_path):
    out = tmp_path / "out"
    args = list(map(str, files_args(xlsx(), src, out)))
    i = args.index(missing)
    del args[i:i + 2]
    r = run(*args)
    assert r.exit_code == 1
    assert missing in r.output
    assert_nothing_written(out)


def test_files_dir_without_files_rejected(xlsx, src, tmp_path):
    r = run("drop", xlsx(), "--preset", "msforms", "--files-dir", src,
            "--out", tmp_path / "o.xlsx")
    assert r.exit_code == 1
    assert "--files" in r.output
    assert not (tmp_path / "o.xlsx").exists()


def test_out_existing_as_file_rejected(xlsx, src, tmp_path):
    out = tmp_path / "out"
    out.write_bytes(b"x")
    r = run(*files_args(xlsx(), src, out))
    assert r.exit_code == 1
    assert out.read_bytes() == b"x"


def test_out_same_as_files_dir_rejected(xlsx, src, tmp_path):
    before = sorted(p.name for p in src.iterdir())
    r = run(*files_args(xlsx(), src, src))
    assert r.exit_code == 1
    assert sorted(p.name for p in src.iterdir()) == before


def test_missing_file_writes_nothing(xlsx, src, tmp_path):
    (src / PDF).unlink()
    out = tmp_path / "out"
    r = run(*files_args(xlsx(), src, out))
    assert r.exit_code == 1
    assert "Row 4" in r.output
    assert_no_secrets(r.output)
    assert_nothing_written(out)


def test_heic_row_reported_writes_nothing(xlsx, src, tmp_path):
    out = tmp_path / "out"
    r = run(*files_args(xlsx(q2=(JPG, HEIC, PDF)), src, out))
    assert r.exit_code == 1
    assert "Row 3" in r.output and "HEIC" in r.output
    assert_no_secrets(r.output)
    assert_nothing_written(out)


def test_existing_numbered_file_needs_force(xlsx, src, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "06-2-1.jpg").write_bytes(b"old")
    r = run(*files_args(xlsx(), src, out))
    assert r.exit_code == 1
    assert "06-2-1.jpg" in r.output and "--force" in r.output
    assert sorted(p.name for p in out.iterdir()) == ["06-2-1.jpg"]
    assert (out / "06-2-1.jpg").read_bytes() == b"old"


def test_existing_prefix_xlsx_needs_force(xlsx, src, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "06-2.xlsx").write_bytes(b"old")
    r = run(*files_args(xlsx(), src, out))
    assert r.exit_code == 1
    assert "06-2.xlsx" in r.output
    assert sorted(p.name for p in out.iterdir()) == ["06-2.xlsx"]


def test_force_overwrites_and_reports_leftovers(xlsx, src, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "06-2-1.jpg").write_bytes(b"old")
    (out / "06-2-9.jpg").write_bytes(b"left")
    r = run(*files_args(xlsx(), src, out), "--force")
    assert r.exit_code == 0, r.output
    assert (out / "06-2-1.jpg").read_bytes() != b"old"
    assert (out / "06-2-9.jpg").read_bytes() == b"left"
    assert "Leftovers from the previous run: 1 (not removed)" in r.output


def test_no_leftover_line_when_none(xlsx, src, tmp_path):
    r = run(*files_args(xlsx(), src, tmp_path / "out"))
    assert r.exit_code == 0, r.output
    assert "Leftovers from the previous run" not in r.output


def test_leak_in_free_text_stops(xlsx, src, tmp_path):
    out = tmp_path / "out"
    r = run(*files_args(xlsx(q1=("架空 太郎です", "回答B", "回答C")), src, out))
    assert r.exit_code == 1
    assert "Personal data remains. Nothing was written." in r.output
    assert "Row 2 / column Q1" in r.output
    assert_no_secrets(r.output)
    assert_nothing_written(out)


def test_original_file_name_in_free_text_stops(xlsx, src, tmp_path):
    out = tmp_path / "out"
    r = run(*files_args(xlsx(q1=("回答A", f"{JPG} を見てください", "回答C")), src, out))
    assert r.exit_code == 1
    assert "Row 3 / column Q1" in r.output
    assert_no_secrets(r.output)
    assert_nothing_written(out)


def test_write_failure_removes_temp_and_reports(xlsx, src, tmp_path, monkeypatch):
    out = tmp_path / "out"
    real = os.replace

    def fake(s, d):
        if os.fspath(d).endswith("06-2-3.pdf"):
            raise PermissionError("locked")
        return real(s, d)

    monkeypatch.setattr(os, "replace", fake)
    r = run(*files_args(xlsx(), src, out))
    assert r.exit_code == 1
    assert "06-2-3.pdf" in r.output
    assert sorted(p.name for p in out.iterdir()) == ["06-2-1.jpg"]


def test_encrypted_input_is_read(src, tmp_path, monkeypatch):
    inp = tmp_path / "enc.xlsx"
    secure_io.write_encrypted_xlsx(Table(HEADERS, rows(), [2, 3, 4]), inp, "pw")
    before = inp.read_bytes()
    monkeypatch.setattr(prompt, "_stdin_isatty", lambda: True)
    monkeypatch.setattr(prompt.getpass, "getpass", lambda p="": "pw")
    out = tmp_path / "out"
    r = run(*files_args(inp, src, out))
    assert r.exit_code == 0, r.output
    assert sorted(p.name for p in out.iterdir()) == ["06-2-1.jpg", "06-2-3.pdf", "06-2.xlsx"]
    assert inp.read_bytes() == before


def write_config(path, body):
    path.write_text("[jtk.table.pii]\n" + body, encoding="utf-8")
    return path


def test_config_move_original_dir_is_ignored(xlsx, src, tmp_path):
    inp = xlsx()
    before = inp.read_bytes()
    config = write_config(tmp_path / "jtk.toml", 'move_original_dir = "moved"\n')
    out = tmp_path / "out"
    r = run(*files_args(inp, src, out), "--config", config)
    assert r.exit_code == 0, r.output
    assert inp.read_bytes() == before
    assert not (tmp_path / "moved").exists()
    assert (out / "06-2.xlsx").exists()


def test_config_hash_is_ignored_in_drop_mode(xlsx, src, tmp_path):
    config = write_config(
        tmp_path / "jtk.toml", f'hash = "メール"\nscope = "{SCOPE}"\nhash_column = "h"\n'
    )
    out = tmp_path / "out"
    r = run(*files_args(xlsx(), src, out), "--config", config)
    assert r.exit_code == 0, r.output
    t = read_table(out / "06-2.xlsx")[0]
    assert "メール" not in t.headers and "h" not in t.headers and "hash" not in t.headers


def test_config_scope_used_in_hash_mode(master_key, xlsx, src, tmp_path):
    config = write_config(tmp_path / "jtk.toml", f'scope = "{SCOPE}"\nhash_column = "h"\n')
    out = tmp_path / "out"
    r = run(*files_args(xlsx(), src, out, mode="hash"), "--config", config)
    assert r.exit_code == 0, r.output
    assert "h" in read_table(out / "06-2.xlsx")[0].headers and SCOPE in r.output


@pytest.mark.parametrize(
    "mode, extra, config_body",
    [
        ("drop", ["--pii", "ID"], None),
        ("drop", [], 'pii = ["ID"]\n'),
        ("drop", [], 'omit = ["ID"]\n'),
    ],
)
def test_id_column_must_stay(mode, extra, config_body, xlsx, src, tmp_path):
    args = []
    if config_body:
        args = ["--config", write_config(tmp_path / "jtk.toml", config_body)]
    out = tmp_path / "out"
    r = run(*files_args(xlsx(), src, out, mode=mode), *extra, *args)
    assert r.exit_code == 1, r.output
    assert "ID" in r.output
    assert_no_secrets(r.output)
    assert_nothing_written(out)


def test_id_column_as_hash_rejected(master_key, xlsx, src, tmp_path):
    out = tmp_path / "out"
    r = run("hash", xlsx(), "--hash", "ID", "--pii", "メール", "--pii", "名前",
            "--scope", SCOPE, "--files", "Q2", "--files-dir", src,
            "--prefix", "06-2", "--out", out)
    assert r.exit_code == 1, r.output
    assert "ID" in r.output
    assert_nothing_written(out)


@pytest.fixture
def numbered_xlsx(forms_xlsx):
    return forms_xlsx(rows=rows(), headers=["番号", *HEADERS[1:]])


def test_id_column_option_names_files(numbered_xlsx, src, tmp_path):
    out = tmp_path / "out"
    r = run(*files_args(numbered_xlsx, src, out), "--id-column", "番号")
    assert r.exit_code == 0, r.output
    assert sorted(p.name for p in out.iterdir()) == ["06-2-1.jpg", "06-2-3.pdf", "06-2.xlsx"]
    t = read_table(out / "06-2.xlsx")[0]
    assert "番号" in t.headers


def test_id_column_missing_names_column(numbered_xlsx, src, tmp_path):
    out = tmp_path / "out"
    r = run(*files_args(numbered_xlsx, src, out), "--id-column", "学籍")
    assert r.exit_code == 1, r.output
    assert "学籍" in r.output
    assert_nothing_written(out)


def test_id_column_without_files_rejected(numbered_xlsx, tmp_path):
    r = run("drop", numbered_xlsx, "--preset", "msforms", "--id-column", "番号",
            "--out", tmp_path / "o.xlsx")
    assert r.exit_code == 1
    assert "--id-column" in r.output
    assert not (tmp_path / "o.xlsx").exists()


@pytest.mark.parametrize(
    "extra",
    [["--omit", "番号"], ["--pii", "番号"], ["--files", "番号"]],
)
def test_chosen_id_column_must_stay(extra, numbered_xlsx, src, tmp_path):
    out = tmp_path / "out"
    r = run(*files_args(numbered_xlsx, src, out), "--id-column", "番号", *extra)
    assert r.exit_code == 1, r.output
    assert "番号" in r.output
    assert_no_secrets(r.output)
    assert_nothing_written(out)


# --- 足りないものを画面で聞く（-i / --interactive） ---


@pytest.fixture
def tty(monkeypatch):
    monkeypatch.setattr(prompt, "_stdin_isatty", lambda: True)
    monkeypatch.delenv("OneDriveCommercial", raising=False)


def run_input(text, *args):
    return runner.invoke(app, ["table", "pii", *map(str, args)], input=text)


def written(out):
    return sorted(p.name for p in out.iterdir())


def test_interactive_asks_everything(tty, xlsx, src, tmp_path):
    out = tmp_path / "out"
    # 列は Enter で URL の列（Q2）、同期フォルダ・書き出し先・prefix を入れ、y で書く
    r = run_input(f"\n{src}\n{out}\n06-2\ny\n", "drop", xlsx(), "--preset", "msforms", "-i")
    assert r.exit_code == 0, r.output
    assert written(out) == ["06-2-1.jpg", "06-2-3.pdf", "06-2.xlsx"]
    assert "--files Q2" in r.output  # 同じことをする 1 行のコマンド
    assert_no_secrets(r.output)


def test_interactive_guesses_files_dir_from_url(tty, monkeypatch, xlsx, src, tmp_path):
    od = tmp_path / "od"
    synced = od / "Apps" / "Microsoft Forms" / "06-2" / "Q2"
    synced.mkdir(parents=True)
    for p in src.iterdir():
        (synced / p.name).write_bytes(p.read_bytes())
    monkeypatch.setenv("OneDriveCommercial", str(od))
    out = tmp_path / "out"
    r = run_input(f"\n\n{out}\n06-2\ny\n", "drop", xlsx(), "--preset", "msforms", "-i")
    assert r.exit_code == 0, r.output
    assert written(out) == ["06-2-1.jpg", "06-2-3.pdf", "06-2.xlsx"]


def test_interactive_column_by_number(tty, xlsx, src, tmp_path):
    out = tmp_path / "out"
    r = run_input(f"7\n{src}\n{out}\n06-2\ny\n", "drop", xlsx(), "--preset", "msforms", "-i")
    assert r.exit_code == 0, r.output
    assert written(out) == ["06-2-1.jpg", "06-2-3.pdf", "06-2.xlsx"]


def test_interactive_declined_writes_nothing(tty, xlsx, src, tmp_path):
    out = tmp_path / "out"
    r = run_input(f"\n{src}\n{out}\n06-2\nn\n", "drop", xlsx(), "--preset", "msforms", "-i")
    assert r.exit_code == 1
    assert_nothing_written(out)


def test_interactive_reasks_bad_prefix_and_missing_dir(tty, xlsx, src, tmp_path):
    out = tmp_path / "out"
    text = f"\n{tmp_path / 'nowhere'}\n\"{src}\"\n{out}\na/b\n06-2\ny\n"
    r = run_input(text, "drop", xlsx(), "--preset", "msforms", "-i")
    assert r.exit_code == 0, r.output
    assert written(out) == ["06-2-1.jpg", "06-2-3.pdf", "06-2.xlsx"]


def test_only_missing_items_are_asked(tty, xlsx, src, tmp_path):
    out = tmp_path / "out"
    r = run_input(f"{out}\ny\n", "drop", xlsx(), "--preset", "msforms",
                  "--files", "Q2", "--files-dir", src, "--prefix", "06-2")
    assert r.exit_code == 0, r.output
    assert written(out) == ["06-2-1.jpg", "06-2-3.pdf", "06-2.xlsx"]


def test_nothing_asked_when_all_given(tty, xlsx, src, tmp_path):
    out = tmp_path / "out"
    r = run_input("", *files_args(xlsx(), src, out))
    assert r.exit_code == 0, r.output
    assert written(out) == ["06-2-1.jpg", "06-2-3.pdf", "06-2.xlsx"]


def test_interactive_without_tty_names_missing_options(xlsx, src, tmp_path):
    out = tmp_path / "out"
    r = run("drop", xlsx(), "--preset", "msforms", "-i")
    assert r.exit_code == 1
    for name in ("--files", "--files-dir", "--prefix", "--out"):
        assert name in r.output
    assert_nothing_written(out)
