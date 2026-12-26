"""Load with fixed send times (Section 7.6): a slow answer never holds the next request back."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from typing import NamedTuple

from a2a.helpers import get_artifact_text, new_text_message
from a2a.types import Role, StreamResponse, TaskState
from a2a.utils.errors import A2AError

from abr.dataplane.errors import Code
from abr.names import Capability
from abr.noc.client import NocClient, OutcomeUnknown, error_name, new_context

FINE = TaskState.TASK_STATE_COMPLETED, TaskState.TASK_STATE_INPUT_REQUIRED
FINAL = (
    TaskState.TASK_STATE_COMPLETED,
    TaskState.TASK_STATE_FAILED,
    TaskState.TASK_STATE_CANCELED,
    TaskState.TASK_STATE_REJECTED,
)


class Plan(NamedTuple):
    rate: float  # requests per second
    seconds: float
    work: float  # how long the agent works on each, in seconds
    pause: float | None = None  # with it, each task gets a second message this much later
    ask: bool = False  # what became of every request with an unknown outcome


async def load(
    noc: NocClient, name: Capability, plan: Plan, write: Callable[[dict[str, object]], None]
) -> None:
    """Calls `write` for every message, as soon as its outcome is known."""
    client = await noc.connect(name)
    now = asyncio.get_running_loop().time
    # One clock says when to send, and the other one what to write. If either jumps, all messages
    # look late, and whoever reads the lines can see that the run is worth nothing.
    began, clock = now(), time.time()

    async def send(at: float, text: str, context: str, task: str | None = None) -> str | None:
        """The task of the answer, if there is one."""
        message = new_text_message(text, context_id=context, task_id=task, role=Role.ROLE_USER)
        await asyncio.sleep(began + at - now())
        line = {"planned": clock + at, "sent": time.time(), "message": message.message_id}
        sent = now()
        try:
            answer = await noc.deliver(client, message)
        except (OutcomeUnknown, A2AError) as error:
            outcome = {"task": task, "by": None, "error": error_name(error), "why": str(error)}
        else:
            outcome = _outcome(answer)
        line |= {"seconds": round(now() - sent, 4), "context": context}
        if plan.ask and outcome["error"] == Code.OUTCOME_UNKNOWN.name:
            line["settled"] = await _settled(noc, name, context)
        write(line | outcome)
        return outcome["task"] if outcome["error"] is None else None

    async def request(at: float) -> None:
        context, work = new_context(), f"work={plan.work}"
        if plan.pause is None:
            await send(at, work, context)
        elif task := await send(at, f"need approval {work}", context):
            await send(at + plan.pause, work, context, task)

    async with asyncio.TaskGroup() as group:
        for number in range(round(plan.rate * plan.seconds)):
            at = number / plan.rate
            await asyncio.sleep(began + at - now())  # to prepare all of them now takes too long
            group.create_task(request(at))


async def _settled(noc: NocClient, name: Capability, context: str) -> str | None:
    """What became of the only message with this context. None if nobody can say that yet."""
    try:
        tasks = await noc.ask(name, context)
    except A2AError:
        return None
    if not tasks:
        return "never done"
    state = tasks[0].status.state
    return TaskState.Name(state) if state in FINAL else None


def _outcome(answer: StreamResponse) -> dict[str, str | None]:
    task = answer.task
    by = re.search(r"done by (\S+)", "\n".join(map(get_artifact_text, task.artifacts)))
    error = None if task.status.state in FINE else TaskState.Name(task.status.state)
    return {"task": task.id, "by": by and by[1], "error": error, "why": None}
