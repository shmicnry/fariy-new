"""Synthetic passages where keyword co-occurrence is weaker than attribution."""

import pytest

from fairy import home_library
from fairy.home_research import research
from fairy.store import Store
from tests.db import postgres_url


@pytest.fixture
def ask():
    db = Store(postgres_url())

    def run(question, *documents, **options):
        with db.tx() as writer:
            for number, document in enumerate(documents):
                title, body = document if isinstance(document, tuple) else (f"纪要{number}", document)
                home_library.put(db, writer, title, body)
        with db.sessions() as session:
            return research(session, question, **options)

    yield run
    db.engine.dispose()


@pytest.mark.parametrize("separator", ["。", "，", "；", "\n"])
def test_other_project_cannot_supply_missing_budget(ask, separator):
    note = "海棠项目的负责人是白鹭" + separator + "松柏项目的预算为三万元。"
    result = ask("海棠项目的预算是多少？", note, ("海棠项目·对照", "松柏项目的预算为五万元。"))
    assert not result["hits"] and result["gaps"]
    partial = ask("海棠项目的负责人和预算分别是什么？")
    assert "白鹭" in partial["answer"] and "万元" not in partial["answer"]
    assert len(partial["gaps"]) == 1 and "预算" in partial["gaps"][0]


@pytest.mark.parametrize("question", ["海棠项目预算是多少？", "交叉验证海棠项目预算"])
def test_compact_project_query_is_bound_to_the_same_subject(ask, question):
    result = ask(question, "海棠项目尚未立项。松柏项目预算为八万元。", "海棠项目预算为三万元。")
    assert "八万元" not in result["answer"] and "三万元" in result["answer"]
    assert len(result["hits"]) == 1


def test_paraphrase_may_span_clauses_under_an_unambiguous_title(ask):
    result = ask("小舟巡演的雨天演出地点", ("小舟·巡演", "雨天取消露天场，改在阁楼演出。"))
    assert "阁楼" in result["answer"] and not result["gaps"]


CHAIN = "海棠项目的负责人的办公室在哪里？"


@pytest.mark.parametrize("note", [
    "海棠项目的预算为三万元。松柏项目的负责人是白鹭。",
    "海棠项目的负责人是白鹭？",
    "海棠项目的负责人不是白鹭。",
    "海棠项目的负责人是白鹭，后来该提案已否决。",
])
def test_first_hop_requires_an_asserted_relation(ask, note):
    result = ask(CHAIN, note, "白鹭的办公室在北楼三层。")
    assert result["gaps"] and "北楼" not in str(result) and len(result["steps"]) == 2


def test_unrelated_name_does_not_ambiguate_a_real_chain(ask):
    result = ask(CHAIN, "松柏项目的负责人是百灵。海棠项目的负责人是白鹭。",
                 "白鹭的办公室在北楼。百灵的办公室在南楼。")
    assert not result["gaps"] and len(result["hits"]) == 2
    assert "白鹭" in result["answer"] and "北楼" in result["answer"] and "百灵" not in result["answer"]


@pytest.mark.parametrize("directory", [
    "白鹭负责安全。金雀的办公室在南楼。",
    "白鹭的办公室在南楼？",
    ("白鹭·通讯录", "金雀的办公室在南楼。"),
])
def test_second_hop_requires_a_bound_attribute(ask, directory):
    result = ask(CHAIN, "海棠项目的负责人是白鹭。", directory)
    assert result["gaps"] and len(result["hits"]) == 1
    assert "白鹭" in result["answer"] and "南楼" not in result["answer"]


def test_title_can_supply_an_omitted_subject_but_not_override_an_explicit_one(ask):
    result = ask(CHAIN, ("海棠项目·分工", "负责人是白鹭。"), ("白鹭·办公信息", "办公室在北楼。"))
    assert not result["gaps"] and len(result["hits"]) == 2 and "北楼" in result["answer"]


def test_explicit_owner_in_the_text_overrides_an_unrelated_title(ask):
    result = ask("白鹭的办公室在哪里？", ("白鹭·工作记录", "金雀的办公室在南楼。"))
    assert result["gaps"] and not result["hits"]


def test_clause_filter_preserves_grouped_numbers(ask):
    result = ask("海棠项目的预算是多少？", "海棠项目的预算为12,000元，松柏项目的预算为8,000元。")
    assert result["answer"] == "[1] 海棠项目的预算为12,000元"


@pytest.mark.parametrize("unsupported", [
    "海棠项目的预算是多少？", "海棠项目的预算不是五万元。", "海棠项目的预算尚未确认。",
    "海棠项目的预算为五万元，提案未通过。", "海棠项目正在立项，松柏项目的预算为五万元。",
])
def test_only_one_assertion_counts_as_one_origin(ask, unsupported):
    result = ask("交叉验证海棠项目的预算", unsupported, ("海棠项目·财务", "预算为三万元。"))
    assert len(result["hits"]) == 1 and "三万元" in result["answer"]
    assert result["gaps"] and "第二份" in result["gaps"][0]


def test_cross_check_discards_questions_and_uses_the_supported_line(ask):
    q = "交叉验证海棠项目的预算"
    result = ask(q, "海棠项目的预算是多少？", "海棠项目的预算不是三万元。")
    assert result["gaps"] and not result["hits"]
    result = ask(q, "海棠项目的预算为十万元？海棠项目的预算为十二万元。",
                 ("海棠项目·财务", "预算为十二万元。"))
    assert not result["gaps"] and len(result["hits"]) == 2
    assert "十万元" not in result["answer"] and result["answer"].count("十二万元") == 2


@pytest.mark.parametrize("body", [
    "海棠项目的预算为12万元，后调整为15万元。",
    "海棠项目的预算为12万元，后已更正为15万元。",
    "海棠项目的预算为12万元，现已作废。",
])
def test_superseded_value_is_not_reported_as_a_standalone_answer(ask, body):
    result = ask("海棠项目的预算是多少？", body)
    assert result["gaps"] and not result["hits"]
