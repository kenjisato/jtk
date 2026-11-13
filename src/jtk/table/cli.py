"""`jtk table pii drop / hash` コマンド。"""

import errno
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Optional

import typer

from jtk import crypto, keys, prompt
from jtk.errors import JtkError, exit_on_error
from jtk.guard import verify_guard
from jtk.table import Table, secure_io
from jtk.table.attach import ID_COLUMN
from jtk.table.io import read_table, sheet_warnings, write_table
from jtk.table.leaks import collect_needles, find_leaks
from jtk.table.pii import HashFill, Roles, plan_hash_fill, resolve_roles, transform
from jtk.table.settings import (
    PiiSettings,
    load_pii_settings,
    moved_original_path,
    output_path,
)

app = typer.Typer(help="Table tools", pretty_exceptions_enable=False)
pii_app = typer.Typer(help="Remove personal-data columns or replace them with hashes", pretty_exceptions_enable=False)
app.add_typer(pii_app, name="pii")

Input = Annotated[Path, typer.Argument(metavar="INPUT", help="Input table (.xlsx / .csv)")]
Config = Annotated[Optional[Path], typer.Option("--config", help="Settings file (TOML)")]
Out = Annotated[Optional[Path], typer.Option("--out", help="Output location")]
Preset = Annotated[Optional[str], typer.Option("--preset", help="Column preset (msforms)")]
Pii = Annotated[Optional[list[str]], typer.Option("--pii", help="Personal-data column to remove (repeatable)")]
Omit = Annotated[Optional[list[str]], typer.Option("--omit", help="Other column to remove (repeatable)")]
MoveOriginal = Annotated[Optional[Path], typer.Option("--move-original", help="Where to move the original")]
Force = Annotated[bool, typer.Option("--force", help="Overwrite an existing file")]
Encrypt = Annotated[
    bool, typer.Option("--encrypt", help="Make the output a password-protected .xlsx (you type the password at the prompt)")
]
Files = Annotated[
    Optional[str],
    typer.Option("--files", help="Column with the upload URLs. --out becomes a folder"),
]
FilesDir = Annotated[
    Optional[Path], typer.Option("--files-dir", help="Folder where the uploaded files are synced")
]
Prefix = Annotated[
    Optional[str], typer.Option("--prefix", help="File name prefix (e.g. 06-2)")
]
Interactive = Annotated[
    bool,
    typer.Option(
        "--interactive", "-i",
        help="Ask on screen for what --files is missing (column, folder, prefix, --out)",
    ),
]
IdColumn = Annotated[
    Optional[str],
    typer.Option("--id-column", help="Column with the numbers used in --files file names (default ID)"),
]


def _same(a: Path, b: Path) -> bool:
    return a.resolve() == b.resolve()


def _check_paths(
    inp: Path,
    out: Path,
    moved: Path | None,
    force: bool,
    keep_pii: bool = False,
    index: Path | None = None,
) -> None:
    """keep_pii（--keep-pii --encrypt）で --force があるときに限り、--out を入力と同じにできる。"""
    if not inp.is_file():
        raise JtkError(f"Input {inp.name} not found")
    if out.suffix.lower() != inp.suffix.lower():
        raise JtkError("--out must have the same extension as the input")
    if _same(out, inp):
        if not (keep_pii and force):
            hint = " Add --force to overwrite." if keep_pii else ""
            raise JtkError(f"--out is the same file as the input.{hint}")
        if moved is not None:
            raise JtkError("--move-original cannot be used when --out is the same as the input")
    if moved is not None:
        if _same(moved, inp):
            raise JtkError("--move-original is the same file as the input")
        if _same(moved, out):
            raise JtkError("--move-original is the same file as --out")
    if out.exists() and not force:
        raise JtkError(f"{out.name} already exists. Add --force to overwrite.")
    if moved is not None and moved.exists() and not force:
        raise JtkError(f"{moved.name} already exists. Add --force to overwrite.")
    if index is not None:
        if index.suffix.lower() not in (".xlsx", ".csv"):
            raise JtkError("--index must have the extension .xlsx or .csv")
        if _same(index, inp):
            raise JtkError("--index is the same file as the input")
        if _same(index, out):
            raise JtkError("--index is the same file as --out")
        if moved is not None and _same(index, moved):
            raise JtkError("--index is the same file as --move-original")
        if index.exists() and not force:
            raise JtkError(f"{index.name} already exists. Add --force to overwrite.")


def _make_parent(out: Path) -> None:
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise JtkError(f"Cannot create {out.parent.name}") from None


def _write_atomic(table, out: Path) -> None:
    _make_parent(out)
    tmp = out.parent / f".{out.stem}.jtk-tmp{out.suffix}"
    try:
        try:
            write_table(table, tmp)
        except JtkError:
            raise JtkError(f"Cannot write to {out.name}") from None
        os.replace(tmp, out)
    except JtkError:
        raise
    except OSError:
        raise JtkError(f"Cannot write to {out.name}") from None
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _discard(tmp: Path) -> None:
    """一時ファイルを消す。消せなければ、残った場所を知らせる。"""
    try:
        tmp.unlink(missing_ok=True)
    except OSError:
        raise JtkError(
            f"Could not delete the temporary file {tmp}. It contains personal data, so delete it by hand."
        ) from None


def _move_across_devices(inp: Path, moved: Path) -> None:
    """別のドライブへは複写してから消す。最後の 1 部は消さない。"""
    tmp = moved.parent / f".{moved.name}.jtk-tmp"
    try:
        shutil.copy2(inp, tmp)
        inp.unlink()
    except Exception:
        _discard(tmp)
        raise
    try:
        os.replace(tmp, moved)
        return
    except OSError:
        pass
    # 原本は消えている。戻せたと確かめられるまで tmp を消さない。
    try:
        size = tmp.stat().st_size
        shutil.copy2(tmp, inp)
        restored = inp.stat().st_size == size
    except Exception:
        restored = False
    if not restored:
        raise JtkError(
            "Could not move the original, and could not put it back. "
            f"The contents of the original are kept in the temporary file {tmp} (do not delete it). "
            "The output was deleted."
        ) from None
    _discard(tmp)
    raise OSError


def _move_original(inp: Path, moved: Path, out: Path) -> None:
    try:
        moved.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(inp, moved)
        except OSError as e:
            if e.errno != errno.EXDEV:
                raise
            _move_across_devices(inp, moved)
    except JtkError:
        out.unlink(missing_ok=True)
        raise
    except Exception:
        out.unlink(missing_ok=True)
        raise JtkError(
            "Could not move the original (check that it is not open in Excel or another program). "
            "The output was deleted."
        ) from None


def _confirm_keep_pii(out: Path) -> None:
    """--keep-pii の守り。端末か、フックで守られているか、ファイル名の打ち直し。"""
    prompt.require_tty()
    failures = verify_guard(out)
    if failures:
        raise JtkError("\n".join(["The output location is not protected by a Claude Code hook.", *failures]))
    if typer.prompt(f"To confirm, type the output file name {out.name} again") != out.name:
        raise JtkError("The file names do not match")


def _build_index(table: Table, fill: HashFill, roles: Roles, hash_column: str) -> Table:
    """ID を埋めた後の表から、--pii・--hash・--omit の列を消した一覧を作る。"""
    headers = list(table.headers)
    rows = [list(r) for r in table.rows]
    if fill.added:
        headers.append(hash_column)
        for r in rows:
            r.append("")
    position = {n: i for i, n in enumerate(table.row_numbers)}
    for number, value in fill.cells:
        rows[position[number]][fill.column] = value
    dropped = set(roles.pii + roles.omit + ([roles.hash] if roles.hash else []))
    keep = [i for i, name in enumerate(headers) if name not in dropped]
    return Table(
        [headers[i] for i in keep],
        [[r[i] for i in keep] for r in rows],
        list(table.row_numbers),
        table.sheet_title,
    )


def _check_index_leaks(index_table: Table, original: Table, roles: Roles, hash_column: str) -> None:
    """照合語は --pii と --hash の列だけ。--omit の列は含めない。"""
    leaks = find_leaks(index_table, collect_needles(original, roles), {hash_column})
    if leaks:
        lines = ["Personal data remains in the index. Neither the mapping table nor the index was written."]
        lines += [f"Row {lk.row} / column {lk.column} / {lk.kind}" for lk in leaks]
        lines.append("Fix the original, or remove that column with --pii or --omit.")
        raise JtkError("\n".join(lines))


def _keep_pii(
    inp: Path,
    out: Path,
    moved: Path | None,
    password: str,
    encrypted_input: bool,
    resolve: Callable[[list[str]], Roles],
    scope_key: bytes,
    hash_column: str,
    index: Path | None = None,
) -> tuple[Table, HashFill, bool, int | None]:
    """hash 列の空欄だけを埋め、ブックを保ったまま暗号化して書く。書いたかどうかも返す。

    書かないのは、埋める行が無く、入力と同じファイルへ書き、入力がすでに暗号化済みのときだけ。
    index があれば、検査がすべて済んでから対応表、その後に一覧を書く。一覧の行数も返す。
    """
    index_table = None
    table, workbook = secure_io.read_workbook(inp, password if encrypted_input else None)
    try:
        for w in sheet_warnings(workbook):
            typer.echo(w, err=True)
        roles = resolve(table.headers)
        if hash_column in roles.pii:
            raise JtkError(f"The hash column name {hash_column} is the same as a --pii column")
        fill = plan_hash_fill(table, roles.hash, hash_column, scope_key)
        if index is not None:
            index_table = _build_index(table, fill, roles, hash_column)
            _check_index_leaks(index_table, table, roles, hash_column)
        write = bool(fill.cells) or not (encrypted_input and _same(out, inp))
        if write:
            ws = workbook.worksheets[0]
            column = fill.column + 1
            if fill.added:
                header = ws.cell(row=1, column=column, value=hash_column)
                header.data_type = "s"
            for row, value in fill.cells:
                cell = ws.cell(row=row, column=column, value=value)
                cell.data_type = "s"
            _make_parent(out)
            secure_io.write_encrypted_workbook(workbook, out, password)
        if index_table is not None:
            _write_atomic(index_table, index)
    finally:
        workbook.close()
    if write and moved is not None:
        _move_original(inp, moved, out)
    return table, fill, write, (len(index_table.rows) if index_table is not None else None)


def _run(
    mode: str,
    inp: Path,
    config: Path | None,
    out: Path | None,
    preset: str | None,
    pii: list[str] | None,
    omit: list[str] | None,
    move_original: Path | None,
    force: bool,
    scope: str | None = None,
    hash_cols: list[str] | None = None,
    hash_column: str | None = None,
    keep_pii: bool = False,
    encrypt: bool = False,
    index: Path | None = None,
    files: str | None = None,
    files_dir: Path | None = None,
    prefix: str | None = None,
    id_column: str | None = None,
    interactive: bool = False,
) -> None:
    if files is not None or interactive:
        _run_files(
            mode, inp, config, out, preset, pii, omit, move_original, force, scope,
            hash_cols, hash_column, keep_pii, encrypt, index, files, files_dir, prefix,
            id_column,
        )
        return
    if files_dir is not None or prefix is not None or id_column is not None:
        raise JtkError("--files-dir, --prefix and --id-column must be used with --files")
    if index is not None and not keep_pii:
        raise JtkError("--index can be used only with --keep-pii")
    if keep_pii and not encrypt:
        raise JtkError(
            "--keep-pii requires --encrypt. If personal data is kept, the output must be encrypted"
        )
    settings = load_pii_settings(config) if config else PiiSettings()
    if out is None:
        if settings.out_dir is None:
            raise JtkError("--out or out_dir in the settings file is required")
        out = output_path(settings, inp)
    moved = move_original if move_original is not None else moved_original_path(settings, inp)
    preset = preset or settings.preset
    pii_cols = settings.pii + (pii or [])
    omit_cols = settings.omit + (omit or [])
    if mode == "hash":
        scope = scope or settings.scope
        if not scope:
            raise JtkError("--scope or scope in the settings file is required")
        hash_cols = hash_cols or ([settings.hash] if settings.hash else [])
        hash_column = hash_column or settings.hash_column or "hash"
    else:
        hash_cols = []
    if encrypt and (inp.suffix.lower() != ".xlsx" or out.suffix.lower() != ".xlsx"):
        raise JtkError("--encrypt can be used only with .xlsx")
    if keep_pii and omit_cols and index is None:
        raise JtkError("--keep-pii does not remove columns. --omit can be used only together with --index")

    _check_paths(inp, out, moved, force, keep_pii=keep_pii, index=index)
    if keep_pii:
        _confirm_keep_pii(out)
    elif encrypt:
        prompt.require_tty()

    scope_key = master = None
    if mode == "hash":
        master = keys.load_master_key()
        scope_key = crypto.derive_scope_key(master, scope)

    encrypted_input = inp.suffix.lower() == ".xlsx" and secure_io.is_encrypted(inp)
    password = None
    if encrypted_input:
        password = prompt.prompt_password()
    elif encrypt:
        password = prompt.prompt_password(confirm=True)

    def roles_for(headers):
        return resolve_roles(
            headers,
            mode=mode,
            preset=preset,
            hash_cols=hash_cols,
            pii=pii_cols,
            omit=omit_cols,
        )

    if keep_pii:
        table, fill, written, index_rows = _keep_pii(
            inp, out, moved, password, encrypted_input, roles_for, scope_key, hash_column, index
        )
        if written:
            typer.echo(f"Output: {out}")
            typer.echo("Encrypted: yes")
        else:
            typer.echo("Output: not rewritten (no rows to fill)")
        typer.echo(f"Rows: {len(table.rows)}")
        typer.echo(f"Filled: {len(fill.cells)}")
        typer.echo("Removed columns: none")
        if written and fill.added:
            typer.echo(f"Added column: {hash_column}")
        typer.echo(f"Scope: {scope}")
        typer.echo(f"Key fingerprint: {crypto.fingerprint(master)}")
        if index_rows is not None:
            typer.echo(f"Index: {index}")
            typer.echo(f"Index rows: {index_rows}")
            typer.echo("Index leak check: nothing found")
        typer.echo("Leak check: not done (--keep-pii)")
        if written and moved is not None:
            typer.echo(f"Original moved to: {moved}")
        if settings.source is not None:
            typer.echo(f"Settings file: {settings.source}")
        return

    if encrypted_input:
        table, warnings = secure_io.read_encrypted_table(inp, password)
    else:
        table, warnings = read_table(inp)
    for w in warnings:
        typer.echo(w, err=True)

    roles = roles_for(table.headers)
    result = transform(table, roles, scope_key=scope_key, hash_column=hash_column or "hash")

    needles = collect_needles(table, roles)
    skip = {hash_column or "hash"} if roles.hash else set()
    leaks = find_leaks(result, needles, skip)
    if leaks:
        lines = ["Personal data remains. Nothing was written."]
        lines += [f"Row {lk.row} / column {lk.column} / {lk.kind}" for lk in leaks]
        lines.append("Fix the original, or remove that column with --omit.")
        raise JtkError("\n".join(lines))

    if encrypt:
        _make_parent(out)
        secure_io.write_encrypted_xlsx(result, out, password)
    else:
        _write_atomic(result, out)
    if moved is not None:
        _move_original(inp, moved, out)

    removed = roles.pii + roles.omit
    typer.echo(f"Output: {out}")
    if encrypt:
        typer.echo("Encrypted: yes")
    typer.echo(f"Rows: {len(result.rows)}")
    typer.echo(f"Removed columns: {', '.join(removed) if removed else 'none'}")
    if mode == "hash":
        typer.echo(f"Added column: {hash_column}")
        typer.echo(f"Scope: {scope}")
        typer.echo(f"Key fingerprint: {crypto.fingerprint(master)}")
    typer.echo("Leak check: nothing found")
    if moved is not None:
        typer.echo(f"Original moved to: {moved}")
    if settings.source is not None:
        typer.echo(f"Settings file: {settings.source}")


def _run_files(
    mode, inp, config, out, preset, pii, omit, move_original, force, scope,
    hash_cols, hash_column, keep_pii, encrypt, index, files, files_dir, prefix, id_column,
) -> None:
    """--files の組み合わせを検査し、設定ファイルの既定値を足して files_cli に渡す。"""
    from jtk.table.files_cli import run_files  # files_cli がこのモジュールの _write_atomic を使う

    conflicts = [
        name
        for name, given in (
            ("--keep-pii", keep_pii),
            ("--encrypt", encrypt),
            ("--index", index is not None),
            ("--move-original", move_original is not None),
        )
        if given
    ]
    if conflicts:
        raise JtkError(f"--files cannot be used with {' / '.join(conflicts)}")
    missing = [
        name
        for name, value in (
            ("--files", files), ("--files-dir", files_dir), ("--prefix", prefix), ("--out", out),
        )
        if value is None
    ]
    ask = bool(missing) and prompt._stdin_isatty()
    if missing and not ask:
        raise JtkError(
            f"--files requires {' / '.join(missing)} (run it from a terminal and it will ask)"
        )
    # 打ち直せる 1 行は、設定ファイルの既定値を足す前の、打たれたものから作る
    base_args = _base_args(
        mode, inp, config, preset, pii, omit, force, scope, hash_cols, hash_column, id_column
    ) if ask else None
    # 設定ファイルの move_original_dir は使わない（原本には触らない）
    settings = load_pii_settings(config) if config else PiiSettings()
    if mode == "hash":
        scope = scope or settings.scope
        hash_cols = hash_cols or ([settings.hash] if settings.hash else [])
        hash_column = hash_column or settings.hash_column
    run_files(
        mode,
        inp,
        out,
        preset or settings.preset,
        settings.pii + (pii or []),
        settings.omit + (omit or []),
        force,
        files,
        files_dir,
        prefix,
        scope=scope,
        hash_cols=hash_cols,
        hash_column=hash_column,
        id_col=id_column if id_column is not None else ID_COLUMN,
        base_args=base_args,
    )


def _base_args(
    mode, inp, config, preset, pii, omit, force, scope, hash_cols, hash_column, id_column,
) -> list[str]:
    """コマンドラインで指定されたもの（--files などの 4 つを除く）を、打ち直せる形で並べる。"""
    args = ["jtk", "table", "pii", mode, str(inp)]
    for name, value in (
        ("--config", config), ("--preset", preset), ("--scope", scope),
        ("--hash-column", hash_column), ("--id-column", id_column),
    ):
        if value is not None:
            args += [name, str(value)]
    for name, values in (("--pii", pii), ("--omit", omit), ("--hash", hash_cols)):
        for v in values or []:
            args += [name, v]
    if force:
        args.append("--force")
    return args


@pii_app.command()
@exit_on_error
def drop(
    input: Input,
    config: Config = None,
    out: Out = None,
    preset: Preset = None,
    pii: Pii = None,
    omit: Omit = None,
    move_original: MoveOriginal = None,
    force: Force = False,
    encrypt: Encrypt = False,
    files: Files = None,
    files_dir: FilesDir = None,
    prefix: Prefix = None,
    id_column: IdColumn = None,
    interactive: Interactive = False,
):
    """Remove personal-data columns and write the result. No key is used."""
    _run(
        "drop", input, config, out, preset, pii, omit, move_original, force, encrypt=encrypt,
        files=files, files_dir=files_dir, prefix=prefix, id_column=id_column,
        interactive=interactive,
    )


@pii_app.command()
@exit_on_error
def hash(
    input: Input,
    config: Config = None,
    out: Out = None,
    preset: Preset = None,
    pii: Pii = None,
    omit: Omit = None,
    move_original: MoveOriginal = None,
    force: Force = False,
    scope: Annotated[Optional[str], typer.Option("--scope", help="Scope of the hash (e.g. 2026-fall/course-name)")] = None,
    hash_: Annotated[Optional[list[str]], typer.Option("--hash", help="Column to hash")] = None,
    hash_column: Annotated[Optional[str], typer.Option("--hash-column", help="Name of the hash column (default: hash)")] = None,
    keep_pii: Annotated[
        bool,
        typer.Option("--keep-pii", help="Keep personal-data columns and fill the empty cells of the hash column (requires --encrypt)"),
    ] = False,
    encrypt: Encrypt = False,
    index: Annotated[
        Optional[Path],
        typer.Option("--index", help="Output location of the ID index (only with --keep-pii; a table with the name columns removed)"),
    ] = None,
    files: Files = None,
    files_dir: FilesDir = None,
    prefix: Prefix = None,
    id_column: IdColumn = None,
    interactive: Interactive = False,
):
    """Replace the email column with a hash, remove personal-data columns and write the result."""
    _run(
        "hash", input, config, out, preset, pii, omit, move_original, force, scope, hash_,
        hash_column, keep_pii=keep_pii, encrypt=encrypt, index=index,
        files=files, files_dir=files_dir, prefix=prefix, id_column=id_column,
        interactive=interactive,
    )
