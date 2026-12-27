"""The two texts about ABRP say what the code does, and every page can be read and followed."""

import json
import re
import subprocess

import pytest

from abr import ROOT, discovery, gateway, health, names, transport
from abr.checks import p13
from abr.config import Dns, GatewayConfig, Neighbor
from abr.core import checks, rib
from abr.core.reasons import Reason
from abr.crypto import grant
from abr.dataplane import exchange, forward, listeners, owners, rpc
from abr.dataplane.errors import Code
from abr.session import fsm, manager
from abr.wire import codec
from abr.wire.messages import MAX_HOPS, SAFE, MessageType, Role

TEXTS = ["docs/protocol.md", "draft/draft-shih-agent-border-routing-00.md"]
VECTORS = json.loads((ROOT / "tests/golden/vectors.json").read_text())


def default(model, field):
    return model.model_fields[field].default


def numbered(items):
    return ", ".join(f"{item.value} {item.name}" for item in items)


# What both texts have to say, in these words. The factors in the timer table are in test_fsm.py
SAID = [
    f"domain has at most {names.MAX_DOMAIN} octets",
    f"capability at most {names.MAX_CAPABILITY}.",
    f"{codec.MAGIC:#x}",
    f"every message starts with {codec.HEADER_OCTETS} octets",
    f"{codec.HEADER_OCTETS} to {codec.MAX_OCTETS}",
    numbered(MessageType),
    f"{Role.PROVIDER} provider, {Role.CUSTOMER} customer, {Role.PEER} lateral peer",
    ", ".join(f"{number} {name}" for number, name in codec.KNOWN.items()),
    f"{codec.CRITICAL:#x} critical",
    f"seconds, {codec.MIN_LIFETIME} to {codec.MAX_LIFETIME}",
    f"{SAFE:#04x} safe",
    f"hop count | 1 | 1 to {MAX_HOPS} |",
    f"up to {codec.MAX_TEXT} octets of utf-8",
    f"algorithm | 1 | {grant.ED25519}, ed25519",
    f"seconds, at least {fsm.LOWEST_HOLD_TIME}",
    f"stay down for {fsm.PENALTY:g} s",
    f"after a session that lasted {fsm.STABLE_TIME:g} s",
    f"local agent {rib.OWN}, from a customer {rib.PREFERENCE[Role.PROVIDER]}, "
    f"from a lateral peer {rib.PREFERENCE[Role.PEER]}, "
    f"from a provider {rib.PREFERENCE[Role.CUSTOMER]}",
    f"wait until {forward.START_LIMIT + checks.CLOCK_DIFFERENCE:g} s after the request was sent",
    f"asks again after {forward.CARD_WAITS[0] * 1000:g} ms",
    f"key{default(Dns, 'protocol_key')}=",
    # The table of timers and limits
    f"| connect timer | {manager.CONNECT_TIME:g} s",
    f"| open timer | {fsm.OPEN_TIME:g} s",
    f"| hold time | {default(GatewayConfig, 'hold_time')} s offered",
    f"| dns lookup | {discovery.LIMIT:g} s",
    f"the question goes out again after {discovery.TRY:g} s",
    f"| dial backoff | {fsm.FIRST_WAIT:g} s, doubling up to {fsm.LONGEST_WAIT:g} s",
    f"| route lifetime | {default(GatewayConfig, 'route_lifetime')} s |",
    f"| sweep | {gateway.SWEEP:g} s",
    f"| clock difference allowed | {checks.CLOCK_DIFFERENCE:g} s",
    f"| next hop block | {forward.BLOCK:g} s",
    f"| routes per neighbor | {default(Neighbor, 'max_routes')} |",
    f"| hops | {MAX_HOPS}",
    f"| agent probe | every {health.EVERY:g} s, timeout {health.TIMEOUT:g} s",
    f"{health.FAILURES} failures in a row mean down, {health.SUCCESSES} successes mean up again",
    f"| request to next hop | connect {exchange.CONNECT:g} s, read {exchange.READ:g} s, "
    f"write {exchange.WRITE:g} s |",
    f"| start limit of a request | {forward.START_LIMIT:g} s",
    f"| retry waits | {', '.join(f'{wait * 1000:g}' for wait in forward.WAITS)} ms",
    f"| http connections kept open | server {listeners.KEEP} s, client {transport.KEEP:g} s",
    f"| request body | {forward.MAX_BODY // 2**20} mib",
    f"| answer body | {exchange.MAX_ANSWER // 2**20} mib",
    f"| remembered tasks and contexts | {owners.Owners.__init__.__defaults__[0]:,} per gateway",
    f"| task and context ids | {rpc._MAX_ID} characters",
]


@pytest.fixture(params=TEXTS)
def text(request):
    """Without the marks for code, and without the stars at values that all domains should share."""
    return (ROOT / request.param).read_text().replace("`", "").replace(" * |", " |")


@pytest.mark.parametrize("words", SAID)
def test_a_text_has_the_codes_and_limits_of_the_code(text, words):
    assert words.lower() in " ".join(text.split()).lower()


def test_a_text_has_the_reasons_and_the_errors_of_the_code(text):
    reasons = re.findall(r"^\| (\d+) \| ([a-z_]+) \|", text, re.M)
    assert reasons == [(str(number), reason) for number, reason in enumerate(Reason, 1)]
    errors = re.findall(r"^\| (-\d+) \| (\w+) \|", text, re.M)
    assert errors == [(str(code.value), code.name) for code in Code if code >= Code.TOO_LATE]


def test_a_text_has_the_notifications_that_the_code_sends(text):
    source = "".join(
        (ROOT / "src/abr" / name).read_text() for name in ("wire/codec.py", "session/fsm.py")
    )
    sent = set(re.findall(r"\b(?:WireError|_refuse|Notification)\((\d), (\d+), ", source))
    sent |= {("6", subcode) for subcode in re.findall(r"\b_cease\((\d), ", source)}
    assert len(sent) == 16
    assert set(re.findall(r"^\| (\d) \| (\d+) \| \w+: ", text, re.M)) == sent


def size(text, field, *lengths):
    """Octets of the table that has this field. Every n in it is the next of these lengths."""
    [table] = [t for t in re.findall(r"(?:^\|.+\n)+", text, re.M) if f"\n| {field} |" in t]
    left, total = list(lengths), 0
    for octets in re.findall(r"^\| [^|]+ \| (\d+|1 \+ n|n|rest) \|", table, re.M):
        total += int(octets) if octets.isdigit() else left.pop(0) + (octets == "1 + n")
    assert not left
    return total


def test_the_fields_in_a_text_add_up_to_the_messages_of_the_code(text):
    east, hub, name = (
        len(x) for x in ("east.example", "hub.example", "netops.example/change.apply")
    )
    header, attribute = codec.HEADER_OCTETS, size(text, "Value", 0)
    path = size(text, "Hop Count", east)
    granted = size(text, "Serial", len("netops.example"), len("change.apply"), east)
    attributes = 3 * attribute + size(text, "Issued") + path + granted
    another_hop = size(text, "Hop Count", hub) - 1
    assert {
        "open": header + size(text, "Boot ID", east, 2 + len("abr/0.1.0")),
        "withdraw": header + size(text, "Withdrawn Length", 1 + name, 0, 0),
        "update_hop_1": header + size(text, "Withdrawn Length", 0, name, attributes),
        "update_hops_1_2": header
        + size(text, "Withdrawn Length", 0, name, attributes + another_hop),
    }.items() <= {name: message["octets"] for name, message in VECTORS["messages"].items()}.items()


def test_a_text_has_the_test_vectors(text):
    printed = "".join(text.split())
    for key in VECTORS["keys"].values():
        assert key["public"] in printed
        assert key["key_id"] in printed
    for value in VECTORS["intermediate"].values():
        assert value in printed
    for message in VECTORS["messages"].values():
        assert message["hex"] in printed or message["sha256"] in printed


MADE = " Created file build/draft/abrp.txt\n Created file build/draft/abrp.html\n"
MISSING = "*** KRAMDOWN_OFFLINE: Inserting broken reference for reference.RFC.9688.xml"
NOBODY = 'abrp.xml(0): Error: IDREF attribute target references an unknown ID "NOBODY", at None'


@pytest.mark.parametrize(
    ("code", "out", "err", "verdict"),
    [
        (0, MADE, "", (True, "text and HTML built, 0 errors")),
        (0, MADE, MISSING, (False, MISSING)),
        (0, MADE, "abrp.xml(15): Warning: too wide", (False, "abrp.xml(15): Warning: too wide")),
        (2, "", NOBODY, (False, NOBODY)),
        (
            2,
            "",
            "make: *** [Makefile:9: draft] Error 1",
            (False, "make: *** [Makefile:9: draft] Error 1"),
        ),
    ],
)
def test_a_draft_with_a_broken_reference_is_not_built(monkeypatch, code, out, err, verdict):
    """What kramdown-rfc 1.7.31 and xml2rfc 3.35.0 print. Only one of them has an exit code."""

    def run(argv, **options):
        return subprocess.CompletedProcess(argv, code, out, err)

    monkeypatch.setattr(subprocess, "run", run)
    assert p13.draft() == verdict


# All pages


def tracked(*patterns):
    listed = subprocess.run(
        ["git", "ls-files", *patterns], cwd=ROOT, capture_output=True, text=True, check=True
    )
    return [ROOT / name for name in listed.stdout.splitlines()]


PAGES = tracked("*.md")


@pytest.mark.parametrize("page", PAGES, ids=lambda page: str(page.relative_to(ROOT)))
def test_a_page_has_no_dashes_and_no_emojis(page):
    text = page.read_text()
    assert text.isascii()
    prose = re.sub(r"^ *(```|~~~).*?^ *\1|<!--.*?-->|`[^`]*`", "", text, flags=re.M | re.S)
    assert re.findall(r"^.*\w *--.*$", prose, re.M) == []


def anchors(page):
    """As GitHub makes them out of headings."""
    headings = re.findall(r"^#+ (.+)$", page.read_text(), re.M)
    return {re.sub(r"[^\w -]", "", heading.lower()).replace(" ", "-") for heading in headings}


@pytest.mark.parametrize("page", PAGES, ids=lambda page: str(page.relative_to(ROOT)))
def test_every_relative_link_of_a_page_leads_somewhere(page):
    for link in re.findall(r"\]\((?!https?:)([^)\s]+)\)", page.read_text()):
        name, _, anchor = link.partition("#")
        target = page.parent / name if name else page
        assert target.exists(), link
        assert not anchor or anchor in anchors(target), link
