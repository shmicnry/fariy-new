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


async def lookup(topic, guard):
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
        page = await chat_search.source_text(hit)
        if not page or not guard():
            continue
        text = ' '.join(page.split())
        match = re.search(re.escape(topic), text, re.I)
        if not match:
            continue
        quote = text[max(0, match.start()-40):match.end()+140]
        if chat_search.PRIVATE.search(quote):
            continue
        excerpts.append(f'「{quote}」\n{url}')
        hosts.add(host)
        if len(hosts) == 2:
            break
    if not excerpts:
        return 'no_evidence', ''
    return 'done', '网页原文摘录，内容时效待核实。\n' + '\n'.join(excerpts)
