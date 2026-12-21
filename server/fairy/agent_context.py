"""Local inspection of the owner's visible conversation. Never trust self-reports by a model."""
import re

from sqlalchemy import cast, select
from sqlalchemy.dialects.postgresql import JSON

from . import initiative
from .chat_reminders import previous_turn
from .store import Record, view


def previous_models(service, turn):
    previous = previous_turn(service, turn, skip_deliveries=False)
    if not previous or initiative._private(previous):
        return "这个对话还没有可核对的上一轮模型记录。", {}
    refs = {}
    with service.db.sessions() as s:
        rid = previous["id"]
        for _ in range(4):
            row = s.get(Record, rid)
            if not (row and row.kind == "turn" and row.scope == "owner" and row.status == "completed"
                    and service.turn_source_visible(s, row)):
                break
            data = view(row)
            if (not data.get("owner_chat") or data.get("hidden_roles") or data.get("call_only") or initiative._private(data)
                    or (data.get("session_id") or "legacy") != (turn.get("session_id") or "legacy")):
                break
            refs[rid] = row.revision
            invocations = s.scalars(select(Record).filter_by(scope="owner", kind="model_invocation").where(
                cast(Record.payload, JSON)["turn_id"].astext == rid).order_by(Record.created_at))
            entries = []
            for record in invocations:
                item = view(record)
                location = {"local":"本地", "cloud":"云端"}.get(item["phase"], "位置未知")
                state = {"succeeded":"成功", "failed":"失败"}.get(record.status, "结果待核实")
                entries.append(f'{location} {item["model"]}（{state}）')
            if entries:
                return "上次实际调用记录为" + "、".join(entries) + "。", refs
            route = data.get("model_route") or {}
            if route.get("provider") != "self_inspection" or not route.get("inspected_turn"):
                break
            rid = route["inspected_turn"]
    return "上一轮没有可核实的模型调用记录，无法据此判断后台模型是否在运行。", refs


def inspect(service, turn, text, selected=None):
    if turn.get("call_only") or len(text) > 120 or re.search("定时|订阅|提醒|转发|发送|发给|不要|不用|不许|禁止|转述|假设|引用|[「」“”《》]",text):
        return
    words = re.sub(r"\s+", "", text)
    if re.search("翻译|模拟|角色扮演|帮我写|怎么实现|假如|例如|为什么要", words):
        return
    refs = {}
    if (re.fullmatch(r"(?:你|现在|你现在)?(?:(?:还)?(?:有哪些|有什么|哪些|什么)(?:任务|事)(?:卡着|卡住|还在)?(?:没完成|没做完|进行中|排队|待处理)?|任务进度|任务状态|任务中心)(?:怎么样|如何|呢)?[？?。]?", words)
            or selected == "state" and re.search("进度|排队|没做完|任务状态|卡住", words)):
        from .workbench import status_summary
        reply = status_summary(service)
    elif (re.search("模型|云端|推理服务", words) and
            (selected == "route" or re.search("你.{0,6}(?:用|走|跑|接入|是|调用)|上次|刚才|上一轮|本轮|后台|用的|走的|调用了", words))):
        reply, refs = previous_models(service, turn)
    elif (re.search("我的?(?:身体|健康)|我.{0,5}(?:步数|睡眠|心率)", words)
          and (selected == "device" or re.search("如何|怎么样|咋样|数据|记录|状况|访问|查看", words))):
        reply = "我可以在 iPhone「我的 → 健康分析」里按你的授权查看记录。具体数值留在手机上，这里不能据此判断身体状况。"
    else:
        return
    return service.finish_turn(turn["id"], text=reply, snapshot=refs, metadata={
        "provider":"self_inspection", "cloud_used":False, "inspected_turn":next(reversed(refs), None)})


def study_cue(words):
    """Match an owner's instruction only after the share parser removes captions and trailers."""
    return bool(re.fullmatch(
        r"(?:这[份个段篇条]?(?:[一-龥]{0,8})?(?:链接|视频|资料|文章|文件|内容))?"
        r"(?:请|麻烦)?(?:你)?(?:可以|能不能|能|帮我)?(?:学习?|研究|借鉴|参考)"
        r"(?:一下|下)?(?:这[份个段篇条]?(?:视频|资料|文章|文件|内容))?"
        r"(?:(?:提升|改进|完善)(?:一下|下)?自己)?(?:吧|吗)?", words)
        and not re.search(r"不|勿|别|禁止|拒绝|仅|忽略|转发|登录|授权", words))
