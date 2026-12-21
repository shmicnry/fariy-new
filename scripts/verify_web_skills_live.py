"""Opt-in development probe. No production data, saved profiles, or supplier adapters."""
import argparse
import asyncio
from datetime import date, timedelta
from pathlib import Path
import json
import os

from fairy import web_search, web_skills

SAMPLES = [
    ("https://kyfw.12306.cn/otn/leftTicket/init","合肥 金寨 高铁票", True),
    ("https://books.toscrape.com/","Books",True),
    ("https://quotes.toscrape.com/","Quotes",False),
    ("https://news.ycombinator.com/","Hacker News",False),
    ("https://www.python.org/downloads/","Python",False),
    ("https://docs.python.org/3/library/index.html","Python",False),
    ("https://www.rfc-editor.org/rfc-index.html","RFC",False),
    ("https://nodejs.org/api/","Node.js",False),
    ("https://www.postgresql.org/docs/","PostgreSQL",False),
    ("https://www.w3.org/TR/","W3C",False),
    ("https://www.djangoproject.com/download/","Django",False),
    ("https://www.sqlite.org/download.html","SQLite",False),
]


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live",action="store_true",required=True)
    parser.add_argument("--rail-only",action="store_true")
    args = parser.parse_args()
    web_search._RUNTIME = Path(os.environ["FAIRY_TEST_BROWSER"])
    for i,(url,terms,price) in enumerate(SAMPLES[:1] if args.rail_only else SAMPLES):
        day = date.today()+timedelta(days=1) if i==0 else None
        task = web_skills.goal(terms,day,{},price)
        data = await web_search.rendered_page(url=url,lesson=task,visible=True,article=False,corrected=None)
        data = data or {}
        sample=data.get("catalogue") or {}
        checked=web_skills.evaluate(sample,url,task)
        status = ("complete" if checked[2] else "partial") if checked else ("restricted" if data.get("blocked")
                  else "redirect" if data.get("redirected") else "no trusted rows")
        print(json.dumps(dict(site=url.split("/")[2],state=status,shape=sample.get("recipe"),
                        count=len(sample.get("rows",[])),total=sample.get("total"),
                        links=sum(bool(s) for s in checked[1]["destinations"]["items"]) if checked else 0,
                        first=checked[1]["blocks"][1]["rows"][1][0][:50] if checked else ""),
                         ensure_ascii=False),flush=True)


if __name__ == "__main__":
    asyncio.run(main())
