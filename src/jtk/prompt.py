"""人の入力（端末の確認とパスワード）。"""

import getpass
import sys

from jtk.errors import JtkError


def _stdin_isatty() -> bool:
    return sys.stdin.isatty()


def require_tty() -> None:
    if not _stdin_isatty():
        raise JtkError(
            "This command needs your input. Run it in PowerShell or Windows Terminal"
        )


def prompt_password(confirm: bool = False) -> str:
    """パスワードを入力欄（画面に出ない）で受け取る。confirm なら 2 回聞いて照合する。"""
    require_tty()
    password = getpass.getpass("File password: ")
    if confirm and getpass.getpass("File password (again): ") != password:
        raise JtkError("The passwords do not match")
    return password
