"""V40 regressions. Synthetic identities only."""
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from fairy import software_skills as skills, software_engine as engine


def native(monkeypatch, replies):
    requests = []
    def run(*args, **kwargs):
        data = json.loads(kwargs["payload"])
        requests.append(data)
        answer = replies.pop(0)
        if isinstance(answer, str):
            return SimpleNamespace(returncode=1, stderr=answer)
        return SimpleNamespace(returncode=0, stdout=json.dumps(answer))

    monkeypatch.setattr(skills, "mac_bridge_helper", lambda: "test")
    monkeypatch.setattr(skills, "run_bridge", run)
    surface = skills.Native({"bundle_id": "fixture", "bundle_path": "/fixture"}, "target", lambda: None)
    return surface, requests


def frame(win="1:2", doc="a"*64):
    return dict(window=win, document=doc, nodes=[], truncated=False)


def test_target_survives_window_rebuild(monkeypatch):
    new = frame("1:3")
    new["nodes"] = [dict(role="text", name="target")]
    s, reqs = native(monkeypatch, [frame(), "focus_mismatch", frame("1:3"), new])
    assert engine.solve(s, "find", "target", lambda: None)["proof"] == "found"
    assert [r["action"] for r in reqs] == ["snapshot","snapshot","locate","snapshot"]
    assert reqs[-1]["expectedPID"] == 1 and reqs[-2]["window"] == "1:2"


@pytest.mark.parametrize("replacement", [frame("2:2"),frame("1:3","b"*64),frame("1:2",None)])
def test_reject_unrelated_recovery(monkeypatch, replacement):
    s, reqs = native(monkeypatch, [frame(), "focus_mismatch", replacement])
    s.observe()
    with pytest.raises(HTTPException):
        s.observe()
    assert s.window == "1:2"
    assert len(reqs)==3


def test_do_not_replay_press(monkeypatch):
    s, reqs = native(monkeypatch, [frame(), "focus_mismatch"])
    s.observe()
    with pytest.raises(HTTPException):
        s.perform("1:2","press",{},"")
    assert len(reqs)==2


def test_checkpoint_is_fenced_and_transient_busy_retries(owner_app, monkeypatch):
    from uuid import uuid4
    from fairy import workbench, live_priority
    app, c = owner_app
    path = "/v2/agent/tasks"
    key = c.get(path).json()['tools'][0]['key']
    c.post(path, json=dict(key=str(uuid4()), tools=[key])).raise_for_status()
    q = workbench.Queue(app.state.db)
    job = q.take("measure")
    assert q.note(job, "read")
    assert not q.note(job, "user text")
    monkeypatch.setattr(live_priority, "busy", lambda _: True)
    import asyncio
    asyncio.run(workbench._execute(app.state.service, q, job))
    public = c.get(path).json()['items'][0]
    assert public['status'] == 'queued' and public['reason'] == 'yielded'
    assert public['progress'] and public['next_step'] and public['updated']
    new = q.take("measure")
    assert not q.note(job, "verify")
    assert not q.finish(job, 'done', 'late')
    assert q.finish(new, 'done', 'fresh')
    final = c.get(path).json()['items'][0]
    assert final['result'] == 'fresh'
    assert final['progress'][-1] == '结果已核实'
    assert not final.get('next_step')


def test_quote_must_have_whole_terms_in_one_region():
    from fairy.agent_research import passage
    assert passage('Silver moon', 'Moon and silver')
    assert not passage('Silver moon', 'silvery moonlight')
    assert not passage('Silver moon', 'silver ' + 'x' * 300 + ' moon')
    assert not passage('Silver moon', 'silver\n\nmoon')


def test_wait_for_other_app_without_stealing_focus(monkeypatch):
    monkeypatch.setattr(skills.time, "sleep", lambda _: None)
    s, calls = native(monkeypatch, [frame(), "focus_mismatch", "focus_mismatch", frame("1:3"), frame("1:3")])
    s.observe()
    assert s.observe()["window"] == "1:3"
    assert [c['action'] for c in calls] == ["snapshot","snapshot","locate","locate","snapshot"]


def test_busy_desktop_preempts_recovery(monkeypatch):
    s, calls = native(monkeypatch, [frame(), "focus_mismatch", "desktop_interrupted"])
    s.observe()
    with pytest.raises(HTTPException) as error:
        s.observe()
    assert error.value.detail == 'desktop_interrupted'
    assert len(calls) == 3


def test_scheduled_measurements_learn_method_without_values(owner_app):
    import asyncio
    from fairy import workbench
    from fairy.store import Record
    from tests.test_v36_decision import pair, send, mind
    app, client = owner_app
    words, calls, values = pair(app)
    turn = send(client, '明天上午9点25，' + words.split('和')[0])
    with app.state.db.tx() as session:
        for rid in turn["model_route"]["work_ids"]:
            row = session.get(Record, rid)
            row.payload = json.dumps({**json.loads(row.payload), "due": "2020-01-01T00:00:00+00:00"})
    asyncio.run(workbench.cycle(app.state.service))
    assert calls == [('one', 'a'), ('two','a')]
    assert sum(m['successes'] for m in mind(client)['methods']) == 1
    calls.clear()
    # One observation is insufficient to promote a method.
    send(client, words)
    assert ('one', 'a') in calls
    calls.clear()
    values['a'] = 55
    answer = send(client, words)
    assert '55m' in answer['reply'] and calls == [('two','a'), ('two','b')]


def test_web_method_gated_by_evidence():
    from fairy import web_skills
    for method in ("lines", "section", "definition"):
        url = "https://public.example/index"
        task = web_skills.goal("Quartz", None, {}, False)
        data = dict(title="Quartz", url=url, recipe=[method], used=[], bound=[],
                    rows=[dict(label="Amber", detail="2 MiB", href="https://other.example/a")])
        body, card, complete = web_skills.evaluate(data, url, task)
        assert not complete and card["destinations"]["items"] == [""]
        assert "总数未核实" in body
        assert not web_skills.evaluate(dict(data,title="Other"), url, task)
