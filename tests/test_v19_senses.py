import asyncio
import base64
import json
from types import SimpleNamespace

import pytest

from fairy import mac_bridge_camera
from fairy.duplex import DuplexSession
from tests.test_p1 import factory, local

JPEG = base64.b64encode(b"\xff\xd8\xffsample\xff\xd9").decode()


@pytest.mark.parametrize(("words", "expected", "expected_request"), [
    ("你能设置提醒吗？", "定时提醒", None),
    ("你能定时推送新闻吗？", "每日简报", None),
    ("你支持视频通话吗？", "视频通话", None),
    ("你现在支持语音通话和视频通话吗？", "语音通话", None),
    ("你可以帮我控制 Mac 吗？", "Mac 桌面", None),
    ("你能操作电脑吗？", "Mac 桌面", None),
    ("你不会主动联系我？", "主动联系", None),
    ("你听得见我吗？", "听得见", None),
    ("你不能通过手机定位获取我的位置吗？", "已允许", "request_location"),
    ("你能看看我手上是什么吗？", "蓝色", "request_frame"),
    ("这台 Mac 是什么颜色？", "蓝色", "request_frame"),
    ("你那边能看到什么？", "外接摄像头", None),
])
def test_video_call_uses_capabilities_before_sampling(factory, words, expected, expected_request):
    app, _ = factory(lambda req: pytest.fail("only an explicit visual question can use the model"))
    app.state.voice.status = lambda: dict(local_asr=True, local_tts=True)

    async def run():
        requests, replies = [], []

        async def send(event):
            if event["type"] == "request_frame":
                requests.append(event["type"])
                await call.handle_json(dict(type="camera_frame", id=event["id"], generation=1, jpeg=JPEG))
            elif event["type"] == "request_location":
                requests.append(event["type"])
                assert event["status_only"] and event["purpose"] == "position"
                await call.handle_json(dict(type="device_location", id=event["id"],
                                            location=dict(purpose="position", status="authorized")))

        async def analyze(image, words, evidence):
            return "蓝色"

        async def deliver(result, started, queue_seconds):
            replies.append(result["reply"])

        call = DuplexSession(SimpleNamespace(send_json=send), app.state.duplex, "topic",
                             dict(owner_chat=True, routing="local_only", call_only=True, session_id="legacy"),
                             device_location=True, location_status=True)
        call.runtime.see = analyze
        call._deliver_reply = deliver
        try:
            await call.handle_json(dict(type="camera_mode", generation=1, lens="back", watch="once", enabled=True))
            await call._turn_body(words, "audio", 1)
            assert requests == ([expected_request] if expected_request else [])
            assert len(replies) == 1 and expected in replies[0]
            if "语音通话和视频通话" in words:
                assert "视频通话" in replies[0]
        finally:
            call.close()

    asyncio.run(run())


def test_switch_preserves_only_history_and_stops_old_inference(owner_app):
    app, _ = owner_app
    async def run():
        log = []
        async def send(event):
            log.append(event)
        async def analyze(image, words, attachment):
            assert image == JPEG and attachment["point"] == [0.3, 0.4]
            return "《秋天》"
        dx = app.state.duplex
        dx.see = analyze
        call = DuplexSession(SimpleNamespace(send_json=send), dx, "topic", {"owner_chat":True, "routing":"local_only"})
        async def mode(n, lens="back", watch="once", enabled=True):
            await call.handle_json(dict(type="camera_mode", generation=n, lens=lens, watch=watch, enabled=enabled))
        await mode(1, watch="quiet")
        await asyncio.sleep(0.05)
        req = next(e for e in log if e["type"]=="request_frame")
        frame = dict(type="camera_frame", jpeg=JPEG, id=req["id"], point_x=0.3, point_y=0.4)
        await call.handle_json(dict(frame, generation=2))
        assert not call.scene.latest()
        await call.handle_json(dict(frame, generation=1))
        await asyncio.sleep(0.05)
        assert "秋天" in call.scene.latest()["summary"] and not any(e["type"]=="speech" for e in log)
        await mode(2,"front")
        assert call.scene.latest()["source"].endswith("后置镜头")
        await mode(1, watch="active")
        assert call.scene.generation == 2
        answer = await call.scene.command("刚才那本书叫什么？")
        assert "后置" in answer and "秋天" in answer and not await call.scene.command("现在看见什么")
        assert "待确认" in await call.scene.command("记住这次")
        await mode(3,enabled=False)
        assert not call.scene.latest()
        call.close()
    asyncio.run(run())


def test_live_frame_is_local_volatile_and_generation_is_fenced(factory):
    seen = []
    def model(request):
        seen.append(json.loads(request.content))
        return local("这是《晴天》。")
    app, c = factory(model)
    from tests.test_duplex import drain
    with c.websocket_connect("/v2/duplex/ws") as ws:
        ws.send_json({"type":"auth","token":"test","topic_id":"legacy","routing":"local_only"})
        assert ws.receive_json()["capabilities"]["live_vision"]
        ws.send_json(dict(type="camera_mode",generation=1,enabled=True,lens="back",watch="once"))
        ws.send_json(dict(type="text",text="这本是什么？"))
        req,_ = drain(ws,lambda e:e["type"]=="request_frame")
        assert req["generation"] == 1
        for generation in (2,1):
            ws.send_json(dict(type="camera_frame",generation=generation,id=req["id"],jpeg=JPEG))
        reply,_ = drain(ws,lambda e:e["type"] in ("reply","error"))
        assert "晴天" in reply["text"]
        assert any("后置镜头" in str(item) for item in seen)
    assert "晴天" not in c.get("/v2/sessions/legacy/messages").text


def test_camera_source_must_match_and_permission_is_per_use(factory, monkeypatch):
    app, client = factory(lambda req:local("桌子上没有书。"))
    camera = "b"*64
    monkeypatch.setattr(mac_bridge_camera, "inventory", lambda:dict(supported=True,permission="granted",
                        cameras=[dict(id=camera,label="外接摄像头 1")]))
    path="/v2/cognition/cameras"
    calls=[]
    def capture(camera_id, *, check):
        check()
        calls.append(camera_id)
        return base64.b64decode(JPEG)
    monkeypatch.setattr(mac_bridge_camera, "capture", capture)
    state=client.get(path).raise_for_status().json()
    assert state["cameras"][0]["id"]==camera and not calls
    data={"camera_id":camera,"text":"有书吗","revision":state["revision"]}
    assert client.post(path+"/once",json={**data,"camera_id":"a"*64}).status_code==409
    assert client.post(path+"/once",json=data).json()["source"]=="Mac 外接摄像头 1"
    assert calls==[camera]


def test_spoken_interrupt_and_expiry_end_active_speech_without_swallowing_next_words(owner_app):
    from tests.test_duplex import LOUD
    async def run(expire):
        log=[]
        sound=asyncio.Event()
        async def send(event):
            log.append(event)
            if event["type"]=="speech_audio":
                sound.set()
        dx=owner_app[0].state.duplex
        call=DuplexSession(SimpleNamespace(send_json=send),dx,"topic",{"owner_chat":True,
                            "routing":"local_only","call_only":True},segmented_audio=True)
        scene=call.scene
        call._synthesize=lambda text:b"audio"
        call.camera_enabled=True
        scene.mode,scene.generation="active",1
        job=scene.inference=asyncio.create_task(scene.reply("看到一本书。",1))
        await asyncio.wait_for(sound.wait(),2)
        await call.handle_json({"type":"playback_started","playback_id":call.playback["playback_id"]})
        if expire:
            await scene.expire(1)
        else:
            await call.handle_audio(LOUD*5)
        await asyncio.gather(job,return_exceptions=True)
        assert call.playback is None and call.state==("idle" if expire else "listening")
        assert any(e["type"]=="stop_playback" for e in log)
        call.close()
    asyncio.run(run(True))
    asyncio.run(run(False))


def test_no_change_does_not_overwrite_last_useful_scene_and_late_result_discarded(owner_app):
    async def run():
        incoming=asyncio.Queue()
        async def send(event):
            if event["type"]=="request_frame":
                await incoming.put(event)
        dx=owner_app[0].state.duplex
        pending=asyncio.Event()
        async def analyze(image,words,evidence):
            if words=="迟到":
                pending.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    return "旧镜头迟到结果"
            return words
        dx.see=analyze
        c=DuplexSession(SimpleNamespace(send_json=send),dx,"topic",{"owner_chat":True,"routing":"local_only"})
        await c.handle_json(dict(type="camera_mode",generation=1,enabled=True,lens="back"))
        c.scene.mode="quiet"
        for name in ("《蓝天》","无变化。","迟到"):
            job=c.scene.inference=asyncio.create_task(c.scene.read(name,ambient=True))
            req=await asyncio.wait_for(incoming.get(),1)
            jpeg=base64.b64encode(b"\xff\xd8\xff"+name.encode()+b"\xff\xd9").decode()
            await c.handle_json(dict(type="camera_frame",id=req["id"],generation=1,jpeg=jpeg))
            if name=="迟到":
                await asyncio.wait_for(pending.wait(),1)
                await c.handle_json(dict(type="camera_mode",generation=2,enabled=True,lens="front"))
            await asyncio.gather(job,return_exceptions=True)
            assert c.scene.latest()["summary"]=="《蓝天》"
        c.close()
    asyncio.run(run())

def test_mobile_audio_backpressure_retains_unread_speech(owner_app):
    from fairy.mobile_duplex import MobileCalls, MobileCallStart, MobileCall
    async def run():
        registry=MobileCalls(owner_app[0].state.duplex)
        call=MobileCall(registry,None,MobileCallStart(session_id="legacy",call_mode="video"))
        await call.send_json({"type":"speech","audio_parts":150})
        async def send():
            for i in range(150):
                await call.send_json({"type":"speech_audio","playback_id":"x","seq":0,"index":i})
        task=asyncio.create_task(send())
        await asyncio.sleep(.03)
        assert not task.done()
        messages=[]
        cursor=0
        while len(messages)<151:
            batch=await call.page(cursor,audio_batch=True)
            cursor=batch["cursor"]
            messages.extend(batch["events"])
        await task
        assert messages[0]["type"]=="speech" and [x["index"] for x in messages[1:]]==list(range(150))
        call.close()
    asyncio.run(run())
