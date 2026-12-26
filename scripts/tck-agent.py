"""The A2A conformance kit's own agent, with JSON-RPC only (Phase 12).

Without a file it listens on 127.0.0.1:9999, and anybody may ask. With the file of a lab agent it
takes the place of that one: its address, its certificate, and only its gateway may ask.
"""

import asyncio
import logging
import socket
import sys
from pathlib import Path
from unittest.mock import MagicMock

from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill
from starlette.applications import Starlette

from abr import ROOT
from abr.agent.server import only_for
from abr.config import AgentConfig, load
from abr.dataplane.listeners import Listener

# The kit's file can speak gRPC too. That needs one more library, and nobody asks for it here
for name in ("grpc", "grpc.aio", "a2a.types.a2a_pb2_grpc"):
    sys.modules[name] = MagicMock()
sys.modules["a2a.server.request_handlers.grpc_handler"] = MagicMock()
sys.path.append(str(ROOT / "vendor/a2a-tck/sut/a2a-python"))
from sut_agent import TckAgentExecutor  # noqa: E402

logging.getLogger().setLevel(logging.WARNING)  # the kit's file sets it to INFO

PLACE = ("127.0.0.1", 9999)
CARD = AgentCard(
    name="The A2A conformance kit's own agent",
    description="Does what the message id says",
    version="1.0.0",
    supported_interfaces=[
        AgentInterface(
            url="http://{}:{}/".format(*PLACE), protocol_binding="JSONRPC", protocol_version="1.0"
        )
    ],
    capabilities=AgentCapabilities(streaming=True, push_notifications=False),
    default_input_modes=["text"],
    default_output_modes=["text"],
    skills=[AgentSkill(id="tck", name="TCK", description="Answers the kit", tags=["tck"])],
)


async def main(*files: str) -> None:
    handler = DefaultRequestHandler(
        agent_executor=TckAgentExecutor(), task_store=InMemoryTaskStore(), agent_card=CARD
    )
    app = Starlette(routes=[*create_jsonrpc_routes(handler, "/"), *create_agent_card_routes(CARD)])
    place, listener = PLACE, Listener(app)
    if files:
        config = load(Path(files[0]), AgentConfig)
        place = (str(config.address), config.port)
        listener = Listener(only_for(config.gateway, app), config.tls.server("http/1.1"))
    with socket.create_server(place) as sock:
        print("{}:{}".format(*place), flush=True)
        await listener.serve([sock])


asyncio.run(main(*sys.argv[1:]))
