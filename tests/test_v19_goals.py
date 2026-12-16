from datetime import UTC,datetime,timedelta
from fairy.store import Record
from tests.test_v18_brief import ask, diary, fix, ready, DAILY, settings, SAVE
from tests.test_v19_continuity import mind


def yesterday(db, turn):
    with db.tx() as s:
        s.get(Record,turn["id"]).created_at = (datetime.now(UTC)-timedelta(days=1)).isoformat()


def test_overnight_resume_keeps_time_but_no_old_location_or_grant(diary):
    db,c,_=diary
    ready(diary)
    original=ask(c,DAILY,fix())
    yesterday(db,original)
    assert len(mind(c)["goals"])==1
    result=ask(c,"接着昨天的事")
    assert "09:00" in result["reply"] and "鄂尔多斯" not in result["reply"]
    assert result["model_route"]["weather_draft"]["minute"]==540
    assert not ask(c,SAVE)["model_route"].get("daily_brief")
    assert not settings(db).get("brief_turn")
    assert "成都" in ask(c,"使用当前城市",fix("成都市"))["reply"]
    assert ask(c,SAVE)["model_route"]["daily_brief"]
    assert not mind(c)["goals"]


def test_location_review_continues_unanswered_goal_and_ui_cancel_invalidates_draft(diary):
    db,c,_=diary
    ready(diary)
    ask(c,DAILY,dict(purpose="weather",status="denied"))
    reply=ask(c,"你不能通过手机定位获取我的位置吗",dict(purpose="position",status="authorized"))
    assert "09:00" in reply["reply"] and "已允许" in reply["reply"]
    assert "简报仍待确认" in reply["reply"]
    draft=ask(c,"使用当前城市",fix())
    assert "鄂尔多斯" in draft["reply"]
    goal=mind(c)["goals"][0]
    url="/v2/cognition/continuity/"+goal["id"]
    c.post(url,json=dict(action="cancel",revision=goal["revision"])).raise_for_status()
    assert not mind(c)["goals"]
    assert not ask(c,SAVE).get("model_route",{}).get("daily_brief")
    assert not settings(db).get("brief_turn")


def test_resumption_never_borrows_another_topic(diary):
    db,c,_=diary
    ready(diary)
    ask(c,DAILY)
    sid=c.post("/v2/sessions",json={}).json()["session_id"]
    assert "09:00" not in ask(c,"接着昨天的事",sid=sid)["reply"]


def test_multiple_goals_require_selection_and_cancel_does_not_authorize(diary):
    db,c,_=diary
    ready(diary)
    ask(c,DAILY)
    ask(c,DAILY.replace("9点","10点"))
    assert len(mind(c)["goals"])==2
    result=ask(c,"接着昨天的事")
    assert all(v in result["reply"] for v in ("多项","09:00","10:00"))
    assert "09:00" in ask(c,"继续第二项")["reply"]
    assert not settings(db).get("brief_turn")
