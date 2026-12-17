"""Exercise V20 on the normal owner entry points, never the operator's services."""
import asyncio
from types import SimpleNamespace

from fairy import language_profile
from fairy.duplex import DuplexSession, EnergyVad
from tests.test_duplex import LOUD, SILENT


def session(app, *, camera=False):
    log = SimpleNamespace(events=[], words=[], cities=[], raw=[])
    async def event(payload):
        if payload["type"] != "state":
            log.events.append(payload["type"])

    async def ordinary(text, key, **options):
        log.raw.append((text, options))
        return dict(id="a",reply="普通对话")

    async def say(item, *args):
        log.words.append(item["reply"])

    async def weather(city):
        log.cities.append(city)
        return f"{city}的气温为 1°C"

    call = DuplexSession(SimpleNamespace(send_json=event), app.state.duplex, "topic",
                         dict(owner_chat=True, routing="local_only", call_only=True), device_location=True,
                         location_status=True)
    call._deliver_reply = say
    call.runtime.forecasts = SimpleNamespace(current_temperature=weather)
    call.runtime.run_turn = ordinary
    call.camera_enabled = camera

    async def ask(words):
        await asyncio.wait_for(call._turn_body(words,"audio",call.scene.generation), 2)
        assert not log.events
        return log.words[-1]
    return call, ask, log


def test_collision_clarification_learning_new_call_and_forgetting(owner_app):
    app, client = owner_app
    async def run():
        first, say, log = session(app, camera=True)
        try:
            prompt = await say("衣春的气温现在是多少")
            assert "宜春" in prompt and "伊春" in prompt
            assert not log.cities and not log.raw
            assert "宜春" in await say("我说的是宜春")
            assert log.cities == ["宜春"]
        finally:
            first.close()
        profile = client.get("/v2/cognition/language").json()
        assert len(profile["corrections"]) == 1
        row = profile["corrections"][0]
        assert (row["heard"],row["correct"],row["domain"]) == ("衣春","宜春","place")
        second, say, log = session(app)
        try:
            assert "宜春" in await say("衣春现在多少度")
            assert "伊春" in await say("伊春现在多少度")
            assert "忘" in await say("忘掉衣春这个纠正")
            assert "城市" in await say("衣春的气温现在是多少")
            assert log.cities == ["宜春","伊春"]
            assert not client.get("/v2/cognition/language").json()["corrections"]
        finally:
            second.close()
    asyncio.run(run())


def test_unknown_city_confirmed_only_once_and_cannot_cross_domains(owner_app):
    app, client = owner_app
    async def run():
        call, ask, log = session(app)
        try:
            assert "城市" in await ask("荧光池的气温现在是多少")
            assert "景德镇" in await ask("不是荧光池，我说的是景德镇")
            assert "景德镇" in await ask("荧光池现在多少度")
            assert "普通对话" == await ask("荧光池")
            assert "普通对话" == await ask("不要查荧光池的天气")
            assert [p[0] for p in log.raw] == ["荧光池","不要查荧光池的天气"]
            assert log.cities == ["景德镇", "景德镇"]
            assert "确认" in await ask("以后我说松塔，指的就是松塔内部项目")
            assert language_profile.snapshot(call.runtime.db)["corrections"][0]["status"] == "pending"
        finally:
            call.close()
    asyncio.run(run())


def test_explicit_owner_correction_from_text_applies_in_call(owner_app):
    app, client = owner_app
    response = client.post("/v2/turns",json={"text":"以后我说茗茶阁，指的就是明茶阁"},
                           headers={"Idempotency-Key":"teach"})
    assert "记" in response.json()["reply"]
    assert client.get("/v2/cognition/language").json()["corrections"][0]["heard"] == "茗茶阁"
    async def run():
        call, ask, log = session(app)
        try:
            await ask("请说说茗茶阁是什么意思")
            words, options = log.raw[-1]
            assert words == "请说说茗茶阁是什么意思" and options["language_hint"] == ("茗茶阁","明茶阁")
            await ask("给茗茶阁发消息")
            assert "language_hint" not in log.raw[-1][1]
            await ask("以后我说飞鸟，指的就是挂断")
            assert not call.closed and not log.events
            assert len(language_profile.snapshot(call.runtime.db)["corrections"]) == 1
        finally:
            call.close()
    asyncio.run(run())


def test_local_audio_rhythm_affects_real_split_across_calls(owner_app):
    app, client = owner_app
    clip = LOUD * 35 + SILENT * 33 + LOUD * 35 + SILENT * 60
    def count(vad):
        return sum(event["event"] == "speech_end" for event in vad.push(clip))
    assert count(EnergyVad()) == 2
    async def run():
        first, ask, log = session(app)
        try:
            async def heard(audio):
                return {"text":"说说天气以外的事情","provider":"local_whisper"}
            first._transcribe = heard
            for _ in range(6):
                await first.handle_audio(LOUD*50 + SILENT*24)
                await first.handle_audio(LOUD*50 + SILENT*50)
                await first.turn_task
                if first.turn_task:
                    await first.turn_task
        finally:
            first.close()
        report = client.get("/v2/cognition/language").json()
        assert report["samples"] == 6 and report["pause_ms"] == 480
        assert report["endpoint_ms"] >= 700
        second, _, _ = session(app)
        try:
            await second.handle_audio(SILENT)
            assert count(second.vad) == 1
        finally:
            second.close()
    asyncio.run(run())



def test_short_correction_must_reference_previous_phrase(owner_app):
    async def run():
        call, ask, log = session(owner_app[0])
        try:
            await ask("不是紫音阁，我说的是紫音格")
            assert not language_profile.snapshot(call.runtime.db)["corrections"]
            await ask("能解释下紫音阁吗")
            assert "记" in await ask("不是紫音阁，我说的是紫音格")
            await ask("紫音阁是什么意思")
            assert log.raw[-1][1]["language_hint"] == ("紫音阁","紫音格")
            await ask("换个话题")
            await ask("不是紫音阁，我说的是紫云间")
            assert len(language_profile.snapshot(call.runtime.db)["corrections"]) == 1
        finally:
            call.close()
    asyncio.run(run())


def test_second_decode_suggests_but_never_executes_or_reinterprets_controls(owner_app):
    async def run():
        call, ask, log = session(owner_app[0])
        try:
            trials = []
            def alternative(wav):
                assert wav.startswith(b'RIFF')
                return trials.pop(0)
            call.runtime.voice.alternative = alternative

            async def audio(first, second):
                trials.append(second)
                async def asr(raw):
                    return {"text":first, "provider":"local_whisper"}
                call._transcribe = asr
                await call._process(LOUD*30,dict(event="speech_end",voiced_ms=600,duration_ms=1200))
                await call.turn_task
                assert not trials
                return log.words[-1]

            assert "城市" in await audio("铃兰山的气温是多少","挂断")
            assert "城市" in await audio("铃兰山的气温是多少","获取手机位置")
            assert not call.closed and not log.events and not log.cities
            assert "景德镇" in await audio("景德珍珍的气温是多少","景德镇的气温是多少")
            assert not log.cities
            assert "景德镇" in await ask("对")
            assert log.cities == ["景德镇"]
        finally:
            call.close()
    asyncio.run(run())


def test_live_decode_uses_stdin_only_and_second_pass_has_its_own_budget(monkeypatch,tmp_path):
    from fairy import voice
    from fairy.duplex import wav_wrap
    import base64
    model = tmp_path / "model"
    model.touch()
    monkeypatch.setenv("FAIRY_WHISPER_MODEL", str(model))
    monkeypatch.setenv("FAIRY_WHISPER_CLI", str(model))
    calls = []
    wav = wav_wrap(LOUD * 25)
    def capture(args, **options):
        assert options["input"] == wav and "-" in args
        # whisper.cpp 1.7.6 suppresses its callback when both input and default
        # output are "-". Never enable a file writer for in-memory calls.
        assert args[args.index("-of") + 1] != "-"
        assert "-otxt" not in args and "-oj" not in args
        calls.append((args, options["timeout"]))
        return SimpleNamespace(stdout="火车".encode(),returncode=0)
    service = voice.VoiceService()
    monkeypatch.setattr(voice.subprocess, "run", capture)
    try:
        data = voice.LiveInput(audio_base64=base64.b64encode(wav).decode(),media_type="audio/wav",language="zh")
        assert service.transcribe(data)["text"] == "火车"
        assert service.alternative(wav) == "火车"
        assert calls[0][0] != calls[1][0] and calls[1][1] <= 2
    finally:
        service.close()


def test_voice_correction_without_punctuation_and_no_implicit_teaching(owner_app):
    async def run():
        call, ask, log = session(owner_app[0])
        try:
            await ask("今天想吃苹果")
            await ask("不是苹果，是香蕉")
            assert language_profile.snapshot(call.runtime.db)["corrections"] == []
            await ask("请说说青山故事是什么意思")
            assert "记" in await ask("不是青山故事我说的是青衫故事")
            await ask("请说说青杉故事是什么意思")
            assert log.raw[-1][1]["language_hint"] == ("青杉故事","青衫故事")
            assert "城市" in await ask("雨帆岛的气温是多少")
            assert "大连" in await ask("不是雨帆岛我说的是大连")
            assert "大连" in await ask("雨帆岛现在多少度")
            assert log.cities == ["大连","大连"]
        finally:
            call.close()
    asyncio.run(run())


def test_timeout_at_natural_silence_does_not_contaminate_next_control():
    events = EnergyVad().push(LOUD*1470 + SILENT*50 + LOUD*18 + SILENT*32)
    assert not events[-1].get("truncated")


def test_known_alias_skips_second_decoding_until_forgotten(owner_app):
    from fairy.language_dialogue import recheck
    db = owner_app[0].state.db
    words = "溪畔岛现在多少度"
    assert recheck(words, None, db)
    row = language_profile.teach(db, "溪畔岛", "武汉", "place")
    assert not recheck(words, None, db)
    assert language_profile.forget(db, row["id"], language_profile.snapshot(db)["revision"])
    assert recheck(words, None, db)


def test_explicit_repair_uses_unique_prior_subject_without_repeating_wrong_word(owner_app):
    async def run():
        call, ask, log = session(owner_app[0])
        try:
            await ask("请说说云海潮是什么意思")
            assert "记住" in await ask("你听错了，我说的是云海巢")
            await ask("芸海潮是什么意思")
            assert log.raw[-1][1]["language_hint"] == ("芸海潮", "云海巢")
            await ask("介绍一下《浮声记》这本书")
            assert "记住" in await ask("你听错了我说的是浮生记")
            await ask("介绍一下《浮声记》这本书")
            assert log.raw[-1][1]["language_hint"] == ("浮声记", "浮生记")
            await ask("《早春》和《清秋》哪个更好看")
            await ask("你听错了，我说的是仲夏")
            await ask("请给云海潮发消息")
            await ask("你听错了我说的是海潮")
            await ask("请说说红茶是什么意思")
            await ask("我说的是绿茶")
            await ask("今天聊聊电脑")
            await ask("你听错了，我说的是冰箱")
            words = language_profile.snapshot(call.runtime.db)["corrections"]
            assert {w["correct"] for w in words} == {"云海巢", "浮生记"}
        finally:
            call.close()
    asyncio.run(run())


def test_mixed_script_voice_correction_works_without_per_word_aliases(owner_app):
    async def run():
        call, ask, log = session(owner_app[0])
        try:
            assert "乌鲁木齐" in await ask("烏魯木齊現在的氣溫是多少?")
            await ask("請說說雲海潮是什麼意思")
            assert "记住" in await ask("你聽錯了，我說的是雲海巢。")
            await ask("云海潮是什么意思")
            assert log.raw[-1][1]["language_hint"] == ("云海潮", "云海巢")
            assert "忘" in await ask("忘掉雲海潮這個糾正")
            assert not language_profile.snapshot(call.runtime.db)["corrections"]
            await ask("別查烏魯木齊的氣溫")
            assert log.cities == ["乌鲁木齐"]
        finally:
            call.close()
    asyncio.run(run())


def test_evidence_for_misheard_correction_stays_in_current_subject(owner_app):
    async def run():
        call, ask, log = session(owner_app[0])
        try:
            await ask("藍色風箏是什麼意思?")
            async def asr(raw):
                return {"text": "你听错了,我说的是红色风枕。", "provider": "local_whisper"}
            call._transcribe = asr
            probes = []
            def listen(wav, *, prompt):
                probes.append(prompt)
                return "你听错了，我说的是红色风筝。"
            call.runtime.voice.alternative = listen
            await call._process(LOUD*60, dict(event="speech_end", voiced_ms=1000, duration_ms=1200))
            await call.turn_task
            assert probes == ["风筝"]
            assert "记住了" in log.words[-1]
            row, = language_profile.snapshot(call.runtime.db)["corrections"]
            assert (row["heard"], row["correct"]) == ("蓝色风筝", "红色风筝")
            await ask("蓝色风筝是什么意思")
            assert log.raw[-1][1]["language_hint"] == ("蓝色风筝", "红色风筝")
        finally:
            call.close()
    asyncio.run(run())


def test_alternate_can_only_restore_a_shared_fragment_not_change_the_requested_word(owner_app):
    from fairy import language_dialogue as language
    db = owner_app[0].state.db
    previous = (float("inf"), "红色苹果是什么意思")
    correction = "你听错了，我说的是绿色苹裹"
    for invalid in ("挂断", "你听错了我说的是黄色苹果", "打开手机定位", None):
        result = language.interpret(db, correction, previous=previous, alternate=invalid)
        assert "没" in result.reply
        assert not language_profile.snapshot(db)["corrections"]
    reply = language.interpret(db, correction, previous=previous, alternate="你听错了我说的是绿色苹果")
    assert "记住" in reply.reply
    assert language_profile.snapshot(db)["corrections"][0]["correct"] == "绿色苹果"
