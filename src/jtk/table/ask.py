"""`--files` で足りないものを画面で聞く。

画面に出すのは列名・件数・パスだけ。セルの中身（名前・メールアドレス・URL）は出さない。
"""

import os
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

import typer

from jtk.errors import JtkError
from jtk.table import Table
from jtk.table.attach import check_prefix

_WIDTH = 40
_URL = re.compile(r"https?://", re.IGNORECASE)
_PS_SPECIAL = re.compile(r"[\s\"'`$;&|(){}<>,@#]")


def url_columns(table: Table) -> list[str]:
    """空でないセルがすべて URL の列。"""
    found = []
    for pos, name in enumerate(table.headers):
        cells = [r[pos] for r in table.rows if r[pos] is not None and str(r[pos]).strip()]
        if cells and all(_URL.match(str(c).strip()) for c in cells):
            found.append(name)
    return found


def guess_files_dir(table: Table, files_col: str) -> Path | None:
    """URL の `Documents/` より後ろを、この PC の OneDrive for Business の下に当てはめる。"""
    base = os.environ.get("OneDriveCommercial")
    if not base or files_col not in table.headers:
        return None
    pos = table.headers.index(files_col)
    url = next((str(r[pos]).strip() for r in table.rows if r[pos]), None)
    if url is None:
        return None
    parts = [unquote(p) for p in urlsplit(url).path.split("/")]
    if "Documents" not in parts:
        return None
    rel = parts[parts.index("Documents") + 1 : -1]
    if not rel or any(p in ("", ".", "..") or "\\" in p or ":" in p for p in rel):
        return None
    candidate = Path(base, *rel)
    return candidate if candidate.is_dir() else None


def _short(name: str) -> str:
    return name if len(name) <= _WIDTH else name[: _WIDTH - 1] + "…"


def ask_files_column(table: Table) -> str:
    typer.echo("提出ファイルの URL が入った列を選んでください:")
    for i, name in enumerate(table.headers, 1):
        typer.echo(f"  {i:>3}. {_short(name)}")
    urls = url_columns(table)
    default = table.headers.index(urls[0]) + 1 if len(urls) == 1 else None
    while True:
        n = typer.prompt("列の番号", default=default, type=int)
        if 1 <= n <= len(table.headers):
            return table.headers[n - 1]
        typer.echo(f"1 から {len(table.headers)} の番号を入れてください")


def _path(text: str) -> Path:
    # エクスプローラーの「パスのコピー」は前後に " が付く
    return Path(text.strip().strip('"').strip("'"))


def ask_files_dir(guess: Path | None) -> Path:
    if guess is None:
        typer.echo("同期フォルダを URL から割り出せませんでした")
    while True:
        text = typer.prompt(
            "提出ファイルが同期されているフォルダ",
            default=str(guess) if guess else None,
        )
        path = _path(text)
        if path.is_dir():
            return path
        typer.echo("そのフォルダは見つかりません")


def ask_out() -> Path:
    return _path(typer.prompt("書き出し先のフォルダ"))


def ask_prefix() -> str:
    while True:
        prefix = typer.prompt("書き出すファイル名の頭（例: 06-2）").strip()
        try:
            check_prefix(prefix)
        except JtkError as e:
            typer.echo(str(e))
            continue
        return prefix


def _quote(arg: str) -> str:
    if arg and not _PS_SPECIAL.search(arg):
        return arg
    escaped = arg.replace("`", "``").replace('"', '`"').replace("$", "`$")
    return f'"{escaped}"'


def command_line(args: list[str]) -> str:
    """PowerShell にそのまま貼れる 1 行。"""
    return " ".join(_quote(a) for a in args)


def confirm_write(lines: list[str], command: str) -> None:
    for line in lines:
        typer.echo(line)
    typer.echo("同じことをする 1 行のコマンド:")
    typer.echo(f"  {command}")
    if not typer.confirm("書き出しますか", default=False):
        raise JtkError("やめました。何も書き出していません")
