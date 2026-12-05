"""Read a JSON document while it is still being written.

The model streams a study as JSON text, a few words at a time. To show the work as it
happens, PartialJson keeps the part that is already complete: the text is cut at the
last comma, where the value before it is finished, and the brackets still open are closed.

    reading = PartialJson()
    reading.feed('{"city": "Vail", "components": [{"name": "Roof", "co')
    reading.value()    # {"city": "Vail", "components": [{}]}
"""

from __future__ import annotations

import json
from typing import Any

CLOSES = {"{": "}", "[": "]"}


class PartialJson:
    def __init__(self) -> None:
        self._chunks: list[str] = []
        self._length = 0
        self._open: list[str] = []     # brackets not closed yet, outermost first
        self._in_string = False
        self._escaped = False
        self._cut = 0                  # the text up to here, followed by _ending, is valid JSON
        self._ending = ""

    def feed(self, chunk: str) -> bool:
        """Add the next piece of text. True when more of the document became complete."""
        before = (self._cut, self._ending)
        for position, char in enumerate(chunk, self._length):
            if self._in_string:
                if self._escaped:
                    self._escaped = False
                elif char == "\\":
                    self._escaped = True
                elif char == '"':
                    self._in_string = False
            elif char == '"':
                self._in_string = True
            elif char in CLOSES:
                self._open.append(char)
            elif char in "}]":
                if self._open:
                    self._open.pop()
                if not self._open:     # the whole document is written
                    self._cut, self._ending = position + 1, ""
            elif char == ",":
                self._cut = position
                self._ending = "".join(CLOSES[bracket] for bracket in reversed(self._open))
        self._chunks.append(chunk)
        self._length += len(chunk)
        return (self._cut, self._ending) != before

    def value(self) -> Any:
        """What is complete so far. An empty dict before the first value is finished."""
        if not self._cut:
            return {}
        text = "".join(self._chunks)
        self._chunks = [text]
        try:
            return json.loads(text[:self._cut] + self._ending)
        except ValueError:             # not JSON after all: nothing to show, and the final parse will say why
            return {}
