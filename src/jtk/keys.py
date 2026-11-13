"""親鍵を OS の鍵保管庫に置く。`jtk key` コマンド。"""

import keyring
import keyring.errors
import typer

from jtk.crypto import (
    decode_master_key,
    encode_master_key,
    fingerprint,
    generate_master_key,
)
from jtk.errors import JtkError, exit_on_error

SERVICE = "jtk"
USERNAME = "master"

KEY_MISSING_MESSAGE = (
    "This PC has no jtk master key. Copy the master key saved in Bitwarden "
    "and register it with `jtk key set`. If this is your first time, create one with `jtk key new`."
)
_KEYRING_UNAVAILABLE = (
    "The key store cannot be used on this PC. Check the key store settings, then copy "
    "the master key saved in Bitwarden and register it with `jtk key set`. "
    "If this is your first time, create one with `jtk key new`."
)

app = typer.Typer(help="Manage the master key", pretty_exceptions_enable=False)


def _read() -> str | None:
    try:
        return keyring.get_password(SERVICE, USERNAME)
    except keyring.errors.KeyringError:
        raise JtkError(_KEYRING_UNAVAILABLE) from None


def _write(text: str) -> None:
    try:
        keyring.set_password(SERVICE, USERNAME, text)
    except keyring.errors.KeyringError:
        raise JtkError(_KEYRING_UNAVAILABLE) from None


def load_master_key() -> bytes:
    text = _read()
    if text is None:
        raise JtkError(KEY_MISSING_MESSAGE)
    return decode_master_key(text)


@app.command()
@exit_on_error
def new() -> None:
    """Create a new master key and store it in this PC's key store."""
    if _read() is not None:
        raise JtkError(
            "This PC already has a master key. To overwrite it, use `jtk key set --force`."
        )
    key = generate_master_key()
    text = encode_master_key(key)
    _write(text)
    typer.echo("Created a master key and stored it in this PC's key store.")
    typer.echo("The master key below is shown only this once. Save it in Bitwarden now.")
    typer.echo(text)
    typer.echo(f"Fingerprint: {fingerprint(key)}")
    typer.echo("On another PC, register the saved master key with `jtk key set`.")


@app.command()
@exit_on_error
def set(
    force: bool = typer.Option(False, "--force", help="Overwrite the existing master key"),
) -> None:
    """Register the master key saved in Bitwarden in this PC's key store."""
    if _read() is not None and not force:
        raise JtkError(
            "This PC already has a master key. To overwrite it, add `--force`."
        )
    key = decode_master_key(typer.prompt("Master key", hide_input=True))
    _write(encode_master_key(key))
    typer.echo(f"Master key registered. Fingerprint: {fingerprint(key)}")


@app.command("fingerprint")
@exit_on_error
def show_fingerprint() -> None:
    """Show the master key fingerprint (8 characters, for checking)."""
    typer.echo(fingerprint(load_master_key()))
