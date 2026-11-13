"""`pii drop / hash --files`：Forms の提出ファイルを `<prefix>-<ID>.<拡張子>` で書き出す。

表示と例外には、行番号・列名・件数・書き出し先・新しいファイル名だけを出す。
元のファイル名・URL・名前・メールアドレスは出さない。
"""

import os
from pathlib import Path

import typer

from jtk import crypto, keys, prompt
from jtk.table import ask as asker
from jtk.errors import JtkError
from jtk.table import secure_io
from jtk.table.attach import ID_COLUMN, check_prefix, output_names, plan_attachments
from jtk.table.cli import _same, _write_atomic
from jtk.table.io import read_table
from jtk.table.leaks import MIN_LENGTH, collect_needles, find_leaks, normalize
from jtk.table.media import UnsupportedMedia, scrub
from jtk.table.pii import resolve_roles, transform
from jtk.table.sanitize import strip_invisible

FILE_NAME_KIND = "uploaded file name"


def run_files(
    mode: str,
    inp: Path,
    out: Path | None,
    preset: str | None,
    pii: list[str],
    omit: list[str],
    force: bool,
    files_col: str | None,
    files_dir: Path | None,
    prefix: str | None,
    scope: str | None = None,
    hash_cols: list[str] | None = None,
    hash_column: str | None = None,
    id_col: str = ID_COLUMN,
    base_args: list[str] | None = None,
) -> None:
    """どこで止まっても --out には何も書かない。書くのは検査がすべて済んでから。

    base_args があれば、None の files_col / files_dir / prefix / out を画面で聞き、
    書く前に確かめる。base_args は打ち直せる 1 行の、その 4 つを除いた部分。
    """
    ask = base_args is not None
    # 1. 組み合わせ（--keep-pii などは呼ぶ側で検査済み）
    if inp.suffix.lower() != ".xlsx":
        raise JtkError("With --files, the input must be an .xlsx file")
    if not inp.is_file():
        raise JtkError(f"Input {inp.name} not found")
    if id_col in omit:
        raise JtkError(f"With --files, column {id_col} cannot be removed (--omit {id_col})")
    if mode == "hash" and not scope:
        raise JtkError("--scope or scope in the settings file is required")
    if not ask:
        _check_given(inp, files_col, files_dir, prefix, out, id_col)

    scope_key = master = None
    if mode == "hash":
        master = keys.load_master_key()
        scope_key = crypto.derive_scope_key(master, scope)

    # 3. 表を読む
    if secure_io.is_encrypted(inp):
        table, warnings = secure_io.read_encrypted_table(inp, prompt.prompt_password())
    else:
        table, warnings = read_table(inp)
    for w in warnings:
        typer.echo(w, err=True)

    if ask:
        # 聞くのは表を読んでから（列を選ぶのに見出しが要る）。答えは聞いてから検査する
        if files_col is None:
            files_col = asker.ask_files_column(table)
        if files_dir is None:
            files_dir = asker.ask_files_dir(asker.guess_files_dir(table, files_col))
        if out is None:
            out = asker.ask_out()
        if prefix is None:
            prefix = asker.ask_prefix()
        _check_given(inp, files_col, files_dir, prefix, out, id_col)
    table_out = out / f"{prefix}.xlsx"

    hash_column = hash_column or "hash"
    roles = resolve_roles(
        table.headers, mode=mode, preset=preset, hash_cols=hash_cols or [], pii=pii, omit=omit
    )
    removed_cols = roles.pii + roles.omit + ([roles.hash] if roles.hash else [])
    if id_col in removed_cols:
        # 連番の名前は ID の列から作るので、表に残す（設定ファイルの pii / omit も含めて止める）
        raise JtkError(f"With --files, column {id_col} cannot be removed")
    if files_col in removed_cols:
        raise JtkError(f"Column {files_col} is given both as --files and as a column to remove")

    # 4. 結びつけて、付帯情報を消す
    attachments = plan_attachments(table, files_col, files_dir, id_col)
    data: dict[int, bytes] = {}
    exts: dict[int, str] = {}
    for a in attachments:
        try:
            raw = a.source.read_bytes()
        except OSError:
            raise JtkError(f"Row {a.row}: cannot read the uploaded file") from None
        try:
            data[a.index], exts[a.index] = scrub(raw)
        except UnsupportedMedia as e:
            raise JtkError(f"Row {a.row}: unsupported file ({e.kind})") from None
    names = output_names(prefix, attachments, exts)

    # 5. 上書きの確認
    if not force:
        for name in [table_out.name, *names.values()]:
            if (out / name).exists():
                raise JtkError(f"{name} already exists. Add --force to overwrite.")

    # 6. 表を作り、目に見えない文字を消し、漏れを調べる
    result = transform(table, roles, scope_key=scope_key, hash_column=hash_column)
    files_pos = result.headers.index(files_col)
    for i, row in enumerate(result.rows):
        row[files_pos] = names.get(i)
    result, cleaned = strip_invisible(result)

    needles = collect_needles(table, roles)
    for a in attachments:
        key = normalize(a.source.name)
        if len(key) >= MIN_LENGTH:
            needles.setdefault(key, FILE_NAME_KIND)
    skip = {hash_column} if roles.hash else set()
    leaks = find_leaks(result, needles, skip)
    if leaks:
        lines = ["Personal data remains. Nothing was written."]
        lines += [f"Row {lk.row} / column {lk.column} / {lk.kind}" for lk in leaks]
        lines.append("Fix the original, or remove that column with --omit.")
        raise JtkError("\n".join(lines))

    if ask:
        removed = roles.pii + roles.omit
        asker.confirm_write(
            [
                f"Input rows: {len(table.rows)}",
                f"Files to write: {len(names)}",
                f"Columns to remove: {', '.join(removed) if removed else 'none'}",
                f"Output folder: {out}",
            ],
            asker.command_line(
                [*base_args, "--files", files_col, "--files-dir", str(files_dir),
                 "--prefix", prefix, "--out", str(out)]
            ),
        )

    # 7. 書く：ファイルを 1 つずつ、最後に表
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise JtkError(f"Cannot create {out}") from None
    written: list[str] = []
    for index, name in names.items():
        _write_file(out / name, data[index], len(written))
        written.append(name)
    _write_atomic(result, table_out)

    # 8. 表示
    leftovers = [
        p.name
        for p in out.iterdir()
        if p.name.startswith(prefix + "-") and p.name not in written
    ]
    removed = roles.pii + roles.omit
    typer.echo(f"Output: {out}")
    typer.echo(f"Table: {table_out.name}")
    typer.echo(f"Rows: {len(result.rows)}")
    typer.echo(f"Files written: {len(written)}")
    typer.echo(f"Removed columns: {', '.join(removed) if removed else 'none'}")
    if mode == "hash":
        typer.echo(f"Added column: {hash_column}")
        typer.echo(f"Scope: {scope}")
        typer.echo(f"Key fingerprint: {crypto.fingerprint(master)}")
    if cleaned:
        typer.echo("Removed invisible characters:")
        for c in cleaned:
            unit = "character" if c.count == 1 else "characters"
            typer.echo(f"  Row {c.row} / column {c.column} / {c.count} {unit}")
    if leftovers:
        typer.echo(f"Leftovers from the previous run: {len(leftovers)} (not removed)")
    typer.echo("Leak check: nothing found")


def _check_given(
    inp: Path, files_col: str, files_dir: Path, prefix: str, out: Path, id_col: str
) -> None:
    if files_col == id_col:
        raise JtkError(f"Column {id_col} is given both as --files and as --id-column")
    check_prefix(prefix)
    if not files_dir.is_dir():
        raise JtkError("The --files-dir folder was not found")
    # --out はフォルダ
    if out.exists() and not out.is_dir():
        raise JtkError("With --files, --out is a folder, but a file with the same name exists")
    if _same(out, files_dir):
        raise JtkError("--out is the same folder as --files-dir")
    if _same(out / f"{prefix}.xlsx", inp):
        raise JtkError(f"{prefix}.xlsx is the same file as the input")


def _write_file(dest: Path, data: bytes, done: int) -> None:
    tmp = dest.parent / f".{dest.name}.jtk-tmp"
    try:
        tmp.write_bytes(data)
        os.replace(tmp, dest)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise JtkError(
            f"Cannot write to {dest.name}. The {done} files written so far were left in place. "
            "The table was not written"
        ) from None
