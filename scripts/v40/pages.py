"""Public-page blind scoring. Only the URL and goal go to the actual reader."""
import asyncio
import json
from pathlib import Path
import sys
import time

from fairy import web_search, web_skills


def normal(value):
    return " ".join(value.split()).casefold()


async def trial(item):
    url = item["url"]
    goal = web_skills.goal(item["query"], None, {}, False)
    response = await web_search.rendered_page(url=url, lesson=goal, visible=True, article=False, corrected=None) or {}
    return score(item, response)


def score(item, response):
    url = item["url"]
    goal = web_skills.goal(item["query"], None, {}, False)
    data = response.get('catalogue', {})
    checked = web_skills.evaluate(data, url, goal)
    rows = data.get("rows") or []
    found = 0
    if 'tables' in item:
        # Rebuild rows from the delivered card, never from the internal DOM proof.
        actual = [row for block in checked[1]["blocks"] if block["kind"] == "table"
                  for row in block["rows"][1:]] if checked else []
        expected = item["expected"]
        def same(index, row, reference):
            if len(reference) == 1:
                return row[0] == f"#{index}" and normal(row[1]) == normal(reference[0])
            if len(reference) < 2 or normal(row[0]) != normal(reference[0]):
                return False
            values = row[1].splitlines()
            return len(values)==len(reference)-1 and all(
                normal(a)==normal(b) or normal(a).endswith(" "+normal(b))
                for a,b in zip(values,reference[1:],strict=True))
        found = sum(same(i,r,e) for i,(r,e) in enumerate(zip(actual,expected),1))
        directed = {}
        if "target" in item:
            directed = dict(landed=bool(checked and checked[1]["destinations"]["source"] == item["target"]
                                        and data["recipe"][0] == "entry"))
        return dict(url=url, correct=found==len(actual)==len(expected) and directed.get("landed",True),
                    **directed, matched=found,
                    rows=len(actual), expected=len(expected), tables=item["tables"],
                    certified=bool(checked and "本页表格" in checked[0].splitlines()[0]),
                    complete=bool(checked and checked[2]), reason=response.get("diagnosis","unavailable"))
    if checked and checked[1]['destinations']['source'] == url:
        for name, value in item["expected"]:
            found += any(normal(r["label"]) == normal(name) and normal(value) in normal(r["detail"]) for r in rows)
    gate = next((k for k in ('blocked','redirected') if response.get(k)), None)
    reason = gate or (response.get("diagnosis") if response else "unavailable")
    if not checked and rows:
        reason = "unverified"
    return dict(url=url, correct=found == 2, matched=found, rows=len(rows), complete=bool(checked and checked[2]),
                reason=reason or "unknown", method=data.get("recipe"))


async def main():
    paired = sys.argv[1] == "--paired"
    if not paired:
        web_search._RUNTIME = Path(sys.argv[1])
    for line in sys.stdin:
        payload = json.loads(line)
        item = payload["item"] if paired else payload
        start = time.monotonic()
        try:
            result = score(item, payload["response"]) if paired else await trial(item)
        except Exception as error:
            result = dict(url=item['url'], correct=False, reason=type(error).__name__)
        print(json.dumps(dict(result, seconds=round(time.monotonic()-start, 2))), flush=True)


if __name__ == '__main__':
    asyncio.run(main())
