"""Grounded retrieval uses synthetic, disposable sources and no network or model."""

import json

import pytest
from fairy import home_library, home_spaces
from fairy.home_research import research
from fairy.store import Record, Store
from fastapi import HTTPException

from tests.db import postgres_url


@pytest.fixture
def library():
    db = Store(postgres_url())
    with db.tx() as session:
        home_library.put(db, session, "海棠项目·人事", "资料稿。海棠项目的负责人是钟晓岚。")
        home_library.put(db, session, "海棠项目·财务", "海棠项目的预算为三万元。")
        home_library.put(db, session, "通讯录", "钟晓岚的办公室在北楼三层。")
        home_library.put(db, session, "松柏项目", "松柏项目的预算为两万元。赞助商是海星基金。")
    with db.sessions() as session:
        yield db, session
    db.engine.dispose()


def test_auto_rag_answers_with_source_sentences_or_abstains(library):
    _, session = library
    result = research(session, "海棠项目的负责人是谁？")
    assert result["mode"] == "rag" and result["rounds"] == 1
    assert result["gaps"] == [] and "钟晓岚" in result["answer"]
    assert "资料稿" not in result["answer"]
    for i, line in enumerate(result["answer"].splitlines(), 1):
        assert line.startswith(f"[{i}] ") and line.split("] ", 1)[1] in result["hits"][i - 1]["quote"]
    for query in ["那个项目的负责人是谁？", "海棠项目的赞助商叫什么？", "夜莺项目的预算是多少？"]:
        missing = research(session, query)
        assert missing["gaps"] and not missing["hits"]
        assert "海星基金" not in missing["answer"]


def test_auto_wiki_is_an_arbitrary_live_topic_with_citations(library):
    db, session = library
    page = research(session, "请整理海棠项目专题")
    assert page["mode"] == "wiki" and not page["gaps"]
    wiki = page["wiki"]
    assert wiki["topic"] == "海棠项目" and len(wiki["sections"]) == 2
    for section in wiki["sections"]:
        hit = page["hits"][section["citation"] - 1]
        assert section["source_id"] == hit["id"]
        assert section["location"] == hit["location"]
        assert section["digest"] in hit["quote"]
    assert research(session, "海棠项目", mode="wiki")["wiki"]["revision"] == wiki["revision"]
    with db.tx() as writer:
        current = home_library.put(db, writer, "海棠项目·财务", "海棠项目修订预算为四万元。")
    revised = research(session, "海棠项目", mode="wiki")
    assert revised["wiki"]["revision"] != wiki["revision"]
    assert "三万元" not in json.dumps(revised, ensure_ascii=False)
    assert any(section["version"] == 2 for section in revised["wiki"]["sections"])
    with db.tx() as writer:
        home_library.revoke(writer, writer.get(Record, current["id"]))
    withdrawn = research(session, "海棠项目", mode="wiki")
    assert len(withdrawn["wiki"]["sections"]) == 1
    assert "四万元" not in json.dumps(withdrawn, ensure_ascii=False)


def test_auto_multi_round_scopes_each_attribute_to_its_subject(library):
    _, session = library
    result = research(session, "海棠项目的负责人和赞助商分别是谁？")
    assert result["mode"] == "sag2" and 2 <= result["rounds"] == len(result["steps"]) <= 5
    assert "钟晓岚" in result["answer"] and "海星基金" not in result["answer"]
    assert len(result["gaps"]) == 1 and "赞助商" in result["gaps"][0]
    comparison = research(session, "比较海棠项目与松柏项目的预算")
    assert comparison["mode"] == "sag2" and not comparison["gaps"]
    assert "三万元" in comparison["answer"] and "两万元" in comparison["answer"]
    limited = research(session, "比较海棠项目与松柏项目的预算", limit=1)
    assert len(limited["hits"]) == 1 and limited["gaps"]


def test_sag2_follows_a_supported_relation_and_revocation_breaks_the_chain(library):
    db, session = library
    question = "海棠项目的负责人的办公室在哪里？"
    result = research(session, question)
    assert result["mode"] == "sag2" and 2 <= result["rounds"] <= 5
    assert not result["gaps"] and len(result["hits"]) == 2
    assert "北楼三层" in result["answer"]
    with db.tx() as writer:
        home_library.revoke(writer, writer.get(Record, result["hits"][0]["id"]))
    missing = research(session, question)
    assert missing["gaps"] and "北楼三层" not in json.dumps(missing, ensure_ascii=False)


def test_final_revalidation_drops_a_withdrawal_during_retrieval(library, monkeypatch):
    db, session = library
    original = home_library.search

    def revoke_after_search(*args, **kwargs):
        hits = original(*args, **kwargs)
        if hits:
            with db.tx() as writer:
                home_library.revoke(writer, writer.get(Record, hits[0]["id"]))
        return hits

    monkeypatch.setattr(home_library, "search", revoke_after_search)
    result = research(session, "海棠项目的负责人是谁？")
    assert not result["hits"] and result["gaps"]
    assert "钟晓岚" not in json.dumps(result, ensure_ascii=False)


@pytest.mark.parametrize("mode", ["rag", "wiki", "sag2"])
def test_all_rounds_honor_the_requested_space(library, mode):
    db, session = library
    with db.tx() as writer:
        home_library.put(db, writer, "海棠项目·人事", "海棠项目的负责人是工作组。", space="work")
    result = research(session, "海棠项目", mode=mode, space="work")
    assert "工作组" in result["answer"] and "钟晓岚" not in json.dumps(result, ensure_ascii=False)
    assert not research(session, "海棠项目", mode=mode, space="research")["hits"]


@pytest.mark.parametrize("options", [{"mode": "free"}, {"space": "all"}, {"limit": 0}])
def test_invalid_options_do_not_run_a_search(options):
    with pytest.raises(HTTPException) as error:
        research(None, "海棠", **options)
    assert error.value.status_code == 422


def test_read_only_grant_is_limited_to_the_explicit_source_and_all_rounds(library, monkeypatch):
    db, session = library
    with db.tx() as writer:
        grant = home_library.put(
            db, writer, "海棠项目·会议", "海棠项目的赞助商是山雀基金。", space="work"
        )
        home_library.put(db, writer, "海棠项目·决策", "海棠项目的赞助商是斑鸠基金。", space="work")
    original = home_library.search
    requests = []

    def collect(*args, **kwargs):
        requests.append(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(home_library, "search", collect)
    query = "海棠项目的赞助商和预算分别是什么？"
    assert "山雀基金" not in research(session, query)["answer"]
    assert all("shared" not in request for request in requests)
    assert "山雀基金" not in research(session, query, shared=(grant["id"],))["answer"]
    with db.tx() as writer:
        home_spaces.grant(
            db,
            writer,
            writer.get(Record, grant["id"]),
            "work",
            home_spaces.Grant(target="life", allow=True),
        )
    assert "山雀基金" not in research(session, query)["answer"]
    requests.clear()
    response = research(session, query, shared=(grant["id"],))
    assert "山雀基金" in response["answer"] and "斑鸠基金" not in response["answer"]
    assert "三万元" in response["answer"]
    assert len(requests) == response["rounds"] >= 2
    assert all(
        request["space"] == "life" and request["shared"] == (grant["id"],) for request in requests
    )
    with db.tx() as writer:
        home_library.revoke(writer, writer.get(Record, grant["id"]))
    assert "山雀基金" not in research(session, query, shared=(grant["id"],))["answer"]


def test_multi_question_reuses_a_passage_and_marks_unsearched_parts(library):
    db, session = library
    with db.tx() as writer:
        home_library.put(db, writer, "红叶", "红叶的花期是四月。红叶的产地是海岛。")
    both = research(session, "红叶的花期和产地分别是什么？", limit=1)
    assert len(both["hits"]) == 1 and not both["gaps"]
    assert "四月" in both["answer"] and "海岛" in both["answer"]
    partial = research(session, "红叶的花期、产地、湿度、颜色、数量、年龄分别是什么？")
    assert partial["rounds"] <= 5 and any("上限" in gap for gap in partial["gaps"])


def test_mid_search_grant_withdrawal_also_invalidates_the_wiki(library, monkeypatch):
    db, session = library
    with db.tx() as writer:
        row = home_library.put(db, writer, "白芷项目", "白芷项目由晓虹主持。", space="research")
        home_spaces.grant(
            db,
            writer,
            writer.get(Record, row["id"]),
            "research",
            home_spaces.Grant(target="work", allow=True),
        )
    original = home_library.search

    def withdraw(*args, **kwargs):
        hits = original(*args, **kwargs)
        assert hits and hits[0]["id"] == row["id"]
        with db.tx() as writer:
            home_spaces.grant(
                db,
                writer,
                writer.get(Record, row["id"]),
                "research",
                home_spaces.Grant(target="work", allow=False),
            )
        return hits

    monkeypatch.setattr(home_library, "search", withdraw)
    page = research(session, "白芷项目", mode="wiki", space="work", shared=(row["id"],))
    assert not page["hits"] and not page["wiki"]["sections"] and page["gaps"]
    assert "晓虹" not in json.dumps(page, ensure_ascii=False)


def test_tool_is_revalidated_if_disabled_during_research(library, monkeypatch):
    db, session = library
    original = home_library.search

    def disable(*args, **kwargs):
        hits = original(*args, **kwargs)
        with db.tx() as writer:
            home_spaces.configure(
                db, writer, "life", home_spaces.Policy(goal="暂停", revision=0, tools=[])
            )
        return hits

    monkeypatch.setattr(home_library, "search", disable)
    with pytest.raises(HTTPException) as error:
        research(session, "海棠项目", mode="wiki")
    assert error.value.status_code == 403


def test_grounding_retains_paraphrased_questions_and_multisource_coverage():
    from tests.test_home_retrieval import MULTIPLE, NO_EVIDENCE, SINGLE

    db = Store(postgres_url())
    with db.tx() as session:
        ids = [home_library.put(db, session, title, body)["id"] for title, body, _, _ in SINGLE]

    def covers(session, query, expected):
        hits = research(session, query)["hits"]
        return all(
            any(hit["id"] == ids[i - 1] and SINGLE[i - 1][3] in hit["quote"] for hit in hits)
            for i in expected
        )

    with db.sessions() as session:
        singles = [covers(session, row[2], (i,)) for i, row in enumerate(SINGLE, 1)]
        multis = [covers(session, question, expected) for question, expected in MULTIPLE]
        assert sum(singles) >= 27 and sum(multis) >= 8
        assert all(not research(session, q)["hits"] for q in NO_EVIDENCE)
    db.engine.dispose()


def test_project_name_alone_cannot_support_unrelated_predicate(library):
    _, session = library
    unsupported = research(session, "海棠项目由谁赞助？")
    assert not unsupported["hits"] and unsupported["gaps"]


def test_sag2_requires_literal_name_in_the_second_hop(library):
    db, session = library
    with db.tx() as writer:
        home_library.put(db, writer, "通讯录", "钟晓梅的办公室在五楼。")
    result = research(session, "海棠项目的负责人的办公室在哪里？")
    assert result["gaps"] and "五楼" not in result["answer"]
    assert len(result["hits"]) == 1


def test_cross_check_requires_distinct_sources(library):
    db, session = library
    question = "交叉验证海棠项目的预算"
    one = research(session, question)
    assert one["mode"] == "sag2" and one["gaps"] and len(one["hits"]) == 1
    with db.tx() as writer:
        home_library.put(db, writer, "海棠项目·纪要", "海棠项目拟定预算为三万元。")
    verified = research(session, question)
    assert not verified["gaps"] and len({hit["id"] for hit in verified["hits"]}) == 2


def test_linked_lookup_cannot_reveal_a_withdrawn_parent(library, monkeypatch):
    db, session = library
    original = home_library.search

    def withdraw_parent(*args, **kwargs):
        hits = original(*args, **kwargs)
        if "钟晓岚" in args[1]:
            with db.tx() as writer:
                row = next(r for r in home_library.catalog(writer) if r["title"] == "海棠项目·人事")
                home_library.revoke(writer, writer.get(Record, row["id"]))
        return hits

    monkeypatch.setattr(home_library, "search", withdraw_parent)
    result = research(session, "海棠项目的负责人的办公室在哪里？")
    assert result["gaps"] and not result["hits"]
    assert "北楼" not in json.dumps(result, ensure_ascii=False)
    assert "钟晓岚" not in json.dumps(result, ensure_ascii=False)


_BUDGET = "海棠项目的预算为三万元。"
_VERIFY = "交叉验证海棠项目的预算"


def _evidence(session, count, *, shared=()):
    for question, mode in [(_VERIFY, "sag2"), ("海棠项目", "wiki")]:
        result = research(session, question, mode=mode, space="research", shared=shared)
        assert len(result["hits"]) == count
        assert all(set(hit) == {"id", "revision", "title", "version", "location", "quote"}
                   for hit in result["hits"])
        if mode == "wiki":
            assert len(result["wiki"]["sections"]) == count
            for index, part in enumerate(result["wiki"]["sections"], 1):
                assert part["citation"] == index
                assert result["hits"][index - 1]["id"] == part["source_id"]
        else:
            assert bool(result["gaps"]) == (count < 2)
            if count == 1:
                assert "第二份" in result["gaps"][0]


def test_same_minutes_under_two_titles_do_not_cross_verify(library):
    db, session = library
    with db.tx() as writer:
        for title in ("纪要原稿", "同一份纪要"):
            home_library.put(db, writer, title, _BUDGET, space="research")
    _evidence(session, 1)
    with db.tx() as writer:
        independent = home_library.put(db, writer, "财务复核", "财务复核。" + _BUDGET,
                                       space="research")
    _evidence(session, 2)
    with db.tx() as writer:
        home_library.revoke(writer, writer.get(Record, independent["id"]))
    _evidence(session, 1)


def test_layout_copy_legacy_versions_and_title_are_not_identity(library):
    db, session = library
    with db.tx() as writer:
        original = home_library.put(db, writer, "归档", _BUDGET, space="research")
        old = writer.get(Record, original["id"])
        payload = json.loads(old.payload)
        payload.pop("copy_sha256", None)  # an imported store predating normalized fingerprints
        old.payload = json.dumps(payload)
        home_library.put(db, writer, "另存", "  海棠项目的预算为\n三万元。", space="research")
    _evidence(session, 1)
    with db.tx() as writer:
        replacement = home_library.put(db, writer, "另存", "补充。" + _BUDGET, space="research")
    _evidence(session, 2)
    with db.tx() as writer:
        home_library.revoke(writer, writer.get(Record, replacement["id"]))
        home_library.put(db, writer, "归档", "独立的签收单。" + _BUDGET,
                         source_key="shelf:second", space="research")
    _evidence(session, 2)


def test_url_alias_and_its_local_reprint_form_one_origin(library):
    db, session = library
    with db.tx() as writer:
        for title, key, url, body in [
            ("公告", "web:1", "https://EXAMPLE.test/report/", _BUDGET),
            ("公告副本", "web:2", "https://example.test/report", "附录。" + _BUDGET),
            ("本地转载", "shelf:3", None, "附录。  " + _BUDGET),
        ]:
            home_library.put(db, writer, title, body, space="research", source_key=key, url=url)
    _evidence(session, 1)
    with db.tx() as writer:
        home_library.put(db, writer, "第三来源", "原始批文。" + _BUDGET, space="research",
                         source_key="web:4", url="https://example.test/approval")
    _evidence(session, 2)


def test_explicitly_shared_copy_cannot_corroborate_local_source(library):
    db, session = library
    with db.tx() as writer:
        home_library.put(db, writer, "当地纪要", _BUDGET, space="research")
        shared = []
        for title, body in [("共享纪要", _BUDGET), ("复核纪要", "另一份记录。" + _BUDGET)]:
            row = home_library.put(db, writer, title, body, space="work")
            shared.append(row["id"])
            home_spaces.grant(db, writer, writer.get(Record, row["id"]), "work",
                              home_spaces.Grant(target="research", allow=True))
    _evidence(session, 1)
    _evidence(session, 1, shared=shared[:1])
    _evidence(session, 2, shared=shared)
    with db.tx() as writer:
        home_spaces.grant(db, writer, writer.get(Record, shared[-1]), "work",
                          home_spaces.Grant(target="research", allow=False))
    _evidence(session, 1, shared=shared)


def test_each_cross_checked_field_must_have_two_origins_and_can_reuse_quotes(library):
    db, session = library
    both = _BUDGET + "海棠项目的地点为北楼。"
    question = "交叉验证海棠项目的预算和地点"
    with db.tx() as writer:
        home_library.put(db, writer, "一", both, space="research")
        home_library.put(db, writer, "另存一", both, space="research")
        home_library.put(db, writer, "二", "财务说明。" + _BUDGET, space="research")
    result = research(session, question, space="research")
    assert len(result["gaps"]) == 1 and "地点" in result["gaps"][0]
    with db.tx() as writer:
        home_library.put(db, writer, "二", "财务说明。" + both, space="research")
    result = research(session, question, space="research", limit=2)
    assert not result["gaps"] and len(result["hits"]) == 2
    assert "三万元" in result["answer"] and "北楼" in result["answer"]


def test_copy_fingerprints_used_once_per_version_before_the_result_limit(library, monkeypatch):
    from fairy import home_compare

    db, session = library
    with db.tx() as writer:
        for index in range(20):
            home_library.put(db, writer, f"海棠项目的预算副本{index}", _BUDGET, space="research")
        other = home_library.put(db, writer, "独立审计", "审计结论。" + _BUDGET, space="research")
        data = json.loads(writer.get(Record, other["id"]).payload)
        assert data["copy_sha256"] == home_compare.copy_sha256(data["text"])
    # More copies than the old top-12 passage cap. Neither the retrieval
    # rounds nor a subscribed topic should rehash a current, indexed book.
    monkeypatch.setattr(home_compare, "copy_sha256", lambda _: pytest.fail("rehashed indexed source"))
    for mode, question in (("sag2", _VERIFY), ("wiki", "海棠项目")):
        answer = research(session, question, space="research", mode=mode, limit=2)
        assert not answer["gaps"] and len(answer["hits"]) == 2
        assert other["id"] in {hit["id"] for hit in answer["hits"]}
        # The full request may yield zero candidates before the targeted round.
        assert max(step["count"] for step in answer["steps"]) == 2
        assert answer["steps"][-1]["count"] == 2


def test_shared_matching_titles_are_not_shared_identity_and_grant_rechecked(library, monkeypatch):
    from fairy import home_research

    db, session = library
    with db.tx() as writer:
        home_library.put(db, writer, "同名纪要", _BUDGET, space="research")
        source = home_library.put(db, writer, "同名纪要", "外部审计。" + _BUDGET, space="work")
        home_spaces.grant(db, writer, writer.get(Record, source["id"]), "work",
                          home_spaces.Grant(target="research", allow=True))
    shared = [source["id"]]
    _evidence(session, 2, shared=shared)
    original = home_research._source_keys

    def withdraw_during_check(*args):
        keys = original(*args)
        assert len(keys) == 2
        with db.tx() as writer:
            home_spaces.grant(db, writer, writer.get(Record, source["id"]), "work",
                              home_spaces.Grant(target="research", allow=False))
        return keys

    monkeypatch.setattr(home_research, "_source_keys", withdraw_during_check)
    result = research(session, _VERIFY, space="research", shared=shared)
    assert result["gaps"] and len(result["hits"]) == 1
    assert "外部审计" not in str(result) and source["id"] not in str(result)
    assert max(step["count"] for step in result["steps"]) == 1
    assert result["steps"][-1]["count"] == 1


def test_legacy_copy_hash_is_streamed_once_and_revision_rechecked(library, monkeypatch):
    from fairy import home_compare

    db, session = library
    with db.tx() as writer:
        home_library.put(db, writer, "原始纪要", _BUDGET, space="research")
        source = home_library.put(db, writer, "待修订", "私下复查。" + _BUDGET, space="research")
        row = writer.get(Record, source["id"])
        data = json.loads(row.payload)
        del data["copy_sha256"]
        row.payload = json.dumps(data)
    original = home_compare.copy_sha256
    calls = []

    def replace_during_check(body):
        calls.append(body)
        with db.tx() as writer:
            writer.get(Record, source["id"]).revision += 1
        return original(body)

    monkeypatch.setattr(home_compare, "copy_sha256", replace_during_check)
    answer = research(session, _VERIFY, space="research")
    assert calls == [data["text"]]
    assert answer["rounds"] >= 2 and answer["gaps"] and len(answer["hits"]) == 1
    assert "私下复查" not in str(answer) and source["id"] not in str(answer)
