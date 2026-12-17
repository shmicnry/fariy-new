"""Owner reads and playback bind to one verified edition, never a reused name."""

import hashlib
import json
import os

import pytest

from fairy import file_plan
from fairy.memories import MemoryService
from fairy.store import Record
from tests.test_chat_voice import wav
from tests.test_file_plan import API, find, managed, put


def detail(item):
    return f"{API}/{item['id']}?version={item['version']}"


def content(item):
    return f"{API}/{item['id']}/content?version={item['version']}"


def test_recent_pending_and_protected_details(managed):
    root, _, c = managed
    for prefix in ('backups', 'identity', 'models', 'settings', 'memory', 'workspace/results'):
        path = root / prefix / (prefix.split('/')[-1] + '.txt')
        path.parent.mkdir(exist_ok=True)
        path.write_text('private')
    put(c, '变动.txt')
    (root / 'storage/files/变动.txt').write_text('new')
    recent = c.get(API, params={'view': 'recent'}).raise_for_status().json()
    assert recent['view'] == 'recent'
    assert not any(x['zone'] in ('backup', 'system', 'tools') for x in recent['items'])
    assert sum(x['count'] for x in recent['zones']) > recent['total']
    pending = c.get(API, params={'view': 'pending'}).raise_for_status().json()
    assert pending['total'] == pending['pending'] == 1
    assert pending['items'][0]['name'] == '变动.txt'
    assert c.get(API, params={'view': 'unknown'}).status_code == 422
    for area in ('backups', 'identity', 'models', 'settings', 'memory'):
        item = find(c, area + '.txt')
        assert item['preview'] == 'none'
        response = c.get(detail(item)).raise_for_status()
        assert 'private' not in response.text and response.json()['reason']
        assert c.get(content(item)).status_code == 403
        assert c.get(content(item) + '&download=true').status_code == 403


def test_old_unlinked_voice_still_playable_with_range_and_head(managed):
    root, _, c = managed
    voice = root / 'storage/files/旧语音.wav'
    voice.write_bytes(wav())
    item = find(c, voice.name)
    assert item['preview'] == 'audio'
    response = c.get(detail(item)).raise_for_status()
    assert response.json()['item'] == item and not response.json()['links']
    assert 'no-store' in response.headers['cache-control']
    url = content(item)
    head = c.head(url).raise_for_status()
    assert not head.content and int(head.headers['content-length']) == len(wav())
    assert head.headers['content-type'].startswith('audio/') and 'no-store' in head.headers['cache-control']
    assert head.headers['accept-ranges'] == 'bytes'
    response = c.get(url, headers={'Range': 'bytes=0-15'})
    assert response.status_code == 206 and response.content == wav()[:16]
    assert response.headers['content-range'] == f'bytes 0-15/{len(wav())}'
    assert c.get(url, headers={'Range': 'bytes=-5'}).content == wav()[-5:]
    assert c.get(url, headers={'Range': 'bytes=99999-'}).status_code == 416
    assert c.get(url, headers={'If-Match': '"other"'}).status_code == 412
    assert c.get(url + '&download=true').headers['content-disposition'].startswith('attachment')
    assert c.get(f"{API}/{item['id']}/content").status_code == 422
    token = c.post('/v2/devices', json={'name': 'paired'}, headers={'Idempotency-Key': 'pair'}).json()['token']
    for path in (detail(item), url):
        for key, expected in ((token, 403), ('not-owner', 401)):
            assert c.get(path, headers={'Authorization': 'Bearer ' + key}).status_code == expected


def test_conversation_voice_links_transcript_and_navigation(managed, monkeypatch):
    root, db, c = managed
    monkeypatch.setattr(c.app.state.voice, 'speak', lambda _: wav())
    turn = c.post('/v2/turns', json={'text': '发条语音说晚安'},
                  headers={'Idempotency-Key': 'voice'}).raise_for_status().json()
    name = turn['model_route']['reply_media_ref']
    item = find(c, name)
    data = c.get(detail(item)).raise_for_status().json()
    [link] = data['links']
    assert link['kind'] == 'chat' and link['message_id'] == turn['id'] + '-assistant'
    assert link['text'] == turn['reply'] and link['session_id']
    assert c.get(content(item)).content == (root / 'storage/files' / name).read_bytes()
    c.delete('/v2/files/item', params={'path': name}).raise_for_status()
    put(c, name, wav())
    assert c.get(detail(item)).status_code == 409
    assert c.get(content(item)).status_code == 409
    assert c.get(detail(find(c, name))).json()['links'] == []


def test_audio_input_and_reviewed_memory_disappear_on_withdrawal(managed):
    root, db, c = managed
    name, phrase = '口述.wav', '春天见面'
    put(c, name, wav())
    service = MemoryService(db)
    t = service.start_turn(phrase, 'input', media_type='audio', media_ref=name, asr_text=phrase, owner_chat=True)
    service.finish_turn(t['id'], text='好')
    service.memory(phrase, [t['evidence_id']], 'approved')
    item = find(c, name)
    assert item['references'] == 2 and item['preview'] == 'audio'
    doc = c.get(detail(item)).raise_for_status().json()
    assert sorted(x['kind'] for x in doc['links']) == ['chat', 'memory']
    assert all(x['text'] == phrase for x in doc['links'])
    assert phrase not in c.get(API).text
    with db.tx() as s:
        service.policy(s).payload = json.dumps({'suppressed_source_ids': [t['evidence_id']]})
    assert c.get(content(item)).status_code == 409
    fresh = c.get(detail(find(c, name))).raise_for_status()
    assert phrase not in fresh.text and not fresh.json()['links']


def test_unlinked_edition_never_inherits_old_voice_transcript(managed):
    _, db, c = managed
    name = '语音.wav'
    put(c, name, wav())
    service = MemoryService(db)
    t = service.start_turn('口述', 'input', media_type='audio', media_ref=name, owner_chat=True)
    service.finish_turn(t['id'], text='好')
    assert find(c, name)['references'] == 1
    c.delete('/v2/files/item', params={'path': name}).raise_for_status()
    put(c, name, wav())
    assert c.get(detail(find(c, name))).json()['links'] == []


def test_file_edition_rechecks_owner_and_rejects_swaps(managed, tmp_path):
    root, _, c = managed
    path = root / 'workspace/results/工作.txt'
    path.parent.mkdir(exist_ok=True)
    path.write_text('手记')
    item = find(c, path.name)
    assert item['preview'] == 'text'
    assert c.get(content(item)).text == '手记'
    path.write_text('新版本')
    assert c.get(content(item)).status_code == 409
    assert c.get(detail(item)).status_code == 409
    original = tmp_path / 'original'
    path.rename(original)
    for make in (lambda: path.symlink_to(original), lambda: os.link(original, path)):
        make()
        assert c.get(content(item)).status_code == 404
        path.unlink()
    assert c.get(f'{API}/untrusted/content', params={'version': item['version']}).status_code in (404, 422)


@pytest.mark.parametrize("name,kind", [
    ("缩略图.png", "image"), ("资料.pdf", "pdf"), ("短片.mp4", "video"), ("说明.md", "text"),
    ("导出.xlsx", "download"), ("声音.m4a", "audio"), ("有风险.svg", "none"), ("秘密.txt", "none"),
])
def test_inert_and_owner_media_types(managed, name, kind):
    _, _, c = managed
    put(c, name)
    item = find(c, name)
    assert item["preview"] == kind
    result = c.get(content(item))
    if kind == "none":
        assert result.status_code == 403
    else:
        assert result.content == b"test" and result.headers["x-content-type-options"] == "nosniff"
        assert result.headers["content-disposition"].startswith("attachment" if kind == "download" else "inline")


def test_authority_revoked_while_media_is_open(managed):
    root, db, c = managed
    path = root / "resources/music/life/片段.wav"
    path.write_bytes(wav())
    item = find(c, path.name)
    assert c.get(content(item)).content == wav()
    key = file_plan.FairyHome().source_key(path)
    with db.tx() as s:
        db.add(s, 'owner', 'home_knowledge', {'source_key': key, 'version': 1}, 'revoked')
    assert c.get(content(item), headers={'Range': 'bytes=4-8'}).status_code == 409
    assert c.get(content(find(c, path.name))).status_code == 403
    with db.tx() as s:
        db.add(s, 'owner', 'home_knowledge', {'source_key': key, 'version': 2}, 'active')
    assert c.get(content(find(c, path.name))).content == wav()
    with db.tx() as s:
        db.add(s, 'owner', 'home_space', {'space': 'life', 'tools': []}, 'active')
    assert c.head(content(find(c, path.name))).status_code == 403


def test_untrusted_version_cannot_read_between_inventory_and_open(managed, monkeypatch):
    from fairy import file_detail

    root, _, c = managed
    name = '旧图.png'
    put(c, name)
    item = find(c, name)
    path = root / 'storage/files' / name
    resolve = file_detail._resolve

    def swapped(*a, **kw):
        doc = resolve(*a, **kw)
        path.rename(path.with_name('moved.png'))
        path.write_bytes(b'wrong')
        return doc

    monkeypatch.setattr(file_detail, '_resolve', swapped)
    response = c.get(content(item))
    assert response.status_code == 409 and b'wrong' not in response.content


def test_task_trace_and_unrelated_large_file_not_hashed(managed, monkeypatch):
    root, db, c = managed
    path = root / 'workspace/results/笔记.md'
    path.parent.mkdir()
    path.write_text('desc')
    with db.tx() as s:
        task = db.add(s, 'owner', 'skill_invocation', {}, 'completed')
        file_plan.produced(db, s, path, task_id=task.id, origin='desktop', digest=hashlib.sha256(b'desc').hexdigest())
    with (root / 'models/weights.bin').open('wb') as out:
        out.truncate(3 * 1024 ** 3)
    monkeypatch.setattr(hashlib, 'file_digest', lambda *_: pytest.fail('unexpected content read'))
    item = find(c, path.name)
    [link] = c.get(detail(item)).json()['links']
    assert link['kind'] == 'task' and link['id'] == task.id
    assert c.get(content(item)).text == 'desc'
    with db.tx() as s:
        s.get(Record, task.id).status = 'deleted'
    assert c.get(detail(item)).status_code == 409
    assert not c.get(detail(find(c, path.name))).json()['links']


def test_previews_growth_transfers_and_bounded_text(managed):
    root, _, c = managed
    growth = root / 'workspace/evolution/lessons/current.json'
    growth.parent.mkdir(parents=True, exist_ok=True)
    growth.write_text('{"记录": []}')
    lesson = find(c, growth.name)
    assert lesson['zone'] == 'growth' and lesson['preview'] == 'text'
    assert c.get(content(lesson)).json() == {'记录': []}
    transfer = c.post('/v2/transfers', json={'filename': '消息.txt', 'content_base64': 'aGk='},
                      headers={'Idempotency-Key': 'transfer'}).raise_for_status().json()
    row = find(c, transfer['sha256'])
    assert row['preview'] == 'text' and c.get(content(row)).text == 'hi'
    put(c, '长文.md', b'0' * (2 * 1024 * 1024 + 1))
    article = find(c, '长文.md')
    assert article['preview'] == 'download'
    assert c.head(content(article)).headers['content-disposition'].startswith('attachment')


def test_concurrent_change_between_stat_and_descriptor_check(managed, monkeypatch):
    from fairy import file_detail

    root, _, c = managed
    put(c, '内容.txt', b'12345')
    item = find(c, '内容.txt')
    serve = file_detail.stream_file

    def race(*a, **kw):
        (root / 'storage/files/内容.txt').write_bytes(b'other data')
        return serve(*a, **kw)

    monkeypatch.setattr(file_detail, 'stream_file', race)
    assert c.get(content(item)).status_code == 409
