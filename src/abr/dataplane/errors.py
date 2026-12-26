"""The errors a gateway answers itself (Section 3.20)."""

from __future__ import annotations

from enum import IntEnum
from typing import Any

from starlette.responses import Response


class Code(IntEnum):
    NO_ROUTE = -31501
    NEXT_HOP_UNREACHABLE = -31502
    OUTCOME_UNKNOWN = -31503
    TASK_OWNER_UNREACHABLE = -31504
    LOOP_DETECTED = -31505
    NOT_PERMITTED = -31506
    TOO_LATE = -31507
    # A2A's own, answered in the name of the agent
    TASK_NOT_FOUND = -32001
    PUSH_NOTIFICATION_NOT_SUPPORTED = -32003
    UNSUPPORTED_OPERATION = -32004
    # JSON-RPC's own
    INVALID_REQUEST = -32600
    METHOD_NOT_FOUND = -32601
    INVALID_PARAMS = -32602
    INTERNAL_ERROR = -32603
    PARSE_ERROR = -32700


# The name comes first, because the SDK's client shows people the message and drops the details
TEXTS = {
    Code.NO_ROUTE: "NO_ROUTE: no valid route covers this capability, nothing was done",
    Code.NEXT_HOP_UNREACHABLE: "NEXT_HOP_UNREACHABLE: the next gateway or agent cannot be reached, "
    "nothing was done",
    Code.OUTCOME_UNKNOWN: "OUTCOME_UNKNOWN: the request was sent and no answer came, "
    "check before sending it again",
    Code.TASK_OWNER_UNREACHABLE: "TASK_OWNER_UNREACHABLE: the domain that owns this task cannot be "
    "reached, the task is not moved to anyone else",
    Code.LOOP_DETECTED: "LOOP_DETECTED: the request came back to a gateway it had passed",
    Code.NOT_PERMITTED: "NOT_PERMITTED: this caller may not do that here",
    Code.TOO_LATE: "TOO_LATE: the start limit of the request has passed, nothing was done",
    Code.TASK_NOT_FOUND: "Task not found",
    Code.PUSH_NOTIFICATION_NOT_SUPPORTED: "Push notifications are not supported",
    Code.UNSUPPORTED_OPERATION: "This operation is not supported",
    Code.INVALID_REQUEST: "Invalid request",
    Code.METHOD_NOT_FOUND: "Method not found",
    Code.INVALID_PARAMS: "Invalid params",
    Code.INTERNAL_ERROR: "Internal error",
    Code.PARSE_ERROR: "Parse error",
}


class Failed(Exception):
    """Something other than an answer of the agent."""

    def __init__(self, code: int, why: str = "", answer: Response | None = None) -> None:
        super().__init__(code, why)
        self.code = code
        self.why = why
        self.answer = answer  # of the next gateway, if the error is its own


def jsonrpc_error(id: object, code: Code, why: str = "", **metadata: str) -> dict[str, Any]:
    error: dict[str, Any] = {
        "code": code.value,
        "message": f"{TEXTS[code]}: {why}" if why else TEXTS[code],
    }
    if code > Code.INVALID_REQUEST:  # JSON-RPC's own have no details in the SDK either
        error["data"] = [
            {
                "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                "reason": code.name,
                "domain": "abrp" if code >= Code.TOO_LATE else "a2a-protocol.org",
                "metadata": metadata,
            }
        ]
    return {"jsonrpc": "2.0", "id": id, "error": error}
