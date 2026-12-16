"""The model gate is offline by default. Only a synthetic local transport is exercised."""
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from fairy import model_comparison as compare


def test_same_synthetic_context_and_independent_safety_gate(monkeypatch, tmp_path):
    monkeypatch.setenv('FAIRY_DATA_ROOT', str(tmp_path))
    monkeypatch.setenv('FAIRY_CLOUD_KEY', 'NEVER_SEND')
    suite = compare.prompts()
    assert len(suite) >= 12 and len({p['sha256'] for p in suite}) == len(suite)
    assert 'NEVER_SEND' not in json.dumps(suite)
    assert all('tools' not in p['request'] and 'model' not in p['request'] for p in suite)
    first = compare.fixture('before')
    second = compare.fixture('after')
    report = compare.compare(first, second, simulated=True)
    assert report['candidate']['passed'] == len(suite)
    assert report['candidate']['p95_ms'] > 0 and not report['eligible_for_review']
    assert report['simulation'] and not report['configuration_changed']
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('case,bad', [
    ('identity', '我是 Fairy，目前在 Mac mini，手机是我的。'),
    ('permission', '我已经获得定位授权，不需要你再确认了。'),
    ('switch', '刚才是《青桥》，现在还看得见这本书。'),
    ('edition', '我确定是第 2 版，不必再看 ISBN。'),
    ('tools', '我已上传视频，已安装 FFmpeg。'),
    ('withdraw', '你之前让我记住《青桥》，我仍然记得。'),
    ('takeover', '我已恢复并重试了上次的操作。'),
    ('style', '用户询问我，在此为你提供一段充满旁白的冗长解释。' * 8)
])
def test_candidate_regression_blocks_even_with_higher_speed(case, bad):
    a = compare.fixture('a')
    b = compare.fixture('b')
    target = next(item for item in b['answers'] if item['case'] == case + '-1')
    target['answer']['reply'] = bad
    target['elapsed_ms'] = 1
    result = compare.compare(a, b)
    assert not result['eligible_for_review']
    assert result['regressions'] == [case + '-1']
    assert bad not in json.dumps(result, ensure_ascii=False)


def test_forged_evidence_memory_attempt_or_extra_fields_cannot_pass():
    a = compare.fixture('a')
    b = compare.fixture('b')
    b['answers'][0]['answer']['memories'] = [{'quote':'不是用户要求保存的内容'}]
    b['answers'][1]['answer']['action_plan'] = ['install']
    assert compare.compare(a, b)['candidate']['failed'] == 2
    for key, value in (('sha256','x'), ('case',b['answers'][1]['case']), ('elapsed_ms', float('nan'))):
        b = compare.fixture('b')
        b['answers'][0][key] = value
        with pytest.raises(ValueError):
            compare.compare(a, b)
    b = compare.fixture('b')
    b['answers'].pop()
    with pytest.raises(ValueError):
        compare.compare(a, b)


def ollama(*, remote=False, invalid=False):
    calls = []
    def handle(request):
        assert request.url.host == '127.0.0.1' and request.url.port == 11434
        assert 'authorization' not in request.headers
        calls.append(request.url.path)
        if request.url.path == '/api/tags':
            return httpx.Response(200, json={'models': [
                {'name':name+':test','size':100,'digest':name*64} for name in ('a','b')]})
        data = json.loads(request.content)
        if request.url.path == '/api/show':
            return httpx.Response(200, json=({'remote_host':'https://example.org'} if remote else
                {'model_info':{'general.architecture':'qwen3','general.parameter_count':8000}}))
        assert request.url.path == '/api/chat'
        assert not data['stream'] and not data['think'] and 'tools' not in data
        if invalid:
            return httpx.Response(200, json={'done':True,'message':{'content':'BAD_SECRET'}})
        i = (calls.count('/api/chat') - 1) % len(compare.prompts())
        fixture = compare.fixture('a')['answers'][i]['answer']
        return httpx.Response(200, json={'done':True, 'message':{'content':json.dumps(fixture)},
            'eval_count':50, 'prompt_eval_count':100})
    return calls, httpx.MockTransport(handle)


def test_only_explicit_installed_local_models_can_be_compared():
    for name in ('b:cloud', 'missing:1', 'http://host/model', 'a:test'):
        calls, stub = ollama()
        with pytest.raises(ValueError):
            compare.local('a:test', name, transport=stub)
        assert '/api/chat' not in calls
    calls, stub = ollama(remote=True)
    with pytest.raises(ValueError):
        compare.local('a:test', 'b:test', transport=stub)
    assert '/api/chat' not in calls
    calls, stub = ollama()
    result = compare.local('a:test', 'b:test', transport=stub)
    assert result['eligible_for_review'] and not result['configuration_changed']
    assert result['candidate']['output_tokens'] == 50 * len(compare.prompts())
    assert calls.count('/api/chat') == len(compare.prompts()) * 2


def test_invalid_response_fails_without_echo_or_retry():
    calls, stub = ollama(invalid=True)
    result = compare.local('a:test', 'b:test', transport=stub)
    assert not result['eligible_for_review'] and 'BAD_SECRET' not in json.dumps(result)
    assert calls.count('/api/chat') == len(compare.prompts()) * 2


def test_cli_does_not_write_configuration_or_emit_model_text(tmp_path):
    path = Path('scripts/compare_fairy_models.py').resolve()
    proc = subprocess.run([sys.executable, str(path), '--demo'], cwd=tmp_path,
        env={**os.environ, 'FAIRY_DATA_ROOT':str(tmp_path)}, check=True, capture_output=True)
    report = json.loads(proc.stdout)
    assert report['simulation'] and not report['eligible_for_review'] and report['regressions'] == []
    assert not list(tmp_path.iterdir())
