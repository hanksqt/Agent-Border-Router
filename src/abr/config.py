"""The configuration files of a gateway, a lab agent and a client (Section 4.11)."""

from __future__ import annotations

import ssl
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, FilePath, IPvAnyAddress

from abr import pki

Port = Annotated[int, Field(ge=1, le=65535)]


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Tls(Section):
    certificate: FilePath
    key: FilePath
    ca: FilePath

    def server(self, alpn: str) -> ssl.SSLContext:
        return pki.server_context(self.certificate, self.key, self.ca, alpn)

    def client(self, alpn: str) -> ssl.SSLContext:
        return pki.client_context(self.certificate, self.key, self.ca, alpn)


class AgentConfig(Section):
    name: str
    gateway: str  # the name in its certificate. Nobody else may ask
    address: IPvAnyAddress
    port: Port = 9443
    tls: Tls
    executions: Path  # one line for every message it worked on
