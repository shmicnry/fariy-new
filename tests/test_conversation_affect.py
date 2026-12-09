from datetime import datetime, timedelta, timezone

from fairy.conversation_affect import conversation_tone


NOW = datetime(2026, 12, 9, 9, tzinfo=timezone.utc)


def previous(text, minutes):
    return {"kind": "recent_dialogue", "turn_id": "prior", "user": text,
            "created_at": (NOW - timedelta(minutes=minutes)).isoformat()}


def test_recent_feeling_is_scoped_to_a_continuation_and_fades():
    history = [previous("我今天真的很难过。", 10)]
    cue = conversation_tone("我还是想说说那件事", "new", NOW, history)
    assert cue["source_turn_id"] == "prior" and cue["tone"] == "关切"
    assert 0 < cue["strength"] < 0.5
    assert conversation_tone("换个话题，帮我写段代码", "new", NOW, history) is None
    assert conversation_tone("那件事", "new", NOW, [previous("我好开心！", 70)]) is None


def test_only_direct_statements_influence_expression():
    cue = conversation_tone("好消息，我通过了！", "new", NOW, [])
    assert cue["source_turn_id"] == "new" and cue["tone"] == "欣喜"
    for text in ["如果我很难过，你怎么办", "她说“好消息，我通过了”", "我没有很开心", "你开心吗？"]:
        assert conversation_tone(text, "new", NOW, []) is None
