from dataclasses import dataclass
from typing import Literal

from jtk import crypto
from jtk.errors import JtkError
from jtk.table import Table

Mode = Literal["drop", "hash"]

PRESETS = {"msforms": {"email": ["Email", "メール"], "name": ["Name", "名前"]}}


@dataclass
class Roles:
    hash: str | None
    pii: list[str]
    omit: list[str]


def _preset_column(headers: list[str], preset: str, item: str) -> str:
    candidates = PRESETS[preset][item]
    found = [c for c in candidates if c in headers]
    if not found:
        raise JtkError(
            f"No column of preset {preset} found ({' / '.join(candidates)})"
        )
    if len(found) > 1:
        raise JtkError(
            f"Several columns match preset {preset} ({' / '.join(found)}). "
            "Name them with --pii / --omit"
        )
    return found[0]


def _unique(names: list[str]) -> list[str]:
    return list(dict.fromkeys(names))


def resolve_roles(
    headers: list[str],
    *,
    mode: Mode,
    preset: str | None,
    hash_cols: list[str],
    pii: list[str],
    omit: list[str],
) -> Roles:
    hash_col: str | None = None
    pii_cols: list[str] = []
    if preset is not None:
        if preset not in PRESETS:
            raise JtkError(f"Preset {preset} is not defined")
        if hash_cols:
            raise JtkError("--preset and --hash cannot be used together")
        email = _preset_column(headers, preset, "email")
        name = _preset_column(headers, preset, "name")
        if mode == "hash":
            hash_col = email
            pii_cols = [name]
        else:
            pii_cols = [email, name]
    elif mode == "hash":
        unique_hash = _unique(hash_cols)
        if not unique_hash:
            raise JtkError("Name the column to hash with --hash or --preset")
        if len(unique_hash) > 1:
            raise JtkError("--hash takes only one column")
        hash_col = unique_hash[0]
    pii_cols = _unique(pii_cols + pii)
    omit_cols = _unique(omit)
    if mode == "drop" and not pii_cols and not omit_cols:
        raise JtkError("No columns to remove were given")

    claimed: set[str] = set()
    for cols in ([hash_col] if hash_col is not None else [], pii_cols, omit_cols):
        for col in cols:
            if col not in headers:
                raise JtkError(f"Column {col} is not in the header")
            if headers.count(col) > 1:
                raise JtkError(f"Column {col} appears several times in the header, so its role cannot be decided")
            if col in claimed:
                raise JtkError(f"Column {col} is given more than one role")
            claimed.add(col)
    return Roles(hash_col, pii_cols, omit_cols)


def _rows_text(numbers: list[int]) -> str:
    word = "row" if len(numbers) == 1 else "rows"
    return f"{word} " + ", ".join(str(n) for n in numbers)


def _hash_cells(table: Table, column: str, scope_key: bytes) -> list[str]:
    idx = table.headers.index(column)
    empty = [
        n
        for n, row in zip(table.row_numbers, table.rows)
        if row[idx] is None or not str(row[idx]).strip()
    ]
    if empty:
        raise JtkError(
            f"Column {column}, which is to be hashed, has empty cells ({_rows_text(empty)})"
        )
    first_seen: dict[str, tuple[str, int]] = {}
    hashes: list[str] = []
    for n, row in zip(table.row_numbers, table.rows):
        text = str(row[idx])
        hashed = crypto.hash_email(scope_key, text)
        normalized = crypto.normalize_email(text)
        if hashed in first_seen and first_seen[hashed][0] != normalized:
            raise JtkError(
                "Different addresses produced the same hash "
                f"(rows {first_seen[hashed][1]}, {n})"
            )
        first_seen.setdefault(hashed, (normalized, n))
        hashes.append(hashed)
    return hashes


def transform(
    table: Table, roles: Roles, *, scope_key: bytes | None, hash_column: str = "hash"
) -> Table:
    if roles.hash is not None and scope_key is None:
        raise ValueError("scope_key is required for hashing")
    removed = set(roles.pii) | set(roles.omit)
    keep = [i for i, h in enumerate(table.headers) if h not in removed]

    hashes: list[str] | None = None
    if roles.hash is not None:
        others = [table.headers[i] for i in keep if table.headers[i] != roles.hash]
        if hash_column in others:
            raise JtkError(f"The hash column name {hash_column} is the same as an existing column")
        hashes = _hash_cells(table, roles.hash, scope_key)

    headers = [
        hash_column if table.headers[i] == roles.hash else table.headers[i]
        for i in keep
    ]
    rows = []
    for r, row in enumerate(table.rows):
        rows.append(
            [
                hashes[r] if hashes is not None and table.headers[i] == roles.hash else row[i]
                for i in keep
            ]
        )
    return Table(headers, rows, list(table.row_numbers), table.sheet_title)


@dataclass
class HashFill:
    """--keep-pii のときに書くセル。column は 0 始まりの列の位置。"""

    column: int
    added: bool
    cells: list[tuple[int, str]]  # (表計算ソフト上の行番号, hash の値)


def _blank(value: object) -> bool:
    return value is None or not str(value).strip()


def plan_hash_fill(
    table: Table, hash_col: str, hash_column: str, scope_key: bytes
) -> HashFill:
    """hash 列の空欄に入れる値を決める。表は変えない。

    hash 列が無ければ右端に足す。値が入っていて計算した値と合わない行があれば止める。
    """
    if hash_column == hash_col:
        raise JtkError(f"The hash column name {hash_column} is the same as the column to hash")
    count = table.headers.count(hash_column)
    if count > 1:
        raise JtkError(f"Column {hash_column} appears several times in the header")
    hashes = _hash_cells(table, hash_col, scope_key)
    if count == 0:
        return HashFill(len(table.headers), True, list(zip(table.row_numbers, hashes)))

    idx = table.headers.index(hash_column)
    cells: list[tuple[int, str]] = []
    mismatched: list[int] = []
    for n, row, hashed in zip(table.row_numbers, table.rows, hashes):
        value = row[idx]
        if _blank(value):
            cells.append((n, hashed))
        elif str(value).strip() != hashed:
            mismatched.append(n)
    if mismatched:
        raise JtkError(
            f"The values in column {hash_column} do not match the values computed from {hash_col} "
            f"({_rows_text(mismatched)})"
        )
    return HashFill(idx, False, cells)
