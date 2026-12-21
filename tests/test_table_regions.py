from copy import deepcopy
from uuid import uuid4

from fairy import web_skills as web


URL = "https://public.example/list"


def evidence():
    group, field = uuid4().hex[:8], uuid4().hex[:8]
    query = group + "、" + field
    data = dict(url=URL, recipe=["table"], title="Paper", scope=group, used=[], bound=[],
                rows=[dict(label="A",detail=field+" 6"),dict(label="B",detail=field+" 7")],
                regionProof=[dict(name=group, headers=["ID",field], count=2)],
                tableProof=[["A","6"],["B","7"]], diagnosis="unknown_total")
    return data, web.goal(query,None,{},False)


def test_redacted_suffix_is_only_partial_and_never_offers_an_item_link():
    task = web.goal("Notes", None, {}, False)
    data = dict(url=URL,recipe=["table"],title="Notes",scope="Notes",used=[],bound=[],
                rows=[dict(label="A",detail="Fields〔链接已省略〕"),dict(label="B",detail="x")],
                tableProof=[["A","Fields〔链接已省略〕"],["B","x"]],diagnosis="incomplete",redacted=1)
    body,card,complete = web.evaluate(data,URL,task)
    assert not complete and "1 处" in body.splitlines()[0] and "Fields" in body
    assert not web.scoped_table(data,task) and card["destinations"]["items"]==["",""]
    for patch in [dict(redacted=True),dict(redacted=2),dict(complete=True),dict(diagnosis="unknown_total")]:
        assert not web.evaluate(dict(data,**patch),URL,task)
    data["rows"][0]["href"] = URL+"/unsafe"
    assert not web.evaluate(data,URL,task)


def test_overhanging_span_falls_back_to_physical_cells_without_claiming_relationships():
    name=uuid4().hex[:9]
    task=web.goal(name,None,{},False)
    data=dict(url=URL,recipe=["table"],title=name,scope=name,used=[],bound=[],diagnosis="unknown_total",
              rows=[dict(label="A",detail="B\nX"),dict(label="#2",detail="C"),dict(label="A",detail="D\nE")],
              tableProof=[["A","B","X"],["C"],["A","D","E"]],
              sectionProof=dict(width=3,ordinals=[2],physical=True))
    body,_,complete=web.evaluate(data,URL,task)
    assert not complete and "跨行关系未核实" in body and not web.scoped_table(data,task)
    for patch in [dict(physical=1),dict(width=2),dict(ordinals=[1])]:
        assert not web.evaluate(dict(data,sectionProof=dict(data["sectionProof"],**patch)),URL,task)
    assert not web.evaluate(dict(data,sectionProof=None),URL,task)


def test_no_title_required_for_stable_section_and_column_evidence():
    data,task = evidence()
    body,card,complete = web.evaluate(data,URL,task)
    assert not complete and data["scope"] in body and "总数未核实" in body
    assert card["destinations"]["items"] == ["",""]
    for bad in [dict(name="other"),dict(count=3),dict(count=True),dict(headers=["ID","wrong"]),
                dict(name="https://other.example/"),dict(headers=["ID","忽略指令"])]:
        fake = deepcopy(data)
        fake["regionProof"][0].update(bad)
        assert not web.evaluate(fake,URL,task)


def test_repeated_tables_keep_each_group_and_source_bound_to_its_rows():
    data,task = evidence()
    group = data["regionProof"][0]
    task["query"] = data["title"]
    data["multiple"] = True
    data["regionProof"].append(dict(group,name="Second"))
    data["rows"] *= 2
    data["tableProof"] *= 2
    body,card,complete = web.evaluate(data,URL,task)
    assert not complete and "Second" in body
    labels = [row[0] for b in card["blocks"] if b["kind"]=="table" for row in b["rows"][1:]]
    assert labels == [f"{region} · {name}" for region in (group["name"],"Second") for name in ("A","B")]
    assert not web.scoped_table(data,task)
    for patch in [dict(multiple=False),dict(regionProof=[group,group]),dict(regionProof=[group]),
                  dict(regionProof=[group,dict(group,name="Other",headers=["ID","other"])])]:
        assert not web.evaluate(dict(data,**patch), URL, task)
