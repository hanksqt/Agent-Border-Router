"""Names of domains and capabilities, and which capability covers which (Section 3.2)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Self

MAX_DOMAIN = 253
MAX_CAPABILITY = 255

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_DOMAIN = re.compile(rf"{_LABEL}(?:\.{_LABEL})+")
_NAME = re.compile(rf"{_LABEL}(?:\.{_LABEL}){{0,7}}")


class NameSyntaxError(ValueError):
    """The text is not a name in the grammar of Section 3.2."""


def check_domain(text: str) -> str:
    """The same text if it is a domain, for example east.example."""
    if len(text) > MAX_DOMAIN or not _DOMAIN.fullmatch(text):
        raise NameSyntaxError(f"not a domain: {text!r}")
    return text


@dataclass(frozen=True, slots=True)
class Capability:
    """Something an agent can do, for example netops.example/change.apply. Create it with parse."""

    namespace: str
    name: str

    @classmethod
    def parse(cls, text: str) -> Self:
        namespace, slash, name = text.partition("/")
        if not slash or len(text) > MAX_CAPABILITY or not _NAME.fullmatch(name):
            raise NameSyntaxError(f"not a capability: {text!r}")
        return cls(check_domain(namespace), name)

    def covers(self, other: Capability) -> bool:
        """True when a route for self also takes requests for other."""
        return self.namespace == other.namespace and (
            self.name == other.name or other.name.startswith(self.name + ".")
        )

    def shorter_names(self) -> Iterator[Capability]:
        """The name itself, then one label less each time: every name that covers this one."""
        labels = self.name.split(".")
        for count in range(len(labels), 0, -1):
            yield Capability(self.namespace, ".".join(labels[:count]))

    def __str__(self) -> str:
        return f"{self.namespace}/{self.name}"
