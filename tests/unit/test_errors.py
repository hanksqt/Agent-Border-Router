import json
import re

import pytest
from a2a.utils.error_handlers import build_error_details
from a2a.utils.errors import (
    JSON_RPC_ERROR_CODE_MAP,
    InternalError,
    InvalidParamsError,
    InvalidRequestError,
    JSONParseError,
    MethodNotFoundError,
    PushNotificationNotSupportedError,
    TaskNotFoundError,
    UnsupportedOperationError,
)
from google.protobuf.json_format import ParseDict
from google.rpc.error_details_pb2 import ErrorInfo

from abr import ROOT
from abr.dataplane.errors import Code, jsonrpc_error

SPEC = (ROOT / "PROJECT_SPEC.md").read_text()
OURS = {name: int(code) for code, name in re.findall(r"^\| (-315\d\d) \| `(\w+)` \|", SPEC, re.M)}


def test_the_codes_are_those_of_section_3_20():
    assert len(OURS) == 7
    assert {code.name: code.value for code in Code if code.value > -32000} == OURS


def test_an_error_of_ours_says_what_was_tried():
    error = jsonrpc_error(
        "a-1", Code.NO_ROUTE, capability="netops.example/diag.path", gateway="noc.example"
    )
    message = error["error"].pop("message")
    assert error == {
        "jsonrpc": "2.0",
        "id": "a-1",
        "error": {
            "code": -31501,
            "data": [
                {
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "reason": "NO_ROUTE",
                    "domain": "abrp",
                    "metadata": {
                        "capability": "netops.example/diag.path",
                        "gateway": "noc.example",
                    },
                }
            ],
        },
    }
    assert message.startswith("NO_ROUTE: ")  # the SDK's client keeps the message and drops the data


@pytest.mark.parametrize("name", OURS)
def test_every_error_of_ours_is_a_valid_error_info(name):
    error = json.loads(json.dumps(jsonrpc_error(1, Code[name], why="refused", tried="east")))
    assert "refused" in error["error"]["message"]
    [detail] = error["error"]["data"]
    assert detail.pop("@type") == "type.googleapis.com/google.rpc.ErrorInfo"
    info = ParseDict(detail, ErrorInfo())
    assert (info.domain, info.reason, info.metadata) == ("abrp", name, {"tried": "east"})


@pytest.mark.parametrize("code", Code)
def test_a_message_without_a_reason_is_a_whole_sentence(code):
    assert jsonrpc_error(1, code)["error"]["message"][-1].isalpha()


@pytest.mark.parametrize(
    ("code", "theirs"),
    [
        (Code.TASK_NOT_FOUND, TaskNotFoundError),
        (Code.PUSH_NOTIFICATION_NOT_SUPPORTED, PushNotificationNotSupportedError),
        (Code.UNSUPPORTED_OPERATION, UnsupportedOperationError),
    ],
)
def test_an_error_in_the_name_of_a2a_looks_like_the_one_of_the_sdk(code, theirs):
    error = jsonrpc_error(1, code)["error"]
    assert error["code"] == JSON_RPC_ERROR_CODE_MAP[theirs]
    assert error["data"] == build_error_details(theirs())


@pytest.mark.parametrize(
    ("code", "theirs"),
    [
        (Code.INVALID_REQUEST, InvalidRequestError),
        (Code.METHOD_NOT_FOUND, MethodNotFoundError),
        (Code.INVALID_PARAMS, InvalidParamsError),
        (Code.INTERNAL_ERROR, InternalError),
        (Code.PARSE_ERROR, JSONParseError),
    ],
)
def test_the_codes_of_json_rpc_itself(code, theirs):
    error = jsonrpc_error(None, code, why="line 1")
    assert error["id"] is None
    assert error["error"]["code"] == JSON_RPC_ERROR_CODE_MAP[theirs]
    assert error["error"]["message"].endswith("line 1")
    assert "data" not in error["error"]
