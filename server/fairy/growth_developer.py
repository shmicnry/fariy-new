"""Generate review-only diffs. No proposal, including its test, is ever run here."""
import ast
import asyncio
import difflib
import hashlib
import json
import re
import tempfile
import textwrap
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select

from .model_settings import ModelConfig, resolve_route
from .store import Record


# A sample exercises one plausible boundary, not a diagnosis of a private turn.
# The model never chooses a file, import, class, signature, or reproduction.
_CASES = {
    "missing_receipt": (
        "chat_reminders", "request_parts", "from fairy.chat_reminders import request_parts",
        """def test_missing_receipt():
    assert request_parts('明天09:00提示我喝水') == ('喝水', '明天09:00')
    assert request_parts('明天09:00不用提示我喝水') is None
""",
    ),
    "unparsed_schedule": (
        "chat_schedule", "_clause", "from fairy.chat_schedule import _clause",
        """def test_unparsed_schedule():
    assert _clause('之前请提醒下我交报告') == ('交报告', True, True)
    assert _clause('之前交报告') == ('交报告', True, False)
""",
    ),
    "model_failed": (
        "models", "LocalAnswer.consistent", "import pytest\nfrom fairy.models import LocalAnswer",
        r"""def test_model_failed():
    with pytest.raises(ValueError):
        LocalAnswer(reply='\u200b', outcome='answered', escalation_reason='none')
    assert LocalAnswer(reply='好', outcome='answered', escalation_reason='none').reply == '好'
""",
    ),
}
_LIMIT = 32_768
_TIMEOUT = 20
_HINTS = {
    "request_parts": "底层解析只认识‘提醒我’，不识别‘提示我’。在调用底层解析前仅处理肯定的别名，保留否定边界。",
    "_clause": "现有 _START 只匹配‘提醒我’，不认识‘提醒下我’。请在 _START 匹配前补充句首的同义表达。",
    "consistent": "strip 不会清除零宽空格 U+200B。请改进空答案判断，保留非空回答和原有升级逻辑。",
}
_SCOPE = "本次使用合成边界样例，尚未确认与实际问题同因。"


def _local(db, task="code"):
    # Do not initialize ModelSettings or open the credential vault in a worker.
    with db.sessions() as s:
        row = s.scalar(select(Record).where(
            Record.scope == "owner", Record.kind == "model_config", Record.status == "active"
        ))
        config = json.loads(row.payload) if row else {}
    model = resolve_route(config, task).get("ollama_model")
    if (not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:-]{0,159}", model)
            or "cloud" in model.lower()):
        return None
    url = urlsplit(ModelConfig.local_url(config["ollama_base_url"]))
    if url.username is not None or url.password is not None:
        return None
    host = "[::1]" if url.hostname == "::1" else "127.0.0.1"
    return f"{url.scheme}://{host}" + (f":{url.port}" if url.port else ""), model


async def _post(client, url, data, limit):
    async with client.stream("POST", url, json=data, headers={"Accept-Encoding": "identity"}) as response:
        response.raise_for_status()
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise ValueError("unexpected compression")
        body = bytearray()
        async for chunk in response.aiter_bytes():
            if len(body) + len(chunk) > limit:
                raise ValueError("response too large")
            body.extend(chunk)
        return json.loads(body)


async def _suggest(url, model, snippet, test, hint):
    async with asyncio.timeout(_TIMEOUT), httpx.AsyncClient(
        timeout=_TIMEOUT, trust_env=False, follow_redirects=False,
    ) as client:
        # Refuse Ollama remote aliases before sending any source.
        info = await _post(client, url + "/api/show", {"model": model}, 512 * 1024)
        if info.get("remote_model") or info.get("remote_host") or not info.get("details", {}).get("format"):
            return None
        payload = {
            "model": model, "stream": False, "think": False,
            "options": {"temperature": 0, "num_predict": 1400},
            "format": {
                "type": "object", "required": ["function", "test"], "additionalProperties": False,
                "properties": {"function": {"type": "string"}, "test": {"type": "string"}},
            },
            "messages": [
                {"role": "system", "content": (
                    "为合成用例修复给出的 Python 单函数。保留原签名、现有行为和否定保护。"
                    "JSON 的 function 为完整 def，test 为一个无参数 test_ 开头的 pytest 函数，"
                    "直接调用示例中的目标并断言。只用现有符号，不要装饰器、导入、文件操作、注释或代码围栏。"
                )},
                {"role": "user", "content": (
                    "当前函数无法通过下方用例。必须修改函数体的处理逻辑，不能照抄原函数。\n"
                    + hint + "\n" + snippet + "\n\n" + test
                )},
            ],
        }
        response = await _post(client, url + "/api/chat", payload, _LIMIT)
        if response.get("done") is not True or response.get("done_reason") == "length" or response.get("error"):
            raise ValueError("incomplete response")
        return json.loads(response["message"]["content"])


def _target(module, qualified):
    path = Path(__file__).with_name(module + ".py")
    if path.is_symlink() or not path.is_file():
        raise ValueError("source unavailable")
    source = path.read_text(encoding="utf-8")
    parent = ast.parse(source)
    for name in qualified.split("."):
        parent, = [node for node in parent.body if getattr(node, "name", None) == name]
    fragment = textwrap.dedent("".join(source.splitlines(keepends=True)[parent.lineno - 1:parent.end_lineno]))
    if not isinstance(parent, ast.FunctionDef) or len(fragment.encode()) > 4096:
        raise ValueError("invalid source scope")
    return source, parent, fragment


def _single(code):
    if type(code) is not str or len(code.encode()) > 8192:
        raise ValueError("invalid output length")
    tree = ast.parse(code)
    node, = tree.body
    if not isinstance(node, ast.FunctionDef) or node.decorator_list or getattr(node, "type_params", None):
        raise ValueError("invalid function")
    for item in ast.walk(node):
        if (isinstance(item, (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal, ast.AsyncFunctionDef,
                              ast.ClassDef, ast.Lambda, ast.Yield, ast.YieldFrom))
                or (item is not node and isinstance(item, ast.FunctionDef))
                or (isinstance(item, ast.Attribute) and item.attr.startswith("__"))
                or (isinstance(item, ast.Name) and item.id in {
                    "__import__", "exec", "eval", "open", "compile", "getattr", "setattr", "globals", "locals",
                    "subprocess", "os", "sys", "socket", "httpx", "requests", "breakpoint",
                })):
            raise ValueError("outside review scope")
    return node


def _review(output, original, qualified):
    if type(output) is not dict or output.keys() != {"function", "test"}:
        raise ValueError("bad proposal")
    func, test = _single(output["function"]), _single(output["test"])
    target = qualified.split(".")[0]
    if (func.name != original.name or ast.dump(func.args) != ast.dump(original.args)
            or func.returns or ast.unparse(func.body) == ast.unparse(original.body)
            or not test.name.startswith("test_") or test.args.args or test.args.posonlyargs
            or test.args.kwonlyargs or test.args.vararg or test.args.kwarg
            or not any(isinstance(n, ast.Assert) for n in ast.walk(test))
            or not any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                       and n.func.id == target for n in ast.walk(test))):
        raise ValueError("wrong target, signature or test")
    return ast.unparse(func) + "\n", ast.unparse(test) + "\n"


def _syntax(work, name, source):
    # Parse a private copy. Never import the file or invoke the proposed tests.
    copy = Path(work) / name
    copy.write_text(source, encoding="utf-8")
    compile(copy.read_bytes(), name, "exec", dont_inherit=True)


def _diff(path, old, new):
    return (f"diff --git a/{path} b/{path}\n" + ("" if old else "new file mode 100644\n")
            + "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                           "a/" + path if old else "/dev/null", "b/" + path)))


def build(db, issue):
    """Static checks only. Never a release artifact, even if both checks pass."""
    result = dict(ok=False, diff="", source_hash="", passed=0, total=2, summary="不支持的诊断类别。")
    if type(issue) is not str or issue not in _CASES:
        return result
    module, qualified, imports, example = _CASES[issue]
    path = f"tests/test_growth_{issue}.py"
    prefix = imports + "\n\n\n"
    reason = "源码或临时副本不可用"
    try:
        source, original, snippet = _target(module, qualified)
        with tempfile.TemporaryDirectory(prefix="fairy-review-") as work:
            _syntax(work, "example.py", prefix + example)
            result.update(source_hash=hashlib.sha256(source.encode()).hexdigest(), passed=1,
                          diff=_diff(path, "", prefix + example))
            reason = "本机模型未配置或不符合本地限制"
            local = _local(db)
            if local:
                reason = "本机模型不可用或返回不完整"
                output = asyncio.run(_suggest(*local, snippet, prefix + example, _HINTS[original.name]))
                if output is not None:
                    reason = "模型草稿未通过静态检查"
                    replacement, test = _review(output, original, qualified)
                    lines = source.splitlines(True)
                    lines[original.lineno - 1:original.end_lineno] = [
                        textwrap.indent(replacement, " " * original.col_offset)
                    ]
                    changed = "".join(lines)
                    _syntax(work, "candidate.py", changed)
                    _syntax(work, "test_candidate.py", prefix + test)
                    diff = _diff("server/fairy/" + module + ".py", source, changed) + _diff(path, "", prefix + test)
                    if len(diff.encode()) > _LIMIT:
                        raise ValueError("proposal too large")
                    return dict(result, ok=True, diff=diff, passed=2,
                                summary=_SCOPE + "模型生成的函数和测试只通过静态检查，未执行，需人工审查。")
                reason = "未确认本地权重，未发送源码"
    except (TimeoutError, httpx.TimeoutException):
        reason = "本机模型请求超时"
    except Exception:
        # Provider exceptions, validation errors and local paths may include private data.
        pass
    result["summary"] = (_SCOPE + reason + "，仅附测试草稿，未执行，需人工审查。"
                         if result["diff"] else reason + "，未生成草稿。")
    return result
