import re
from dataclasses import dataclass

from jtk.table import Table

# プロンプトインジェクション対策として、AI に読ませる前に目に見えない文字を消す。
# 改行 \n・\t に加え \r も残す: Excel の改行が "\r\n" で届くことがあり、
# 見える改行の一部なので消さない。Unicode 正規化はしない。
# 異体字セレクタも消す（絵文字や異体字は既定の字形で表示される）。
_INVISIBLE = re.compile(
    "["
    "\u200b-\u200d\u2060-\u2064\ufeff"
    "\u202a-\u202e\u2066-\u2069\u200e\u200f\u061c"
    "\U000e0000-\U000e007f"
    "\u00ad\u034f\u180e\u206a-\u206f\ufff9-\ufffb"
    "\u115f\u1160\u3164\uffa0"
    "\ufe00-\ufe0f\U000e0100-\U000e01ef"
    "\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f"
    "]"
)


@dataclass(frozen=True)
class Cleaned:
    row: int
    column: str
    count: int


def strip_invisible(table: Table) -> tuple[Table, list[Cleaned]]:
    """文字列セルから目に見えない文字を消した新しい表と、消したセルの記録を返す。"""
    rows: list[list[object]] = []
    cleaned: list[Cleaned] = []
    for row_number, row in zip(table.row_numbers, table.rows):
        new_row = list(row)
        for i, cell in enumerate(new_row):
            if not isinstance(cell, str):
                continue
            new, count = _INVISIBLE.subn("", cell)
            if count:
                new_row[i] = new
                cleaned.append(Cleaned(row=row_number, column=table.headers[i], count=count))
        rows.append(new_row)
    out = Table(
        headers=list(table.headers),
        rows=rows,
        row_numbers=list(table.row_numbers),
        sheet_title=table.sheet_title,
    )
    return out, cleaned
