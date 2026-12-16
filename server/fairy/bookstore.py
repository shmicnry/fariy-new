"""An observed title is a lookup key, never authority to send data to a peer."""
import re

from fastapi import HTTPException

from . import embodiment, home, home_chat, home_library, home_spaces
from .store import view

_TITLE = re.compile(r"《([^《》\r\n]{1,80})》")
_EDITION = r"(?:[ ·（(]*(?:第?[一二三四五六七八九十0-9]+|修订|增补)版[）)]*)?"
_CHAPTER = re.compile(r"^第[一二三四五六七八九十百0-9]+[章节篇部][\s、·.：:]*[\w、，· ]{1,60}$")
_COMPARE = re.compile(r"(?:请|给我|帮我|把|比较|对比|整理)*(?:书店那本书|那本书|《[^《》]{1,80}》)(?:的)?(?:这)?两(?:个版本|版)(?:的)?目录(?:有何不同|差异|区别|有什么不同)?(?:整理成|做成|生成)?(?:一张)?(?:卡片)?(?:回去再看)?")
HOME_QUESTION = re.compile(r"(?:我家|家里|家中|书架|书目|我是不是已经|我有这本|我买过)")


def title(words):
    titles = list(dict.fromkeys(_TITLE.findall(words)))
    return titles[0].strip() if len(titles)==1 else None


def lookup(db, words, *, compare=False):
    key = title(words)
    if not key:
        return "还没核对出唯一的书名，请让我看清封面或告诉我书名。", {}
    with db.sessions() as s:
        try:
            prefs = home.check_enabled(s)
            policy = home_spaces.policy(s, "life")
            if not policy["chat_search"] or "read" not in prefs.activities:
                raise HTTPException(403)
        except HTTPException:
            return "查本机书目需要授权，请核对居家阅读和生活空间的对话检索权限。", {}
        matches = []
        for item in home_library.catalog(s, "life"):
            if re.fullmatch(r"(?:《"+re.escape(key)+"》|"+re.escape(key)+")"+_EDITION, item["title"]):
                row = home_library.require_source(s, item["id"], "life")
                matches.append(dict(id=row.id, revision=row.revision, title=item["title"],
                                    headings=[line.strip() for line in view(row)["text"][:12000].splitlines()
                                              if _CHAPTER.fullmatch(line.strip())][:50] if compare else []))
        refs = home_chat.SearchSources(matches, prefs.revision, policy, key, dict(gaps=[],ambiguous=False), None)
        if not matches:
            return (f"生活空间最近 100 条资料中没查到《{key}》同名记录，无法断定家中没有。"
                    "若要核对已配对的书目，可以在聊天里指定另一台 Mac 和书名。"), refs
        if not compare:
            return (f"生活空间中查到 {len(matches)} 条《{key}》同名资料，还不能确定是哪一版。请给我看封底的书号。"), refs
        if len(matches) != 2 or not all(m["headings"] for m in matches):
            return f"《{key}》有 {len(matches)} 条同名资料。还缺唯一可核对的两份目录，请补充或指定版本。", refs
        a, b = sorted(matches, key=lambda item: item["title"])

        def difference(left, right):
            unique = [x for x in left["headings"] if x not in right["headings"]]
            titles = "、".join(unique)[:380] or "未发现独有标题"
            return f"- 仅见于{left['title']}　{titles}"

        return (f"《{key}》目录对照\n\n{difference(a, b)}\n{difference(b, a)}\n\n"
                "仅比较生活空间两份资料开头各自能识别的前 50 个章节标题。"), refs


def compare(service,turn,text):
    phrase = re.sub(r"[。，！？?!\s]","",text)
    if not _COMPARE.fullmatch(phrase):
        return
    key = title(phrase)
    scene = None
    if not key:
        with service.db.sessions() as s:
            scenes = [r for r in s.scalars(embodiment._scenes("active").limit(40)) if title(view(r)["title"])]
            if len(scenes)==1:
                scene = scenes[0]
                key = title(view(scene)["title"])
    if not key:
        answer, refs = "请告诉我书名，或先在识海确认那次经历，再比较两版目录。", {}
    else:
        answer, refs = lookup(service.db, "《"+key+"》", compare=True)
        if scene is not None:
            refs[scene.id] = scene.revision
    return service.finish_turn(turn["id"], text=answer, snapshot=refs,
                               metadata=dict(provider="home",book_compare=True,cloud_used=False))
