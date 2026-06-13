"""boomi-keyfinder CLI entry point."""

from __future__ import annotations

import typer

from . import __version__
from .commands import find as find_command
from .config import CONFIG_PATH, init_config

app = typer.Typer(
    name="boomi-keyfinder",
    help="Find which Boomi APIM application owns a subscription key by its prefix.",
    no_args_is_help=True,
)

app.command("find")(find_command.find)


@app.command("init")
def init(
    account_id: str = typer.Option(..., prompt="Boomi account ID"),
    username: str = typer.Option(..., prompt="Boomi username"),
    api_token: str = typer.Option(..., prompt="Boomi API token", hide_input=True),
) -> None:
    """Store credentials in ~/.boomi-keyfinder/config.json (chmod 600)."""
    path = init_config(account_id, username, api_token, config_path=CONFIG_PATH)
    typer.echo(f"✅ Config written to {path} (permissions locked to 600)")


@app.command("version")
def version() -> None:
    """Print the boomi-keyfinder version."""
    typer.echo(__version__)


if __name__ == "__main__":
    app()
