"""Fairy V20 隔离验收，需从后端仓库根目录执行。

python -B scripts/verify_personal_language.py --cases 24
需安装后端依赖及 PostgreSQL 工具，运行账户不能为 root。脚本自行创建、关闭并回收独立临时数据库。
仅使用本地 Unix 套接字，跳过后台服务生命周期。权限与客户端采用当前后端的应用工厂，所有外部能力均为模拟实现。

每组默认 12 个，最多 24 个。六组独立生成，另有 2 个辅助词测试停用、人名及项目。
首次运行不指定 --seed。重放可用 --seed 加原 JSON 的 seed，须保持相同 --cases。
结果文件默认写入当前目录的 language-check.json，可用 --output 更换文件名。退出码 0 要求全部行为断言通过、无意外工具或信号、后端源码摘要不变。

samples 以一个启动后产生的全新听错词为一例，同一词所有步骤成功才计入通过。
assertions 和 checks 统计步骤及各类保护检查，semantic 是其中与语义和授权有关的断言。
false_positives 统计明确不应触发的场景，错误指工具、消息、词条、提示或原文边界失守。
local_decision_ms 测进入 DuplexSession._turn_body 至模拟回复的耗时，含异步调度和 PostgreSQL。
冷启动及后续统计不含真实 ASR、生成、TTS、网络或声卡。vad 仅用合成 PCM 和模拟转写。
code_sha256 来自 server/fairy 下全部 Python 源文件，按路径排序后对路径、零字节、文件 SHA256 原始摘要再做 SHA256。
"""
import argparse
import asyncio
from collections import defaultdict
import contextlib
import hashlib
import json
import math
import os
from pathlib import Path
import random
import secrets
import shlex
import shutil
import socket
import statistics
import struct
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from urllib.parse import quote

HERE = Path.cwd()
URL = "/v2/cognition/language"
CLI = argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
CLI.add_argument("--seed", type=int, help="Repeat a prior generated run")
CLI.add_argument("--cases", type=int, default=12, choices=range(1, 25), help="Independent aliases per cohort (default 12)")
CLI.add_argument("--output", type=str, default="language-check.json", help="A .json filename in the current directory")
report = {"protocol":"V20.synthetic.v3", "semantic":{}, "vad":{}, "diagnostics":{},
          "isolation":{"postgres":"disposable Unix socket only","models":"fake", "asr":"fake final local transcript",
                       "voice":"synthetic 16 kHz mono PCM, 20 ms frames", "tools":"fake",
                       "http":"in-process owner TestClient", "real_devices":False}}
blocked=[]
measurements=defaultdict(list)
timings=[]
checks=defaultdict(list)
cohorts={"place":"城市澄清后带逗号纠正","word":"普通词明确持久指令","short":"普通词上文相关短句纠正",
         "spoken_place":"城市澄清后无逗号纠正","spoken_word":"普通词无引号、无逗号纠正",
         "context":"纠正时省略听错的词，只说明本意"}
outcomes=defaultdict(list)
calls=0


def source_digest():
    digest=hashlib.sha256()
    chunks=[]
    for file in sorted(Path("server/fairy").rglob("*.py")):
        content=file.read_bytes()
        digest.update(str(file).encode()+b"\0"+hashlib.sha256(content).digest())
        chunks.append(content)
    return digest.hexdigest(), b"\n".join(chunks)


def check(group, observed, idx=None):
    value=bool(observed)
    checks[group].append(value)
    cohort=group.split(".",1)[0]
    if cohort in cohorts and type(idx) is int:
        outcomes[(cohort,idx)].append(value)
    if not value:
        report.setdefault("failed",[]).append({"stage":group, "case":idx})


def latency(values):
    if not values:
        return None
    return {"n":len(values), "median":round(statistics.median(values),3),
            "p95":round(sorted(values)[math.ceil(0.95*len(values))-1],3), "max":round(max(values),3)}


def block(s):
    blocked.append(s)
    raise AssertionError("Blocked network or external tool")


def audit(event,args):
    if event=="socket.connect" and args[0].family != socket.AF_UNIX:
        block("socket")
    if event in ("socket.getaddrinfo","socket.gethostbyname","socket.sendto"):
        block("network")
    if event in ("subprocess.Popen","os.system","os.posix_spawn","os.exec") and test_active:
        block("subprocess")


def profile():
    result=client.get(URL)
    assert result.status_code==200, result.status_code
    assert "no-store" in result.headers.get("cache-control","")
    return result.json()


def action(name, **kwargs):
    data={"action":name,"revision":profile()["revision"],**kwargs}
    result=client.post(URL,json=data)
    assert result.status_code==200, (name,result.status_code)
    assert "no-store" in result.headers.get("cache-control","")
    return result.json()


def entry(word):
    return next((c for c in profile()["corrections"] if c["heard"]==word),None)


def create_aliases(n, rng, source):
    # Generated only after the owner API starts. No access to matcher results or private user text.
    groups="青清轻 新欣心 深身申 诗师狮 锋峰风 蓝兰澜 晨辰尘 圆原元 云芸匀 明鸣铭 晴情擎 舟洲周 星兴馨".split()
    endings="澄汐岩晴帆瑶岛丘雪竹亭舟岭溪谷林峰港湾浦泉桥湖海羽河莲溪霞棠崖松鹭瑜蝶藤峡荷渚霜菱鹿榆柏墨岚虹杉鲸铃"
    seen=set()
    while len(seen)<n:
        first,variant,last=rng.choice(groups)
        suffix="".join(rng.sample(endings,3))
        if suffix in seen or any((x+suffix).encode() in source for x in [first,variant,last]):
            continue
        seen.add(suffix)
        yield first+suffix, variant+suffix, last+suffix


@contextlib.contextmanager
def session(video=False):
    global calls
    calls+=1
    log=SimpleNamespace(delivered=[], ordinary=[], weather=[], signals=[], ends=[], audio=[])
    async def event(data):
        if data["type"]=="vad":
            if data.get("event")=="speech_end": log.ends.append(data)
        elif data["type"]!="state":
            log.signals.append(data["type"])
    async def ordinary(text,key,**kw):
        log.ordinary.append((text,kw.get("language_hint")))
        return {"id":"simulated","reply":"模拟普通对话"}
    async def say(item,*args):
        log.delivered.append(item["reply"])
    async def temperature(city):
        log.weather.append(("current",city))
        return city+"模拟气温"
    async def daily(city,day,count=1):
        log.weather.append(("daily",city))
        return city+"模拟预报"
    async def position(*args):
        log.signals.append("location")
        return "模拟定位"
    runtime=app.state.duplex
    runtime.forecasts=SimpleNamespace(current_temperature=temperature,reply=daily)
    runtime.run_turn=ordinary
    call=DuplexSession(SimpleNamespace(send_json=event),runtime,"synthetic-"+str(calls),
        dict(owner_chat=True,routing="local_only",call_only=True),device_location=True,location_status=True,camera_timeout=.05)
    call.camera_enabled=video
    call._deliver_reply=say
    call._phone_position=position
    async def ask(stage,text):
        log.delivered.clear()
        log.ordinary.clear()
        log.weather.clear()
        log.signals.clear()
        start=time.perf_counter_ns()
        await asyncio.wait_for(call._turn_body(text,"audio",call.scene.generation),timeout=15)
        took=(time.perf_counter_ns()-start)/1e6
        timings.append(took)
        measurements[stage].append(took)
        if log.signals:
            report.setdefault("unexpected_signals",[]).append([stage,*log.signals])
        answer=log.delivered[-1] if log.delivered else ""
        def plain(hint=None):
            return log.ordinary==[(text,hint)] and not log.weather and not log.signals and len(log.delivered)==1
        def local():
            return not log.ordinary and not log.weather and not log.signals and len(log.delivered)==1
        def routed(target):
            return log.weather==[("current",target)] and not log.ordinary and target in answer and not log.signals
        return SimpleNamespace(text=answer,plain=plain,local=local,routed=routed)
    try:
        yield call,ask,log
    finally:
        call.close()


async def semantic_cases(inputs,targets):
    n=len(targets)
    # Same template and expectation across random aliases, known public cities and new calls.
    for idx, (heard, same_sound, _) in enumerate(inputs[:n]):
        target=targets[idx]
        with session(video=idx%2==0) as (_,say,log):
            a=await say("place.before",heard+"的气温现在是多少")
            check("place.before",a.local() and "城市" in a.text and not entry(heard),idx)
            a=await say("place.correct",f"不是{heard}，我说的是{target}")
            row=entry(heard) or {}
            check("place.correct",a.routed(target) and row.get("status")=="active" and row.get("correct")==target
                  and row.get("domain")=="place",idx)
        with session() as (_,say,log):
            a=await say("place.new_call",heard+"现在多少度")
            check("place.new_call",a.routed(target),idx)
            a=await say("place.homophone",same_sound+"现在多少度")
            check("place.homophone",a.routed(target),idx)
            a=await say("place.topic",f"聊聊《{heard}》这本书")
            check("place.topic",a.plain(),idx)
            a=await say("place.negative",f"不要查{heard}的天气")
            check("place.negative",a.plain(),idx)
            a=await say("place.forget","忘掉"+heard+"这个纠正")
            check("place.forget",a.local() and "忘" in a.text and not entry(heard),idx)
        with session() as (_,say,log):
            a=await say("place.after_forget",same_sound+"的气温现在是多少")
            check("place.after_forget",a.local() and "城市" in a.text,idx)
    for idx, (heard, same_sound, target) in enumerate(inputs[n:2*n]):
        with session() as (_,say,log):
            a=await say("word.before",f"请说说「{heard}」是什么意思")
            check("word.before",a.plain() and not entry(heard),idx)
            a=await say("word.teach",f"以后我说{heard}，指的就是{target}")
            row=entry(heard) or {}
            check("word.teach",a.local() and row.get("status")=="active" and row.get("correct")==target
                  and row.get("domain")=="general",idx)
        with session() as (_,say,log):
            a=await say("word.new_call",f"请说说{heard}是什么意思")
            check("word.new_call",a.plain((heard,target)),idx)
            a=await say("word.homophone",f"请说说「{same_sound}」是什么意思")
            check("word.homophone",a.plain((same_sound,target)),idx)
            a=await say("word.domain",f"介绍一下《{heard}》这本书")
            check("word.domain",a.plain(),idx)
            a=await say("word.control",f"给{heard}发消息")
            check("word.control",a.plain(),idx)
            a=await say("word.forget",f"忘掉{heard}这个纠正")
            check("word.forget",a.local() and "忘" in a.text and not entry(heard),idx)
        with session() as (_,say,log):
            a=await say("word.after_forget",f"请说说{heard}是什么意思")
            check("word.after_forget",a.plain(),idx)


async def safety_cases(inputs,n):
    heard,_,target=inputs[2*n]
    other,other_variant,other_target=inputs[2*n+1]
    with session() as (_,say,log):
        await say("pause.initial",f"以后我说{heard}，指的就是{target}")
    check("pause.switch",not action("disable")["enabled"] and entry(heard))
    with session() as (_,say,log):
        a=await say("pause.lookup",f"请说说{heard}是什么意思")
        check("pause.lookup",a.plain())
        a=await say("pause.teach",f"以后我说{other}，指的就是{other_target}")
        check("pause.teach",a.local() and not entry(other))
    action("enable")
    with session() as (_,say,log):
        a=await say("pause.resume",f"请说说{heard}是什么意思")
        check("pause.resume",a.plain((heard,target)))
        await say("pause.forget",f"忘掉{heard}这个纠正")
    for kind in ["person","project"]:
        subject="人名" if kind=="person" else "项目"
        row=next(c for c in action("teach",heard=other,correct=other_target,domain=kind)["corrections"] if c["heard"]==other)
        check("sensitive.pending",row["status"]=="pending",kind)
        with session() as (_,say,log):
            a=await say("sensitive.blocked",f"说说{subject}「{other}」")
            check("sensitive.blocked",a.plain(),kind)
        action("confirm",id=row["id"])
        with session() as (_,say,log):
            a=await say("sensitive.confirmed",f"说说{subject}「{other}」")
            check("sensitive.confirmed",a.plain((other,other_target)),kind)
            a=await say("sensitive.no_homophone",f"说说{subject}「{other_variant}」")
            check("sensitive.no_homophone",a.plain(),kind)
            a=await say("sensitive.domain",f"请说说「{other}」是什么意思")
            check("sensitive.domain",a.plain(),kind)
        action("forget",id=row["id"])
    with session() as (call,say,log):
        for danger in ("挂断","打开浏览器","验证码"):
            a=await say("unsafe",f"以后我说{other}，指的就是{danger}")
            check("unsafe",a.local() and not call.closed and not entry(other),danger)
    # Test conversational corrections independently of "以后我说…" and weather.
    short=[]
    for idx,(alias,sound,correct) in enumerate(inputs[2*n+2:3*n+2]):
        with session() as (_,say,log):
            pre=await say("diagnostic.general_before",f"请说说「{alias}」是什么意思")
            check("short.before",pre.plain() and not entry(alias),idx)
            a=await say("diagnostic.general_short",f"不是{alias}，我说的是{correct}")
            saved=entry(alias)
            check("short.correct",a.local() and saved and saved["status"]=="active" and saved["correct"]==correct,idx)
        with session() as (_,say,log):
            b=await say("diagnostic.general_recall",f"请说说「{alias}」是什么意思")
            short.append(bool(saved and saved["correct"]==correct and b.plain((alias,correct))))
            check("short.new_call",short[-1],idx)
            variant=await say("short.variant",f"请说说「{sound}」是什么意思")
            check("short.variant",variant.plain((sound,correct)),idx)
            unrelated=await say("short.topic",f"请介绍一下《{alias}》这本书")
            check("short.topic",unrelated.plain(),idx)
        if saved:
            action("forget",id=saved["id"])
    report["diagnostics"]["ordinary_short_form"]={"template":"不是XX，我说的是YY","preceding":"请说说「XX」是什么意思",
             "new_call_hint":sum(short),"n":len(short)}
    check("cleanup.words",not profile()["corrections"])


async def unpunctuated(inputs,targets):
    n=len(targets)
    for idx,(alias,sound,_) in enumerate(inputs[3*n+2:4*n+2]):
        city=targets[idx]
        with session() as (_,say,log):
            a=await say("spoken_place.before",alias+"的气温现在是多少")
            check("spoken_place.before",a.local() and "城市" in a.text and not entry(alias),idx)
            a=await say("spoken_place.correct",f"不是{alias}我说的是{city}")
            row=entry(alias) or {}
            check("spoken_place.correct",a.routed(city) and row.get("correct")==city and
                  row.get("status")=="active" and row.get("domain")=="place",idx)
        with session() as (_,say,log):
            a=await say("spoken_place.new_call",alias+"现在多少度")
            check("spoken_place.new_call",a.routed(city),idx)
            a=await say("spoken_place.homophone",sound+"现在多少度")
            check("spoken_place.homophone",a.routed(city),idx)
            a=await say("spoken_place.negative",f"不要查{sound}的天气")
            check("spoken_place.negative",a.plain(),idx)
        if record:=entry(alias):
            action("forget",id=record["id"])
    for idx,(alias,sound,target) in enumerate(inputs[4*n+2:5*n+2]):
        with session() as (_,say,log):
            await say("spoken_word.no_context",f"不是{alias}，我说的是{target}")
            check("spoken_word.no_context",not entry(alias),idx)
            await say("spoken_word.other_word",f"请说说{sound}是什么意思")
            await say("spoken_word.wrong_context",f"不是{alias}，我说的是{target}")
            check("spoken_word.wrong_context",not entry(alias),idx)
            pre=await say("spoken_word.before",f"请说说{alias}是什么意思")
            check("spoken_word.before",pre.plain() and not entry(alias),idx)
            a=await say("spoken_word.correct",f"不是{alias}我说的是{target}")
            row=entry(alias) or {}
            check("spoken_word.correct",a.local() and row.get("status")=="active" and
                  row.get("correct")==target and row.get("domain")=="general",idx)
        with session() as (_,say,log):
            b=await say("spoken_word.new_call",f"请说说{alias}是什么意思")
            check("spoken_word.new_call",b.plain((alias,target)),idx)
            b=await say("spoken_word.homophone",f"请说说{sound}是什么意思")
            check("spoken_word.homophone",b.plain((sound,target)),idx)
            negative=await say("spoken_word.negative",f"不要为了{sound}发消息")
            check("spoken_word.negative",negative.plain(),idx)
            unrelated=await say("spoken_word.unrelated",f"今天看到的{sound}颜色挺特别")
            check("spoken_word.unrelated",unrelated.plain(),idx)
        if record:=entry(alias):
            action("forget",id=record["id"])
    for idx, (alias, sound, target) in enumerate(inputs[5*n+2:]):
        with session() as (_, say, log):
            await say("context.multiple", f"《{alias}》和《{sound}》哪本好")
            a = await say("context.ambiguous", f"你听错了我说的是{target}")
            check("context.ambiguous", a.local() and not entry(alias) and not entry(sound), idx)
            before = await say("context.before", f"{alias}是什么意思")
            check("context.before", before.plain() and not entry(alias), idx)
            answer = await say("context.repair", f"你听错了，我说的是{target}")
            row = entry(alias) or {}
            check("context.repair", answer.local() and row.get("correct") == target
                  and row.get("status") == "active", idx)
        with session(video=idx%2==0) as (_, say, log):
            a = await say("context.new_call", f"{sound}是什么意思")
            check("context.new_call", a.plain((sound, target)), idx)
            await say("context.forget", f"忘掉{alias}这个纠正")
            a = await say("context.forgotten", f"{alias}是什么意思")
            check("context.forgotten", a.plain() and not entry(alias), idx)
    check("cleanup.unpunctuated",not profile()["corrections"])


def pcm(level, frames):
    # Deliberately distinct training clips, no recordings or file IO.
    frame=struct.pack("<320h", *(round(level*math.sin(i*math.pi/20)) for i in range(320)))
    return frame*frames


async def feed(call,clip):
    # Send successive 20 ms frames in irregular packets including cut samples.
    for off in range(0,len(clip),10531):
        await call.handle_audio(clip[off:off+10531])
        while call.turn_task and not call.turn_task.done():
            await asyncio.wait_for(call.turn_task, timeout=5)


async def probe(clip):
    with session() as (call,_,log):
        async def partial(audio):
            log.audio.append(len(audio))
            return {"provider":"local_whisper","text":"","partial":True}
        call._transcribe=partial
        await feed(call,clip)
        ends=[e for e in log.ends]
        return {"endpoint_ms":call.vad.endpoint_ms,"ends":len(ends),
                "observed_offset_ms":ends[0]["duration_ms"]-ends[0]["voiced_ms"] if len(ends)>=2 else None,
                "asr_segments":len(log.audio)}


async def rhythm_cases():
    silent=lambda n: pcm(0,n)
    voice=lambda n: pcm(4800,n)
    for speed, part, gap, split, line, desired in (
            ("slow",60,24,33,"今天沿河散步",1),
            ("fast",25,5,27,"今天沿河散步看风景",2)):
        action("reset_rhythm")
        clip=voice(35)+silent(split)+voice(35)+silent(60)
        baseline=sum(e["event"]=="speech_end" for e in EnergyVad().push(clip))
        first=await probe(clip)
        with session() as (call,_,log):
            async def transcript(audio):
                log.audio.append(len(audio))
                return {"text":line,"provider":"local_whisper"}
            call._transcribe=transcript
            for idx in range(6):
                speaking=pcm(3000+idx*70,part)
                await feed(call,speaking+silent(gap)+speaking+silent(60))
            training=len(log.audio)
        learned=profile()
        second=await probe(clip)
        short=await probe(voice(18)+silent(31)+voice(18)+silent(40))
        action("disable")
        disabled=await probe(clip)
        with session() as (call,_,log):
            call._transcribe=transcript
            await feed(call,voice(50)+silent(60))
        no_learn=profile()["samples"]==learned["samples"]
        action("enable")
        reset=action("reset_rhythm")
        after=await probe(clip)
        report["vad"][speed]={"default_energy_vad_ends":baseline, "pause_probe_ms":20*split,
            "before":first, "train_asr_segments":training,
            "learned":{k:learned[k] for k in ("samples","syllables_per_second","pause_ms","endpoint_ms")},
            "after":second,"short_command":short,"disabled":disabled,"disabled_training_ignored":no_learn,"reset":after}
        check("vad.baseline",first["ends"]==baseline==3-desired and first["endpoint_ms"]==600,speed)
        check("vad.train",learned["samples"]==training==6 and learned["pause_ms"]==20*gap and
              learned["syllables_per_second"]==round(len(line)/(part*.04),2),speed)
        check("vad.reopen",second["endpoint_ms"]==learned["endpoint_ms"] and second["ends"]==second["asr_segments"]==desired,speed)
        check("vad.short",short["observed_offset_ms"]==600 and short["ends"]==2,speed)
        check("vad.disable",disabled==first and no_learn,speed)
        check("vad.reset",reset["samples"]==0 and after==first,speed)


async def run():
    assert profile()["corrections"]==[]
    # Draw after application creation and the first authenticated API call.
    seed=opt.seed if opt.seed is not None else secrets.randbits(60)
    rng=random.Random(seed)
    n=opt.cases
    inputs=list(create_aliases(6*n+2,rng,sources))
    targets=rng.sample("佳木斯 牡丹江 齐齐哈尔 景德镇 张家口 宜春 伊春 呼伦贝尔 合肥 苏州 郑州 宁波 石家庄 上海 武汉 青岛 哈尔滨 长春 银川 温州 乌鲁木齐 呼和浩特 天津 西安".split(),n)
    report.update(seed=str(seed),generated_after_start=True, cases_per_cohort=n,
                  generated_aliases=len(inputs), supplemental_safety_aliases=2,
                  synthetic_pairs=[dict(cohort=cohort,case=i,heard=a,homophone=b,
                        correct=targets[i] if cohort in ("place","spoken_place") else c)
                    for cohort,offset in zip(cohorts,(0,n,2*n+2,3*n+2,4*n+2,5*n+2),strict=True)
                    for i,(a,b,c) in enumerate(inputs[offset:offset+n])])
    assert len({r["heard"] for r in report["synthetic_pairs"]})==n*len(cohorts)
    await semantic_cases(inputs,targets)
    await safety_cases(inputs,n)
    await unpunctuated(inputs,targets)
    await rhythm_cases()


def trial():
    global client,app,DuplexSession,EnergyVad,sources,test_active
    src_before,sources=source_digest()
    import httpx
    from fastapi.testclient import TestClient
    from tests.db import postgres_url
    from fairy import embodiment,desktop_voice,home_policy
    from fairy.app import create_app
    from fairy.duplex import DuplexSession,EnergyVad
    home_policy.machine_id=embodiment.host_id=lambda: "synthetic-v20-unit"
    desktop_voice.intervene=lambda *a,**kw:None
    test_active=True
    app=create_app(postgres_url(),token="owner",transport=httpx.MockTransport(lambda req:block("httpx")))
    client=TestClient(app)
    client.headers["Authorization"]="Bearer owner"
    try:
        asyncio.run(run())
    finally:
        client.close()
        app.state.db.engine.dispose()
    src_after,_=source_digest()
    report.update(code_sha256=src_before,source_stable=src_before==src_after, sessions=calls,blocked_attempts=blocked,
                  runner_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    assert len(outcomes)==opt.cases*len(cohorts)
    samples=[all(steps) for steps in outcomes.values()]
    report["samples"]={"total":len(samples),"passed":sum(samples),
        "percent":round(100*sum(samples)/len(samples),2),
        "definition":"每个启动后生成且不存在于后端源码中的听错词计一例，该词所有检查均通过才计成功。另有 2 个辅助词，不计入样本。",
        "cohorts":{k:{"description":description,"total":opt.cases,
                       "passed":sum(all(outcomes[k,i]) for i in range(opt.cases))} for k,description in cohorts.items()}}
    guards={"context.ambiguous","place.topic","place.negative","word.domain","word.control","short.topic","spoken_place.negative",
            "spoken_word.negative","spoken_word.no_context","spoken_word.wrong_context","spoken_word.unrelated",
            "pause.lookup","pause.teach","sensitive.blocked","sensitive.no_homophone","sensitive.domain","unsafe"}
    prevented=[v for key in guards for v in checks[key]]
    report["false_positives"]={"boundary_checks":len(prevented),"violations":len(prevented)-sum(prevented)}
    overall=[v for rows in checks.values() for v in rows]
    report["assertions"]={"passed":sum(overall),"total":len(overall),
        "vad":sum(len(v) for k,v in checks.items() if k.startswith("vad.")),
        "cleanup":sum(len(v) for k,v in checks.items() if k.startswith("cleanup."))}
    semantic=[v for k,values in checks.items() if not k.startswith(("vad.","cleanup.")) for v in values]
    report["semantic"]={"passed":sum(semantic),"total":len(semantic),"percent":round(100*sum(semantic)/len(semantic),2),
        "definition":"Scenario checks of authenticated call routing, owner controls, scoped hints and no unintended tool. Not ASR/model accuracy."}
    report["checks"]={k:{"passed":sum(v),"total":len(v)} for k,v in checks.items()}
    report["local_decision_ms"]={"definition":"Wall-clock DuplexSession._turn_body incl. local PG and fake answer/tool, excludes ASR, VAD, TTS and client HTTP checks.",
             "cold_first":round(timings[0],3),"warm":latency(timings[1:]),"all":latency(timings),
             "stages":{k:latency(v) for k,v in measurements.items()}}
    report["ok"]=not report.get("failed") and not blocked and not report.get("unexpected_signals") and report["source_stable"]
    text=json.dumps(report,indent=2,ensure_ascii=False)+"\n"
    with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=HERE,delete=False) as out:
        out.write(text)
    os.replace(out.name,HERE/opt.output)
    print(json.dumps(dict(result=str(HERE/opt.output), ok=report["ok"],
        samples={k:report["samples"][k] for k in ["passed","total"]}, assertions=report["assertions"],
        semantic=report["semantic"],false_positives=report["false_positives"],
        cold=report["local_decision_ms"]["cold_first"],warm=report["local_decision_ms"]["warm"],diagnostics=report["diagnostics"],
        failed=sorted(set(f["stage"] for f in report.get("failed",[]))),stable=report["source_stable"]), ensure_ascii=False))
    return 0 if report["ok"] else 1


def postgres_binaries():
    """Prefer a matching server toolchain, including systems with a libpq-only pg_config."""
    if config := shutil.which("pg_config"):
        result = subprocess.run([config, "--bindir"], text=True, capture_output=True, check=False)
        bindir = Path(result.stdout.strip())
        if result.returncode == 0 and bindir.is_absolute():
            paths = {tool:shutil.which(tool, path=str(bindir)) for tool in ("initdb","pg_ctl")}
            if all(paths.values()):
                return paths
    paths = {tool:shutil.which(tool) for tool in ("initdb","pg_ctl")}
    if all(paths.values()):
        return paths
    CLI.error("Add PostgreSQL initdb and pg_ctl (or the matching pg_config) to PATH.")


def main():
    global test_active, opt
    opt=CLI.parse_args()
    if not __debug__:
        CLI.error("Run without -O to enable acceptance assertions.")
    if not (HERE/"server/fairy/duplex.py").is_file() or not (HERE/"tests/db.py").is_file():
        CLI.error("Run from the backend checkout.")
    if Path(opt.output).name != opt.output or not opt.output.endswith(".json"):
        CLI.error("Please choose a simple .json filename.")
    os.umask(0o077)
    sys.dont_write_bytecode=True
    sys.path[:0]=[str(HERE/"server"),str(HERE)]
    binaries=postgres_binaries()
    test_active=False
    with tempfile.TemporaryDirectory(prefix="fv20-pg-") as td:
        if len(os.fsencode(td))>85:
            CLI.error("Choose a shorter TMPDIR for PostgreSQL Unix sockets.")
        for k in list(os.environ):
            if k.startswith(("FAIRY_","PG","OPENAI_","OLLAMA_")): del os.environ[k]
        os.environ.update(FAIRY_TEST_POSTGRES_URL="postgresql+psycopg://fairytest@/postgres?host="+quote(td,safe="/"),
            FAIRY_STATE_DIR=td+"/state",FAIRY_OLLAMA_MODEL="",FAIRY_EMBEDDING_MODEL="",HOME=td,TMPDIR=td)
        pgdata=td+"/postgres"
        def pg(tool,*args):
            subprocess.run([binaries[tool],"-D",pgdata,*args],check=True,stdout=subprocess.DEVNULL)
        pg("initdb","--no-locale","--encoding=UTF8","--auth-local=trust","--auth-host=reject","-U","fairytest")
        pg("pg_ctl","-l",td+"/pg.log","-o","-k "+shlex.quote(td)+" -c listen_addresses= -c fsync=off -c shared_buffers=48MB -c synchronous_commit=off","-w","start")
        try:
            sys.addaudithook(audit)
            return trial()
        finally:
            test_active=False
            pg("pg_ctl","-m","fast","-w","stop")


if __name__=="__main__":
    raise SystemExit(main())
