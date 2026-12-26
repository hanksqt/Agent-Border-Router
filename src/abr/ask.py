"""A question to the admin API of a running gateway (Section 4.12)."""

from __future__ import annotations

import json
import socket
import sys
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from typing import Any


class _Unix(HTTPConnection):
    """HTTP on a unix socket. httpx would leave it open if nobody answers."""

    def __init__(self, file: Path) -> None:
        super().__init__("abr", timeout=5)
        self._file = file

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self._file))


def ask(file: Path, method: str, path: str, /, **body: str | None) -> dict[str, Any]:
    """The answer. Raises OSError if there is none, and ValueError if the gateway says no."""
    with closing(_Unix(file)) as connection:
        try:
            connection.request(method, path, json.dumps(body))
            response = connection.getresponse()
            content = response.read()
        except (OSError, HTTPException) as error:
            raise OSError(f"no gateway answers at {file}: {error}") from None
    if response.status >= 500:
        raise OSError("the gateway could not do that, its own output says why")
    answer: dict[str, Any] = json.loads(content)
    if response.status >= 400:
        raise ValueError(answer["error"])
    return answer


if __name__ == "__main__":  # how the lab asks a gateway in a container
    file, method, path, body = sys.argv[1:]
    said: dict[str, object]
    try:
        said = {"answer": ask(Path(file), method, path, **json.loads(body))}
    except OSError as error:
        said = {"failed": str(error)}
    except ValueError as error:
        said = {"refused": str(error)}
    print(json.dumps(said))
