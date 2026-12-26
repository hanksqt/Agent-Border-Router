import os
import resource
import stat
from contextlib import contextmanager

import pytest

from abr.dataplane.owners import Owners
from abr.names import Capability

CHANGE = Capability.parse("netops.example/change")
APPLY = Capability.parse("netops.example/change.apply")
DIAG = Capability.parse("netops.example/diag")
OPS, GUEST = "lan/noc-ops", "lan/noc-guest"


@pytest.fixture
def file(tmp_path):
    return tmp_path / "state" / "owners.jsonl"


def origin(owners, capability, id="c-1", who=OPS, kind="context"):
    owner = owners.find(kind, id, who, capability)
    return owner and owner.origin


@contextmanager
def room_for(octets, file):
    """The disk is full after so many octets more."""
    before = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (file.stat().st_size + octets, before[1]))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, before)


def test_an_entry_is_found_for_every_name_the_announced_one_covers(file):
    owners = Owners(file)
    owners.remember("task", "t-1", OPS, "east.example", CHANGE)
    for asked in (CHANGE, APPLY):
        found = owners.find("task", "t-1", OPS, asked)
        assert (found.who, found.origin, found.name) == (OPS, "east.example", CHANGE)
    assert owners.find("task", "t-1", OPS, DIAG) is None
    assert owners.find("context", "t-1", OPS, CHANGE) is None
    assert owners.find("task", "t-2", OPS, CHANGE) is None


def test_a_client_can_use_one_context_for_several_capabilities(file):
    owners = Owners(file)
    owners.remember("context", "c-1", OPS, "east.example", CHANGE)
    owners.remember("context", "c-1", OPS, "west.example", DIAG)
    owners.remember("context", "c-1", OPS, "noc.example", APPLY)
    for memory in (owners, Owners(file), Owners(file)):  # each start writes the file again
        assert origin(memory, DIAG) == "west.example"
        assert origin(memory, CHANGE) == "east.example"
        assert origin(memory, APPLY) == "noc.example"  # the longest name wins, as for routes


def test_nobody_sees_or_takes_the_id_of_somebody_else(file):
    owners = Owners(file)
    owners.remember("context", "c-1", OPS, "east.example", CHANGE)
    assert owners.foreign("context", "c-1", GUEST)
    assert not owners.foreign("context", "c-1", OPS)
    assert not owners.foreign("context", "c-2", GUEST)
    assert owners.find("context", "c-1", GUEST, CHANGE) is None
    for name in (CHANGE, DIAG):
        assert owners.remember("context", "c-1", GUEST, "west.example", name) is None
    assert origin(owners, CHANGE) == "east.example"
    assert not owners.foreign("context", "c-1", OPS)


def test_another_attempt_moves_an_entry(file):
    owners = Owners(file)
    owners.remember("context", "c-1", OPS, "east.example", CHANGE)
    owners.remember("context", "c-1", OPS, "west.example", CHANGE)
    assert origin(owners, CHANGE) == "west.example"


def test_an_entry_that_somebody_used_since_is_not_forgotten(file):
    """Two requests with one new context id. The first was not done, the second was."""
    owners = Owners(file)
    first = owners.remember("context", "c-1", OPS, "east.example", CHANGE)
    second = owners.remember("context", "c-1", OPS, "east.example", CHANGE)
    owners.forget("context", "c-1", first)
    assert origin(owners, CHANGE) == "east.example"
    owners.forget("context", "c-1", second)
    owners.forget("context", "c-1", second)
    assert origin(owners, CHANGE) is None
    assert not owners.foreign("context", "c-1", GUEST)


def test_forgetting_one_capability_leaves_the_others(file):
    owners = Owners(file)
    gone = owners.remember("context", "c-1", OPS, "east.example", CHANGE)
    owners.remember("context", "c-1", OPS, "west.example", DIAG)
    owners.forget("context", "c-1", gone)
    for memory in (owners, Owners(file)):
        assert origin(memory, CHANGE) is None
        assert origin(memory, DIAG) == "west.example"


def test_a_restart_changes_nothing(file):
    owners = Owners(file)
    owners.remember("task", "t-1", OPS, "east.example", CHANGE)
    owners.remember("context", 'c\n"é\u2028', GUEST, "west.example", DIAG)
    owners.remember("context", "c-1", OPS, "east.example", CHANGE)
    owners.remember("context", "c-1", OPS, "west.example", CHANGE)
    gone = owners.remember("context", "c-2", OPS, "east.example", CHANGE)
    owners.forget("context", "c-2", gone)
    for _ in range(3):
        owners = Owners(file)
        assert origin(owners, CHANGE, "t-1", OPS, "task") == "east.example"
        assert origin(owners, DIAG, 'c\n"é\u2028', GUEST) == "west.example"
        assert origin(owners, CHANGE) == "west.example"
        assert origin(owners, CHANGE, "c-2") is None


def test_a_line_that_broke_off_costs_only_itself(file):
    owners = Owners(file)
    owners.remember("task", "t-1", OPS, "east.example", CHANGE)
    with file.open("ab") as broken:
        broken.write(b'\n{"kind": "task", "id": "t-2", "who": "lan/no')
    owners.remember("task", "t-3", OPS, "east.example", CHANGE)
    owners = Owners(file)
    assert [origin(owners, CHANGE, f"t-{n}", kind="task") for n in (1, 2, 3)] == [
        "east.example",
        None,
        "east.example",
    ]


@pytest.mark.parametrize(
    "line",
    [
        "5",
        "[]",
        "{}",
        '{"kind": "task", "id": "t-2"}',
        '{"kind": "task", "id": "t-2", "who": "lan/a", "origin": "a.example", "name": "no name"}',
        '{"kind": "task", "id": [], "who": "lan/a", "origin": "a.example", "name": "a.example/a"}',
        "\ufffd" * 3,
        "[" * 100_000,
    ],
)
def test_a_line_that_makes_no_sense_is_skipped(file, line):
    Owners(file).remember("task", "t-1", OPS, "east.example", CHANGE)
    with file.open("a") as lines:
        lines.write("\n" + line)
    assert origin(Owners(file), CHANGE, "t-1", kind="task") == "east.example"


def test_the_oldest_go_first(file):
    owners = Owners(file, size=3)
    for id in ("c-1", "c-2", "c-3"):
        owners.remember("context", id, OPS, "east.example", CHANGE)
    owners.remember("context", "c-1", OPS, "east.example", CHANGE)  # used again, so not the oldest
    assert not owners.forgetful
    owners.remember("context", "c-4", OPS, "east.example", CHANGE)
    for memory in (owners, Owners(file, size=3), Owners(file, size=3)):
        ids = [n for n in range(1, 5) if origin(memory, CHANGE, f"c-{n}")]
        assert ids == [1, 3, 4]
        assert memory.forgetful  # an id that is not here may have been here


def test_what_was_forgotten_on_purpose_is_no_gap(file):
    owners = Owners(file, size=1)
    owners.forget("context", "c-1", owners.remember("context", "c-1", OPS, "east.example", CHANGE))
    owners.remember("context", "c-2", OPS, "east.example", CHANGE)
    assert not owners.forgetful
    assert not Owners(file, size=1).forgetful


def test_a_full_disk_is_reported_and_costs_nothing_that_was_written(file):
    owners = Owners(file)
    owners.remember("context", "c-1", OPS, "east.example", CHANGE)
    with room_for(20, file):
        for id in ("c-2", "c-3"):  # the first write is cut off, the second writes nothing
            with pytest.raises(OSError):
                owners.remember("context", id, OPS, "east.example", CHANGE)
    assert origin(owners, CHANGE, "c-2") == "east.example"  # known until the next start
    owners.remember("context", "c-4", OPS, "east.example", CHANGE)
    owners = Owners(file)
    assert [n for n in range(1, 5) if origin(owners, CHANGE, f"c-{n}")] == [1, 4]


def test_the_file_does_not_grow_without_end(file):
    owners = Owners(file, size=10)
    owners.remember("task", "t-1", OPS, "east.example", DIAG)
    longest = 0
    for n in range(500):
        owners.remember("context", f"c-{n % 5}", OPS, "east.example", CHANGE)
        longest = max(longest, len(file.read_bytes().splitlines()))
    assert 15 < longest < 20  # 6 entries, and 10 more lines before it is written again
    owners = Owners(file)
    assert origin(owners, DIAG, "t-1", kind="task") == "east.example"
    assert all(origin(owners, CHANGE, f"c-{n}") for n in range(5))
    assert os.listdir(file.parent) == [file.name]


def test_writing_the_file_again_can_fail_without_loss(file):
    owners = Owners(file)
    owners.remember("context", "c-1", OPS, "east.example", CHANGE)
    before = file.read_bytes()
    file.parent.chmod(0o500)
    try:
        with pytest.raises(OSError):
            Owners(file)
    finally:
        file.parent.chmod(0o700)
    assert file.read_bytes() == before
    file.with_suffix(".new").write_bytes(before.replace(b"c-1", b"c-2"))  # left by an earlier try
    for _ in range(2):
        assert origin(Owners(file), CHANGE) == "east.example"
        assert origin(Owners(file), CHANGE, "c-2") is None


def test_only_the_gateway_can_read_the_file(file):
    mask = os.umask(0)
    try:
        owners = Owners(file, size=1)
        for _ in range(20):
            owners.remember("context", "c-1", OPS, "east.example", CHANGE)
            assert stat.S_IMODE(file.stat().st_mode) == 0o600
    finally:
        os.umask(mask)
