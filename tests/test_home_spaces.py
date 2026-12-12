from fairy import home_library

from tests.test_home import action, setup

ROOT = "/v2/home"


def put(client, space, text, title="项目规则"):
    return (
        client.post(ROOT + "/knowledge", json={"space": space, "title": title, "text": text})
        .raise_for_status()
        .json()
    )


def test_isolated_versions_search_topics_and_direct_access(owner_app):
    app, c = owner_app
    assert "auto_learn" in setup(c)
    private = put(c, "work", "主动联系之前，内部代号白鹭。")
    other = put(c, "life", "生活中的主动联系。")
    assert private["version"] == other["version"] == 1
    assert [k["id"] for k in c.get(ROOT + "/status").json()["knowledge"]] == [other["id"]]
    assert "白鹭" not in c.get(ROOT + "/topics/initiative/export").text
    assert app.state.home.lookup("白鹭")["results"] == []
    assert (
        c.post(ROOT + "/search", json={"query": "白鹭", "space": "work"}).json()["results"][0]["id"]
        == private["id"]
    )
    path = ROOT + "/knowledge/" + private["id"]
    assert c.get(path).status_code == c.delete(path).status_code == 404
    assert c.get(path + "?space=work").json()["text"].endswith("白鹭。")
    assert put(c, "work", "新的内部规则")["version"] == 2
    assert c.get(ROOT + "/knowledge/" + other["id"]).status_code == 200
    with app.state.db.sessions() as s:
        assert home_library.require_source(s, other["id"], "life").id == other["id"]


def test_scoped_upload_is_not_available_to_autonomous_read(owner_app):
    app, c = owner_app
    setup(c)
    c.post(
        ROOT + "/shelf/read?space=research&filename=sample.txt", content=b"private example"
    ).raise_for_status()
    assert not app.state.home._sources()
    assert not c.get(ROOT + "/status").json()["sources"]
    src = c.get(ROOT + "/spaces/research").json()["sources"][0]
    assert action(c, activity="read", source=src["id"]).json()["status"] == "blocked"
    path = ROOT + "/knowledge/import/" + src["id"]
    assert c.post(path).status_code == 404
    item = c.post(path + "?space=research").raise_for_status().json()
    assert item["space"] == "research"
    assert c.post(ROOT + "/search", json={"query": "private"}).json()["results"] == []


def test_access_grant_is_explicit_scoped_read_only_and_revocable(owner_app):
    _, c = owner_app
    setup(c)
    kid = put(c, "work", "白鹭迁徙。")["id"]
    path = ROOT + "/spaces/work/grants/" + kid
    body = {"space": "research", "query": "白鹭", "shared": [kid]}
    assert c.post(ROOT + "/research", json=body).status_code == 403
    assert c.put(path, json={"target": "research", "allow": True}).status_code == 200
    assert c.post(ROOT + "/research", json={**body, "shared": []}).json()["hits"] == []
    assert c.post(ROOT + "/research", json={**body, "space": "life"}).status_code == 403
    assert c.post(ROOT + "/research", json=body).json()["hits"][0]["id"] == kid
    assert c.delete(ROOT + "/knowledge/" + kid + "?space=research").status_code == 404
    c.put(path, json={"target": "research", "allow": False}).raise_for_status()
    assert c.post(ROOT + "/research", json=body).status_code == 403
    c.put(path, json={"target": "research", "allow": True}).raise_for_status()
    put(c, "work", "白鹭保护。")
    assert not c.get(ROOT + "/spaces/research").json()["shared"]
    assert c.post(ROOT + "/research", json=body).status_code == 403


def test_space_goal_and_tools_are_enforced(owner_app):
    _, c = owner_app
    setup(c)
    path = ROOT + "/spaces/work"
    policy = {"goal": "只查资料", "tools": ["search"], "revision": 0}
    assert c.put(path, json=policy).raise_for_status().json()["revision"] == 1
    assert c.put(path, json=policy).status_code == 409
    assert c.get(path).json()["goal"] == "只查资料"
    assert (
        c.post(ROOT + "/knowledge", json={"space": "work", "title": "白鹭", "text": "x"}).status_code
        == 403
    )
    assert c.get(ROOT + "/spaces/wrong").status_code == 422
