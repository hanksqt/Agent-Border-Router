"""The lab agent: an ordinary A2A agent on the SDK. It waits a moment and says who it is."""

from __future__ import annotations

import asyncio
import re
import socket
import time
from pathlib import Path
from typing import Any

from a2a.helpers import new_task_from_user_message, new_text_message, new_text_part
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.context import ServerCallContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    ListTasksRequest,
    ListTasksResponse,
    Task,
    TaskState,
)
from a2a.utils.errors import TaskNotFoundError
from google.protobuf import json_format  # type: ignore[import-untyped]
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from abr import jsonl
from abr.config import AgentConfig
from abr.dataplane.listeners import Listener

WORK = 0.02  # seconds, if the text does not say something like work=0.5
KEPT = 10_000  # tasks


class LabAgent:
    def __init__(self, config: AgentConfig) -> None:
        self._config = config
        self._listener: Listener | None = None

    async def run(self) -> None:
        """Until `stop` is called."""
        config = self._config
        with socket.create_server((str(config.address), config.port)) as place:
            jsonl.write(config.executions, [])  # better now than at the first request
            tasks = _Tasks(config.tasks)
            await tasks.load()
            app = only_for(config.gateway, _app(config, tasks))
            self._listener = Listener(app, config.tls.server("http/1.1"))
            await self._listener.serve([place])

    def stop(self) -> None:
        if self._listener:
            self._listener.should_exit = True


class _Tasks(InMemoryTaskStore):
    """Keeps the newest tasks in a file too.

    A client takes an empty list of tasks as "never done" (Section 3.20). So a task has to be known
    before its work begins, and still after a crash. Once an old one had to go, there is an error
    in place of an empty list.
    """

    # shortcut: the file gets shorter only at a start, do it on the way if an agent runs for weeks

    def __init__(self, file: Path) -> None:
        super().__init__()
        self._file = file
        self._ids: dict[str, None] = {}  # the oldest come first
        self._forgetful = False

    async def load(self) -> None:
        """What an earlier process has left. Nobody works on its open tasks any more."""
        jsonl.write(self._file, [])
        last: dict[str, Any] = {}  # there is a line for every change of a task
        for line in jsonl.read(self._file):
            if "forgetful" in line:
                self._forgetful = True
            else:
                last[line["id"]] = line
        self._forgetful |= len(last) > KEPT
        lines = list(last.values())[-KEPT:]
        for line in lines:
            task = json_format.ParseDict(line, Task())
            if task.status.state in (TaskState.TASK_STATE_SUBMITTED, TaskState.TASK_STATE_WORKING):
                task.status.state = TaskState.TASK_STATE_FAILED
                why = new_text_message("The agent stopped before this was done")
                task.status.message.CopyFrom(why)
            await super().save(task, ServerCallContext())
            self._ids[task.id] = None
        first = [{"forgetful": True}] if self._forgetful else []
        jsonl.replace(self._file, first + lines)

    def note(self, task: Task) -> None:
        jsonl.write(self._file, [json_format.MessageToDict(task)])

    async def save(self, task: Task, context: ServerCallContext) -> None:
        self.note(task)
        await super().save(task, context)
        self._ids[task.id] = None
        if len(self._ids) > KEPT:
            oldest = next(iter(self._ids))
            del self._ids[oldest]
            await self.delete(oldest, context)
            self._forgetful = True

    async def list(self, params: ListTasksRequest, context: ServerCallContext) -> ListTasksResponse:
        if self._forgetful and params.context_id:
            asked = ListTasksRequest(context_id=params.context_id)
            if not (await super().list(asked, context)).total_size:
                raise TaskNotFoundError("There is none, or it was so old that it had to go")
        return await super().list(params, context)


class _Work(AgentExecutor):
    def __init__(self, config: AgentConfig, tasks: _Tasks) -> None:
        self._name = config.name
        self._log = config.executions
        self._tasks = tasks

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        message, task = context.message, context.current_task
        if message is None:
            raise ValueError("there is nothing to do without a message")
        first = task is None
        if task is None:
            task = new_task_from_user_message(message)
        begun = Task()
        begun.CopyFrom(task)
        begun.status.state = TaskState.TASK_STATE_WORKING
        self._tasks.note(begun)
        # Before the work, because this file is the only proof that nothing was done twice
        line = {
            "t": round(time.time(), 4),
            "agent": self._name,
            "message": message.message_id,
            "capability": context.call_context.state["headers"].get("abrp-requested"),
        }
        jsonl.write(self._log, [line])

        if first:
            await event_queue.enqueue_event(begun)
        updates = TaskUpdater(event_queue, begun.id, begun.context_id)
        await updates.start_work()
        text = context.get_user_input()
        if first and "need approval" in text:
            question = updates.new_agent_message([new_text_part("Shall I do it?")])
            await updates.requires_input(question)
            return
        said = re.search(r"\bwork=(\d+(?:\.\d+)?)", text)
        await asyncio.sleep(float(said[1]) if said else WORK)
        await updates.add_artifact([new_text_part(f"done by {self._name}")], name="result")
        await updates.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        await TaskUpdater(event_queue, context.task_id or "", context.context_id or "").cancel()


def _app(config: AgentConfig, tasks: _Tasks) -> Starlette:
    card = AgentCard(
        name=config.name,
        description="Waits a moment and says who did the work",
        version="1.0.0",
        supported_interfaces=[
            AgentInterface(
                url=f"https://{config.address}:{config.port}/",
                protocol_binding="JSONRPC",
                protocol_version="1.0",
            )
        ],
        capabilities=AgentCapabilities(streaming=True, push_notifications=False),
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        skills=[
            AgentSkill(
                id="work",
                name="Work",
                description="Takes work=0.5 seconds if the text says so, and asks back when it"
                " says need approval",
                tags=["lab"],
            )
        ],
    )
    handler = DefaultRequestHandler(
        agent_executor=_Work(config, tasks),
        task_store=tasks,
        agent_card=card,
    )
    return Starlette(routes=[*create_agent_card_routes(card), *create_jsonrpc_routes(handler, "/")])


def only_for(gateway: str, app: ASGIApp) -> ASGIApp:
    """The gateways keep the tasks of clients apart, so nobody may go around them."""

    async def guarded(scope: Scope, receive: Receive, send: Send) -> None:
        allowed = scope["state"]["peer"] == gateway
        await (app if allowed else Response(status_code=403))(scope, receive, send)

    return guarded
