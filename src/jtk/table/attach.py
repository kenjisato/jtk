"""Forms の提出ファイル列の URL と、ダウンロード済みのファイルを行ごとに結びつける。

エラー文には行番号・列名・件数だけを入れる。URL・ファイル名・氏名は入れない。
"""

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from jtk.errors import JtkError
from jtk.table import Table

ID_COLUMN = "ID"
_BAD_PREFIX_CHARS = re.compile(r'[/\\:*?"<>|\x00-\x1f\x7f]')


@dataclass
class Attachment:
    index: int  # table.rows の位置
    row: int  # 表計算ソフト上の行番号
    source: Path
    number: str  # ゼロ詰めした ID


def check_prefix(prefix: str) -> None:
    if not prefix:
        raise JtkError("The prefix is empty")
    if _BAD_PREFIX_CHARS.search(prefix):
        raise JtkError("The prefix contains characters that cannot be used in file names, or control characters")
    if prefix != prefix.rstrip(". \t"):
        raise JtkError("The prefix cannot end with a dot or a space")


def basename_from_url(url: str) -> str:
    path = urlsplit(url.strip()).path
    return unquote(path.rsplit("/", 1)[-1])


def _id_value(value: object, row: int, id_col: str) -> int:
    if isinstance(value, bool):
        pass
    elif isinstance(value, int):
        return value
    elif isinstance(value, float) and value.is_integer():
        return int(value)
    elif isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        return int(value.strip())  # CSV では数値も文字列で届く
    raise JtkError(f"Row {row}: {id_col} is not an integer")


def _urls(cell: object) -> list[str]:
    if cell is None:
        return []
    parts = re.split(r"[;\n]", str(cell).replace("\r", "\n"))
    return [p.strip() for p in parts if p.strip()]


def plan_attachments(
    table: Table, files_col: str, files_dir: Path, id_col: str = ID_COLUMN
) -> list[Attachment]:
    for col in (id_col, files_col):
        if col not in table.headers:
            raise JtkError(f"Column \"{col}\" not found")
    id_pos = table.headers.index(id_col)
    files_pos = table.headers.index(files_col)

    ids: list[int] = []
    seen: set[int] = set()
    for row, cells in zip(table.row_numbers, table.rows):
        n = _id_value(cells[id_pos], row, id_col)
        if n in seen:
            raise JtkError(f"Row {row}: {id_col} is the same as in another row")
        seen.add(n)
        ids.append(n)
    width = len(str(max(ids))) if ids else 1

    plans: list[Attachment] = []
    for index, (row, cells) in enumerate(zip(table.row_numbers, table.rows)):
        urls = _urls(cells[files_pos])
        if not urls:
            continue
        if len(urls) > 1:
            raise JtkError(f"Row {row}: there are several uploaded files ({len(urls)})")
        name = basename_from_url(urls[0])
        if name in ("", ".", "..") or any(c in name for c in "/\\:"):
            raise JtkError(f"Row {row}: cannot get the uploaded file name from the URL")
        source = files_dir / name
        if source.parent != files_dir or not source.is_file():
            raise JtkError(f"Row {row}: the uploaded file was not found directly in the folder")
        plans.append(Attachment(index, row, source, str(ids[index]).zfill(width)))
    return plans


def output_names(prefix: str, attachments: list[Attachment], exts: dict[int, str]) -> dict[int, str]:
    return {a.index: f"{prefix}-{a.number}.{exts[a.index]}" for a in attachments}
