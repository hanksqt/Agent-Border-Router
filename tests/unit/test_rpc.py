import json

import pytest

from abr.dataplane.errors import Code, Failed
from abr.dataplane.rpc import Call, ids, parse, read_answer, read_call, read_event

MESSAGE = {"messageId": "m-1", "role": "ROLE_USER", "parts": [{"text": "hello"}]}


def call(method, params):
    return read_call(parse(json.dumps({"id": 1, "method": method, "params": params}).encode()))


def refused(code, body):
    with pytest.raises(Failed) as failed:
        read_call(parse(body if isinstance(body, bytes) else json.dumps(body).encode()))
    assert failed.value.code is code
    return failed.value.why


@pytest.mark.parametrize("method", ["SendMessage", "SendStreamingMessage"])
def test_where_a_message_keeps_its_ids(method):
    assert call(method, {"message": MESSAGE}) == Call(method)
    named = MESSAGE | {"taskId": "t-1", "contextId": "c-1", "referenceTaskIds": ["t-2", "t-3"]}
    assert call(method, {"message": named}) == Call(method, "t-1", "c-1", ("t-2", "t-3"))


@pytest.mark.parametrize("method", ["GetTask", "CancelTask", "SubscribeToTask"])
def test_where_a_question_about_a_task_keeps_its_id(method):
    assert call(method, {"id": "t-1", "contextId": "no field of this method"}) == Call(
        method, task="t-1"
    )


def test_an_id_has_at_most_256_characters():
    longest = "x" * 256
    assert call("GetTask", {"id": longest}).task == longest
    assert ids({"id": longest, "contextId": longest + "x"}) == [("task", longest)]


def test_where_a_list_keeps_its_context():
    assert call("ListTasks", {"contextId": "c-1"}) == Call("ListTasks", context="c-1")
    assert call("ListTasks", {}) == Call("ListTasks")


@pytest.mark.parametrize("nothing", ["", None])
def test_an_empty_id_is_no_id_as_in_protobuf(nothing):
    empty = {"taskId": nothing, "contextId": nothing, "referenceTaskIds": nothing or []}
    assert call("SendMessage", {"message": MESSAGE | empty}) == Call("SendMessage")


@pytest.mark.parametrize("what", ["Create", "Get", "List", "Delete"])
def test_methods_about_push_configs_are_not_supported(what):
    method = f"{what}TaskPushNotificationConfig{'s' if what == 'List' else ''}"
    refused(Code.PUSH_NOTIFICATION_NOT_SUPPORTED, {"id": 1, "method": method, "params": {}})


def test_a_push_config_inside_a_message_is_not_supported_either():
    """The agent would call an address that a client gave it, and our card says it does not."""
    config = {"taskPushNotificationConfig": {"url": "https://10.0.0.1/"}}
    params = {"message": MESSAGE, "configuration": config}
    refused(
        Code.PUSH_NOTIFICATION_NOT_SUPPORTED, {"id": 1, "method": "SendMessage", "params": params}
    )
    fine = {"message": MESSAGE, "configuration": {"returnImmediately": True}}
    assert call("SendMessage", fine) == Call("SendMessage")


def test_the_extended_card_is_an_unsupported_operation():
    refused(Code.UNSUPPORTED_OPERATION, {"id": 1, "method": "GetExtendedAgentCard", "params": {}})


@pytest.mark.parametrize("method", ["message/send", "sendMessage", "Foo", ""])
def test_everything_else_is_an_unknown_method(method):
    assert method in refused(Code.METHOD_NOT_FOUND, {"id": 1, "method": method, "params": {}})


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"{",
        b"\xff",
        b"[" * 100_000,
        '{"id": 1}'.encode("utf-16"),  # JSON is UTF-8 (RFC 8259), another parser may not guess
        b'{"id": 1, "id": 2, "method": "GetTask", "params": {"id": "t-1"}}',
        b'{"id": 1, "method": "GetTask", "params": {"id": "mine", "id": "victim"}}',
        b'{"id": %s}' % (b"9" * 5000),
    ],
)
def test_what_is_not_clearly_json_is_a_parse_error(body):
    refused(Code.PARSE_ERROR, body)


@pytest.mark.parametrize(
    "body",
    [
        [],
        "GetTask",
        [{"id": 1, "method": "GetTask", "params": {"id": "t-1"}}],  # A2A has no batches
        {"id": 1},
        {"id": 1, "method": 5},
        {"id": {"a": 1}, "method": "GetTask"},
    ],
)
def test_what_is_not_a_request_of_json_rpc(body):
    refused(Code.INVALID_REQUEST, body)


@pytest.mark.parametrize(
    ("method", "params"),
    [
        ("GetTask", {}),
        ("GetTask", {"id": ""}),
        ("GetTask", {"id": 5}),
        ("GetTask", ["t-1"]),
        ("GetTask", None),
        ("ListTasks", {"contextId": ["c-1"]}),
        ("SendMessage", {}),
        ("SendMessage", {"message": "hello"}),
        ("SendMessage", {"message": {"taskId": {"id": "t-1"}}}),
        ("SendMessage", {"message": {"referenceTaskIds": "t-1"}}),
        ("SendMessage", {"message": {"referenceTaskIds": [1]}}),
        ("SendMessage", {"message": {}, "configuration": []}),
        ("GetTask", {"id": "x" * 257}),
        ("ListTasks", {"contextId": "x" * 257}),
        ("SendMessage", {"message": {"taskId": "x" * 257}}),
        ("SendMessage", {"message": {"contextId": "x" * 257}}),
        ("SendMessage", {"message": {"referenceTaskIds": ["t-1", "x" * 257]}}),
    ],
)
def test_ids_that_cannot_be_read_are_refused(method, params):
    refused(Code.INVALID_PARAMS, {"id": 1, "method": method, "params": params})


@pytest.mark.parametrize(
    ("path", "name"),
    [
        ((), "Method"),
        ((), "PARAMS"),
        (("params",), "Message"),
        (("params", "message"), "task_id"),
        (("params", "message"), "TaskID"),
        (("params", "message"), "ta\u017fkId"),  # a long s is an s to Go
        (("params", "message"), "context__id"),
        (("params", "message"), "Reference_Task_Ids"),
        (("params", "configuration"), "taskpushnotificationconfig"),
    ],
)
def test_a_name_that_only_looks_like_one_we_check_is_refused(path, name):
    """A2A's own parser takes task_id for taskId, and the last one wins. Go ignores the case."""
    body = {
        "id": 1,
        "method": "SendMessage",
        "params": {"message": MESSAGE | {"taskId": "mine"}, "configuration": {}},
    }
    place = body
    for step in path:
        place = place[step]
    place[name] = "victim"
    assert name in refused(Code.INVALID_PARAMS, body)


def test_a_look_alike_of_the_id_of_a_task_or_of_the_context_of_a_list():
    refused(Code.INVALID_PARAMS, {"id": 1, "method": "GetTask", "params": {"id": "a", "ID": "b"}})
    refused(Code.INVALID_PARAMS, {"id": 1, "method": "ListTasks", "params": {"contextID": "b"}})


def test_the_names_of_the_proto_file_count_too():
    """ProtoJSON parsers take both, and the A2A conformance kit sends these."""
    assert call("ListTasks", {"context_id": "c-1"}) == Call("ListTasks", context="c-1")
    ids = {"task_id": "t-1", "context_id": "c-1", "reference_task_ids": ["t-2"]}
    known = Call("SendMessage", "t-1", "c-1", ("t-2",))
    assert call("SendMessage", {"message": MESSAGE | ids}) == known
    wanted = {"task_push_notification_config": {"url": "https://noc.example/"}}
    body = {"message": MESSAGE, "configuration": wanted}
    refused(
        Code.PUSH_NOTIFICATION_NOT_SUPPORTED, {"id": 1, "method": "SendMessage", "params": body}
    )


@pytest.mark.parametrize("second", ["mine", "", None])
def test_both_names_of_one_field_are_refused(second):
    """The agent may read the other one."""
    params = {"contextId": "mine", "context_id": second}
    why = refused(Code.INVALID_PARAMS, {"id": 1, "method": "ListTasks", "params": params})
    assert "contextId and context_id" in why


@pytest.mark.parametrize("params", [{}, {"contextId": "mine"}])
def test_a_long_look_alike_does_not_fill_the_answer(params):
    params |= {"context" + "_" * 60_000 + "id": "victim"}
    body = {"id": 1, "method": "ListTasks", "params": params}
    assert len(refused(Code.INVALID_PARAMS, body)) < 100


def test_other_names_are_none_of_our_business():
    free = {"message": MESSAGE | {"metadata": {"task_id": "x"}}, "metadata": {"TaskId": 1}}
    assert call("SendMessage", free) == Call("SendMessage")


def test_the_id_of_the_request_is_kept_for_the_answer():
    assert parse(b'{"id": "a-1", "method": "GetTask"}')["id"] == "a-1"
    assert parse(b'{"method": "GetTask"}').get("id") is None


@pytest.mark.parametrize(
    ("result", "found"),
    [
        ({"task": {"id": "t", "contextId": "c"}}, [("task", "t"), ("context", "c")]),
        ({"message": {"messageId": "m", "contextId": "c"}}, [("context", "c")]),
        ({"message": {"messageId": "m", "taskId": "t"}}, [("task", "t")]),
        ({"message": {"messageId": "m"}}, []),
        ({"statusUpdate": {"taskId": "t", "contextId": "c"}}, [("task", "t"), ("context", "c")]),
        ({"artifactUpdate": {"taskId": "t", "contextId": "c"}}, [("task", "t"), ("context", "c")]),
        ({"id": "t", "contextId": "c", "status": {}}, [("task", "t"), ("context", "c")]),
        ({"id": 7, "contextId": ""}, []),
        ({"task": "t"}, []),
        ("t", []),
        (None, []),
    ],
)
def test_which_task_and_context_an_answer_is_about(result, found):
    assert ids(result) == found


def test_no_error_can_be_written_as_null():
    """JSON-RPC 1.0 did it like that."""
    assert read_answer(b'{"id": 1, "result": {}, "error": null}')["result"] == {}


def test_an_answer_has_a_result_or_an_error():
    assert read_answer(b'{"id": 1, "result": {}}')["result"] == {}
    assert read_answer(b'{"id": 1, "error": {"code": -32001}}')["error"]["code"] == -32001


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"Internal Server Error",
        b"[]",
        b"{}",
        b'{"error": "x"}',
        b'{"error": {"code": "x"}}',
        b'{"error": null}',
        b'{"result": {}, "error": "x"}',
        b'{"result": {}, "error": {"code": "x"}}',
        b"\xff",
        b"[" * 100_000,
    ],
)
def test_anything_else_is_no_answer(body):
    with pytest.raises(ValueError):
        read_answer(body)


@pytest.mark.parametrize("end", [b"\r\n", b"\n", b"\r"])
def test_the_data_of_an_event_can_have_several_lines(end):
    lines = [b": comment", b"event: message", b'data: {"result":', b'data:{"task": {"id": "t"}}}']
    assert read_event(end.join([*lines, b"", b""])) == {"result": {"task": {"id": "t"}}}


@pytest.mark.parametrize("event", [b": ping\r\n\r\n", b"data: {\n\n", b"data: 5\n\n", b"\n"])
def test_an_event_without_an_answer(event):
    assert read_event(event) is None
