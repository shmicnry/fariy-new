import asyncio
import base64
from datetime import datetime, UTC, timedelta
import json
import subprocess

import httpx
import pytest


@pytest.fixture
def apple(tmp_path, monkeypatch):
    from fairy import apple_services as services
    folder = tmp_path / 'apple'
    folder.mkdir(mode=0o700)
    monkeypatch.setenv('FAIRY_APPLE_DIR', str(folder))
    for service in ['apns', 'weather']:
        key = folder / (service+'.p8')
        subprocess.run(['openssl', 'genpkey', '-algorithm', 'EC', '-pkeyopt',
                        'ec_paramgen_curve:prime256v1', '-out', key], check=True)
        key.chmod(0o600)
    config = folder / 'services.json'
    config.write_text(json.dumps({'team':'A123456789','weather':{'kid':'B123456789','service':'org.example.weather'},
        'apns':{'kid':'C123456789','environment':'sandbox','topic':'io.fairy.owner'}}))
    config.chmod(0o600)
    return services, folder


def decode(token):
    return [base64.urlsafe_b64decode(s + '=' * (-len(s)%4)) for s in token.split('.')]


def test_distinct_apple_tokens(apple):
    services, folder = apple
    auth = services.token('apns')
    assert auth == services.token('apns')
    head, body, sig = decode(auth)
    assert len(sig) == 64 and json.loads(head) == dict(alg='ES256', kid='C123456789')
    assert set(json.loads(body)) == {'iss','iat'}
    head, body, sig = decode(services.token('weather'))
    assert len(sig)==64 and json.loads(head)['id']=='A123456789.org.example.weather'
    claims=json.loads(body)
    assert claims['sub']=='org.example.weather' and 0 < claims['exp']-claims['iat'] <= 3600
    (folder/'weather.p8').chmod(0o644)
    assert services.token('weather') is None
    assert services.token('apns') == auth


def test_private_apns_transport(apple, monkeypatch):
    from fairy import initiative_push as push
    from types import SimpleNamespace
    services, folder = apple
    token = services.token('apns')
    calls=[]
    def run(args, **kw):
        calls.append(args)
        assert token not in str(args) and 'ab'*32 not in str(args)
        assert token in kw['input'] and 'api.sandbox.push.apple.com' in kw['input']
        assert 'apns-topic: io.fairy.owner' in kw['input']
        return SimpleNamespace(returncode=0, stdout='\n200')
    monkeypatch.setattr(push.subprocess,'run',run)
    dest=dict(environment='sandbox',token='ab'*32)
    assert push._send(None,None,dest,{'aps':{}},'test')=='sent'
    assert push._send(None,None,dict(dest,environment='production'),{'aps':{}},'test')!='sent'
    assert len(calls)==1


@pytest.mark.parametrize('fails',[True,False])
def test_forecasts_and_live_conditions(apple, fails):
    from fairy.weather import CityForecasts
    from fairy.briefings import ForecastRequest
    from fairy import card_layout
    now=datetime.now(UTC).replace(microsecond=0)
    seen=[]
    def handle(req):
        host=req.url.host
        seen.append(host)
        if host=='weatherkit.apple.com':
            assert req.headers['authorization'].startswith('Bearer ')
            assert '上海' not in str(req.url) and 'timezone' in req.url.params
            return httpx.Response(200,json={
                'currentWeather':{'asOf':(now-timedelta(hours=3 if fails else 0)).isoformat(),'temperature':12.5},
                'forecastDaily':{'days':[{'forecastStart':now.isoformat(),'temperatureMin':18 if fails else 5,
                    'temperatureMax':15,'conditionCode':'PartlyCloudy'}]}})
        assert 'authorization' not in req.headers
        if host.startswith('geocoding'):
            return httpx.Response(200,json={'results':[{'name':'上海','feature_code':'PPL','latitude':31.2,
                'longitude':121.5,'timezone':'Asia/Shanghai'}]})
        assert host=='api.open-meteo.com'
        return httpx.Response(200,json=dict(timezone='UTC',current={'time':now.replace(tzinfo=None).isoformat(),
            'temperature_2m':6},current_units={'temperature_2m':'°C'},daily=dict(time=[now.date().isoformat()],
            temperature_2m_min=[4],temperature_2m_max=[9],weather_code=[0])))
    f=CityForecasts(httpx.MockTransport(handle))
    current=asyncio.run(f.current_temperature('上海'))
    daily=asyncio.run(f.reply('上海','今天'))
    assert ('6°C' if fails else '12.5°C') in current
    assert ('Open-Meteo' if fails else 'Apple Weather') in daily
    assert bool(card_layout._weather(daily))
    assert 'weatherkit.apple.com' in seen
    brief=ForecastRequest('t','k','上海').forecast(f.fetch('上海'), now)
    assert ('Open-Meteo' if fails else 'Apple Weather') in brief
    assert 'latitude' not in brief
    if not fails:
        assert 'api.open-meteo.com' not in seen
        assert 'Apple Weather' in current
    count=len(seen)
    assert asyncio.run(f.reply('上海','今天'))==daily
    assert len(seen)==count
    assert asyncio.run(f.current_temperature('上海某小区8号')) is None and len(seen)==count



def test_notification_fallback_and_authority(owner_app, apple, monkeypatch):
    from fairy import initiative_push as push
    from fairy.store import Record
    from uuid import uuid4
    app, client = owner_app
    db = app.state.db
    device = dict(device_id=str(uuid4()), environment="sandbox", token="ac"*32, scheduled={})
    sent = []
    monkeypatch.setattr(push, "_send", lambda cert,key,dest,pkt,uid: sent.append(pkt) or "sent")
    now = datetime.now(UTC)
    first = str(uuid4())
    device["scheduled"][first] = now.isoformat()
    assert client.put("/v2/initiative/devices",json=device).is_success
    with db.tx() as s:
        for k in range(2):
            card = db.add(s,"owner","card",dict(remind_at=now.isoformat(),reminded_at=now.isoformat()))
            if not k:
                card.id = first
            db.emit(s,"owner","card.reminder_due",dict(id=card.id,remind_at=now.isoformat(),title="private"))
        for status in ("active","deleted"):
            row = db.add(s,"owner","approval",dict(title="private",expires_at=(now+timedelta(minutes=2)).isoformat()),status)
            db.emit(s,"owner","approval.proposed",dict(id=row.id))
    for _ in range(4):
        push.deliver_pending(db)
    assert [p["route"] for p in sent]==["cards","approvals"]
    assert sent[0]["id"]!=first and "private" not in str(sent)
    with db.tx() as s:
        job = db.add(s,"owner","home_task",dict(desktop_topic="source",kind="activity"),"completed")
        db.emit(s,"owner","home.task_changed",dict(id=job.id,status="completed",revision=job.revision))
    monkeypatch.setattr(push.initiative, "_pause_reason", lambda *a,**kw:None)
    push.deliver_pending(db)
    assert sent[-1]["route"]=="tasks"
    assert all(p["aps"]["mutable-content"] == 1 for p in sent)
    assert client.delete("/v2/initiative/devices/"+device["device_id"]).is_success
    with db.tx() as s:
        assert not s.get(Record,push._id(device["device_id"]))
