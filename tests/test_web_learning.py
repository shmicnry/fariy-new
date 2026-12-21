"""Method transfer must survive irrelevant rankings and unrelated source corrections."""
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from fairy import browser_session, web_search, web_skills
from fairy.models import ModelRouter
from fairy.store import Record
from tests.test_chat_douyin import desktop, send


def test_applicable_recipe_is_not_crowded_out_by_other_workflows():
    ranks = {f"query-search-{kind}": None for kind in (
        "article", "table", "group", "list", "definition", "section", "lines", "list-next")}
    ranks.update({"table": None, "table-index": None, "execute-arbitrary": None})
    hints = web_skills.goal("展览", None, ranks, False)["hints"]
    assert ["table", "index"] in hints and ["table"] in hints
    assert not any("execute" in hint for hint in hints)


def test_reuse_claim_needs_an_attested_attempt():
    visit = SimpleNamespace(turn={"revision": 5}, learned=False)
    data = dict(recipe=["table"], reused=True, attempted=["article"])
    web_skills.remember(visit, 1, data, {"table": (None, True)}, True)
    assert not visit.learned


@pytest.mark.parametrize("hidden", [False, True])
def test_negative_evidence_only_affects_the_observed_source(owner_app, monkeypatch, hidden):
    app, client = owner_app
    desktop(client)
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "1")
    calls = []
    sequence = [("a", "article"), ("b", "article"), ("c", "article"),
                ("a", "list"), ("c", "list"), ("b", "article")]

    async def hits(*args, **kwargs):
        origin, _ = sequence[len(calls)]
        return web_search.clean({"results": [dict(url=f"https://{origin}.example/view", title="展馆")]})

    async def keywords(self, topic, **kw):
        return "展馆清单"

    async def read(grant, valid, **args):
        goal = args["lesson"]
        _, shape = sequence[len(calls)]
        calls.append(goal["hints"])
        tried = next(iter(goal["hints"]), [])
        return dict(catalogue=dict(
            url=args["url"], used=[], bound=[], attempted=tried, complete=True, total=2,
            title=goal["query"], scope=goal["query"]+" 共 2 条", recipe=[shape],
            repaired=bool(tried and tried != [shape]), reused=tried == [shape],
            rows=[dict(label="甲", detail="信息甲"), dict(label="乙", detail="信息乙")])), None

    monkeypatch.setattr(ModelRouter, "public_search_keywords", keywords)
    monkeypatch.setattr(web_search, "search", hits)
    monkeypatch.setattr(browser_session, "open_page", read)
    turns = [send(client, "联网查展馆清单") for _ in sequence[:-1]]
    if hidden:
        with app.state.service.db.tx() as s:
            app.state.service.bump_policy(s, suppress=[turns[1]["id"]])
    result = send(client, "联网查展馆清单")
    if hidden:
        assert calls[-1][0] == ["list"] and not result["model_route"]["decision"]["learned"]
    else:
        assert calls[-1][0] == ["article"] and result["model_route"]["decision"]["learned"]
    with app.state.service.db.sessions() as s:
        rows = list(s.scalars(select(Record).filter_by(scope="method_private")))
        assert not any(text in row.payload for row in rows for text in ("example", "展馆", "信息甲"))
