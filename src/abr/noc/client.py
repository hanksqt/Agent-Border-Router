"""One request to a capability, and the question what became of it (Section 3.20)."""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
from a2a.client import A2AClientError, Client, ClientCallContext, create_client
from a2a.client import ClientConfig as SdkConfig
from a2a.helpers import new_text_message
from a2a.types import (
    AgentCard,
    AgentInterface,
    ListTasksRequest,
    Message,
    Role,
    SendMessageRequest,
    StreamResponse,
    Task,
)

from abr.config import ClientConfig, load
from abr.dataplane.errors import Code
from abr.names import Capability
from abr.transport import ByAddress, Place

START_LIMIT = 10.0  # seconds until the last gateway may pass our request on
SETTLED = START_LIMIT + 5  # clocks may differ by 5 s (Section 3.25)
AGAIN = 5.0  # seconds between two questions
SILENCE = 75.0  # a gateway gives up after 60 s, so it always speaks first


class OutcomeUnknown(Exception):
    """An agent may have done it, and may still do it. `NocClient.ask` finds out."""


def to_gateway(file: Path) -> httpx.AsyncClient:
    """HTTPS to the gateway of our own domain, and to nothing else.

    Raises OSError or ValueError if this file is wrong, or one that it names.
    """
    config = load(file, ClientConfig)
    there = {config.gateway: Place(str(config.address or config.gateway), config.port)}

    async def find(host: str) -> Place | None:
        return there.get(host)

    return httpx.AsyncClient(
        transport=ByAddress(find, config.tls.client("http/1.1")),
        base_url=f"https://{config.gateway}:{config.port}",
        timeout=httpx.Timeout(SILENCE, connect=5),
        trust_env=False,
        event_hooks={"response": [_say_why]},
    )


async def _say_why(response: httpx.Response) -> None:
    """Errors with the words of the gateway. Those of httpx only have a link to a web page."""
    if response.is_error:
        why = (await response.aread()).decode(errors="replace").strip()
        raise httpx.HTTPStatusError(why, request=response.request, response=response)


def new_context() -> str:
    """An id that says when it was made."""
    return str(uuid.uuid7())


def settled_in(context: str, now: float) -> float:
    """Seconds until no gateway can start a request any more that was sent with a new context id."""
    try:
        id = uuid.UUID(context)
    except ValueError:
        return SETTLED
    if id.version != 7:
        return SETTLED
    return min(SETTLED, max(0.0, id.time / 1000 + SETTLED - now))


class NocClient:
    def __init__(
        self,
        http: httpx.AsyncClient,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        *,
        straight: bool = False,  # there is an agent and no gateway at the other end
    ) -> None:
        self.http = http
        self._clock = clock
        self._sleep = sleep
        self._straight = straight

    async def connect(self, name: Capability) -> Client:
        """The SDK's client for whoever offers this now."""
        url = str(self.http.base_url).rstrip("/")
        config = SdkConfig(httpx_client=self.http, streaming=False)
        if self._straight:  # the card of an agent has an address that is in no certificate
            here = AgentInterface(url=url, protocol_binding="JSONRPC", protocol_version="1.0")
            return await create_client(AgentCard(supported_interfaces=[here]), config)
        return await create_client(f"{url}/cap/{name}", config)

    async def send(self, name: Capability, text: str, context: str) -> StreamResponse:
        """One message, and the answer to it. Errors are those of `deliver`."""
        message = new_text_message(text, context_id=context, role=Role.ROLE_USER)
        return await self.deliver(await self.connect(name), message)

    async def deliver(self, client: Client, message: Message) -> StreamResponse:
        """The answer to one message. After any error but `OutcomeUnknown` the agent has refused it,
        or nobody has done anything.
        """
        start_by = {"ABRP-Start-By": str(int((self._clock() + START_LIMIT) * 1000))}
        call = ClientCallContext(service_parameters=start_by)
        try:
            events = client.send_message(SendMessageRequest(message=message), context=call)
            [answer] = [event async for event in events]
        except A2AClientError as error:
            if _in_doubt(error):
                raise OutcomeUnknown(str(error)) from error
            raise
        return answer

    async def ask(self, name: Capability, context: str) -> list[Task]:
        """The tasks of this context. None means that the request was never done.

        Every error means that nobody can say yet.
        """
        await self._sleep(settled_in(context, self._clock()))
        client = await self.connect(name)
        question = ListTasksRequest(context_id=context, include_artifacts=True)
        answer = await client.list_tasks(question)
        if not answer.tasks:  # an agent that was frozen may still have it in a buffer
            await self._sleep(AGAIN)
            answer = await client.list_tasks(question)
        return list(answer.tasks)


def error_name(error: Exception) -> str:
    """As in Section 3.20, if it is one of those, or else what httpx or the SDK calls it."""
    if isinstance(error, OutcomeUnknown):
        return Code.OUTCOME_UNKNOWN.name
    code = _code(error)
    if code is None:
        return type(error.__cause__ or error).__name__
    return Code(code).name if code in Code else f"JSON-RPC Error {code}"


def _code(error: Exception) -> int | None:
    """The SDK has it only in the text."""
    found = re.match(r"JSON-RPC Error (-?\d+)", str(error))
    return int(found[1]) if found else None


def _in_doubt(error: A2AClientError) -> bool:
    """Whether an agent may have got the request, although this is all we know."""
    if code := _code(error):
        return code == Code.OUTCOME_UNKNOWN
    match error.__cause__:
        case httpx.HTTPStatusError(response=response):
            return response.status_code >= 500
        case httpx.ConnectError() | httpx.ConnectTimeout() | httpx.PoolTimeout():
            return False
    return True
