"""The abr command (Section 4.12)."""

from __future__ import annotations

import asyncio
import base64
import signal
import sys
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Protocol

import typer

from abr.crypto import grant as grants
from abr.crypto import keys
from abr.wire import codec
from abr.wire.messages import Direction, Message, Notification, Open, Role, Route, Update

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


OPERATORS_MISTAKES = (OSError, ValueError, codec.WireError, codec.UnusableRoute)


@contextmanager
def _one_line_errors(kinds: tuple[type[Exception], ...] = OPERATORS_MISTAKES) -> Iterator[None]:
    """What an operator can get wrong ends in one line, not in a traceback."""
    try:
        yield
    except kinds as error:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(1) from None


class Service(Protocol):
    async def run(self) -> None: ...
    def stop(self) -> None: ...


def _serve(service: Service) -> None:
    """Runs it until somebody stops this process."""

    async def main() -> None:
        for number in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_running_loop().add_signal_handler(number, service.stop)
        await service.run()

    with _one_line_errors((OSError,)):  # a port that is taken. Everything else is a bug
        asyncio.run(main())


@app.command()
def gateway(
    config: Annotated[Path, typer.Option(help="The YAML file, usually /etc/abr/gateway.yaml.")],
) -> None:
    """Run a gateway."""
    from abr.gateway import Gateway  # here, so that all other commands start faster

    with _one_line_errors():
        service = Gateway(config)
    _serve(service)


@app.command()
def agent(
    config: Annotated[Path, typer.Option(help="The YAML file, usually /etc/abr/agent.yaml.")],
) -> None:
    """Run a lab agent."""
    from abr.agent.server import LabAgent
    from abr.config import AgentConfig, load

    with _one_line_errors():
        service = LabAgent(load(config, AgentConfig))
    _serve(service)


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
        _show(_grant_rows(file.read_bytes()))


@app.command()
def decode(
    octets: Annotated[
        str, typer.Argument(metavar="HEX", help="Hex digits, or - for standard input.")
    ] = "-",
) -> None:
    """Print ABRP messages field by field."""
    with _one_line_errors():
        rest = bytes.fromhex(sys.stdin.read() if octets == "-" else octets)
        if not rest:
            raise ValueError("no octets to decode")
        header = codec.HEADER_OCTETS
        while rest:
            length = codec.decode_header(rest[:header])[1] if len(rest) >= header else header
            message, rest = rest[:length], rest[length:]
            _show_message(codec.decode(message), length)


def _show(rows: Iterable[tuple[str, object]], indent: int = 0) -> None:
    for name, value in rows:
        typer.echo(f"{'':{indent}}{name + ':':<14}{value}")


def _show_message(message: Message, length: int) -> None:
    """Texts of a neighbor are shown with repr, which leaves no control character alive."""
    typer.echo(f"{type(message).__name__.upper()}, {length} octets")
    match message:
        case Open(role=role):
            known = f"{Role(role).name.lower()} of the receiver" if role in Role else "unknown"
            rows: list[tuple[str, object]] = [
                ("domain", message.domain),
                ("role", f"{role}, {known}"),
                ("hold time", f"{message.hold_time} s"),
                ("boot id", message.boot_id.hex()),
                ("software", repr(message.software)),
            ]
            _show(rows, 2)
        case Notification():
            rows = [
                ("code", message.code),
                ("subcode", message.subcode),
                ("text", repr(message.text)),
            ]
            _show(rows, 2)
        case Update(withdrawn=(), route=None):
            typer.echo("  End-of-RIB")
        case Update():
            _show((("withdrawn", name) for name in message.withdrawn or ("none",)), 2)
            if message.route:
                _show_route(message.route)
            else:
                _show([("capability", "none")], 2)


def _show_route(route: Route) -> None:
    origin = route.origin
    rows = [
        ("capability", route.capability),
        ("issued", f"{_utc(origin.issued // 1000)}, {origin.issued} ms"),
        ("lifetime", f"{origin.lifetime} s"),
        ("safe", "yes" if origin.safe else "no"),
        ("card digest", origin.card_digest.hex()),
        ("path", "origin first"),
    ]
    _show(rows, 2)
    for number, hop in enumerate(route.path, 1):
        typer.echo(f"    {number}. {hop.domain} {Direction(hop.direction).name.lower()}")
        typer.echo(f"       key id {hop.key_id.hex()}")
        typer.echo(f"       signature {hop.signature.hex()}")
    try:
        grant_rows = _grant_rows(route.grant)
    except ValueError:
        _show([("grant", f"{len(route.grant)} octets, malformed")], 2)
    else:
        _show([("grant", f"{len(route.grant)} octets")], 2)
        _show(grant_rows, 4)


def _grant_rows(blob: bytes) -> list[tuple[str, object]]:
    shown = grants.parse(blob)
    return [
        ("capability", f"{shown.namespace}/{shown.prefix}"),
        ("extra labels", shown.max_extra),
        ("origin", shown.origin),
        ("valid from", _utc(shown.not_before)),
        ("valid until", _utc(shown.not_after)),
        ("serial", shown.serial),
        ("key id", shown.key_id.hex()),
        ("signature", "not checked, that takes the trust anchor of the namespace"),
    ]


def _utc(seconds: int) -> str:
    try:
        return f"{datetime.fromtimestamp(seconds, UTC):%Y-%m-%d %H:%M:%S} UTC"
    except OverflowError, ValueError:  # the field has 64 bits, a calendar has fewer
        return f"{seconds} s after 1970"
