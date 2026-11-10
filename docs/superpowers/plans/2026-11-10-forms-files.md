# Forms ファイル提出の書き出し Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `jtk table pii drop / hash` に `--files` / `--files-dir` / `--prefix` を足し、Forms の提出ファイルを連番の名前・情報を消した形で、名前を伏せた表と一緒にフォルダへ書き出す。

**Architecture:** 3 つの部品を足し、CLI の `_run` から `--files` のときだけ別の道（`_run_files`）に入る。`attach.py` が行とファイルを結びつけ、`media.py` がファイルの付帯情報を消したバイト列を作り、`sanitize.py` が表の目に見えない文字を消す。すべての検査とバイト列の用意が済んでから書く。

**Tech Stack:** Python 3.11+, typer, openpyxl, Pillow（新規）, pypdf（新規）, pytest

**Spec:** `docs/superpowers/specs/2026-11-10-forms-files-design.md`

## Global Constraints

- 表示と例外に出してよいのは、行番号・列名・件数だけ。名前・メールアドレス・元のファイル名・URL・消した文字の中身は出さない（`JtkError` の文にも入れない）
- テストは架空のデータだけ。実在の名前・メールアドレスを入れない
- 元の Excel と `--files-dir` のファイルは、読むだけでバイト単位で変えない
- 何かの検査で止まれば、`--out` には何も書かない
- 書き出し名：表 `<prefix>.xlsx`、ファイル `<prefix>-<ID>.<ext>`。`<ID>` は ID の最大値の桁数にゼロ詰め。`<ext>` は中身から判定した `jpg` / `png` / `pdf`（Claude の判断：拡張子ではなく中身で決める。小文字の要件も満たす）
- ID の列名は `ID`（Forms の英語版・日本語版とも同じ）
- 新しい依存は `Pillow` と `pypdf` の 2 つだけ（`pyproject.toml` の `dependencies`）

## Review Focus

1. URL にクエリやフラグメントが付いている（`…/a.jpg?web=1`）→ basename はクエリの前まで。Task 2 にテスト
2. ファイル名に空白・`+`・日本語（`%20`、`+` そのもの、`%E6…`）→ `urllib.parse.unquote`（`unquote_plus` ではない）で戻し、`+` は `+` のまま。Task 2 にテスト
3. 透明つき PNG（RGBA・パレット）や CMYK の JPEG → 書き直しで落ちない・色の形を変えない。Task 1 にテスト
4. パスワード付き・壊れた PDF、開けない画像 → その行番号を出して止まる（中身を推しはからない）。Task 1・Task 4 にテスト
5. `--force` なしで、書き出し先に `<prefix>.xlsx` は無いが `<prefix>-001.jpg` だけある → 止まる。Task 4 にテスト

---

### Task 1: ファイルの付帯情報を消す（`media.py`）

**Files:**
- Create: `src/jtk/table/media.py`
- Modify: `pyproject.toml`（`Pillow`, `pypdf` を足す）
- Test: `tests/test_media.py`

**Interfaces:**
- Produces:
  - `class UnsupportedMedia(JtkError)`（行番号は呼ぶ側が付ける。文には形式名だけ）
  - `def scrub(data: bytes) -> tuple[bytes, str]`：中身から形式を判定し、付帯情報を消したバイト列と拡張子（`"jpg"` / `"png"` / `"pdf"`）を返す。それ以外の形式・開けないもの・パスワード付き PDF は `UnsupportedMedia`

- [ ] **Step 1: 失敗するテストを書く**（画像・PDF はテストの中で Pillow / pypdf で作る）

```python
def test_jpeg_exif_removed_and_orientation_applied():
    # 縦 20 x 横 10 の JPEG に Orientation=6（90 度回転）、GPS、Make を付ける
    out, ext = scrub(jpeg_bytes)
    assert ext == "jpg"
    img = Image.open(BytesIO(out))
    assert not img.getexif()            # EXIF が空
    assert img.size == (20, 10)         # 向きが反映されている
    assert "exif" not in img.info and "xmp" not in img.info

def test_png_text_chunks_removed_icc_kept():
    # tEXt / iTXt / zTXt と ICC を付けた PNG
    img = Image.open(BytesIO(scrub(png_bytes)[0]))
    assert not img.text
    assert img.info.get("icc_profile") == icc

def test_png_rgba_and_palette_keep_mode():   # Review Focus 3
    for mode in ("RGBA", "P"):
        assert Image.open(BytesIO(scrub(png_of(mode))[0])).mode == mode

def test_cmyk_jpeg_ok():                     # Review Focus 3
    assert Image.open(BytesIO(scrub(cmyk_jpeg)[0])).mode == "CMYK"

def test_pdf_metadata_and_active_content_removed():
    # Info（/Author /Title）、XMP、/OpenAction の JavaScript、/Names /JavaScript、
    # /EmbeddedFiles、ページの /AA を付けた 1 ページの PDF
    out, ext = scrub(pdf_bytes)
    r = PdfReader(BytesIO(out))
    assert ext == "pdf" and len(r.pages) == 1
    assert not r.metadata                     # Info が空か無い
    root = r.trailer["/Root"]
    for key in ("/Metadata", "/OpenAction", "/AA", "/Names"):
        assert key not in root
    assert "/AA" not in r.pages[0]
    assert b"/JavaScript" not in out and b"/EmbeddedFile" not in out

def test_encrypted_pdf_rejected():           # Review Focus 4
    with pytest.raises(UnsupportedMedia): scrub(encrypted_pdf)

def test_heic_and_garbage_rejected():
    for data in (b"\x00\x00\x00\x18ftypheic" + b"\x00" * 32, b"not an image"):
        with pytest.raises(UnsupportedMedia): scrub(data)
```

- [ ] **Step 2: `uv run pytest tests/test_media.py -v` で失敗を確かめる**

- [ ] **Step 3: `scrub` を実装する**

画像は `ImageOps.exif_transpose` の後、`icc_profile` だけを渡して同じ形式で保存し直す（JPEG は `quality=95`）。PDF は `PdfWriter(clone_from=…)` ではなく、ページだけを新しい `PdfWriter` に足して書く（Info・XMP・Names・OpenAction を持ち込まないため）。各ページから `/AA` を除く。判定は先頭のバイト列（`%PDF-`、`\xff\xd8\xff`、`\x89PNG`）で行う。

- [ ] **Step 4: テストが通ることを確かめる**
- [ ] **Step 5: Commit** `feat: 提出ファイルの付帯情報を消す media.scrub`

---

### Task 2: 行とファイルの結びつけ（`attach.py`）

**Files:**
- Create: `src/jtk/table/attach.py`
- Test: `tests/test_attach.py`

**Interfaces:**
- Consumes: `Table`（`src/jtk/table/__init__.py`）
- Produces:
  - `@dataclass class Attachment: index: int; row: int; source: Path; number: str`（`index` は `table.rows` の位置、`row` は Excel の行番号、`number` はゼロ詰めした ID）
  - `def check_prefix(prefix: str) -> None`：`/ \ : * ? " < > |`、制御文字、空、末尾の `.` や空白で `JtkError`
  - `def basename_from_url(url: str) -> str`
  - `def plan_attachments(table: Table, files_col: str, files_dir: Path) -> list[Attachment]`
  - `def output_names(prefix: str, attachments: list[Attachment], exts: dict[int, str]) -> dict[int, str]`（`index` → `"<prefix>-<number>.<ext>"`）

- [ ] **Step 1: 失敗するテストを書く**

```python
def test_basename_decodes_and_drops_query():            # Review Focus 1, 2
    u = "https://x.sharepoint.com/personal/p/Documents/Apps/Microsoft%20Forms/F/Q/%E5%9B%B3%201+a_%E6%9E%B6%E7%A9%BA.jpg?web=1#x"
    assert basename_from_url(u) == "図 1+a_架空.jpg"

def test_plan_matches_flat_dir_and_pads(tmp_path):
    # ID 1, 2, 10（最大 10 → 2 桁）。ID 2 は提出なし（空セル）
    plans = plan_attachments(table, "Q2", tmp_path)
    assert [(p.row, p.number, p.source.name) for p in plans] == [(2, "01", "a_架空.jpg"), (4, "10", "c.png")]

def test_subdirectory_not_searched(tmp_path):           # 直下だけ
    (tmp_path / "sub").mkdir(); (tmp_path / "sub" / "a.jpg").write_bytes(b"x")
    with pytest.raises(JtkError, match="行 2"): plan_attachments(t, "Q2", tmp_path)

def test_missing_file_message_has_row_only(tmp_path):
    with pytest.raises(JtkError) as e: plan_attachments(t, "Q2", tmp_path)
    assert "行 2" in str(e.value) and "架空" not in str(e.value) and "http" not in str(e.value)

def test_two_urls_in_cell_rejected():                   # ";" と改行の両方
def test_id_blank_noninteger_duplicate_rejected():      # 3 通り、それぞれ行番号が文に入る
def test_files_column_or_id_column_missing():           # 列名だけが文に入る
def test_check_prefix_rejects_bad_chars():              # "a/b", "a\\b", "a:b", "", "a."
```

- [ ] **Step 2: 失敗を確かめる**
- [ ] **Step 3: 実装する**

URL は `urllib.parse.urlsplit(url).path` の最後の `/` の後を `unquote` する。ID は `int` か、整数値の `float` を受け付ける。桁数は提出の無い行も含めた ID の最大値で決める。ファイルの探索は `files_dir / name` の `is_file()` だけ（`iterdir` や `rglob` はしない）。

- [ ] **Step 4: 通ることを確かめる**
- [ ] **Step 5: Commit** `feat: Forms の URL から提出ファイルを結びつける attach`

---

### Task 3: 目に見えない文字を消す（`sanitize.py`）

**Files:**
- Create: `src/jtk/table/sanitize.py`
- Test: `tests/test_sanitize.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class Cleaned: row: int; column: str; count: int`
  - `def strip_invisible(table: Table) -> tuple[Table, list[Cleaned]]`：文字列のセルだけを対象に、新しい `Table` を返す（入力は変えない）

消す文字（仕様どおり）：U+200B〜U+200D、U+2060〜U+2064、U+FEFF、U+202A〜U+202E、U+2066〜U+2069、U+200E、U+200F、U+061C、U+E0000〜U+E007F、`\n` `\t` 以外の C0 制御文字（U+0000〜U+001F）と U+007F〜U+009F。正規化はしない。

- [ ] **Step 1: 失敗するテストを書く**

```python
def test_removes_zero_width_bidi_tag_and_control():
    s = "図​は‮増加\U000E0041\U000E0042\x07です\n改行\tタブ"
    out, cleaned = strip_invisible(table_with(s))
    assert out.rows[0][0] == "図は増加です\n改行\tタブ"
    assert cleaned == [Cleaned(row=2, column="Q1", count=5)]

def test_visible_text_and_non_strings_untouched():
    # 全角英数・絵文字（ZWJ を含まないもの）・数値・日時は同じまま、cleaned は空
def test_input_table_not_mutated():
```

- [ ] **Step 2: 失敗を確かめる**
- [ ] **Step 3: 実装する**（`str.translate` か、上の範囲を並べた正規表現 1 本）
- [ ] **Step 4: 通ることを確かめる**
- [ ] **Step 5: Commit** `feat: 表から目に見えない文字を消す sanitize`

---

### Task 4: CLI につなぐ（`--files` / `--files-dir` / `--prefix`）と README

**Files:**
- Modify: `src/jtk/table/cli.py`（オプション 3 つを `drop` と `hash` に足し、`_run` の頭で `--files` のときに `_run_files` へ分ける）
- Modify: `README.md`（`pii drop` の節に「Forms の提出ファイル（`--files`）」を足す。限界も書く）
- Test: `tests/test_files_cli.py`
- Modify: `tests/conftest.py`（Forms の表に画像の列 `Q2` を持つ fixture を足す。既存の `forms_xlsx` に `headers` 引数を足す形でよい）

**Interfaces:**
- Consumes: Task 1 `scrub`, `UnsupportedMedia`; Task 2 `check_prefix`, `plan_attachments`, `output_names`; Task 3 `strip_invisible`; 既存の `resolve_roles`, `transform`, `collect_needles`, `find_leaks`, `_write_atomic`
- Produces: `def _run_files(mode, inp, out, preset, pii, omit, force, files_col, files_dir, prefix, scope=None, hash_cols=None, hash_column=None) -> None`

`_run_files` の順番（どこで止まっても `--out` には何も書かない）：

1. 組み合わせの検査：`--files-dir`・`--prefix`・`--out` が揃っているか。`--keep-pii`・`--encrypt`・`--index`・`--move-original` があれば止まる。入力が `.xlsx` でなければ止まる。`--omit ID` は止まる。`check_prefix`
2. `--out` をフォルダとして扱う。ファイルとして存在すれば止まる
3. 表を読む（パスワード付きなら今と同じく画面で聞く）
4. `plan_attachments` → 各ファイルを読んで `scrub`（`UnsupportedMedia` は `行 N: <形式名> は扱えません` にして止まる）
5. `<prefix>.xlsx` と書き出す予定のファイルのどれかが存在し、`--force` が無ければ止まる
6. `transform` → `--files` の列を新しい名前に置き換え（提出なしは空のまま）→ `strip_invisible` → 漏れの検査（今と同じ文面）
7. 書く：ファイルを 1 つずつ `os.replace` で、最後に `<prefix>.xlsx` を `_write_atomic` で
8. 表示：出力フォルダ、行数、書き出したファイルの件数、削除した列、（hash なら）スコープ・鍵の指紋、目に見えない文字を消した `行 N / 列 C / M 文字`、今回書かなかった `<prefix>-*` の件数（あれば「前回の残り N 件（消していません）」）、漏れの検査の結果

- [ ] **Step 1: 失敗するテストを書く**（ファイル名・URL・名前はすべて架空。`--files-dir` には `架空_太郎.jpg` のような名前入りのファイルを置く）

```python
def test_writes_prefix_xlsx_and_numbered_files(tmp_path, ...):
    r = run("pii", "drop", str(xlsx), "--preset", "msforms", "--files", "Q2",
            "--files-dir", str(src), "--prefix", "06-2", "--out", str(out))
    assert r.exit_code == 0
    assert sorted(p.name for p in out.iterdir()) == ["06-2-1.jpg", "06-2-3.pdf", "06-2.xlsx"]  # ID 最大 3 → 1 桁
    t = read_table(out / "06-2.xlsx")[0]
    assert "名前" not in t.headers and "メール" not in t.headers and "ID" in t.headers
    assert t.rows[0][t.headers.index("Q2")] == "06-2-1.jpg"
    assert t.rows[1][t.headers.index("Q2")] in (None, "")       # 提出なし
    assert "架空" not in r.output and "sharepoint" not in r.output

def test_originals_unchanged_bytewise(...):        # 入力の xlsx と src の全ファイルの bytes が実行前後で同じ
def test_hash_mode_adds_hash_column_keeps_numbered_names(master_key, ...):
def test_invisible_chars_reported(...):            # 自由記述に ​ を入れる → 出力から消え、"行 2 / 列 Q1" が出る
def test_conflicting_options_rejected(...):        # --encrypt / --index / --move-original / --keep-pii（hash）/ CSV 入力 / --omit ID、どれも out に何も無い
def test_missing_file_writes_nothing(...):         # out フォルダが空か存在しない
def test_heic_row_reported_writes_nothing(...):    # "行 3" が出る
def test_existing_numbered_file_needs_force(...):  # Review Focus 5
def test_force_overwrites_and_reports_leftovers(...):   # 前回の 06-2-9.jpg は消えず、「前回の残り 1 件」
def test_leak_in_free_text_stops(...):             # 自由記述に名前 → 今と同じ漏れの文面、何も書かない
```

- [ ] **Step 2: 失敗を確かめる**
- [ ] **Step 3: 実装する**（上の順番どおり。`_check_paths` は使わない）
- [ ] **Step 4: `uv run pytest -q` で全体が通ることを確かめる**
- [ ] **Step 5: README を書く**（使い方の例 1 つ、オプション表、書き出すもの、消す情報、組み合わせられないオプション、限界：画像・ページの中の名前とプロンプトインジェクションの文は消せない）
- [ ] **Step 6: Commit** `feat: pii drop / hash に --files を足し、Forms の提出ファイルを連番で書き出す`
