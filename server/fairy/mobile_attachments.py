"""Read bounded, owner-selected chat evidence inside the file-center directory."""
import base64
import hashlib
import os
import re
import stat
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import text as sql

from .document_extract import MAX_WORKBOOK_BYTES, extract
from .media_extract import AUDIO_SUFFIXES, MEDIA_SUFFIXES, VIDEO_SUFFIXES, MAX_MEDIA_BYTES, SIZE_LIMIT, extract_media
from .mobile_document_evidence import CONTINUATION, document_evidence
from .mobile_files import directory, parts, visible


def withdraw_file_evidence(session, reference):
    # The file-center transaction commits this withdrawal together with the deletion audit.
    # Even identical bytes uploaded at the same path later are a separate owner selection.
    session.execute(sql("""
        UPDATE records e SET revision=e.revision+1,
            payload=CAST((e.payload::jsonb || jsonb_build_object('attachment_file_removed', true)) AS text)
        WHERE e.scope='owner' AND e.kind='evidence' AND e.status='active'
          AND NOT (e.payload::jsonb ? 'attachment_file_removed')
          AND e.id IN (
              SELECT r.payload::jsonb->>'evidence_id' FROM chat_messages m
              JOIN records r ON r.id=m.turn_id
              WHERE m.role='user' AND m.type IN ('file','image','video') AND m.media_ref=:reference
          )
    """), {"reference": reference})


def display_name(filename):
    # The mobile outbox prepends a UUID to avoid collisions in the file center.
    return re.sub(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}-", "", filename,
                  flags=re.IGNORECASE) or filename


def attachment_context(root, reference, media_type, question="", *, source_id=None, expected_digest=None,
                       previous_question=""):
    try:
        names = parts(reference)
    except HTTPException:
        return {"name": "附件", "status": "无法读取此附件路径"}
    name = display_name(names[-1])
    suffix = Path(name).suffix.lower()
    if media_type == "image" and suffix in (".png", ".jpg", ".jpeg", ".webp"):
        limit = 4 * 1024 * 1024
    elif (media_type == "file" and suffix in MEDIA_SUFFIXES) or (media_type == "video" and suffix in VIDEO_SUFFIXES):
        limit = MAX_MEDIA_BYTES
    elif media_type == "file" and suffix == ".xlsx":
        limit = MAX_WORKBOOK_BYTES
    elif media_type == "file" and suffix in (".txt", ".md", ".pdf", ".docx"):
        limit = 1024 * 1024
    else:
        return {"name": name, "status": "此格式仅提供原文件，未提取内容"}
    try:
        with directory(root, names[:-1]) as fd:
            descriptor = os.open(names[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(descriptor, "rb") as file:
                info = os.fstat(file.fileno())
                if not stat.S_ISREG(info.st_mode) or not visible(info):
                    return {"name": name, "status": "未能读取附件内容"}
                if info.st_size > limit:
                    return {"name": name, "status": SIZE_LIMIT if suffix in MEDIA_SUFFIXES else "文件超过分析限额"}
                data = file.read(limit + 1)
        if len(data) > limit:
            return {"name": name, "status": SIZE_LIMIT if suffix in MEDIA_SUFFIXES else "文件超过分析限额"}
        provenance = {}
        if source_id:
            digest = hashlib.sha256(data).hexdigest()
            if expected_digest and expected_digest != digest:
                return {"unavailable": f"《{name}》的来源不可用，文件内容已变更。请重新选择要分析的版本。"}
            provenance["_source_route"] = {"attachment_source_turn_id": source_id, "attachment_sha256": digest}
        if media_type == "image":
            return {"name": name, "image": base64.b64encode(data).decode("ascii"), **provenance}
        if suffix in MEDIA_SUFFIXES:
            result = extract_media(data, suffix, question, include_image=True)
            return {"name": name, **result, **provenance}
        result = extract(data, suffix, question=question)
        value = result["text"]
        if suffix == ".xlsx":
            return {"name": name, "format": "xlsx", "excerpt": value, "overview": result["overview"], **provenance}
        evidence = document_evidence(result, question, name, previous_question,
                                     overview=overview_request(question, name))
        if source_id:
            provenance["_source_route"]["attachment_locations"] = evidence.pop("locations")
        return {"name": name, **evidence, **provenance}
    except ValueError as error:
        if str(error) == "workbook_expansion_limit":
            return {"name": name, "status": "工作簿展开后超过分析限额"}
        return {"name": name, "status": "未能读取附件内容"}
    except (HTTPException, OSError):
        return {"unavailable": f"《{name}》的来源不可用。请重新选择要分析的文件。"}


def turn_attachment(db, root, question, turn, metadata, allow_attachment_history=False):
    media = metadata.get("media_type", "text")
    if metadata.get("media_ref") and media in ("image", "file", "video"):
        with db.sessions() as s:
            revision = s.execute(sql("""
                SELECT e.revision FROM records e JOIN chat_messages m ON m.turn_id=:turn
                WHERE e.id=:evidence AND e.scope='owner' AND e.kind='evidence' AND e.status='active'
                  AND NOT (e.payload::jsonb ? 'attachment_file_removed')
                  AND m.role='user' AND m.media_ref=:reference AND m.type=:media
            """), {"turn": turn["id"], "evidence": turn["evidence_id"],
                   "reference": metadata["media_ref"], "media": media}).scalar_one_or_none()
        if revision is None:
            return {"unavailable": "来源不可用。请重新选择要分析的文件。"}
        result = attachment_context(root, metadata["media_ref"], media, question, source_id=turn["id"])
        result["_source_revisions"] = {turn["evidence_id"]: revision}
        return result
    if media not in ("text", "audio") or not allow_attachment_history:
        return None
    media_extensions = "|".join(sorted(s[1:] for s in MEDIA_SUFFIXES))
    named = re.search(rf"[^\s.]\.(?:xlsx|pdf|docx|txt|md|png|jpe?g|webp|{media_extensions})(?![a-z0-9])", question, re.I)
    media_query = re.search(
        r"(?:[这那该上]个?段?|刚才的?|上传的?|发的?|分析|转写|总结|解读|描述|看一下|听一下)"
        r"(?:视频|音频|录音|短片)|(?:视频|录音|音频|短片)(?:[里中]|的?内容|说了|讲了|的字幕)|"
        r"\b(?:this|that|the|my) (?:video|audio|recording)\b", question, re.I)
    explicit = named or media_query or re.search(
        r"附件|[这那该上]个?(?:份|张|本)?(?:文件|文档|表格?|图)|工作[表簿]|电子表格|"
        r"[文图]件[里中]|文档[里中]|表[里中]|(?:分析|总结|解读|描述|读取).{0,5}(?:文件|文档|表格|图片)|"
        r"\b(?:spreadsheet|workbook|attachment|this (?:file|image|document|table))\b", question, re.I)
    if not explicit:
        if re.search(r"联网|网上|搜索|上网", question):
            return None
        continuation = re.fullmatch(
            r"(?:那[么]?|所以|具体|再|请|帮我)*(?:为什么(?:会这样)?|怎么得出的|依据是什么|展开说说|"
            r"再解释一下|分析一下|总结一下|最[高低大小](?:的)?(?:是)?(?:哪(?:一)?(?:个|家|种)?"
            r"(?:月(?:份)?|年|季度|地区|机构|项|产品))|why|how so)[呢吗？?！!。\s]*", question.strip(), re.I)
        media_continuation = re.search(
            r"\d+\s*秒|\d{1,2}[:：]\d{2}|(?:当时|刚才|里面|他|她)?(?:说了什么|讲了什么)|"
            r"(?:请|再|帮我)?(?:转写|转文字|提取字幕|逐字稿)|(?:画面|字幕|音轨)(?:呢|里|中|上|是|有什么)",
            question)
        if not media_continuation and not continuation and not CONTINUATION.fullmatch(question.strip()) and not re.search(r"销量|销售额|合计|总计|平均值|最[高低大小]值", question):
            return None
    wanted = None
    if re.search(r"图片|照片|张图|幅图|this image", question, re.I):
        wanted = "image"
    elif re.search(r"文档|文件|表格?|工作簿|销量|销售额|spreadsheet|workbook|document", question, re.I):
        wanted = "file"
    suffixes = None
    if not named and media_query:
        wanted = None
        suffixes = VIDEO_SUFFIXES if re.search(r"视频|短片|video", question, re.I) else AUDIO_SUFFIXES
    elif not explicit and media_continuation:
        suffixes = MEDIA_SUFFIXES
    elif not named and wanted == "file" and re.search(r"文档|表格|工作簿|document|workbook", question, re.I):
        suffixes = {".xlsx", ".pdf", ".docx", ".txt", ".md"}
    options = {"session": metadata.get("session_id") or "legacy", "time": turn["created_at"],
               "current": turn["id"], "media": None if named else wanted, "limit": 32 if named else 1,
               "suffixes": r"\.(" + "|".join(sorted(x[1:] for x in suffixes)) + ")$" if suffixes else "",
               "source": None}
    previous = None
    expected = None
    with db.sessions() as s:
        if not explicit:
            # Call summaries have no conversational content. A hidden or failed
            # message still marks a possible topic change.
            previous = s.execute(sql("""
                SELECT id,revision,status,payload::jsonb AS data FROM records
                WHERE scope='owner' AND kind='turn' AND id<>:current AND created_at<=:time
                  AND status<>'call_summary'
                  AND payload::jsonb#>>'{model_route,provider}' IS DISTINCT FROM 'reminder_due'
                  AND coalesce(payload::jsonb->>'session_id','legacy')=:session
                ORDER BY created_at DESC,id DESC LIMIT 1
            """), options).mappings().first()
            if not previous or previous["status"] not in ("completed", "failed", "interrupted"):
                return None
            data = previous["data"]
            if data.get("hidden_roles") or data.get("retried_by"):
                return None
            route = data.get("model_route") or {}
            if previous["status"] == "completed" and route.get("attachment_source_turn_id"):
                options["source"] = route["attachment_source_turn_id"]
                expected = route.get("attachment_sha256")
            elif data.get("media_type") in ("file", "image", "video") and data.get("media_ref"):
                options["source"] = previous["id"]
            else:
                return None
        rows = s.execute(sql("""
            SELECT m.media_ref,m.type,r.id,r.revision,e.id AS evidence_id,e.revision AS evidence_revision,
                   e.payload::jsonb ? 'attachment_file_removed' AS removed,
                   r.payload::jsonb->'model_route'->>'attachment_sha256' AS digest
            FROM chat_messages m JOIN records r ON r.id=m.turn_id
            JOIN records e ON e.scope='owner' AND e.kind='evidence' AND e.id=r.payload::jsonb->>'evidence_id' AND e.status='active'
            WHERE m.session_id=:session AND m.role='user' AND m.type IN ('file','image','video')
              AND m.type=coalesce(CAST(:media AS text),m.type) AND r.id=coalesce(CAST(:source AS text),r.id)
              AND m.media_ref ~* :suffixes
              AND m.media_ref IS NOT NULL AND r.status IN ('completed','failed','interrupted') AND m.created_at<=:time
            ORDER BY m.created_at DESC,m.turn_id DESC LIMIT :limit
        """), options).mappings().all()
    if named:
        # The client sends the original filename in chat and a UUID-prefixed upload path.
        matches = []
        for row in rows:
            name = display_name(Path(row["media_ref"]).name)
            if re.search(r"(?<![a-z0-9_.-])" + re.escape(name) + r"(?![a-z0-9_.-])", question, re.I):
                matches.append((len(name), row))
        if not matches:
            return {"unavailable": "来源不可用，当前会话最近的附件中没有找到这个文件名。请确认名称或重新选择文件。"}
        row = max(matches, key=lambda match: match[0])[1]
    elif rows:
        row = rows[0]
    elif not explicit and media_continuation:
        return None
    else:
        return {"unavailable": "来源不可用，当前会话中没有可读取的对应附件。请重新选择要分析的文件。"}
    if row["removed"]:
        return {"unavailable": "来源不可用，原附件已删除。请重新选择要分析的文件。"}
    result = attachment_context(root, row["media_ref"], row["type"], question, source_id=row["id"],
                                expected_digest=expected or row["digest"],
                                previous_question=previous["data"]["text"] if previous else "")
    result["_source_revisions"] = {row["id"]: row["revision"], row["evidence_id"]: row["evidence_revision"]}
    if previous:
        result["_source_revisions"][previous["id"]] = previous["revision"]
    return result


def overview_request(question, name):
    if question.strip().casefold() == name.casefold():
        return True
    return bool(re.fullmatch(r"(?:请|可以|麻烦|能否|帮忙|帮我|给我|你)*(?:分析|总结|解读|概括|介绍|看看|看一下)"
                             r"(?:一下|下)?(?:我(?:刚刚?|之前)?上传的|刚才的|上面的|我发的|这|那|该|上)?"
                             r"(?:个|份|张|本)?(?:文档|表格?|工作[表簿]|文件|附件|Excel)?(?:的内容|内容)?"
                             r"(?:吗|么)?[？?！!。\s]*", question.strip(), re.IGNORECASE))


def direct_attachment_reply(question, attachment):
    if not attachment:
        return None
    if "unavailable" in attachment:
        return attachment["unavailable"]
    name = attachment["name"]
    if "status" in attachment:
        return f"已收到《{name}》的附件引用。{attachment['status']}。"
    if attachment.get("format") in ("video", "audio"):
        plain_file = question.strip().casefold() == name.casefold()
        if (plain_file and not attachment.get("image")) or re.fullmatch(
                r"(?:请|帮我|把|将|这段|这个|音频|视频|录音)*(?:转写|转文字|转成文字|逐字稿)[。？！?！\s]*", question):
            return f"《{name}》\n\n{attachment['overview']}"
    if attachment.get("format") == "xlsx" and overview_request(question, name):
        return f"《{name}》\n\n{attachment['overview']}"
    return None
