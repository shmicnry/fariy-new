"""Pipe isolated Chrome --frames output through the normal decision and commit path."""
import asyncio
import json
import os
import sys
from uuid import uuid4
from unittest.mock import patch

from fairy import chat_search, web_search
from fairy.app import create_app
from fairy.browser_read import Visit
from tests.db import cleanup_schemas, postgres_url


class Fixture:
    transport = None

    async def public_search_keywords(self, topic):
        return "甲馆 乙厅 展览"


async def validate():
    assert os.environ["FAIRY_TEST_POSTGRES_URL"]
    service = create_app(postgres_url(),token="fixture").state.service
    os.environ["FAIRY_SEARXNG_PORT"] = "1"
    cases = {item['mode']: item for item in map(json.loads,sys.stdin)}
    for mode in ("stale", "stale", "learned", "blocked"):
        case = cases[mode]
        async def hits(query,*args,**kwargs):
            assert query=="甲馆 乙厅 展览 2027-04-02 价格",query
            return web_search.clean(dict(results=[{"url":case["url"]}]))

        async def page(**request):
            assert request["corrected"]==case["corrected"]
            if mode=="learned":
                assert request["methods"]==["parameter"]
            return case["out"]

        text="帮我查一下甲馆乙厅展览价格，2027年4月2日"
        turn=service.start_turn(text,str(uuid4()),owner_chat=True)
        visit=Visit(service,turn)
        with patch.object(web_search,'search',hits),patch.object(web_search,'rendered_page',page):
            answer, meta=await chat_search.chat_reply(text,None,turn["id"],service.db,Fixture(),None,visit=visit)
        saved=service.finish_turn(turn["id"],text=answer,metadata=meta,method_trial=visit.trial)
        assert saved['status']=='completed'
        receipt=saved['model_route']['decision']
        if mode=='blocked':
            assert 'restricted' in receipt['steps'] and '元' not in answer and 'https' not in answer
        else:
            assert '66元起' in answer and '9元' not in answer and case['corrected'] in answer,answer
            assert receipt['state']=='verified' and receipt['learned']==(mode=='learned')
        print(mode,receipt,answer.splitlines()[0])


if __name__ == '__main__':
    try:
        asyncio.run(validate())
    finally:
        cleanup_schemas()
