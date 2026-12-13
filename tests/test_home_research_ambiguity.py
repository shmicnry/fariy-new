"""Disambiguation on live local evidence, independent of the retrieval benchmark."""

import pytest
from fairy import home_chat, home_library
from fairy.home import HomeService
from fairy.home_research import research
from fairy.store import Record, Store

from tests.db import postgres_url


@pytest.fixture
def home(monkeypatch):
    db = Store(postgres_url())
    monkeypatch.setattr("fairy.home.machine_id", lambda: "test-host")
    with db.tx() as s:
        db.add(s, "owner", "home_preferences", {"enabled": True, "host": "test-host"})
    try:
        yield HomeService(db)
    finally:
        db.engine.dispose()


def add(home, title, text, *, space="life"):
    with home.db.tx() as s:
        return home_library.put(home.db, s, title, text, space=space)["id"]


def ask(home, query, **kwargs):
    with home.db.sessions() as s:
        return research(s, query, **kwargs)


def assert_ambiguous(result):
    assert result["mode"] == "rag" and result.get("ambiguous")
    assert not result["hits"] and result["answer"] == "没有找到可核实的原文。"
    assert "明确" in result["gaps"][0]


def test_missing_qualifier_needs_clarification_before_display_limit(home):
    add(home, "雨杉中心·课程表", "慢班的课本可借三册，期末归还。")
    add(home, "雨杉中心·教务表", "快班的课本可借五册，按次登记。")
    assert_ambiguous(ask(home, "雨杉中心的课本可借几册？", limit=1))
    assert_ambiguous(ask(home, "请问雨杉中心的课本可借几册？", mode="rag"))
    # A named class is enough to select a single source, even with a common title prefix.
    result = ask(home, "雨杉中心快班的课本可借几册？")
    assert not result["gaps"] and "五册" in result["answer"] and "三册" not in result["answer"]


def test_parallel_labels_and_schedules_require_a_specific_object(home):
    add(home, "飞云公园·夏季通告", "夏季开放时段为每日六点。遇雨另行通知。")
    add(home, "飞云公园·冬季通告", "冬季开放时段为每日八点。")
    assert_ambiguous(ask(home, "飞云公园的开放时段是什么？"))
    result = ask(home, "飞云公园冬季的开放时段是什么？")
    assert (
        not result["gaps"] and "每日八点" in result["answer"] and "每日六点" not in result["answer"]
    )


def test_supported_attribute_variants_preserve_scope_and_modifier(home):
    add(home, "清晖剧场·场刊", "晨场的剧照限领两张。")
    add(home, "清晖剧场·海报", "夜场剧照最多领用四张。")
    add(home, "清晖剧场·附录", "晨场的票根限领三张。")
    assert_ambiguous(ask(home, "清晖剧场的剧照领用上限是多少？"))
    result = ask(home, "清晖剧场晨场的剧照领取上限是多少？")
    assert len(result["hits"]) == 1 and "两张" in result["answer"]


def test_matching_values_same_object_or_keywords_are_not_blocked(home):
    add(home, "松林场馆·甲队", "甲队报名费用为12 元。")
    add(home, "松林场馆·乙队", "乙队报名费用为12元。")
    query = "松林场馆的报名费用是多少？"
    same = ask(home, query)
    assert len(same["hits"]) == 2 and not same["gaps"]
    add(home, "松林场馆·丙队", "丙队报名费用为18元。")
    assert_ambiguous(ask(home, query))
    for words in ("松林场馆", "松林场馆的报名费用", "松林场馆 报名费用"):
        assert len(ask(home, words)["hits"]) == 3
    assert len(ask(home, "交叉验证松林场馆的报名费用")["hits"]) == 2
    assert len(ask(home, "松林场馆", mode="wiki")["hits"]) == 3


def test_same_subject_disagreement_and_other_properties_still_show_sources(home):
    add(home, "云帆公司·清单", "一厂的投产日期为2027年3月1日。")
    add(home, "云帆公司·更正", "一厂的投产日期为2027年3月2日。")
    add(home, "云帆公司·其他", "二厂的落成日期为2027年4月1日。")
    add(home, "云帆公司·原计划", "三厂的投产日期为待定。")
    result = ask(home, "云帆公司的投产日期是什么？")
    assert not result["gaps"] and all(d in result["answer"] for d in ["3月1日", "3月2日"])


def test_direct_answer_keeps_corroboration_without_repeated_subject(home):
    add(home, "紫云营地·通知", "紫云营地的报名人数为三十人。")
    add(home, "紫云营地·复核", "报名人数为三十人。")
    result = ask(home, "紫云营地的报名人数是多少？")
    assert len(result["hits"]) == 2 and not result["gaps"]


def test_rejected_quantity_is_not_an_alternative_answer(home):
    add(home, "成荫园区·记录", "西区的外套可领三件。")
    add(home, "成荫园区·草案", "东区的外套可领五件的申请未通过。")
    add(home, "成荫园区·咨询", "北区的外套可领七件？")
    result = ask(home, "成荫园区的外套可领几件？")
    assert not result["gaps"] and "三件" in result["answer"]


def test_withdrawn_or_inaccessible_material_does_not_create_ambiguity(home):
    add(home, "晨星组织·内务", "一组的报名期限为三天。")
    add(home, "晨星组织·异空间", "二组的报名期限为七天。", space="work")
    other = add(home, "晨星组织·外勤", "三组的报名期限为五天。")
    query = "晨星组织的报名期限是多少？"
    assert_ambiguous(ask(home, query))
    with home.db.tx() as s:
        home_library.revoke(s, s.get(Record, other))
    result = ask(home, query)
    assert not result["gaps"] and len(result["hits"]) == 1 and "三天" in result["answer"]


def test_owner_chat_does_not_fall_back_to_raw_search_on_ambiguous_question(home):
    add(home, "风铃工场·说明", "内场的入场费为五元。")
    add(home, "风铃工场·通知", "外场的入场费为九元。")
    reply, refs = home_chat.answer(home, "查我的知识库 风铃工场的入场费是多少？", "turn")
    assert "明确" in reply and not refs and "五元" not in reply and "九元" not in reply
    reply, refs = home_chat.answer(home, "查我的知识库 风铃工场", "ordinary")
    assert len(refs) == 2 and "五元" in reply and "九元" in reply


def test_calendar_questions_require_subject_and_activity(home):
    add(home, "新社公告", "新社商行每周六盘点。")
    add(home, "旧城通知", "旧城商行每周三盘点。")
    add(home, "新社新闻", "新社商行每周日演出。")
    add(home, "活动", "广场每周六盘点。")
    assert_ambiguous(ask(home, "商行每周哪天盘点？"))
    result = ask(home, "新社商行每周几盘点？")
    assert len(result["hits"]) == 1 and "每周六" in result["answer"]
    assert not ask(home, "新社商行每周几开会？")["hits"]
    assert not ask(home, "图书馆每周几盘点？")["hits"]


def test_calendar_queries_handle_title_scope_and_same_day(home):
    add(home, "黄杨社 · 排班表", "每月15日轮班。")
    add(home, "水杉社 · 排班表", "每月25日轮班。")
    result = ask(home, "请问黄杨社每月几号轮班？")
    assert len(result["hits"]) == 1 and "每月15日" in result["answer"]
    add(home, "北区", "北区小队每周二集合。")
    add(home, "南区", "南区小队每周二集合。")
    result = ask(home, "小队每周哪一天集合？")
    assert len(result["hits"]) == 2 and not result["ambiguous"]
