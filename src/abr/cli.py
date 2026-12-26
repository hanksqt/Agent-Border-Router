"""The abr command (Section 4.12)."""

from __future__ import annotations

import base64
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer

from abr.crypto import grant as grants
from abr.crypto import keys

app = typer.Typer(
    help="A border router for AI agents.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,  # they can print local variables, and those can be keys
)
key = typer.Typer(help="Ed25519 signing keys.", no_args_is_help=True)
grant = typer.Typer(help="Grants: who may announce which capability.", no_args_is_help=True)
app.add_typer(key, name="key")
app.add_typer(grant, name="grant")


@contextmanager
def _one_line_errors() -> Iterator[None]:
    """What an operator can get wrong ends in one line, not in a traceback."""
    try:
        yield
    except (OSError, ValueError) as error:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(1) from None


@key.command("new")
def key_new(file: Annotated[Path, typer.Argument(help="Where to write the private key.")]) -> None:
    """Create a signing key. Prints the public key for the trust files of the others."""
    with _one_line_errors():
        private = keys.new_key()
        keys.save_private(file, private)
        public = keys.public_bytes(private)
        typer.echo(f"public key: {base64.b64encode(public).decode()}")
        typer.echo(f"key id:     {keys.key_id(public).hex()}")


@grant.command("issue")
def grant_issue(
    capability: Annotated[
        str, typer.Argument(help="netops.example/change.apply, or netops.example/ for everything.")
    ],
    origin: Annotated[str, typer.Argument(help="The domain that may announce it.")],
    key: Annotated[Path, typer.Option(help="Private key of the namespace.")],
    out: Annotated[Path, typer.Option(help="Where to write the grant.")],
    max_extra: Annotated[int, typer.Option(min=0, help="Extra labels a name may have.")] = 0,
    hours: Annotated[int, typer.Option(min=1, help="How long it is valid.")] = 24,
    serial: Annotated[
        int | None, typer.Option(min=0, help="Unique per namespace. Default: the time in ms.")
    ] = None,
) -> None:
    """Sign a grant with the key of a namespace."""
    with _one_line_errors():
        namespace, slash, prefix = capability.partition("/")
        if not slash:
            raise ValueError(f"{capability} has no slash, use {capability}/ to grant all of it")
        now = int(time.time())
        blob = grants.issue(
            keys.load_private(key),
            grants.Grant(
                serial=time.time_ns() // 1_000_000 if serial is None else serial,
                not_before=now,
                not_after=now + hours * 3600,
                namespace=namespace,
                prefix=prefix,
                max_extra=max_extra,
                origin=origin,
            ),
        )
        out.write_bytes(blob)
        typer.echo(f"{out}: {len(blob)} octets")


@grant.command("show")
def grant_show(file: Annotated[Path, typer.Argument(help="A grant file.")]) -> None:
    """Print the fields of a grant."""
    with _one_line_errors():
        shown = grants.parse(file.read_bytes())
        for name, value in (
            ("capability", f"{shown.namespace}/{shown.prefix}"),
            ("extra labels", shown.max_extra),
            ("origin", shown.origin),
            ("valid from", _utc(shown.not_before)),
            ("valid until", _utc(shown.not_after)),
            ("serial", shown.serial),
            ("key id", shown.key_id.hex()),
            ("signature", "not checked, that takes the trust anchor of the namespace"),
        ):
            typer.echo(f"{name + ':':<14}{value}")


def _utc(seconds: int) -> str:
    try:
        return f"{datetime.fromtimestamp(seconds, UTC):%Y-%m-%d %H:%M:%S} UTC"
    except OverflowError, ValueError:  # the field has 64 bits, a calendar has fewer
        return f"{seconds} s after 1970"
