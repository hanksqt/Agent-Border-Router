"""Follow-ups to a task (Section 3.21): who may name it, where it goes, what a gateway remembers."""

import asyncio
import json

import pytest
from hops import http, says
from network import EAST, HUB, NOC, WEST, offer
from sessions import until
from stage import APPLY, DIAG, LOOKUP, Stage, answered, done, error_of, failed, message, on, task

from abr.dataplane import forward
from abr.dataplane.errors import Code
from abr.names import Capability

FASTER = Capability.parse("netops.example/change.apply.srlinux")
OPS, GUEST = "lan/noc-ops", "lan/noc-guest"


@pytest.fixture
async def stage(certificates, tmp_path, monkeypatch):
    monkeypatch.setattr(forward, "WAITS", (0.001, 0.001, 0.001))
    stage = Stage(certificates, tmp_path)
    yield stage
    await stage.transport.aclose()


async def hangs_up(asked, writer):
    writer.close()


def about(method, task="t-1", context="c-1"):
    """The params of each method when it is about this task or context."""
    return {
        "SendMessage": message(taskId=task, contextId=context),
        "SendStreamingMessage": message(taskId=task),
        "GetTask": {"id": task},
        "CancelTask": {"id": task},
        "SubscribeToTask": {"id": task},
        "ListTasks": {"contextId": context},
    }[method]


FOLLOW_UPS = sorted(
    ["SendMessage", "SendStreamingMessage", "GetTask", "CancelTask", "SubscribeToTask", "ListTasks"]
)


@pytest.mark.parametrize("method", FOLLOW_UPS)
async def test_it_goes_to_the_domain_that_has_the_task(stage, method):
    """gw-noc has asked west. East is the better way again, but it knows nothing of the task."""
    stage.net.cut(EAST, HUB)
    stage.net.cut(EAST, NOC)
    stage.net.settle()
    async with stage.hop(HUB, says(done(by=WEST))) as hub:
        await stage.client("SendMessage", message())
        assert hub.asked[0].headers["abrp-origin"] == WEST
        stage.net.connect((EAST, NOC))
        stage.net.settle()
        assert stage.core.best_for(APPLY).origin == EAST
        response = await stage.client(method, about(method), FASTER)
        assert "result" in response.json()
    assert hub.asked[1].headers["abrp-origin"] == WEST
    assert hub.asked[1].headers["abrp-requested"] == str(FASTER)
    assert hub.asked[1].path == "/fwd/netops.example/change.apply"


async def test_a_neighbor_tells_only_its_best_route(stage):
    """A known limit. West still has the task, but gw-hub prefers east again and says no more of it.

    BGP has the same gap and closes it with ADD-PATH (RFC 7911).
    """
    stage.net.cut(EAST, HUB)
    stage.net.cut(EAST, NOC)
    stage.net.settle()
    async with stage.hop(HUB, says(done(by=WEST))) as hub:
        await stage.client("SendMessage", message())
        stage.net.connect((EAST, HUB))
        stage.net.settle()
        assert stage.net[HUB].best_to(APPLY, WEST)
        response = await stage.client("GetTask", {"id": "t-1"})
    assert error_of(response) == Code.TASK_OWNER_UNREACHABLE  # and it is never moved to east
    assert len(hub.asked) == 1


@pytest.mark.parametrize("method", FOLLOW_UPS)
async def test_a_task_of_somebody_else_looks_like_one_that_does_not_exist(stage, method):
    async with stage.hop(EAST, says(done())) as east:
        await stage.client("SendMessage", message())
        theirs = await stage.client(method, about(method), who="noc-guest")
        assert error_of(theirs) == Code.TASK_NOT_FOUND
        if method != "ListTasks":  # a context that nobody knows is a case of its own, see below
            nobodys = await stage.client(method, about(method, "t-9", "c-9"), who="noc-guest")
            assert theirs.json() == nobodys.json()
    assert len(east.asked) == 1


async def test_a_message_may_only_refer_to_tasks_of_the_client(stage):
    async with stage.hop(EAST, says(done("t-1"), done("t-2", "c-2"))) as east:
        await stage.client("SendMessage", message())
        await stage.client("SendMessage", message(), who="noc-guest")
        for others, code in ((["t-1"], None), (["t-1", "t-2"], Code.TASK_NOT_FOUND)):
            response = await stage.client("SendMessage", message(referenceTaskIds=others))
            assert response.json().get("error", {}).get("code") == code
    assert len(east.asked) == 3


async def test_a_task_that_is_only_referred_to_also_decides_where_a_message_goes(stage):
    stage.net.cut(EAST, HUB)
    stage.net.settle()
    async with stage.hop(EAST, says(done())), stage.hop(HUB, says(done(by=WEST))) as hub:
        stage.owners.remember("task", "t-west", OPS, WEST, APPLY)
        await stage.client("SendMessage", message(referenceTaskIds=["t-west"]))
    assert hub.asked[0].headers["abrp-origin"] == WEST


async def test_the_context_says_more_than_a_task_that_is_only_referred_to(stage):
    stage.owners.remember("task", "t-west", OPS, WEST, APPLY)
    stage.owners.remember("context", "c-east", OPS, EAST, APPLY)
    async with stage.hop(EAST, says(done())) as east, stage.hop(HUB, says(done(by=WEST))) as hub:
        mixed = message(contextId="c-east", referenceTaskIds=["t-west"])
        await stage.client("SendMessage", mixed)
    assert (len(east.asked), len(hub.asked)) == (1, 0)


async def test_a_known_id_never_changes_its_owner(stage):
    """Not by a client that mixes them up, and not by an agent that answers with one of another."""
    stage.owners.remember("task", "t-east", OPS, EAST, APPLY)
    stage.owners.remember("context", "c-west", OPS, WEST, APPLY)
    before = stage.file.read_text()
    async with stage.hop(EAST, says(done("t-east", "c-west"))):
        await stage.client("GetTask", {"id": "t-east"})
        assert stage.file.read_text() == before  # asking again and again does not fill it
        await stage.client("SendMessage", message(taskId="t-east", contextId="c-west"))
    assert where(stage, "c-west") == WEST


async def test_the_owner_is_out_of_reach(stage):
    async with stage.hop(EAST, says(done())):
        await stage.client("SendMessage", message())
    stage.net[EAST].local_down(APPLY)
    stage.net.settle()
    async with stage.hop(HUB, says(done(by=WEST))) as hub:
        response = await stage.client("GetTask", {"id": "t-1"})
        assert error_of(response) == Code.TASK_OWNER_UNREACHABLE
        assert "result" in (await stage.client("SendMessage", message())).json()  # to west
    assert len(hub.asked) == 1


@pytest.mark.parametrize("code", [Code.NO_ROUTE, Code.NEXT_HOP_UNREACHABLE, Code.LOOP_DETECTED])
async def test_the_owner_is_out_of_reach_for_the_next_gateway(stage, code):
    async with stage.hop(EAST, says(done(), failed(code))) as east:
        await stage.client("SendMessage", message())
        response = await stage.client("GetTask", {"id": "t-1"})
    assert error_of(response) == Code.TASK_OWNER_UNREACHABLE
    assert len(east.asked) == 5


@pytest.mark.parametrize("code", [Code.TOO_LATE, Code.TASK_NOT_FOUND, Code.NOT_PERMITTED])
async def test_other_errors_about_a_task_stay_what_they_are(stage, code):
    async with stage.hop(EAST, says(done(), failed(code))) as east:
        await stage.client("SendMessage", message())
        assert error_of(await stage.client("GetTask", {"id": "t-1"})) == code
    assert len(east.asked) == 2


async def test_the_path_to_the_owner_changes(stage):
    async with stage.hop(EAST, says(done())), stage.hop(HUB, says(answered(task()))) as hub:
        await stage.client("SendMessage", message())
        stage.net.cut(EAST, NOC)
        stage.net.settle()
        assert "result" in (await stage.client("GetTask", {"id": "t-1"})).json()
    assert hub.asked[0].headers["abrp-origin"] == EAST


async def test_everything_is_remembered_across_a_restart(stage):
    async with stage.hop(EAST, says(done())) as east:
        await stage.client("SendMessage", message(contextId="mine"))
        stage.restart()
        assert "result" in (await stage.client("GetTask", {"id": "t-1"})).json()
        assert "result" in (await stage.client("ListTasks", {"contextId": "mine"})).json()
        response = await stage.client("GetTask", {"id": "t-1"}, who="noc-guest")
        assert error_of(response) == Code.TASK_NOT_FOUND
    assert len(east.asked) == 3


# A context id that the client chose


async def test_it_is_in_the_file_before_the_request_leaves(stage):
    files = []

    async def looks(asked, writer):
        files.append(stage.file.read_text())
        writer.write(done())

    async with stage.hop(EAST, looks):
        await stage.client("SendMessage", message(contextId="mine"))
    entry = json.loads(files[0])
    assert (entry["id"], entry["origin"]) == ("mine", EAST)


def where(stage, id="mine", name=APPLY, who=OPS):
    entry = stage.owners.find("context", id, who, name)
    return entry and entry.origin


async def test_after_an_unknown_outcome_the_client_can_ask_for_it(stage):
    async with stage.hop(EAST, hangs_up) as east:
        response = await stage.client("SendMessage", message(contextId="mine"))
        assert error_of(response) == Code.OUTCOME_UNKNOWN
        assert where(stage) == EAST
        stage.net.cut(EAST, NOC)  # the best way now leads somewhere else
        stage.net[HUB].block(EAST, 5)
        stage.net.settle()
        assert stage.core.best_for(APPLY).origin == WEST
        response = await stage.client("ListTasks", {"contextId": "mine"})
        assert error_of(response) == Code.TASK_OWNER_UNREACHABLE  # never an empty list of west's
    assert len(east.asked) == 1


@pytest.mark.parametrize("code", [Code.NO_ROUTE, Code.TOO_LATE, Code.INTERNAL_ERROR])
async def test_it_is_forgotten_if_nothing_was_done(stage, code):
    async with stage.hop(EAST, says(failed(code))):
        assert error_of(await stage.client("SendMessage", message(contextId="mine"))) == code
    assert where(stage) is None
    stage.restart()
    assert where(stage) is None


async def test_it_is_kept_if_nobody_knows_what_the_error_means(stage):
    async with stage.hop(EAST, says(failed(-31599))):
        assert error_of(await stage.client("SendMessage", message(contextId="mine"))) == -31599
    assert where(stage) == EAST


async def test_it_is_kept_if_the_agent_answered_with_an_error(stage):
    async with stage.hop(EAST, says(failed(Code.INVALID_PARAMS, by=EAST))):
        await stage.client("SendMessage", message(contextId="mine"))
    assert where(stage) == EAST


async def test_it_moves_with_the_request(stage):
    async def dies(asked, writer):
        stage.net[EAST].local_down(APPLY)
        stage.net.settle()
        writer.write(failed(Code.NO_ROUTE))

    async with stage.hop(EAST, dies), stage.hop(HUB, hangs_up):
        response = await stage.client("SendMessage", message(contextId="mine"))
    assert error_of(response) == Code.OUTCOME_UNKNOWN
    assert where(stage) == WEST


async def test_it_also_moves_to_another_announced_name(stage):
    """The longer name comes first when the client asks for it, so the old entry has to go."""
    offer(stage.net[WEST], WEST, FASTER)
    stage.net.settle()

    async def dies(asked, writer):
        stage.net[WEST].local_down(FASTER)
        stage.net.settle()
        writer.write(failed(Code.NO_ROUTE))

    async with stage.hop(HUB, dies), stage.hop(EAST, hangs_up):
        await stage.client("SendMessage", message(contextId="mine"), FASTER)
    assert where(stage, name=FASTER) == EAST


async def test_it_goes_back_to_where_the_request_may_have_been_done(stage):
    """Unknown at hub.example, then certainly not done at west.example."""

    async def dies(asked, writer):
        stage.net[HUB].local_down(DIAG)
        stage.net.settle()
        writer.close()

    late = failed(Code.TOO_LATE)
    async with stage.hop(HUB, _first_then(dies, says(late))) as hub:
        response = await stage.client("SendMessage", message(contextId="mine"), DIAG)
    assert [asked.headers["abrp-origin"] for asked in hub.asked] == [HUB, WEST]
    assert error_of(response) == Code.OUTCOME_UNKNOWN
    assert where(stage, name=DIAG) == HUB


def _first_then(first, then):
    behaviors = [first]

    async def answer(asked, writer):
        await (behaviors.pop() if behaviors else then)(asked, writer)

    return answer


async def test_one_context_for_two_capabilities(stage):
    """The client finds both again, each where it was done."""
    async with (
        stage.hop(EAST, says(done("t-1", "mine"))) as east,
        stage.hop(HUB, says(done("t-2", "mine", by=HUB))) as hub,
    ):
        await stage.client("SendMessage", message(contextId="mine"), APPLY)
        await stage.client("SendMessage", message(contextId="mine"), LOOKUP)
        await stage.client("ListTasks", {"contextId": "mine"}, APPLY)
        await stage.client("ListTasks", {"contextId": "mine"}, LOOKUP)
    assert [asked.json["method"] for asked in east.asked] == ["SendMessage", "ListTasks"]
    assert [asked.json["method"] for asked in hub.asked] == ["SendMessage", "ListTasks"]


async def test_two_requests_with_one_new_context(stage):
    """The first one made the entry and was not done. The second one still needs it."""
    second_is_lost = asyncio.Event()

    async def answer(asked, writer):
        if asked.json["params"]["message"]["parts"][0]["text"] == "second":
            writer.close()
        else:
            await second_is_lost.wait()
            writer.write(failed(Code.TOO_LATE))

    async with stage.hop(EAST, answer) as east:
        first = asyncio.create_task(stage.client("SendMessage", message(contextId="mine")))
        await until(lambda: east.asked)
        second = await stage.client("SendMessage", message("second", contextId="mine"))
        assert error_of(second) == Code.OUTCOME_UNKNOWN
        second_is_lost.set()
        assert error_of(await first) == Code.TOO_LATE
    assert where(stage) == EAST


async def test_two_clients_with_one_new_context(stage):
    """Whoever sends first has it. The other one was still waiting for a route."""
    forward.WAITS = (0.05, 0.05, 0.05)
    stage.net.cut(EAST, NOC)
    stage.net.cut(HUB, NOC)
    waits = asyncio.create_task(stage.client("SendMessage", message(contextId="mine")))
    await asyncio.sleep(0.02)
    stage.net.connect((EAST, NOC))
    stage.net.settle()
    async with stage.hop(EAST, says(done("t-1", "mine"))) as east:
        await stage.client("SendMessage", message(contextId="mine"), who="noc-guest")
        assert error_of(await waits) == Code.TASK_NOT_FOUND
    assert len(east.asked) == 1


async def test_the_second_request_follows_the_first_one(stage):
    """It was already on its way when the first one was sent, and by then west was the best way."""
    forward.WAITS = (0.05, 0.05, 0.05)
    stage.net.cut(EAST, NOC)
    stage.net.cut(HUB, NOC)
    waits = asyncio.create_task(stage.client("SendMessage", message(contextId="mine")))
    await asyncio.sleep(0.02)
    stage.net.connect((EAST, NOC))
    stage.net.settle()
    async with stage.hop(EAST, hangs_up), stage.hop(HUB, says(done(by=WEST))) as hub:
        response = await stage.client("SendMessage", message(contextId="mine"))
        assert error_of(response) == Code.OUTCOME_UNKNOWN
        stage.net[EAST].local_down(APPLY)
        stage.net.connect((HUB, NOC))
        stage.net.settle()
        assert stage.core.best_for(APPLY).origin == WEST
        assert error_of(await waits) == Code.TASK_OWNER_UNREACHABLE
    assert hub.asked == []
    assert where(stage) == EAST


async def test_a_context_of_another_client(stage):
    async with stage.hop(EAST, says(done("t-1", "theirs"))) as east:
        await stage.client("SendMessage", message(), who="noc-guest")
        for method, params in (
            ("SendMessage", message(contextId="theirs")),
            ("ListTasks", {"contextId": "theirs"}),
        ):
            assert error_of(await stage.client(method, params)) == Code.TASK_NOT_FOUND
    assert len(east.asked) == 1


# A file that cannot be written


@pytest.fixture
def full(stage):
    """Every write from now on fails, as on a full disk."""

    def broken(*args):
        raise OSError(28, "No space left on device")

    def fill():
        stage.owners.remember = broken

    return fill


async def test_without_the_entry_for_a_context_nothing_is_sent(stage, full):
    full()
    async with stage.hop(EAST, says(done())) as east:
        response = await stage.client("SendMessage", message(contextId="mine"))
        assert error_of(response) == Code.INTERNAL_ERROR
        assert east.asked == []
        response = await stage.client("SendMessage", message())  # its answer still arrives
        assert "result" in response.json()
    events = stage.log.of("owner_file_failed")
    assert len(events) == 3  # the context, then the task and the context of the answer
    assert "No space left" in events[0]["error"]


async def test_a_full_disk_after_an_unknown_outcome(stage, full):
    """Nobody may tell the client now that nothing was done."""

    async def last(asked, writer):
        full()
        stage.net[HUB].local_down(DIAG)
        stage.net.settle()
        writer.close()

    async with stage.hop(HUB, last) as hub:
        response = await stage.client("SendMessage", message(contextId="mine"), DIAG)
    assert error_of(response) == Code.OUTCOME_UNKNOWN
    assert len(hub.asked) == 1


# ListTasks


async def test_a_client_lists_only_its_own_tasks(stage):
    tasks = [task("t-1", "c-1"), task("t-2", "c-2"), task("t-3", "c-1"), {"id": 5}, "x"]
    listed = answered({"tasks": tasks, "totalSize": 90, "pageSize": 5, "nextPageToken": "p"})
    async with stage.hop(EAST, says(done("t-1", "c-1"), done("t-2", "c-2"), listed)) as east:
        await stage.client("SendMessage", message())
        await stage.client("SendMessage", message(), who="noc-guest")
        response = await stage.client("ListTasks", {})
        assert response.json()["result"] == {
            "tasks": [tasks[0], tasks[2]],
            "totalSize": 87,
            "pageSize": 5,
            "nextPageToken": "p",
        }
        assert "result" in (await stage.client("GetTask", {"id": "t-3"})).json()  # it is known now
        response = await stage.client("GetTask", {"id": "t-3"}, who="noc-guest")
        assert error_of(response) == Code.TASK_NOT_FOUND
    assert len(east.asked) == 4


async def test_a_list_without_tasks_of_others_goes_on_as_it_is(stage):
    lists = [
        b'{"id":1,  "result":{"tasks":[{"id":"t-1" }], "totalSize":1}}',
        b'{"id":1,  "result":{"tasks":"none"}}',
        b'{"id":1,  "result":["tasks"]}',
        b'{"id":1,  "error":{"code":-32603}}',
    ]
    async with stage.hop(EAST, says(done(), *(http(one, abrp_served_by=EAST) for one in lists))):
        await stage.client("SendMessage", message())
        for one in lists:
            assert (await stage.client("ListTasks", {})).content == one


async def test_a_list_for_a_context_that_nobody_knows(stage):
    """An empty list then means that nothing was done. It would not, had we forgotten something."""
    empty = answered({"tasks": [], "totalSize": 0})
    async with stage.hop(EAST, says(empty)) as east:
        response = await stage.client("ListTasks", {"contextId": "new"})
        assert response.json()["result"]["tasks"] == []
        stage.owners.forgetful = True
        response = await stage.client("ListTasks", {"contextId": "new"})
        assert error_of(response) == Code.TASK_NOT_FOUND
        assert "result" in (await stage.client("ListTasks", {})).json()
        assert "result" in (await stage.client("SendMessage", message(contextId="new"))).json()
    assert len(east.asked) == 3


async def test_the_same_rules_for_two_gateways_in_a_row(certificates, tmp_path, stage):
    """gw-noc and gw-east, both real, with the agent of east behind them."""
    (tmp_path / "east").mkdir()
    origin = Stage(certificates, tmp_path / "east", EAST, stage.net)
    origin.agent()
    stage.net.settle()

    async def passes(asked, writer):
        headers = {name.replace("-", "_"): value for name, value in asked.headers.items()}
        del headers["host"], headers["content_length"]
        answer = await origin.wan(f"gw.{NOC}", asked.body, APPLY, **headers)
        back = {k.replace("-", "_"): v for k, v in answer.headers.items() if k != "content-length"}
        writer.write(http(answer.content, answer.status_code, **back))

    async with on(origin.own_agent(says(done(by=None))), stage.hop(EAST, passes)):
        response = await stage.client("SendMessage", message(contextId="mine"))
        assert response.headers["abrp-served-by"] == EAST
        assert "result" in (await stage.client("GetTask", {"id": "t-1"})).json()
        response = await stage.client("GetTask", {"id": "t-1"}, who="noc-guest")
        assert error_of(response) == Code.TASK_NOT_FOUND
    assert origin.owners.find("context", "mine", f"wan/{NOC}", APPLY)
    await origin.transport.aclose()
