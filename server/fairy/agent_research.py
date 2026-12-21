"""Scheduled public-keyword reads. No chat history, model instructions or search snippets."""
import asyncio
import re
import unicodedata

from fastapi import HTTPException

from . import chat_search, initiative, link_fetch, web_search


def safe(topic):
    normalized = unicodedata.normalize('NFKC', topic)
    return bool(normalized == topic == topic.strip() and initiative.safe_topic_query(topic, 80)
                and re.fullmatch(r'[\w .+\-]+', topic) and re.search(r'[^\W\d_]', topic)
                and not (chat_search.PRIVATE.search(topic) or chat_search.MULTIPLE.search(topic)
                         or re.search('上面|上述|刚才|之前|这些|它们|前文|附件|截图|本机|删除|执行|发送|推送|帮我', topic)))


def valid(job):
    return bool(safe(job['goal']) and job['inputs']['name'] == job['goal']
                and job['inputs']['signature'] == web_search.search_url() and job['inputs']['signature'])


def passage(topic, page):
    """Prefer literal evidence, then match reordered words in one small passage."""
    terms = list(dict.fromkeys(topic.split()))
    if not terms or len(terms) > 12:
        return
    def pattern(word):
        return (r"(?<![a-z0-9_])" if word[0].isascii() and word[0].isalnum() else "") + re.escape(word) + (
            r"(?![a-z0-9_])" if word[-1].isascii() and word[-1].isalnum() else "")
    chunks = [" ".join(c.split()) for c in re.split(r"\n\s*\n", page[:30000])]
    for words in ([topic], terms):
        for chunk in chunks:
            starts = {}
            for m in re.finditer("|".join(map(pattern, sorted(words, key=len, reverse=True))), chunk, re.I):
                starts[m[0].casefold()] = m.start()
                left = min(starts.values())
                if len(starts) == len(words) and m.end()-left <= 160:
                    quote = chunk[max(0, left-40):m.end()+140]
                    if not chat_search.PRIVATE.search(quote):
                        return quote


async def lookup(topic, guard, note=None):
    if not guard():
        return 'changed', ''
    try:
        hits = await web_search.search(topic, browser=True)
    except (HTTPException, TimeoutError, OSError):
        return 'offline', ''
    excerpts, hosts = [], set()
    for hit in hits['results'][:4]:
        if not guard():
            return 'changed', ''
        try:
            url = hit['url']
            host = link_fetch.validate_url(url).hostname
        except (KeyError, TypeError, ValueError):
            continue
        if host in hosts:
            continue
        if note:
            note('source')
        try:
            page = await chat_search.source_text(hit)
        except (HTTPException, TimeoutError, OSError):
            continue
        if not page or not guard():
            continue
        quote = passage(topic, page)
        if not quote:
            continue
        excerpts.append(f'「{quote}」\n{url}')
        hosts.add(host)
        if len(hosts) == 2:
            break
    if not excerpts:
        return 'no_evidence', ''
    return 'done', '网页原文摘录，内容时效待核实。\n' + '\n'.join(excerpts)
