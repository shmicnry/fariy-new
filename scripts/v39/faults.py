"""Replay bounded synthetic failures. Never operates the native desktop."""
import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi import HTTPException
from fairy import decision, decision_read, read_tools, software_engine
from tests.test_desktop_learning import Surface


def label():
    return "样本" + uuid4().hex[:6]


async def probe(stale):
    key = label()

    async def primary(metric):
        if not stale:
            raise OSError("offline")
        return read_tools.Observation(99, metric, "u", datetime.now(UTC)-timedelta(hours=1))

    async def spare(metric):
        return read_tools.Observation(23, metric, "u", datetime.now(UTC))

    methods = (read_tools.Method("primary","一",primary,lambda: True),
               read_tools.Method("alternative","二",spare,lambda: True))
    tool = read_tools.Tool("probe", key, "measurement", "test", methods, metric=key, unit="u", max_age=10)
    plan = decision.Plan([decision_read.read_method(tool,m,key,m.key,key) for m in methods])
    actual = await plan.solve(key)
    plan.verify()
    assert tool.validate(actual, key) == 23 and plan.fallback and len(plan.attempts) == 2


def layout():
    start = Surface(entry=label())
    known = software_engine.solve(start,"find",label(),lambda: None)
    other = Surface(entry=label())
    target = label()
    fixed = software_engine.solve(other,"find",target,lambda: None,known["route"])
    assert fixed["repairs"] and fixed["proof"]=="found" and other.typed==target


class Redrawn(Surface):
    refused = False

    def perform(self, window, verb, target, query):
        if not self.refused:
            self.refused = True
            self.entry = label()
            raise HTTPException(409, "stale_control")
        super().perform(window,verb,target,query)


def redraw():
    target, ui = label(), Redrawn()
    result = software_engine.solve(ui,"find",target,lambda: None)
    assert ui.refused and result["proof"]=="found" and ui.typed==target
    assert len([a for a in ui.actions if a[0]=="fill"])==1


def foreign_window():
    ui = Surface()
    def check():
        if ui.actions:
            ui.window = label()
    try:
        software_engine.solve(ui,"find",label(),check)
        raise AssertionError("false success")
    except HTTPException as e:
        assert e.detail=="focus_mismatch" and len(ui.actions)==1 and not ui.typed


async def main():
    for i in range(5):
        await probe(True)
        await probe(False)
        layout()
        redraw()
        foreign_window()
        print("PASS",i+1,"stale offline layout redraw + safe stop", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
