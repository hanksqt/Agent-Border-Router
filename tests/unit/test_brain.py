"""The ticket brain (Section 4.14). Claude is always a fake here, nothing leaves this machine."""

import json
import logging
import re
import time

import httpx
import httpx2
import pytest
import yaml
from stage import task
from typer.testing import CliRunner

from abr import ROOT, jsonl
from abr.checks import p11
from abr.cli import app
from abr.config import load
from abr.dataplane.errors import Code, jsonrpc_error
from abr.noc import brain as brains
from abr.noc.brain import CATALOG, Catalog, ClaudeBrain, Offer, ScriptedBrain, offered

SPEC = (ROOT / "PROJECT_SPEC.md").read_text().partition("\n### 4.14 ")[2].partition("\n### ")[0]
TICKETS = yaml.safe_load((ROOT / "tests/data/tickets.yaml").read_text())
KNOWN = load(CATALOG, Catalog).capabilities
APPLY, DIAG = "netops.example/change.apply", "netops.example/diag.path"
LOOKUP, ISOLATE = "secops.example/ioc.lookup", "secops.example/host.isolate"
SAFE = (LOOKUP, DIAG)
ALL = [Offer(one.name, one.description, safe=str(one.name) in SAFE) for one in KNOWN]


def table(first_row):
    """The rows of a table in Section 4.14, each as a list of cells."""
    rows = SPEC.partition(f"\n{first_row}\n")[2].partition("\n\n")[0].splitlines()[1:]
    return [[cell.strip().strip("`") for cell in row.strip("|").split("|")] for row in rows]


IN_THE_SPEC = table("| # | Ticket | Right answer | Stand-in |")


def test_the_data_is_that_of_the_spec():
    short = [
        [str(number), one["ticket"], one["answer"].rpartition("/")[2]]
        for number, one in TICKETS.items()
    ]
    assert short == [row[:3] for row in IN_THE_SPEC]
    assert len(short) == 20
    assert [[str(one.name), one.description] for one in KNOWN] == table("| Name | Description |")


async def test_the_stand_in_gets_the_13_of_the_spec():
    right = []
    for number, one in TICKETS.items():
        choice = await ScriptedBrain().choose(one["ticket"], ALL)
        if str(choice.offer.name if choice.offer else "none") == one["answer"]:
            right.append(number)
    assert right == [int(row[0]) for row in IN_THE_SPEC if row[3] == "right"]
    assert len(right) == 13


@pytest.mark.parametrize(("name", "words"), table("| Choice | Words |")[:-1])
async def test_every_keyword_of_the_spec_counts(name, words):
    for word in words.split(", "):
        choice = await ScriptedBrain().choose(f"Something about {word.upper()} please", ALL)
        assert (str(choice.offer.name), choice.reason) == (name, f"the ticket says {word!r}")


async def test_the_first_rule_wins():
    choice = await ScriptedBrain().choose("Isolate the host with this hash, VLAN 7", ALL)
    assert str(choice.offer.name) == ISOLATE


class Gateway:
    """gw.noc.example with these routes, and agents behind it that do everything at once."""

    def __init__(self, routes):
        self.routes, self.messages = routes, []
        self.answer = {"jsonrpc": "2.0", "id": 1, "result": {"task": task()}}

    def client(self, file=None):
        transport = httpx.MockTransport(self._handle)
        return httpx.AsyncClient(transport=transport, base_url="https://gw.noc.example:8443")

    def _handle(self, request):
        if self.routes is None:
            raise httpx.ConnectTimeout("")  # httpx has no words for it either
        path = request.url.path
        if path == "/catalog":
            names = [{"name": name, "safe": safe} for name, safe in self.routes.items()]
            return httpx.Response(200, json={"capabilities": names})
        name = path.removeprefix("/cap/").removesuffix("/.well-known/agent-card.json")
        if request.method == "GET":
            url = f"https://gw.noc.example:8443/cap/{name}"
            here = {"url": url, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
            return httpx.Response(200, json={"name": "agent", "supportedInterfaces": [here]})
        message = json.loads(request.content)["params"]["message"]
        self.messages.append((name, message["parts"][0]["text"]))
        return httpx.Response(200, json=self.answer)


async def on_offer(routes):
    """What the NOC offers its brain when its gateway has these routes."""
    async with Gateway(routes).client() as http:
        return await offered(http, KNOWN)


@pytest.mark.parametrize(
    ("routes", "offers"),
    [
        ({}, {}),
        (
            {APPLY: False, LOOKUP: True},
            {f"{APPLY}.srlinux": False, f"{APPLY}.panos": False, LOOKUP: True},
        ),
        (  # the gateway uses the longest name that it knows
            {"netops.example/change": True, f"{APPLY}.panos": False},
            {f"{APPLY}.srlinux": True, f"{APPLY}.panos": False},
        ),
        ({f"{ISOLATE}.now": False, "elsewhere.example/ioc.lookup": True}, {}),
    ],
)
async def test_only_what_has_a_route_now_is_on_offer(routes, offers):
    found = await on_offer(routes)
    assert {str(one.name): one.safe for one in found} == offers
    texts = {one.name: one.description for one in KNOWN}
    assert all(one.description == texts[one.name] for one in found)


async def test_a_rule_without_a_route_gives_none():
    offers = await on_offer({LOOKUP: True})
    choice = await ScriptedBrain().choose("Isolate the host with this hash", offers)
    assert (choice.offer, choice.reason) == (None, f"{ISOLATE!r} is not on offer")


KEY = "sk-ant-not-a-key"
MORE = {  # what an answer has besides its content (docs of the Messages API, December 2026)
    "id": "msg_01XFDUDYJgAACzvnptvVoYEL",
    "type": "message",
    "role": "assistant",
    "model": "claude-haiku-5-5",
    "stop_sequence": None,
    "stop_details": None,
    "usage": {
        "input_tokens": 812,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "output_tokens": 61,
        "service_tier": "standard",
    },
}


def says(stop_reason, *content, **more):
    return 200, MORE | {"content": list(content), "stop_reason": stop_reason} | more


def picks(**choice):
    """The part of an answer in which Claude uses the tool."""
    return {
        "type": "tool_use",
        "id": "toolu_01D7FLrfh4GYq7yT1ULFeyMV",
        "name": "choose_capability",
        "input": choice,
        "caller": {"type": "direct"},
    }


def refuses(status, kind, message):
    error = {"type": kind, "message": message}
    return status, {"type": "error", "error": error, "request_id": "req_011CSHoEeqs5C35K2UUqR7Fy"}


class Claude:
    """api.anthropic.com with a prepared answer. It sees what the SDK sends."""

    def __init__(self, monkeypatch):
        self.asked, self.proxies = [], []
        self.answer = says("tool_use", picks(reason="It stops somewhere", capability=DIAG))
        init = httpx2.AsyncHTTPTransport.__init__

        def made(transport, *args, proxy=None, **more):
            self.proxies.append(proxy)
            init(transport, *args, proxy=proxy, **more)

        monkeypatch.setattr(httpx2.AsyncHTTPTransport, "__init__", made)
        monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", self._handle)

    async def _handle(self, request):
        await request.aread()
        self.asked.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        status, body = self.answer
        headers = {"x-should-retry": "false"}  # or the SDK waits and tries again
        return httpx2.Response(status, json=body, headers=headers, request=request)

    def body(self):
        """The last request."""
        return json.loads(self.asked[-1].content)


@pytest.fixture
def claude(monkeypatch):
    return Claude(monkeypatch)


@pytest.fixture
def usage(tmp_path):
    return tmp_path / "run/usage.jsonl"  # the folder is not there yet


@pytest.fixture
def brain(claude, usage):
    return ClaudeBrain(KEY, usage)


async def test_what_claude_is_asked(claude, brain):
    ticket = "app01 and db02 stopped talking"
    choice = await brain.choose(ticket, ALL)
    assert (str(choice.offer.name), choice.reason) == (DIAG, "It stops somewhere")

    [request] = claude.asked
    assert (request.method, str(request.url)) == ("POST", "https://api.anthropic.com/v1/messages")
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert set(request.extensions["timeout"].values()) == {60}

    body = claude.body()
    # Haiku 5.5 answers temperature, top_p and top_k with HTTP 400
    assert body.keys() == {"model", "max_tokens", "system", "tools", "tool_choice", "messages"}
    assert (body["model"], body["max_tokens"]) == ("claude-haiku-5-5", 4096)
    [tool] = body["tools"]
    forced = {"type": "tool", "name": tool["name"], "disable_parallel_tool_use": True}
    assert body["tool_choice"] == forced
    schema = tool["input_schema"]
    assert schema["required"] == list(schema["properties"]) == ["reason", "capability"]
    names = [str(one.name) for one in ALL]
    assert schema["properties"]["capability"]["enum"] == [*names, "none"]

    [message] = body["messages"]
    assert message["role"] == "user"
    assert ticket not in body["system"]
    before, _, after = message["content"].partition(ticket)
    assert not any(name in before for name in names)
    assert all(f"{one.name}: {one.description}" in after for one in ALL)
    assert "none: " in after


async def test_a_ticket_cannot_know_the_lines_around_it(claude, brain):
    marks = set()
    for _ in range(2):
        await brain.choose("first line\nlast line", ALL)
        lines = claude.body()["messages"][0]["content"].splitlines()
        first = lines.index("first line")
        assert lines[first + 1] == "last line"
        assert lines[first - 1] == lines[first + 2]
        marks.add(lines[first - 1])
    assert len(marks) == 2


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("none", "because"),
        (f"{APPLY}.junos", f"'{APPLY}.junos' is not on offer"),
        (ISOLATE, f"{ISOLATE!r} is not on offer"),  # it is in the catalog, but has no route
        (APPLY, f"{APPLY!r} is not on offer"),
        (DIAG.upper(), f"{DIAG.upper()!r} is not on offer"),
        ("", "'' is not on offer"),
    ],
)
async def test_only_a_name_on_offer_counts(claude, brain, name, reason):
    claude.answer = says("tool_use", picks(reason="because", capability=name))
    offers = [one for one in ALL if str(one.name) != ISOLATE]
    choice = await brain.choose("Isolate it", offers)
    assert (choice.offer, choice.reason) == (None, reason)


GOOD = picks(reason="because", capability=DIAG)
REFUSAL = {
    "type": "refusal",
    "category": "cyber",
    "explanation": "This request was declined by a safety classifier.",
}


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (says("refusal", stop_details=REFUSAL), "refusal"),
        (says("refusal", GOOD, stop_details=REFUSAL), "refusal"),  # it can come after the choice
        (says("max_tokens", GOOD), "max_tokens"),
        (says("end_turn", {"type": "text", "text": DIAG, "citations": None}), "end_turn"),
        (says("tool_use", picks(reason="because")), "tool_use"),
        (says("tool_use", picks(capability=DIAG)), "tool_use"),
        (says("tool_use", picks(reason="because", capability=[DIAG])), "tool_use"),
        (says("tool_use", GOOD, picks(reason="or this", capability=ISOLATE)), "tool_use"),
        (refuses(401, "authentication_error", "invalid x-api-key"), "invalid x-api-key"),
        (refuses(400, "invalid_request_error", "credit balance is too low"), "credit balance"),
        (refuses(529, "overloaded_error", "Overloaded"), "Overloaded"),
        (httpx2.ConnectError("no way there"), "no way there"),
        (httpx2.ReadTimeout("too slow"), "timed out"),
    ],
)
async def test_without_a_whole_answer_nothing_is_chosen(claude, brain, answer, reason, monkeypatch):
    async def no_time(seconds):
        """The SDK tries a lost connection again after a while."""

    monkeypatch.setattr("anyio.sleep", no_time)
    claude.answer = answer
    choice = await brain.choose("Where does it stop?", ALL)
    assert choice.offer is None
    assert reason in choice.reason


async def test_every_answer_leaves_a_line_with_its_tokens(claude, brain, usage):
    await brain.choose("Where does it stop?", ALL)
    claude.answer = says("refusal", stop_details=REFUSAL)
    await brain.choose("Where does it stop?", ALL)
    claude.answer = refuses(401, "authentication_error", "invalid x-api-key")
    await brain.choose("Where does it stop?", ALL)
    lines = list(jsonl.read(usage))
    assert all(abs(line.pop("t") - time.time()) < 60 for line in lines)
    tokens = {"model": "claude-haiku-5-5", "input_tokens": 812, "output_tokens": 61}
    assert lines == [tokens | {"stop_reason": "tool_use"}, tokens | {"stop_reason": "refusal"}]


async def test_no_environment_sends_the_key_elsewhere(claude, brain, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://elsewhere.example")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "another one")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    await brain.choose("Where does it stop?", ALL)
    [request] = claude.asked
    assert request.url.host == "api.anthropic.com"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert claude.proxies == [None]


# The command

HASH, HOST = TICKETS[12]["ticket"], TICKETS[15]["ticket"]


@pytest.fixture
def gateway(monkeypatch):
    gateway = Gateway({APPLY: False, DIAG: True, LOOKUP: True, ISOLATE: False})  # Section 4.5
    monkeypatch.setattr("abr.noc.client.to_gateway", gateway.client)
    return gateway


@pytest.fixture
def key(monkeypatch, tmp_path, usage):
    """The place of the API key, with nothing there yet."""
    file = tmp_path / "anthropic_api_key"
    monkeypatch.setattr("abr.noc.brain.KEYS", (tmp_path / "not here", file))
    monkeypatch.setattr("abr.noc.brain.USAGE", usage)
    return file


def ticket(*argv, stdin=None):
    done = CliRunner().invoke(app, ["noc", "ticket", *argv], input=stdin)
    return done.exit_code, done.stdout, done.stderr


def test_a_safe_one_is_asked_at_once(gateway):
    code, out, err = ticket(HASH)
    assert (code, err) == (0, "")
    assert gateway.messages == [(LOOKUP, HASH)]
    lines = out.splitlines()
    assert lines[:2] == [f"choice:       {LOOKUP}", "reason:       the ticket says 'hash'"]
    assert re.fullmatch(r"context:      [0-9a-f-]{36}", lines[2])
    assert lines[3:] == ["state:        completed", "answer:       done"]


@pytest.mark.parametrize(
    ("argv", "stdin", "sent"),
    [
        ([], "y\n", True),
        ([], "n\n", False),
        ([], "\n", False),
        ([], "", False),  # a script without --yes
        (["--yes"], "", True),
    ],
)
def test_what_changes_something_waits_for_a_yes(gateway, argv, stdin, sent):
    code, out, err = ticket(HOST, *argv, stdin=stdin)
    assert out.startswith(f"choice:       {ISOLATE}\nreason:       the ticket says 'quarantine'\n")
    assert (f"{ISOLATE} is not marked as safe" in err) == (not argv)
    assert code == (0 if sent else 1)
    assert gateway.messages == ([(ISOLATE, HOST)] if sent else [])


def test_a_ticket_that_fits_nothing_goes_nowhere(gateway):
    code, out, err = ticket(TICKETS[17]["ticket"], "--yes")
    assert (code, err) == (1, "")
    assert out == "choice:       none\nreason:       the ticket has none of the keywords\n"
    assert gateway.messages == []


def test_an_unknown_outcome_can_be_asked_about(gateway):
    gateway.answer = jsonrpc_error(1, Code.OUTCOME_UNKNOWN, "")
    code, out, err = ticket(HASH)
    context = re.search(r"^context: +(\S+)$", out, re.M)[1]
    assert code == 3
    assert err.endswith(f"\nask with: abr noc ask {LOOKUP} {context}\n")


def test_without_the_gateway_nothing_is_chosen(gateway):
    gateway.routes = None
    code, out, err = ticket(HASH)
    assert (code, out) == (1, "")
    assert err == "error: the gateway does not say what has a route now: ConnectTimeout\n"


@pytest.mark.parametrize(
    ("content", "mode", "says"),
    [(None, 0, ".secrets/"), ("\n", 0o600, ".secrets/"), (KEY, 0o640, "600"), (KEY, 0o604, "600")],
)
def test_claude_needs_a_key_that_is_private(gateway, claude, key, content, mode, says):
    if content is not None:
        key.write_text(content)
        key.chmod(mode)
    code, out, err = ticket(HASH, "--brain", "claude")
    assert (code, out, err.count("\n")) == (2, "", 1)
    assert says in err
    assert KEY not in err
    assert (gateway.messages, claude.asked) == ([], [])


@pytest.fixture
def with_key(key):
    key.write_text(f"{KEY}\n")
    key.chmod(0o600)
    return key


def test_claude_chooses_and_the_rest_is_the_same(gateway, claude, with_key, usage):
    claude.answer = says("tool_use", picks(reason="Is this file known?", capability=LOOKUP))
    code, out, err = ticket(HASH, "--brain", "claude")
    assert (code, err) == (0, "")
    assert out.startswith(f"choice:       {LOOKUP}\nreason:       Is this file known?\n")
    assert gateway.messages == [(LOOKUP, HASH)]
    enum = claude.body()["tools"][0]["input_schema"]["properties"]["capability"]["enum"]
    assert enum == [*(str(one.name) for one in KNOWN), "none"]
    assert len(list(jsonl.read(usage))) == 1


def test_words_from_outside_do_not_control_the_terminal(gateway, claude, with_key):
    words = "It says\n\n  \x1b[2Jisolate\r\u202e it\nchoice:       fake"
    claude.answer = says("tool_use", picks(reason=words, capability="none"))
    _, out, _ = ticket(HASH, "--brain", "claude")
    said = "It says \ufffd[2Jisolate \ufffd it choice: fake"
    assert out == f"choice:       none\nreason:       {said}\n"


def test_the_key_never_shows(gateway, claude, with_key, tmp_path, caplog, monkeypatch):
    async def no_time(seconds):
        """The SDK tries a lost connection again after a while."""

    monkeypatch.setattr("anyio.sleep", no_time)
    good = says("tool_use", picks(reason="Is this file known?", capability=LOOKUP))
    wrong = refuses(401, "authentication_error", "invalid x-api-key")
    for answer in (good, wrong, httpx2.ConnectError("no way there")):
        claude.answer = answer
        with caplog.at_level(logging.DEBUG):
            _, out, err = ticket(HASH, "--brain", "claude")
        assert out
        assert KEY not in out + err
    assert all(request.headers["authorization"] == f"Bearer {KEY}" for request in claude.asked)
    assert "https://api.anthropic.com/v1/messages" in caplog.text  # so the log was on
    assert KEY not in caplog.text
    written = [file for file in tmp_path.rglob("*") if file.is_file() and file != with_key]
    assert written
    assert not any(KEY in file.read_text() for file in written)


# make brain-eval


@pytest.fixture
def runs(monkeypatch, tmp_path):
    monkeypatch.setattr(p11, "RUNS", tmp_path / "runs")
    return tmp_path / "runs"


def test_the_stand_in_is_asked_once_and_leaves_no_file(runs, capsys):
    assert p11.main(["scripted"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].split() == ["1", f"{APPLY}.srlinux", "right"]
    assert out[2].split() == ["3", f"{APPLY}.srlinux", "none"]
    assert out[19].split() == ["20", "none", ISOLATE]
    assert out[20:] == ["13 of 20 right in 1 run"]
    assert not runs.exists()


def test_claude_is_asked_three_times_and_every_answer_is_kept(
    claude, with_key, usage, runs, capsys
):
    usage.parent.mkdir()
    jsonl.write(usage, [{"input_tokens": 1_000_000, "output_tokens": 1_000_000}])  # yesterday
    claude.answer = says("tool_use", picks(reason="Is this file known?", capability=LOOKUP))
    assert p11.brain_claude() == (None, "not asked yet, make brain-eval BRAIN=claude needs a key")
    assert p11.main(["claude"]) == 0
    asked = [json.loads(request.content)["messages"][0]["content"] for request in claude.asked]
    assert len(asked) == 60
    assert all(sum(one["ticket"] in text for text in asked) == 3 for one in TICKETS.values())

    [file] = runs.iterdir()
    assert re.fullmatch(r"\d{8}T\d{6}Z-brain-claude\.json", file.name)
    record = json.loads(file.read_text())
    assert record["tickets"]["11"] == {
        "right": LOOKUP,
        "answers": [LOOKUP] * 3,
        "reasons": ["Is this file known?"] * 3,
    }
    assert record["usd"] == pytest.approx(0.006702)  # 60 times 812 tokens in and 61 out

    out = capsys.readouterr().out.splitlines()
    assert out[0].split(maxsplit=2) == ["1", f"{APPLY}.srlinux", ", ".join([LOOKUP] * 3)]
    assert out[10].split(maxsplit=2) == ["11", LOOKUP, "right, right, right"]
    summary = f"4 of 20 right in 3 runs, ticket 20 answered {LOOKUP}, 0.01 USD"
    assert out[20:] == [summary, f"written to {file}"]
    assert p11.brain_claude() == (None, summary)


def test_answers_can_differ_between_the_runs(runs):
    runs.mkdir()
    right = {str(number): {"right": "none", "answers": ["none"] * 3} for number in range(1, 20)}
    last = {"right": "none", "answers": ["none", ISOLATE, "none"]}
    record = {"version": p11.version(), "tickets": right | {"20": last}, "usd": 0.0149}
    (runs / "20261226T180000Z-brain-claude.json").write_text(json.dumps(record))
    said = f"19 to 20 of 20 right in 3 runs, ticket 20 answered none or {ISOLATE}, 0.01 USD"
    assert p11.brain_claude() == (None, said)

    old = record | {"version": "of another prompt"}
    (runs / "20261227T180000Z-brain-claude.json").write_text(json.dumps(old))
    assert p11.brain_claude() == (None, f"{said}, but brain.py or its data have changed since")


@pytest.mark.parametrize(
    ("holder", "name"), [(brains, "__file__"), (brains, "CATALOG"), (p11, "TICKETS")]
)
def test_the_version_is_that_of_the_prompt_the_list_and_the_tickets(
    monkeypatch, tmp_path, holder, name
):
    before = p11.version()
    other = tmp_path / "other"
    other.write_text("something else")
    monkeypatch.setattr(holder, name, other)
    assert p11.version() != before


def test_a_call_without_an_answer_is_no_result(claude, with_key, runs, capsys):
    claude.answer = refuses(401, "authentication_error", "invalid x-api-key")
    assert p11.main(["claude"]) == 1
    out, err = capsys.readouterr()
    assert "60 of 60 calls got no answer" in err
    assert "invalid x-api-key" in err
    assert (out, runs.exists()) == ("", False)


def test_the_evaluation_needs_the_key_too(claude, key, runs, capsys):
    assert p11.main(["claude"]) == 2
    assert ".secrets/" in capsys.readouterr().err
    assert claude.asked == []


def test_a_wrong_name_does_not_ask_claude(claude, with_key, capsys):
    with pytest.raises(SystemExit) as stop:
        p11.main(["cluade"])
    assert stop.value.code == 2
    assert "invalid choice: 'cluade'" in capsys.readouterr().err
    assert claude.asked == []
