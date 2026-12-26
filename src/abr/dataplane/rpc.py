"""What a gateway reads in A2A's JSON. The octets themselves are passed on unchanged.

The agent reads the same octets with a parser of its own, so everything here is strict: what two
parsers could read in two ways is refused. Otherwise a client could show us one task and the agent
another.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from abr.dataplane.errors import Code, Failed

MESSAGES = ("SendMessage", "SendStreamingMessage")  # everything else asks or stops
STREAMS = ("SendStreamingMessage", "SubscribeToTask")
_ABOUT_A_TASK = ("GetTask", "CancelTask", "SubscribeToTask")
_MAX_ID = 256  # characters. The gateway remembers thousands of them
_LINE_END = re.compile(rb"\r\n|\r|\n")
_CAPITAL = re.compile("[A-Z]")

type _Fields = dict[str, Any]


@dataclass(frozen=True, slots=True)
class Call:
    """A request, as far as a gateway needs to know it."""

    method: str
    task: str | None = None
    context: str | None = None
    references: tuple[str, ...] = ()  # other tasks that a message mentions


def parse(body: bytes) -> _Fields:
    """The JSON-RPC envelope: one object with a method."""
    try:
        fields = json.loads(body.decode(), object_pairs_hook=_no_name_twice)
    except (ValueError, RecursionError) as error:
        raise Failed(Code.PARSE_ERROR, str(error)) from None
    if not isinstance(fields, dict) or not isinstance(fields.get("method"), str):
        raise Failed(Code.INVALID_REQUEST, "expected one object with a method")
    if not isinstance(fields.get("id"), (str, int, type(None))):
        raise Failed(Code.INVALID_REQUEST, "the id is neither a text nor a whole number")
    return fields


def read_call(fields: _Fields) -> Call:
    """Only the six methods that a gateway passes on (Section 3.19, rule 6)."""
    method = _get(fields, "method", str) or ""
    if "PushNotificationConfig" in method:
        raise Failed(Code.PUSH_NOTIFICATION_NOT_SUPPORTED)
    if method == "GetExtendedAgentCard":
        raise Failed(Code.UNSUPPORTED_OPERATION)
    if method not in (*MESSAGES, *_ABOUT_A_TASK, "ListTasks"):
        raise Failed(Code.METHOD_NOT_FOUND, method)
    params = _get(fields, "params", dict)
    if params is None:
        raise Failed(Code.INVALID_PARAMS, "params is missing")
    if method == "ListTasks":
        return Call(method, context=_id(params, "contextId"))
    if method in _ABOUT_A_TASK:
        if task := _id(params, "id"):
            return Call(method, task)
        raise Failed(Code.INVALID_PARAMS, "id is missing")
    message = _get(params, "message", dict)
    if message is None:
        raise Failed(Code.INVALID_PARAMS, "message is missing")
    if _get(_get(params, "configuration", dict) or {}, "taskPushNotificationConfig", dict):
        raise Failed(Code.PUSH_NOTIFICATION_NOT_SUPPORTED)
    references = _get(message, "referenceTaskIds", list) or []
    if not all(isinstance(task, str) and len(task) <= _MAX_ID for task in references):
        raise Failed(Code.INVALID_PARAMS, "referenceTaskIds holds something that is no id")
    return Call(method, _id(message, "taskId"), _id(message, "contextId"), tuple(references))


def read_answer(body: bytes) -> _Fields:
    """A JSON-RPC answer, with a result or an error. Raises ValueError if it is none."""
    try:
        answer = json.loads(body)
    except RecursionError:
        raise ValueError("nested too deeply") from None
    if isinstance(answer, dict):
        match answer.get("error"):
            case {"code": int()}:
                return answer
            case None if "result" in answer:
                return answer
    raise ValueError("neither a result nor an error of JSON-RPC")


def read_event(event: bytes) -> _Fields | None:
    """The answer inside one server sent event. None for a comment, or what is no answer."""
    lines = (line.partition(b":") for line in _LINE_END.split(event))
    try:
        return read_answer(b"\n".join(value for name, _, value in lines if name == b"data"))
    except ValueError:
        return None


def ids(result: Any) -> list[tuple[str, str]]:
    """The task and the context an answer or an event is about."""
    if not isinstance(result, dict):
        return []
    name, about = "id", result  # GetTask and CancelTask answer with the task itself
    for part in ("task", "message", "statusUpdate", "artifactUpdate"):
        if isinstance(result.get(part), dict):
            name, about = "id" if part == "task" else "taskId", result[part]
    found = (("task", about.get(name)), ("context", about.get("contextId")))
    return [
        (kind, value)
        for kind, value in found
        if isinstance(value, str) and 0 < len(value) <= _MAX_ID
    ]


def alike(one: str, other: str) -> bool:
    """Whether some parser of A2A takes one name for the other."""
    return one.replace("_", "").casefold() == other.replace("_", "").casefold()


def _id(fields: _Fields, name: str) -> str | None:
    value = _get(fields, name, str)
    if value is not None and len(value) > _MAX_ID:
        raise Failed(Code.INVALID_PARAMS, f"{name} is longer than {_MAX_ID} characters")
    return value


def _get[T](fields: _Fields, name: str, kind: type[T]) -> T | None:
    """One field, also under its name in A2A's proto file. An empty text is none, as in protobuf."""
    found = [other for other in fields if alike(other, name)]
    if len(found) > 1:
        both = " and ".join(other[:40] for other in found[:2])
        raise Failed(Code.INVALID_PARAMS, f"{both} are one field")
    if found and found[0] not in (name, _CAPITAL.sub(r"_\g<0>", name).lower()):
        raise Failed(Code.INVALID_PARAMS, f"{found[0][:40]} is not a name in A2A, use {name}")
    value = fields[found[0]] if found else None
    if value is None or value == "":
        return None
    if not isinstance(value, kind):
        raise Failed(Code.INVALID_PARAMS, f"{name} has the wrong type")
    return value


def _no_name_twice(pairs: Iterable[tuple[str, Any]]) -> _Fields:
    fields: _Fields = {}
    for name, value in pairs:
        if name in fields:
            raise ValueError(f"{name[:40]!r} appears twice in one object")
        fields[name] = value
    return fields
