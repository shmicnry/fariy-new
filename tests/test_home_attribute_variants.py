"""Lexical variants can improve recall without authorising unsupported matches."""

import pytest

from fairy import home_chat, home_library, home_research
from tests.test_home import setup


@pytest.mark.parametrize(
    "query, expected, distractor",
    [
        ("归档纸的领取上限是多少？", "归档纸限领七张。", "归档纸由行政组管理。"),
        (
            "展厅的最高温度是多少？",
            "展厅峰值温度达到二十度。",
            "展厅的最低温度为十二度。",
        ),
        ("耗材的领用上限是多少？", "耗材限领五份。", "耗材必须登记。"),
    ],
)
def test_attribute_equivalents_preserve_evidence(
    owner_app, query, expected, distractor
):
    app, c = owner_app
    setup(c)
    with app.state.db.tx() as s:
        home_library.put(app.state.db, s, "对照", distractor)
        selected = home_library.put(app.state.db, s, "通知", expected)
    with app.state.db.sessions() as s:
        hits = home_library.search(s, query)
        assert [(h["id"], h["quote"]) for h in hits] == [(selected["id"], expected)]
        assert not home_library.search(s, "这个的领取上限是多少？")


def test_owner_chat_preserves_research_scope(owner_app):
    app, client = owner_app
    setup(client)
    with app.state.db.tx() as s:
        home_library.put(app.state.db, s, "雨杉中心·课表", "慢班的课本可借三册。")
        selected = home_library.put(
            app.state.db, s, "雨杉中心·教务", "快班的课本可借五册。"
        )
    reply, refs = home_chat.answer(
        app.state.home, "查我的知识库 雨杉中心快班的课本可借几册？", "turn"
    )
    assert "五册" in reply and "三册" not in reply
    assert list(refs) == [selected["id"]]
    client.delete("/v2/home/knowledge/" + selected["id"]).raise_for_status()
    reply, refs = home_chat.answer(
        app.state.home, "查我的知识库 雨杉中心快班的课本可借几册？", "withdrawn"
    )
    assert not refs and "三册" not in reply and "五册" not in reply


@pytest.mark.parametrize("reverse", [True, False])
def test_answer_must_quote_requested_property(owner_app, reverse):
    app, c = owner_app
    setup(c)
    highest = "展厅峰值温度达到二十度。"
    lowest = "展厅的最低温度为十二度。"
    with app.state.db.tx() as s:
        home_library.put(
            app.state.db, s, "记录", highest + lowest if reverse else lowest + highest
        )
        home_library.put(app.state.db, s, "旁证", "白鹭仓储展厅峰值温度为四十度。")
    with app.state.db.sessions() as s:
        result = home_research.research(s, "展厅的最高温度是多少？")
        assert highest in result["answer"] and lowest not in result["answer"]
        assert not home_research.research(s, "白鹭记录展厅的最高温度是多少？")["hits"]


@pytest.mark.parametrize(
    "note", ["印泥限领十盒的提案未通过。", "印泥限领十盒？", "印泥限领十盒尚未确认。"]
)
def test_attribute_variant_does_not_assert_an_unconfirmed_limit(owner_app, note):
    app, c = owner_app
    setup(c)
    with app.state.db.tx() as s:
        home_library.put(app.state.db, s, "书画室", note)
    with app.state.db.sessions() as s:
        result = home_research.research(s, "书画室的印泥领取上限是多少？")
        assert not result["hits"] and result["gaps"]
