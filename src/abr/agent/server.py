"""The lab agent: an ordinary A2A agent on the SDK. It waits a moment and says who it is."""

from __future__ import annotations

import asyncio
import json
import re
import socket
import time
from typing import TextIO

from a2a.helpers import new_task_from_user_message, new_text_part
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from abr.config import AgentConfig
from abr.dataplane.listeners import Listener

WORK = 0.02  # seconds, if the text does not say something like work=0.5


class LabAgent:
    def __init__(self, config: AgentConfig) -> None:
        self._config = config
        self._listener: Listener | None = None

    async def run(self) -> None:
        """Until `stop` is called."""
        config = self._config
        with (
            config.executions.open("a", buffering=1) as log,
            socket.create_server((str(config.address), config.port)) as place,
        ):
            app = _only_for(config.gateway, _app(config, log))
            self._listener = Listener(app, config.tls.server("http/1.1"))
            await self._listener.serve([place])

    def stop(self) -> None:
        if self._listener:
            self._listener.should_exit = True


class _Work(AgentExecutor):
    def __init__(self, name: str, log: TextIO) -> None:
        self._name = name
        self._log = log

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        message, task = context.message, context.current_task
        if message is None:
            raise ValueError("there is nothing to do without a message")
        # First of all, because this file is the only proof that nothing was done twice
        line = {
            "t": round(time.time(), 4),
            "agent": self._name,
            "message": message.message_id,
            "capability": context.call_context.state["headers"].get("abrp-requested"),
        }
        self._log.write(json.dumps(line) + "\n")

        first = task is None
        if task is None:
            task = new_task_from_user_message(message)
            await event_queue.enqueue_event(task)
        updates = TaskUpdater(event_queue, task.id, task.context_id)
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


def _app(config: AgentConfig, log: TextIO) -> Starlette:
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
        agent_executor=_Work(config.name, log),
        # shortcut: remembers every task until it ends, a real agent needs a store with a limit
        task_store=InMemoryTaskStore(),
        agent_card=card,
    )
    return Starlette(routes=[*create_agent_card_routes(card), *create_jsonrpc_routes(handler, "/")])


def _only_for(gateway: str, app: ASGIApp) -> ASGIApp:
    """The gateways keep the tasks of clients apart, so nobody may go around them."""

    async def guarded(scope: Scope, receive: Receive, send: Send) -> None:
        allowed = scope["state"]["peer"] == gateway
        await (app if allowed else Response(status_code=403))(scope, receive, send)

    return guarded
