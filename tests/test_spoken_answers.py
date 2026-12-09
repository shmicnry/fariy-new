import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from fairy.chat_voice import chat_voice_reply, render_voice_answer
from fairy.duplex import DuplexSession
from fairy.voice import VoiceService
from tests.test_chat_voice import wav


ANSWER = ('## 明天的天气\n- **上海**预计有小雨，最低 -2.5°C，最高 6°C。\n'
          '- 早上 08:05（Asia/Shanghai）出门，记得带伞！\n\n'
          '[预报来源：Open-Meteo](https://example.com/forecast?q=temp)')


class Recorder:
    def __init__(self):
        self.spoken = []

    def speak(self, text):
        self.spoken.append(text)
        return wav()


def check_reading(reading):
    for markup in ('#', '**', 'https', 'Asia/Shanghai', '°C', '08:05'):
        assert markup not in reading
    for fact in ('明天的天气', '上海', '小雨', '零下2.5摄氏度', '6摄氏度', '8点05分', '北京时间', '带伞！', 'Open-Meteo'):
        assert fact in reading


def test_audio_answer_keeps_rich_transcript_and_verbatim_requests(tmp_path):
    recorder = Recorder()
    reply, receipt = asyncio.run(render_voice_answer(ANSWER, str(uuid4()), recorder, tmp_path))
    assert reply == ANSWER and receipt['reply_type'] == 'audio'
    check_reading(recorder.spoken[0])
    quote = '08:05（Asia/Shanghai）'
    reply, _ = asyncio.run(chat_voice_reply('用语音说：' + quote, str(uuid4()), recorder, tmp_path))
    assert recorder.spoken[-1] == reply == quote


def test_duplex_reads_the_same_facts_and_acknowledges_actual_chunks():
    async def run():
        recorder = Recorder()
        session = DuplexSession(None, SimpleNamespace(voice=recorder), 'test')
        events = []

        async def receive(event):
            events.append(event['text'])
            session.ack(event['item_id'], event['seq'], True, event['playback_id'])

        session.send = receive
        assert await session.speak('answer', ANSWER, 'reply') == 'played'
        assert events == recorder.spoken
        check_reading(''.join(events))

    asyncio.run(run())


def test_missing_selected_reference_never_uses_system_voice(tmp_path, monkeypatch):
    monkeypatch.setenv('FAIRY_DATA_ROOT', str(tmp_path))
    selector = tmp_path / 'identity/voice/active-profile'
    selector.parent.mkdir(parents=True)
    selector.write_text('qwen')
    service = VoiceService()
    assert service.status()['tts_provider'] == 'fairy_qwen3_reference'
    assert not service.status()['local_tts']
    with pytest.raises(HTTPException, match='fairy_voice_assets_unavailable'):
        service.speak('你好')


def test_long_utterance_prefers_clause_end_over_cutting_the_next_word():
    from fairy.duplex import split_sentences
    clause = '我在认真听' * 20 + '，'
    ending = '你可以慢慢说' * 7 + '。'
    assert split_sentences(clause + ending, limit=120) == [clause, ending]


def test_device_speech_api_preserves_timezone_and_reply_facts(monkeypatch):
    from fastapi.testclient import TestClient

    from fairy.app import create_app
    from tests.db import postgres_url

    app = create_app(postgres_url(), token="test")
    recorder = Recorder()
    monkeypatch.setattr(app.state.voice, "speak", recorder.speak)
    client = TestClient(app, headers={"Authorization": "Bearer test"})
    text = "已创建“给阿姨打电话”提醒，时间是 2026-12-14 09:30（America/New_York）。"
    response = client.post("/v2/voice/speak", json={"text": text})
    assert response.status_code == 200 and response.content == wav()
    assert recorder.spoken == ["已创建“给阿姨打电话”提醒，时间是 2026年12月14日 9点30分（纽约时间）。"]


def test_literal_numbers_identifiers_and_unsupported_markdown_urls_remain_readable():
    from fairy.speech_text import spoken_answer

    text = "比分 12:10，范围 -10 到 20，字段 some__id 和 other__id。"
    assert spoken_answer(text) == text
    assert spoken_answer("详情见[公告](https://[bad/path)。") == "详情见公告。"
    assert spoken_answer("请看 https://example.org. Next step.") == "请看 链接见文字回复. Next step."
    assert spoken_answer("*先休息*，再回来。") == "先休息，再回来。"
    assert spoken_answer("（Australia/Lord_Howe）") == "（Lord Howe 时间）"


def test_long_duplex_reply_stops_before_the_next_partial_fact():
    statement = "需要核对温度计读数。" * 58
    next_fact = "明天这座城市临近海岸的几个监测站预计最低气温为零下九摄氏度。"

    async def run():
        recorder = Recorder()
        session = DuplexSession(None, SimpleNamespace(voice=recorder), "test")

        async def receive(event):
            session.ack(event["item_id"], event["seq"], True, event["playback_id"])

        session.send = receive
        assert await session.speak("answer", statement + next_fact * 4, "reply") == "played"
        spoken = "".join(recorder.spoken)
        prefix, _ = spoken.split("完整内容见文字回复")
        assert prefix.rstrip("…") == statement
    asyncio.run(run())
