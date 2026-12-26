"""What one request may name, and what a gateway writes down about it (Section 3.21)."""

from __future__ import annotations

from typing import Any

from abr.core.rib import Events
from abr.dataplane import rpc
from abr.dataplane.errors import Code, Failed
from abr.dataplane.owners import Owner, Owners
from abr.names import Capability


class Notes:
    """For one request at the first or at the origin gateway.

    After an unknown outcome the client asks for its context id, and an empty answer means "never
    done". So the entry of a new context id is written before the request is sent. It moves and
    goes only with the request that made it, and only while no other request uses it.
    """

    def __init__(
        self, owners: Owners, events: Events, call: rpc.Call, who: str, name: Capability
    ) -> None:
        self._owners = owners
        self._events = events
        self._who = who
        self._name = name
        self._context = call.context if call.method in rpc.MESSAGES else None
        self._mine: Owner | None = None  # the entry this request made
        self._owner = self._allowed(call)

    def _allowed(self, call: rpc.Call) -> Owner | None:
        """Whoever owns what the request is about. Ids of others and unknown ones look the same."""
        tasks = [self._find("task", id) for id in (call.task, *call.references) if id]
        if None in tasks:
            raise Failed(Code.TASK_NOT_FOUND)
        context = self._find("context", call.context) if call.context else None
        if call.context and not context:
            gap = call.method == "ListTasks" and self._owners.forgetful
            if gap or self._owners.foreign("context", call.context, self._who):
                raise Failed(Code.TASK_NOT_FOUND)
        return (tasks[0] if call.task else context) or next(iter(tasks), None)

    def owner(self) -> Owner | None:
        """Where the request has to go. None as long as that is open."""
        if not self._owner and self._context:
            entry = self._find("context", self._context)
            if entry is not self._mine:  # another request of this client went there meanwhile
                self._owner = entry
        return self._owner

    def write(self, origin: str, name: Capability) -> None:
        """Before every attempt. Raises Failed if it cannot be written, so nothing is sent."""
        if not self._context:
            return
        key = ("context", self._context)
        known = self._find(*key)
        try:
            if known and known is not self._mine:
                # Written again as a new entry, so that whoever made it does not take it away
                self._owners.remember(*key, self._who, known.origin, known.name)
                return
            if known:
                self._owners.forget(*key, known)
            self._mine = self._owners.remember(*key, self._who, origin, name)
        except OSError as error:
            self._events.write("owner_file_failed", error=str(error))
            raise Failed(Code.INTERNAL_ERROR, "the context id cannot be written down") from None
        if not self._mine:  # another client took the same id while we looked for a way
            raise Failed(Code.TASK_NOT_FOUND)

    def drop(self) -> None:
        """The request was certainly not done."""
        if self._mine and self._context:
            try:
                self._owners.forget("context", self._context, self._mine)
            except OSError as error:
                self._events.write("owner_file_failed", error=str(error))

    def learn(self, origin: str, name: Capability, result: Any) -> None:
        """The ids in an answer. An id that is known already stays where it is."""
        for kind, id in rpc.ids(result):
            if not self._find(kind, id):
                try:
                    self._owners.remember(kind, id, self._who, origin, name)
                except OSError as error:
                    self._events.write("owner_file_failed", error=str(error))

    def sort_out(self, origin: str, name: Capability, listed: Any) -> bool:
        """Take the tasks of others out of the answer to ListTasks. True if there were any."""
        if not isinstance(listed, dict) or not isinstance(listed.get("tasks"), list):
            return False
        ours = [
            task
            for task in listed["tasks"]
            if any(self._find(kind, id) for kind, id in rpc.ids(task))
        ]
        for task in ours:
            self.learn(origin, name, task)
        others = len(listed["tasks"]) - len(ours)
        listed["tasks"] = ours
        if isinstance(listed.get("totalSize"), int):
            listed["totalSize"] -= others
        return others > 0

    def _find(self, kind: str, id: str) -> Owner | None:
        return self._owners.find(kind, id, self._who, self._name)
