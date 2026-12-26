"""The abr command (Section 4.12)."""

from __future__ import annotations

import asyncio
import base64
import json
import signal
import sys
import time
from collections.abc import Awaitable, Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from itertools import groupby
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, NoReturn, Protocol, cast

import typer

from abr import LabNotReady, in_the_lab
from abr.ask import ask
from abr.crypto import grant as grants
from abr.crypto import keys
from abr.names import Capability
from abr.wire import codec
from abr.wire.messages import Direction, Message, Notification, Open, Role, Route, Update

if TYPE_CHECKING:  # they are slow to import, so only the commands that need them do it
    from a2a.types import Message as A2AMessage
    from a2a.types import Task
    from httpx import AsyncClient

    from abr.lab.backend import Backend
    from abr.lab.clab import ClabBackend

app = typer.Typer(
    help="A border router for AI agents.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,  # they can print local variables, and those can be keys
)
key = typer.Typer(help="Ed25519 signing keys.", no_args_is_help=True)
grant = typer.Typer(help="Grants: who may announce which capability.", no_args_is_help=True)
show = typer.Typer(help="What a running gateway knows.", no_args_is_help=True)
neighbor = typer.Typer(help="Sessions of a running gateway.", no_args_is_help=True)
noc = typer.Typer(help="The client side: ask others for a capability.", no_args_is_help=True)
lab = typer.Typer(help="The five domains of the lab.", no_args_is_help=True)
app.add_typer(show, name="show")
app.add_typer(neighbor, name="neighbor")
app.add_typer(noc, name="noc")
app.add_typer(lab, name="lab")
app.add_typer(key, name="key")
app.add_typer(grant, name="grant")


OPERATORS_MISTAKES = (OSError, ValueError, codec.WireError, codec.UnusableRoute)


@contextmanager
def _one_line_errors(kinds: tuple[type[Exception], ...] = OPERATORS_MISTAKES) -> Iterator[None]:
    """What an operator can get wrong ends in one line, not in a traceback."""
    try:
        yield
    except kinds as error:
        _fail(error)


def _fail(error: object, code: int = 1) -> NoReturn:
    typer.echo(_clean(f"error: {error}"), err=True)
    raise typer.Exit(code) from None


def _clean(text: str) -> str:
    """Others wrote some of what we print, and a terminal obeys control characters."""
    return "".join(c if c.isprintable() or c == "\n" else "\N{REPLACEMENT CHARACTER}" for c in text)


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


# A running gateway: every command asks its admin API and prints the answer

ADMIN_SOCKET = Path("/run/abr/admin.sock")  # as in gateway.yaml
Socket = Annotated[
    Path, typer.Option(envvar="ABR_ADMIN_SOCKET", help="The admin socket of the gateway.")
]
OurCapability = Annotated[str | None, typer.Argument(help="One of our own. Default: all of them.")]
KnownNeighbor = Annotated[str, typer.Argument(help="The domain of a neighbor.")]


@show.command("summary")
def show_summary(socket: Socket = ADMIN_SOCKET) -> None:
    """One line for each neighbor. The messages are counted since the gateway started."""
    with _one_line_errors():
        header = ["Neighbor", "We are", "State", "For", "In", "Out", "Accepted", "Refused"]
        numbers = ("received", "sent", "accepted", "refused")
        rows = [
            [one["domain"], one["local_role"], one["state"], _span(one["seconds"])]
            + [one[number] for number in numbers]
            for one in ask(socket, "GET", "/summary")["neighbors"]
        ]
        _table(header, rows)


@show.command("routes")
def show_routes(socket: Socket = ADMIN_SOCKET) -> None:
    """All routes: *> best, * usable, - its neighbor is blocked for a while, ! refused."""
    with _one_line_errors():
        header = ["", "Capability", "Via", "Path (nearest first)", "Pref", "Safe", "Age", "Note"]
        rows = []
        for one in ask(socket, "GET", "/routes")["routes"]:
            start = [f" {_mark(one):2}", one["capability"], one["via"], " ".join(one["path"][::-1])]
            if one["reason"]:
                rows.append([*start, "", "", "", _reason(one)])
            else:
                note = "blocked" if one["blocked"] else ""
                rows.append([*start, one["preference"], _yes(one["safe"]), _span(one["age"]), note])
        _table(header, rows)


@show.command("route")
def show_route(
    capability: Annotated[str, typer.Argument(help="Its full name.")],
    socket: Socket = ADMIN_SOCKET,
) -> None:
    """Everything about every route for one capability. The checks are those of Section 3.13."""
    with _one_line_errors():
        found = ask(socket, "GET", f"/route/{Capability.parse(capability)}")["routes"]
        for number, one in enumerate(found):
            if number:
                typer.echo()
            _show_candidate(one)


@show.command("catalog")
def show_catalog(socket: Socket = ADMIN_SOCKET) -> None:
    """What our own clients can reach now."""
    with _one_line_errors():
        names = ask(socket, "GET", "/catalog")["capabilities"]
        _table(["Capability", "Safe"], [[one["name"], _yes(one["safe"])] for one in names])


@app.command()
def drain(capability: OurCapability = None, socket: Socket = ADMIN_SOCKET) -> None:
    """Take a capability back before its agent stops. What is under way goes on."""
    _show_names(socket, "/drain", capability)


@app.command()
def undrain(capability: OurCapability = None, socket: Socket = ADMIN_SOCKET) -> None:
    """Announce it again."""
    _show_names(socket, "/undrain", capability)


def _show_names(socket: Path, path: str, capability: str | None) -> None:
    with _one_line_errors():
        names = ask(socket, "POST", path, capability=capability)["capabilities"]
        typer.echo("\n".join(names) or "nothing")


@neighbor.command("shut")
def neighbor_shut(domain: KnownNeighbor, socket: Socket = ADMIN_SOCKET) -> None:
    """End the session, until `abr neighbor open`."""
    _show_state(socket, domain, "shut")


@neighbor.command("open")
def neighbor_open(domain: KnownNeighbor, socket: Socket = ADMIN_SOCKET) -> None:
    """Allow the session again, and dial at once if that is our side's job."""
    _show_state(socket, domain, "open")


def _show_state(socket: Path, domain: str, action: str) -> None:
    with _one_line_errors():
        state = ask(socket, "POST", "/neighbor", domain=domain, action=action)["state"]
        typer.echo(f"{domain}: {state}")


@app.command()
def reload(socket: Socket = ADMIN_SOCKET) -> None:
    """Read lists, preferences, trust files, grants and the signing key again."""
    with _one_line_errors():
        names = ask(socket, "POST", "/reload")["capabilities"]
        same = "reloaded, the best routes are the same"
        typer.echo("\n".join(f"changed: {name}" for name in names) or same)


@app.command()
def switch(
    changes: Annotated[
        list[str] | None, typer.Argument(metavar="[NAME=VALUE]...", help="As in mode=off.")
    ] = None,
    socket: Socket = ADMIN_SOCKET,
) -> None:
    """Show the lab switches of a gateway (Section 4.16), or change some until `abr reload`."""
    with _one_line_errors():
        wanted = dict(map(_switched, changes or []))
        for name, value in ask(socket, "POST" if wanted else "GET", "/lab", **wanted).items():
            typer.echo(f"{name}={value if isinstance(value, str) else json.dumps(value)}")


def _switched(text: str) -> tuple[str, object]:
    name, equals, value = text.partition("=")
    if not equals:
        raise ValueError(f"{text!r} is not NAME=VALUE")
    try:
        return name, json.loads(value)
    except ValueError:  # as in mode=off
        return name, value


@app.command()
def attack(
    kind: Annotated[str, typer.Argument(help="As in Section 4.16, for example H1. Or stop.")],
    socket: Socket = ADMIN_SOCKET,
) -> None:
    """Let a gateway of the lab lie to its neighbors.

    Needs ABR_LAB=1 in the environment, and a gateway whose file says attacker: true.
    """
    with _one_line_errors():
        if not in_the_lab():
            raise ValueError("attacks need ABR_LAB=1 in the environment")
        ask(socket, "POST", "/lab", attack=None if kind == "stop" else kind)
        typer.echo("no attack" if kind == "stop" else f"{kind} is on, until: abr attack stop")


def _show_candidate(one: dict[str, Any]) -> None:
    blocked = "blocked, " if one["blocked"] else ""
    typer.echo(
        f"{_mark(one)} via {one['via']}, {blocked}preference {one['preference']}, "
        f"safe {_yes(one['safe'])}, age {_span(one['age'])} of {one['lifetime']} s"
    )
    hops = zip(one["path"], one["directions"], strict=True)
    path = ", ".join(f"{domain} {direction}" for domain, direction in reversed([*hops]))
    rows: list[tuple[str, object]] = [("path", path or "our own agent")]
    if granted := one["grant"]:
        key_id = bytes.fromhex(granted.pop("key_id"))
        (_, granted_name), *others = _grant_rows(grants.Grant(**granted, key_id=key_id))
        rows += [("grant", granted_name), *others]
    else:
        rows.append(("grant", "malformed"))
    _show([*rows, ("card digest", one["card_digest"]), ("checks", _checks(one["checks"]))], 2)


def _checks(outcomes: dict[str, str]) -> str:
    """The numbers are those of Section 3.13."""
    if not outcomes:
        return "none, it is our own"
    if set(outcomes.values()) == {"passed"}:
        return "all passed"
    parts, first = [], 1
    for outcome, group in groupby(outcomes, key=lambda name: outcomes[name]):
        names = list(group)
        last = first + len(names) - 1
        which = f"{first} {names[0]}" if first == last else f"{first} to {last}"
        parts.append(f"{which} {outcome}")
        first = last + 1
    return ", ".join(parts)


def _mark(one: dict[str, Any]) -> str:
    if one["reason"]:
        return "!"
    if one["blocked"]:
        return "-"
    return "*>" if one["best"] else "*"


def _reason(one: dict[str, Any]) -> str:
    return f"{one['reason']} ({one['who']})" if one["who"] else one["reason"]


def _yes(value: bool) -> str:
    return "yes" if value else "no"


def _span(seconds: float) -> str:
    whole = int(seconds)
    return f"{whole} s" if whole < 120 else str(timedelta(seconds=whole))


def _table(header: list[str], rows: list[list[Any]]) -> None:
    """Columns as wide as they have to be, two spaces apart."""
    lines = [header, *([str(cell) for cell in row] for row in rows)]
    widths = [max(map(len, column)) for column in zip(*lines, strict=True)]
    for line in lines:
        cells = (f"{cell:{width}}" for cell, width in zip(line, widths, strict=True))
        typer.echo("  ".join(cells).rstrip())


# The client side

CLIENT_FILE = Path("/etc/abr/client.yaml")
ClientFile = Annotated[Path, typer.Option("--config", help="The YAML file of the client.")]
ItsName = Annotated[str, typer.Argument(help="The full name of the capability.")]
UNKNOWN = 3  # the exit code when nobody can say whether it was done


@noc.command("send")
def noc_send(
    capability: ItsName,
    text: Annotated[str, typer.Argument(help="What the agent shall do.")],
    config: ClientFile = CLIENT_FILE,
) -> None:
    """Send one request and print the answer. Its context id comes first, for `abr noc ask`.

    Exit code 1 means that it was not done, and 3 that nobody can say.
    """
    from a2a.utils.errors import A2AError

    with _one_line_errors((*OPERATORS_MISTAKES, A2AError)):
        _send(config, Capability.parse(capability), text)


@noc.command("ticket")
def noc_ticket(
    text: Annotated[str, typer.Argument(help="The ticket, in plain words.")],
    brain: Annotated[
        Literal["scripted", "claude"],
        typer.Option(help="Who reads it: keyword rules, or Claude Haiku with your API key."),
    ] = "scripted",
    yes: Annotated[
        bool, typer.Option("--yes", help="Send it without a question, also if it changes things.")
    ] = False,
    config: ClientFile = CLIENT_FILE,
) -> None:
    """Choose a capability for a ticket, say why, and send the ticket there (Section 4.14).

    Exit code 1 means that it was not done, 2 that there is no API key, and 3 that nobody can say.
    """
    from a2a.utils.errors import A2AError
    from httpx import HTTPError

    from abr.config import load
    from abr.noc import brain as brains
    from abr.noc.client import to_gateway

    with _one_line_errors((*OPERATORS_MISTAKES, A2AError)):
        reader: brains.Brain = brains.ScriptedBrain()
        if brain == "claude":
            try:
                reader = brains.ClaudeBrain(brains.read_key(), brains.USAGE)
            except brains.NoKey as error:
                _fail(error, 2)
        known, http = load(brains.CATALOG, brains.Catalog).capabilities, to_gateway(config)
        try:
            offers = _closing(http, brains.offered(http, known))
        except HTTPError as error:
            why = str(error) or type(error).__name__
            _fail(f"the gateway does not say what has a route now: {why}")
        choice = asyncio.run(reader.choose(text, offers))
        name = choice.offer.name if choice.offer else brains.NONE
        _show([("choice", name), ("reason", " ".join(choice.reason.split()))])
        if choice.offer is None:
            raise typer.Exit(1)
        if not (choice.offer.safe or yes):
            typer.confirm(f"{name} is not marked as safe. Send it?", abort=True, err=True)
        _send(config, choice.offer.name, text)


def _send(config: Path, name: Capability, text: str) -> None:
    from abr.noc.client import NocClient, OutcomeUnknown, new_context, to_gateway

    http, context = to_gateway(config), new_context()
    _show([("context", context)])
    try:
        answer = _closing(http, NocClient(http).send(name, text, context))
    except OutcomeUnknown as error:
        _fail(f"{error}\nask with: abr noc ask {name} {context}", UNKNOWN)
    _show_answer(answer.task if answer.HasField("task") else answer.message)


@noc.command("ask")
def noc_ask(
    capability: ItsName,
    context: Annotated[str, typer.Argument(help="The context id of the request.")],
    config: ClientFile = CLIENT_FILE,
) -> None:
    """Find out what became of a request (Section 3.20). Exit code 3 if nobody can say yet."""
    from a2a.utils.errors import A2AError

    from abr.noc.client import NocClient, settled_in, to_gateway

    with _one_line_errors():
        name, http = Capability.parse(capability), to_gateway(config)
        if wait := settled_in(context, time.time()):
            typer.echo(f"waiting {wait:.0f} s, until no gateway can start it any more", err=True)
        try:
            tasks = _closing(http, NocClient(http).ask(name, context))
        except A2AError as error:
            _fail(f"{error}\nstill unknown, ask again later", UNKNOWN)
        for task in tasks:
            _show_answer(task)
        if not tasks:
            typer.echo("never done, sending it again is safe")


@noc.command("load")
def noc_load(
    capability: ItsName,
    rate: Annotated[float, typer.Option(help="Requests per second.")] = 20,
    seconds: Annotated[float, typer.Option(help="For how long.")] = 12,
    work: Annotated[float, typer.Option(help="Seconds the agent works on each.")] = 0.02,
    pause: Annotated[
        float | None, typer.Option(help="Send a second message into each task, this much later.")
    ] = None,
    ask: Annotated[
        bool, typer.Option("--ask", help="Find out what became of a request without an answer.")
    ] = False,
    straight: Annotated[
        bool, typer.Option("--straight", help="The configuration leads to an agent, not a gateway.")
    ] = False,
    config: ClientFile = CLIENT_FILE,
) -> None:
    """Send requests at fixed times. Prints one line of JSON for each, when its outcome is known."""
    from a2a.utils.errors import A2AError

    from abr.noc.client import NocClient, to_gateway
    from abr.noc.load import Plan, load

    def write(line: dict[str, object]) -> None:
        typer.echo(json.dumps(line))

    with _one_line_errors((*OPERATORS_MISTAKES, A2AError)):
        name, http, plan = (
            Capability.parse(capability),
            to_gateway(config),
            Plan(rate, seconds, work, pause, ask),
        )
        _closing(http, load(NocClient(http, straight=straight), name, plan, write))


def _closing[T](http: AsyncClient, question: Awaitable[T]) -> T:
    async def main() -> T:
        async with http:
            return await question

    return asyncio.run(main())


def _show_answer(answer: Task | A2AMessage) -> None:
    """An agent answers with a task, or in simple cases only with a message."""
    from a2a.helpers import get_artifact_text, get_message_text
    from a2a.types import Task, TaskState

    if not isinstance(answer, Task):
        _show([("answer", get_message_text(answer))])
        return
    said = [*map(get_artifact_text, answer.artifacts), get_message_text(answer.status.message)]
    state = TaskState.Name(answer.status.state).removeprefix("TASK_STATE_")
    _show(
        [
            ("state", state.lower().replace("_", " ")),
            ("answer", "\n".join(filter(None, said))),
        ]
    )


# The lab


WhichLab = Annotated[
    Literal["local", "clab"],
    typer.Option("--backend", help="Processes on loopback addresses, or containers."),
]


@contextmanager
def _the_lab(backend: str) -> Iterator[Backend]:
    from abr.lab import gen
    from abr.lab.backend import LocalBackend
    from abr.lab.clab import ClabBackend

    kind = LocalBackend if backend == "local" else ClabBackend
    with _one_line_errors():
        try:
            yield kind(gen.FILE, gen.RUN)
        except LabNotReady as error:
            _fail(error, 2)


@lab.command("gen")
def lab_gen() -> None:
    """Make new certificates, keys, grants, zones and configuration files from lab/lab.yaml."""
    from abr.lab import gen
    from abr.lab.clab import renew

    with _one_line_errors():
        made = renew(gen.FILE, gen.RUN)
        typer.echo(f"{len(made.domains)} domains in {gen.RUN / 'lab'} and {gen.RUN / 'local'}")


@lab.command("up")
def lab_up(backend: WhichLab = "local") -> None:
    """Start whatever does not run, and wait until the lab is healthy."""
    with _the_lab(backend) as lab:
        typer.echo(f"healthy after {lab.up():.1f} s")


@lab.command("down")
def lab_down(backend: WhichLab = "local") -> None:
    """Stop the whole lab."""
    with _the_lab(backend) as lab:
        lab.down()


@lab.command("status")
def lab_status(backend: WhichLab = "local") -> None:
    """Every role, and what is wrong with the sessions and routes. Exit code 2 if not healthy."""
    with _the_lab(backend) as lab:
        states, missing = lab.states(), lab.missing()
        _table(["Role", "State"], [[role, state] for role, state in states.items()])
        if set(states.values()) == {"running"}:
            typer.echo("\n".join(missing) or "healthy")
        if missing:
            raise typer.Exit(2)


@lab.command("fault")
def lab_fault(
    name: Annotated[str, typer.Argument(help="As in Sections 4.15 and 4.16: F1 to F8, H1 ...")],
    backend: WhichLab = "local",
) -> None:
    """Break something. `abr lab heal` undoes it."""
    with _the_lab(backend) as lab:
        lab.fault(name)


@lab.command("heal")
def lab_heal(backend: WhichLab = "local") -> None:
    """Undo all faults, and wait until the lab is healthy."""
    with _the_lab(backend) as lab:
        typer.echo(f"healthy after {lab.heal():.1f} s")


@lab.command("capture")
def lab_capture(
    seconds: Annotated[float, typer.Option(min=1, help="How long.")] = 10,
    out: Annotated[Path | None, typer.Option(help="Default: run/capture.pcapng.")] = None,
) -> None:
    """Record what gw-noc exchanges with other domains, with the TLS keys inside.

    Only the lab in containers can do it. The sessions of gw-noc begin anew.
    """
    from abr.lab import gen

    file = out or gen.RUN / "capture.pcapng"
    with _the_lab("clab") as lab:
        with cast("ClabBackend", lab).capture(file):
            typer.echo(f"recording for {seconds:g} s")
            time.sleep(seconds)
        typer.echo(file)


@lab.command("scenario")
def lab_scenario(
    names: Annotated[
        list[str] | None, typer.Argument(metavar="[ID]...", help="As in lab/scenarios.yaml.")
    ] = None,
    group: Annotated[
        str | None, typer.Option(help="All scenarios of a group, or its limits for those named.")
    ] = None,
    repeat: Annotated[int, typer.Option(min=1, help="So many runs of each that count.")] = 1,
    backend: WhichLab = "local",
) -> None:
    """Send requests, break something, and compare the result with the limits.

    Writes a folder into runs/ for every run. Exit code 1 if a limit was missed.
    """
    import abr
    from abr.config import load
    from abr.lab import scenarios

    with _the_lab(backend) as lab:
        chosen = load(scenarios.FILE, scenarios.Scenarios).choose(names or [], group)
        runner, failed = scenarios.Runner(lab, abr.RUNS), False
        for number in range(1, repeat + 1):  # all of them, then all again
            for name, scenario, lateness in chosen:
                for record in runner.run(name, scenario, lateness, number):
                    passed, text = scenarios.verdict(record)
                    if record["problems"]:
                        typer.echo(f"INFO {name}: {text}")
                        text = "no run counts"
                typer.echo(f"{'PASS' if passed else 'FAIL'} {name}: {text}")
                failed |= not passed
        if failed:
            raise typer.Exit(1)


@lab.command("report")
def lab_report(
    check: Annotated[
        bool, typer.Option("--check", help="Write nothing, and say which file is wrong.")
    ] = False,
) -> None:
    """Write REPORT.md, its chart and the results in the README from the records in runs/."""
    import abr
    from abr.lab import report

    with _one_line_errors():
        span = report.period(abr.ROOT) if check else ()
        files = report.build(report.collect(abr.RUNS, *span), abr.ROOT)
        wrong = report.differences(files, abr.ROOT)
        if check and wrong:
            raise ValueError(f"{', '.join(wrong)}: not what the runs say, run make report")
        for name in wrong:
            (abr.ROOT / name).parent.mkdir(parents=True, exist_ok=True)
            (abr.ROOT / name).write_text(files[name])
            typer.echo(name)


# Files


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
        _show([*_grant_rows(grants.parse(file.read_bytes())), UNCHECKED])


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
        typer.echo(_clean(f"{'':{indent}}{name + ':':<14}{value}"))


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
        shown = grants.parse(route.grant)
    except ValueError:
        _show([("grant", f"{len(route.grant)} octets, malformed")], 2)
    else:
        _show([("grant", f"{len(route.grant)} octets")], 2)
        _show([*_grant_rows(shown), UNCHECKED], 4)


UNCHECKED = ("signature", "not checked, that takes the trust anchor of the namespace")


def _grant_rows(shown: grants.Grant) -> list[tuple[str, object]]:
    return [
        ("capability", f"{shown.namespace}/{shown.prefix}"),
        ("extra labels", shown.max_extra),
        ("origin", shown.origin),
        ("valid from", _utc(shown.not_before)),
        ("valid until", _utc(shown.not_after)),
        ("serial", shown.serial),
        ("key id", shown.key_id.hex()),
    ]


def _utc(seconds: int) -> str:
    try:
        return f"{datetime.fromtimestamp(seconds, UTC):%Y-%m-%d %H:%M:%S} UTC"
    except OverflowError, ValueError:  # the field has 64 bits, a calendar has fewer
        return f"{seconds} s after 1970"
