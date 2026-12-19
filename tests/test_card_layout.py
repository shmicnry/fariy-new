"""Dynamic layouts are derived from final replies and trusted route metadata."""
import pytest

from fairy import briefings, market_history
from fairy.card_layout import build, checked


HOME = {"provider": "home"}
NEWS = {**HOME, "brief_request": True}
DAILY = {"provider": "initiative", "trigger": "news_brief"}
STORY = dict(title="新一代卫星成功发射", published_at="2026-12-15T08:30:00+08:00", source="中国新闻网",
             topic="科技", url="https://www.chinanews.com.cn/gn/2026/12-15/12345678.shtml")


def test_on_demand_and_scheduled_briefs_share_layout_and_preserve_source_warning():
    reply = briefings._render("科技", [STORY])
    card = build("科技简报", reply, NEWS)
    assert card == build("", reply, DAILY)
    assert card["family"] == "briefing" and card["title"] == "科技简报"
    warning, article = card["blocks"]
    assert "尚未独立核实" in warning["text"]
    assert article == dict(kind="article", title=STORY["title"], url=STORY["url"],
                           text="2026-12-15 08:30 · 中国新闻网 · 科技")


def test_only_trusted_briefs_can_produce_article_links():
    reply = briefings._render("科技", [STORY])
    assert build("", reply, {"provider": "local"}) is None
    assert build("", reply, HOME) is None
    assert build("", reply + "?redirect=bad", DAILY) is None
    assert build("", reply.replace("12-15/", "02-31/"), NEWS) is None
    assert build("", "暂无符合条件的科技简报。", NEWS) is None
    assert build("", "已设置每天北京时间 09:00 的科技简报。", NEWS) is None


def test_local_history_keeps_method_limits_and_plots_only_close_values():
    words = ("分析K线\n日期,开盘,最高,最低,收盘,成交量\n2026-12-01,10,11,8,10,20\n"
             "2026-12-02,10,12,7,8,30\n2026-12-03,9,12,9,11,40")
    card = build(words, market_history.answer(words), HOME)
    assert card["family"] == "market" and "3 条日线" in card["title"]
    metrics, trend, note = card["blocks"]
    assert metrics["kind"] == "metrics" and metrics["rows"][0][1] == "+10.00%"
    assert "收盘" in metrics["rows"][1][0] and metrics["rows"][1][1] == "20.00%"
    assert trend["kind"] == "trend" and trend["values"] == [10, 8, 11]
    assert "不做行情预测" in note["text"]
    assert build("分析K线", market_history.answer("分析K线"), HOME) is None


def test_model_comparison_retains_estimate_label():
    reply = ("Fairy 后端硬件估算（llama.cpp，4096 上下文），未下载或实测模型。\n"
             "Qwen/Qwen3-4B · Q4_K_M · 3.5 GB · 约 25 token/s")
    card = build("本机能跑什么模型", reply, HOME)
    assert card["family"] == "models"
    note, table = card["blocks"]
    assert "未下载或实测" in note["text"]
    assert table["kind"] == "table" and table["rows"][1] == reply.splitlines()[1].split(" · ")


def test_research_layout_keeps_question_citation_conflict_and_gap_together():
    reply = ("【工作空间】分题调研\n\n1. 预算\n预算为九万元。\n资料存在冲突，请核对原文。\n"
             "[1] 《预算》第 2 版，正文\n\n2. 交期\n缺少证据 · 请补充资料")
    card = build("重新执行上次调研", reply, HOME)
    assert card["family"] == "research" and card["title"] == "【工作空间】分题调研"
    blocks = card["blocks"]
    assert [b["kind"] for b in blocks] == ["heading", "text", "list", "heading", "text"]
    assert "冲突" in blocks[1]["text"] and "第 2 版" in blocks[2]["items"][0]
    assert "缺少证据" in blocks[-1]["text"]


@pytest.mark.parametrize("forecast,kind", [
    ("杭州明天（12月15日）预计阴，最低 -2°C，最高 5°C。", "metrics"),
    ("杭州未来2天预报（从今天起）：\n12月15日：阴，-2°C 至 5°C\n12月16日：晴，2°C 至 6°C", "timeline"),
])
def test_weather_displays_temperatures_and_source_without_link(forecast, kind):
    reply = forecast + "\n\n[预报来源：Open-Meteo](https://api.open-meteo.com/v1/forecast?latitude=30)"
    card = build("杭州天气", reply, {"provider": "open-meteo"})
    assert card["family"] == "weather" and "杭州" in card["title"]
    assert any(b["kind"] == kind for b in card["blocks"])
    assert "-2°C" in str(card) and "Open-Meteo" in str(card) and "https:" not in str(card)


def test_arbitrary_markdown_uses_generic_components():
    reply = ("# 园艺周记\n> 阳台东侧\n## 工具\n- 水壶\n- 小铲\n\n"
             "09:00 浇水\n09:30 松土\n\n播种进度：75%\n\n"
             "| 植物 | 高度 |\n|:---|---:|\n| 罗勒 | 10 cm |\n\n"
             "温度：28°C\n湿度：50%")
    card = build("总结园艺记录", reply, {})
    assert card["family"] == "general" and card["title"] == "园艺周记"
    blocks = card["blocks"]
    assert [b["kind"] for b in blocks] == ["quote", "heading", "list", "timeline", "progress", "table", "metrics"]
    assert blocks[2]["items"] == ["水壶", "小铲"]
    assert blocks[3]["items"] == ["09:00 浇水", "09:30 松土"]
    assert blocks[4]["values"] == [75]
    assert blocks[5]["rows"] == [["植物", "高度"], ["罗勒", "10 cm"]]
    assert blocks[6]["rows"] == [["温度", "28°C"], ["湿度", "50%"]]


def test_chat_stays_text_by_default_and_force_can_wrap_a_short_reply():
    assert build("在吗", "我在。", {}) is None
    assert build("", "好呀。\n周末愉快！", {}) is None
    assert build("做成卡片", "我在。", {}, force=True)["blocks"] == [dict(kind="text", text="我在。")]
    assert build("清单", "1. 买花\n2. 换盆", {})["blocks"][0]["kind"] == "list"


def test_custom_card_can_use_plain_title_and_lines():
    card = build("制作卡片", "园艺清单\n买花\n换盆", {}, force=True)
    assert card["title"] == "园艺清单" and card["blocks"] == [dict(kind="list", items=["买花", "换盆"])]


def test_daily_prices_trend_explicitly_labels_the_last_sixty_samples():
    from datetime import date, timedelta

    words = "分析日线\n" + "\n".join(
        f"{date(2025, 1, 1) + timedelta(days=i)},1,100,1,{i},10" for i in range(1, 62))
    trend = build(words, market_history.answer(words), HOME)["blocks"][1]
    assert "60" in trend["title"] and trend["values"] == list(range(2, 62))


def test_decimal_numbers_are_never_stripped_as_list_markers():
    card = build("", "水量\n1.5 升\n2.0 升", {}, force=True)
    assert card["blocks"] == [dict(kind="list", items=["1.5 升", "2.0 升"])]


def test_markdown_heading_can_introduce_a_paragraph():
    card = build("", "## 操作提示\n打开菜单查看详情。", {})
    assert card == dict(family="general", title="操作提示", blocks=[dict(kind="text", text="打开菜单查看详情。")])


def test_standalone_title_and_series_can_describe_an_unseen_topic():
    reply = "阳台观测\n气温趋势：-1,2.5,3,4\n湿度曲线：75 → 74 → 73"
    card = build("", reply, {})
    assert card["title"] == "阳台观测"
    assert card["blocks"] == [dict(kind="trend", title="气温趋势", text="-1,2.5,3,4", values=[-1, 2.5, 3, 4]),
                              dict(kind="trend", title="湿度曲线", text="75 → 74 → 73", values=[75, 74, 73])]
    assert build("", "趋势：上升", {}) is None
    assert build("", "趋势：0,1000000000001", {}, force=True) is None


def test_bold_heading_above_a_structured_answer_is_used_automatically():
    card = build("", "**旅行清单**\n\n- 雨伞\n- 地图", {})
    assert card["title"] == "旅行清单" and card["blocks"] == [dict(kind="list", items=["雨伞", "地图"])]


@pytest.mark.parametrize("reply", ["", "\n", "甲" * 2001, "- " + "甲" * 501,
                                   "# 活动\n" + "\n".join("## 环节" for _ in range(17)),
                                   "清单\n" + "\n".join("- 事项" for _ in range(21))])
def test_unsupported_sizes_fall_back_without_a_partial_card(reply):
    assert build("用卡片", reply, {}, force=True) is None


def test_checked_accepts_all_supported_components():
    blocks = [dict(kind=k, text="内容") for k in ("heading", "text", "quote", "details")]
    blocks.extend(dict(kind=k, items=["单项"]) for k in ("list", "timeline"))
    blocks.extend([dict(kind="progress", title="完成率", values=[100]),
                   dict(kind="trend", values=[-1e12, 1e12], text="区间"),
                   dict(kind="metrics", rows=[["名称", "值"]]),
                   dict(kind="table", rows=[["名称", "值"], ["温度", "28℃"]]),
                   dict(kind="article", title=STORY["title"], text="来源", url=STORY["url"])])
    assert checked("general", "布局", blocks) == dict(family="general", title="布局", blocks=blocks)


def test_checked_rejects_malformed_payloads_with_no_partial_output():
    good = dict(kind="text", text="有效")
    invalid = [
        None, [], {}, {"kind": []}, dict(kind="script", text="bad"), dict(good, action="save"),
        dict(good, title=""), dict(good, title="甲" * 101), dict(good, title=None), dict(good, text=" "),
        dict(good, text=1), dict(good, text="甲" * 2001), dict(kind="list", items=[]),
        dict(kind="timeline", items=["甲"] * 21), dict(kind="list", items=["甲" * 501]),
        dict(kind="list", items="甲"), dict(kind="metrics", rows=[["甲"]]),
        dict(kind="metrics", rows=[["甲", "乙", "丙"]]), dict(kind="table", rows=[["甲", "乙"]]),
        dict(kind="table", rows=[["甲", "乙"], ["甲", "乙", "丙"]]),
        dict(kind="table", rows=[["甲"] * 6] * 2), dict(kind="metrics", rows=[["甲", "乙"]] * 21),
        dict(kind="metrics", rows=[["甲" * 301, "乙"]]), dict(kind="progress", values=[101]),
        dict(kind="progress", values=[0, 100]), dict(kind="progress", values=[False]),
        dict(kind="trend", values=[0, float("nan")]), dict(kind="trend", values=[0, -1e13]),
        dict(kind="trend", values=[0, "1"]), dict(kind="trend", values=[0] * 61),
        dict(kind="trend", values=[0]), dict(kind="trend", values=[0, 1], text=""),
        dict(kind="article", title="摘要", text="来源", url=STORY["url"] + "#jump"),
        dict(kind="article", text="来源", url=STORY["url"]),
    ]
    for block in invalid:
        assert checked("general", "布局", [good, block]) is None, block
    for blocks in [None, [], [good] * 17]:
        assert checked("general", "布局", blocks) is None
    for title in [None, " ", "甲" * 101]:
        assert checked("general", title, [good]) is None


def test_weather_keeps_measures_separate_from_derived_advice():
    from fairy.weatherkit import MARK
    reply = "南京明天（5月1日）预计晴，最低 7°C，最高 20°C。\n温差较大。\n\n"+MARK
    blocks = build("天气",reply,{"provider":"weatherkit"})["blocks"]
    assert [b["kind"] for b in blocks] == ["metrics","text","text"]
    assert blocks[1]["text"]=="温差较大。" and blocks[2]["text"]==MARK
