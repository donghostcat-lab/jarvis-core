"""Prompt cache: nothing that changes between calls may sit before the last cache marker.

A cache entry is a prefix match on tools, then system, then messages, and it is written only at a
`cache_control` marker. The tests capture the real request through the fake client.
"""

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from conftest import KIND, OLIVER, FakeClient, resp, text_block, tool_block
from jarvis_core import brain as brain_module
from jarvis_core.brain import Brain, PendingAction
from jarvis_core.tools import Tool, ToolRegistry

TZ = ZoneInfo("Europe/Berlin")
NOTE = "- Oliver war 5 Tage nicht hier.\n"


def freeze(monkeypatch, *times):
    """datetime.now(tz) in the brain gives the next time on each call; the last one repeats."""
    left = list(times)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return (left.pop(0) if len(left) > 1 else left[0]).astimezone(tz)

    monkeypatch.setattr(brain_module, "datetime", Clock)


def make_brain(*responses):
    registry = ToolRegistry()

    async def look(args, ctx):
        return "ok"

    registry.add(Tool("look", "", {"type": "object"}, look))
    client = FakeClient(list(responses) or [resp("end_turn", text_block("ok"))] * 2)
    return Brain(client, "m", registry, "Europe/Berlin"), client


def cached_prefix(call):
    """Everything the last cache marker covers: the tools and the system blocks up to that marker."""
    marked = [i for i, block in enumerate(call["system"]) if "cache_control" in block]
    assert marked, "no cache marker in the system prompt"
    return call["tools"], call["system"][:marked[-1] + 1]


def after_the_marker(call):
    return "".join(b["text"] for b in call["system"][len(cached_prefix(call)[1]):])


def test_a_new_day_keeps_the_cached_prefix(monkeypatch):
    freeze(monkeypatch, datetime(2026, 3, 1, 23, 59, tzinfo=TZ), datetime(2026, 3, 2, 0, 1, tzinfo=TZ))
    brain, client = make_brain()
    for _ in range(2):
        asyncio.run(brain.respond([], "Hi", OLIVER))
    first, second = client.calls
    assert cached_prefix(first) == cached_prefix(second)
    assert "01.03.2026" in after_the_marker(first) and "02.03.2026" in after_the_marker(second)


def test_a_note_for_one_answer_keeps_the_cached_prefix(monkeypatch):
    freeze(monkeypatch, datetime(2026, 3, 1, 12, 0, tzinfo=TZ))
    brain, client = make_brain()
    asyncio.run(brain.respond([], "Hi", OLIVER, note=NOTE))
    asyncio.run(brain.respond([], "Hi", OLIVER))
    with_note, without = client.calls
    assert cached_prefix(with_note) == cached_prefix(without)
    assert NOTE in after_the_marker(with_note) and NOTE not in after_the_marker(without)


def test_midnight_inside_a_tool_loop_keeps_the_cached_prefix(monkeypatch):
    freeze(monkeypatch, datetime(2026, 3, 1, 23, 59, tzinfo=TZ), datetime(2026, 3, 2, 0, 1, tzinfo=TZ))
    brain, client = make_brain(resp("tool_use", tool_block("t1", "look", {})), resp("end_turn", text_block("ok")))
    asyncio.run(brain.respond([], "Hi", OLIVER, note=NOTE))
    first, second = client.calls
    assert cached_prefix(first) == cached_prefix(second)


def test_the_answer_after_a_confirmation_keeps_the_cached_prefix(monkeypatch):
    # resume() has no note, so the call after a confirmation differs from the one that asked for it.
    freeze(monkeypatch, datetime(2026, 3, 1, 12, 0, tzinfo=TZ))
    brain, client = make_brain()
    asyncio.run(brain.respond([], "Hi", OLIVER, note=NOTE))
    pending = PendingAction("Hi", [{"role": "user", "content": "Hi"}], "t1", "look", {}, "?")
    asyncio.run(brain.resume(pending, True, OLIVER))
    first, second = client.calls
    assert cached_prefix(first) == cached_prefix(second)


@pytest.mark.parametrize("user, voice", [(OLIVER, False), (OLIVER, True), (KIND, False)])
def test_the_model_still_gets_every_part_and_no_placeholder(monkeypatch, user, voice):
    freeze(monkeypatch, datetime(2026, 3, 1, 12, 0, tzinfo=TZ))
    brain, client = make_brain()
    asyncio.run(brain.respond([], "Hi", user, voice=voice, note=NOTE))
    system = client.calls[0]["system"]
    text = "".join(b["text"] for b in system)
    for part in (f"Du sprichst gerade mit {user.name}.", "So arbeitest du:", "Sicherheit:",
                 "Heute ist Sunday, 01.03.2026.", NOTE):
        assert text.count(part) == 1
    assert "{" not in text and "}" not in text
    assert all(b["type"] == "text" and b["text"].strip() for b in system)   # the API refuses empty blocks
