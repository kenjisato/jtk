import typer

from jtk import keys
from jtk.guard import guard_command
from jtk.table.cli import app as table_app

app = typer.Typer(help="Small tools for course grades and rosters", pretty_exceptions_enable=False)
app.add_typer(keys.app, name="key")
app.add_typer(table_app, name="table")
app.command("guard")(guard_command)
