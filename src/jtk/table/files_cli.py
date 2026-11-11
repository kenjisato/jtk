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

FILE_NAME_KIND = "提出ファイルの名前"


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
        raise JtkError("--files のときの入力は .xlsx だけです")
    if not inp.is_file():
        raise JtkError(f"入力 {inp.name} が見つかりません")
    if id_col in omit:
        raise JtkError(f"--files のときは {id_col} の列を消せません（--omit {id_col}）")
    if mode == "hash" and not scope:
        raise JtkError("--scope か、設定ファイルの scope が要ります")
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
        raise JtkError(f"--files のときは {id_col} の列を消せません")
    if files_col in removed_cols:
        raise JtkError(f"列 {files_col} は --files と、消す列の両方に指定されています")

    # 4. 結びつけて、付帯情報を消す
    attachments = plan_attachments(table, files_col, files_dir, id_col)
    data: dict[int, bytes] = {}
    exts: dict[int, str] = {}
    for a in attachments:
        try:
            raw = a.source.read_bytes()
        except OSError:
            raise JtkError(f"行 {a.row}: 提出ファイルを読めません") from None
        try:
            data[a.index], exts[a.index] = scrub(raw)
        except UnsupportedMedia as e:
            raise JtkError(f"行 {a.row}: {e.kind} は扱えません") from None
    names = output_names(prefix, attachments, exts)

    # 5. 上書きの確認
    if not force:
        for name in [table_out.name, *names.values()]:
            if (out / name).exists():
                raise JtkError(f"{name} がすでにあります。上書きするなら --force を付けてください")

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
        lines = ["個人情報が残っています。何も書き出していません。"]
        lines += [f"行 {lk.row} / 列 {lk.column} / {lk.kind}" for lk in leaks]
        lines.append("原本を直すか、その列を --omit で消してください。")
        raise JtkError("\n".join(lines))

    if ask:
        removed = roles.pii + roles.omit
        asker.confirm_write(
            [
                f"入力の行数: {len(table.rows)}",
                f"書き出すファイル: {len(names)} 件",
                f"消す列: {', '.join(removed) if removed else 'なし'}",
                f"書き出し先: {out}",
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
        raise JtkError(f"{out} を作れません") from None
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
    typer.echo(f"出力: {out}")
    typer.echo(f"表: {table_out.name}")
    typer.echo(f"行数: {len(result.rows)}")
    typer.echo(f"書き出したファイル: {len(written)} 件")
    typer.echo(f"削除した列: {', '.join(removed) if removed else 'なし'}")
    if mode == "hash":
        typer.echo(f"追加した列: {hash_column}")
        typer.echo(f"スコープ: {scope}")
        typer.echo(f"鍵の指紋: {crypto.fingerprint(master)}")
    if cleaned:
        typer.echo("目に見えない文字を消しました:")
        for c in cleaned:
            typer.echo(f"  行 {c.row} / 列 {c.column} / {c.count} 文字")
    if leftovers:
        typer.echo(f"前回の残り {len(leftovers)} 件（消していません）")
    typer.echo("漏れの検査: 見つかりませんでした")


def _check_given(
    inp: Path, files_col: str, files_dir: Path, prefix: str, out: Path, id_col: str
) -> None:
    if files_col == id_col:
        raise JtkError(f"列 {id_col} は --files と --id-column の両方に指定されています")
    check_prefix(prefix)
    if not files_dir.is_dir():
        raise JtkError("--files-dir のフォルダが見つかりません")
    # --out はフォルダ
    if out.exists() and not out.is_dir():
        raise JtkError("--files のときの --out はフォルダです。同じ名前のファイルがあります")
    if _same(out, files_dir):
        raise JtkError("--out が --files-dir と同じフォルダです")
    if _same(out / f"{prefix}.xlsx", inp):
        raise JtkError(f"{prefix}.xlsx が入力と同じ場所です")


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
            f"{dest.name} に書き込めません。ここまでに書いた {done} 件はそのまま残っています。"
            "表は書き出していません"
        ) from None
