"""Synthetic evidence only. The route tests require the suite's disposable PostgreSQL."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fairy.home_compare import _compare, _verified, compare_routes


def hit(rid, quote, **extra):
    return (
        dict(
            id=rid,
            title="资料" + rid,
            version=1,
            revision=1,
            location="第 2 页 · 字符 1",
            quote=quote,
            sha256=rid,
        )
        | extra
    )


class ComparisonRules(unittest.TestCase):
    def test_negations_and_questions_cannot_supply_fields_or_values(self):
        hits = [
            hit(str(i), line)
            for i, line in enumerate(
                [
                    "项目A的预算：12万元。",
                    "项目A的预算是否为12万元。",
                    "项目A的预算：不确定。",
                    "项目A的负责人不是甲。",
                    "项目A的负责人不是乙。",
                    "项目A的预算还未确认。",
                ]
            )
        ]
        self.assertEqual(_compare("项目A", hits), [])

    def test_code_word_boundaries_survive_copy_detection(self):
        hits = []
        for rid, body in [
            ("a", "项目A的代号：AB C。"),
            ("b", "项目A的代号：ABC。"),
            ("c", "项目A的代号:  AB   C。"),
        ]:
            source = dict(text=body, version=1, title="资料", source_key=rid)
            hits.extend(_verified(source, [hit(rid, body)]))
        (group,) = _compare("项目A", hits)
        self.assertEqual(group["status"], "conflict")
        self.assertEqual(
            [(v["value"], len(v["sources"])) for v in group["values"]],
            [("AB C", 1), ("ABC", 1)],
        )

    def test_padded_sources_and_unit_spacing_preserve_visible_evidence(self):
        hits = []
        for rid, body in [
            ("a", "   项目A的预算：12 万元   "),
            ("b", "财务。项目A的预算：12万元。"),
        ]:
            source = dict(text=body, version=1, title="资料", source_key=rid)
            hits.extend(_verified(source, [hit(rid, body.strip())]))
        (group,) = _compare("项目A 预算", hits)
        self.assertEqual(group["status"], "agreement")
        self.assertEqual(
            group["values"][0]["sources"][0]["quote"], "项目A的预算：12 万元"
        )

    def test_only_whole_assertions_backed_by_the_current_source_survive(self):
        start = "甲" * 479 + "。"
        middle = "上期项目A的地点：南楼。项目A的预算：12万元。项目A的地点：北"
        body = start + middle + "楼。"
        part = hit("a", middle[2:], location="text · 字符 483")
        source = dict(text=body, version=1, title="原文", source_key="a")
        (checked,) = _verified(source, [part])
        self.assertEqual(checked["quote"], "项目A的预算：12万元。")
        self.assertEqual(list(_verified(source, [dict(part, version=2)])), [])
        self.assertEqual(
            list(_verified(source, [dict(part, quote="项目A的预算：假的")])), []
        )

    def test_url_aliases_and_transitive_copies_count_once(self):
        one = hit("a", "项目A的预算：12万元", url="https://example.test/report/")
        alias = hit("b", "公告。项目A的预算：12万元", url="https://EXAMPLE.test/report")
        reprint = hit("c", alias["quote"], sha256="b")
        for hits in ([one, alias, reprint], [reprint, one, alias]):
            self.assertEqual(_compare("项目A", hits), [])

    def test_dates_are_compared_without_rewriting_quotes(self):
        first = "项目Ａ 的 截止日：２０２６年１２月１６日"
        hits = [
            hit("a", "说明。" + first + "。附注。"),
            hit("b", "项目A的截止日: 2026/12/16"),
            hit("c", "项目A的截止日为2026-12-18。"),
        ]
        (group,) = _compare("项目A", hits)
        self.assertEqual(group["status"], "conflict")
        self.assertEqual(group["field"], "截止日")
        early, late = group["values"]
        self.assertEqual([early["value"], late["value"]], ["2026-12-16", "2026-12-18"])
        self.assertEqual({s["source_id"] for s in early["sources"]}, {"a", "b"})
        self.assertEqual(early["sources"][0]["quote"], first)
        self.assertEqual(_compare("项目A的截止日", hits[:2])[0]["status"], "agreement")
        self.assertEqual(_compare("项目A的预算", hits), [])

    def test_require_exact_subject_field_and_unambiguous_assertion(self):
        hits = [
            hit(str(i), sentence)
            for i, sentence in enumerate(
                [
                    "项目A的预算：12万元。",
                    "项目AB的预算：11万元。",
                    "项目B的预算：10万元。",
                    "去年项目A的预算：9万元。",
                    "项目A的试点预算：8万元。",
                    "项目A的预算：7万元？",
                    "项目A的预算：待定。",
                    "如果获批，项目A的预算：6万元。",
                    "项目A的预算是多少？",
                    "项目A的预算：5万元（仅一期）。",
                    "项目A的预算：4万元，尚未确认。",
                    "项目A的预算：12万元 项目B的预算：2万元。",
                    "项目A的预算：3万元或4万元。",
                    "项目A的预算：" + "一" * 200,
                    "项目A的成本：2万元。",
                    "预算：1万元。",
                ]
            )
        ]
        self.assertEqual(_compare("项目A", hits), [])
        self.assertEqual(_compare("资料", hits), [])
        self.assertEqual(_compare("项目C", hits), [])

    def test_a_single_document_cannot_corroborate_or_contradict_itself(self):
        one = hit("a", "项目A的负责人是甲。项目A的负责人是甲。")
        copy = hit("b", one["quote"], sha256="a")
        self.assertEqual(_compare("项目A", [one, one, copy]), [])
        other = hit("a", "项目A的负责人是乙。")
        self.assertEqual(_compare("项目A", [one, other]), [])
        (group,) = _compare(
            "项目A", [one, one, copy, hit("c", "记录。项目A的负责人：甲。")]
        )
        self.assertEqual(group["status"], "agreement")
        self.assertEqual(len(group["values"][0]["sources"]), 2)


class CompareRoutes(unittest.TestCase):
    def setUp(self):
        from fairy.store import Store
        from fastapi import FastAPI, Header, HTTPException
        from fastapi.testclient import TestClient
        from tests.db import postgres_url

        db = self.db = Store(postgres_url())
        self.addCleanup(db.engine.dispose)
        self.enterContext(patch("fairy.home.machine_id", return_value="test-host"))
        with db.tx() as s:
            db.add(
                s, "owner", "home_preferences", {"enabled": True, "host": "test-host"}
            )

        def owner(authorization: str = Header("")):
            if authorization != "owner":
                raise HTTPException(403)

        app = FastAPI()
        app.include_router(compare_routes(SimpleNamespace(db=db), owner))
        self.client = self.enterContext(
            TestClient(app, headers={"Authorization": "owner"})
        )

    def write(self, title, body, space="work", **options):
        from fairy import home_library

        with self.db.tx() as s:
            return home_library.put(self.db, s, title, body, space=space, **options)[
                "id"
            ]

    def read(self, query="项目A", space="work", **kwargs):
        return self.client.post(
            "/home/compare/" + space, json={"query": query}, **kwargs
        )

    def groups(self, **kwargs):
        response = self.read(**kwargs).raise_for_status()
        self.assertIn("no-store", response.headers["cache-control"])
        return response.json()["groups"]

    def test_citations_reprints_and_read_only(self):
        from fairy.store import Event, Record
        from sqlalchemy import func, select

        def counts():
            with self.db.sessions() as s:
                return [
                    s.scalar(select(func.count()).select_from(model))
                    for model in (Record, Event)
                ]

        text = "项目A的截止日：2026-12-16。项目A的负责人：甲。"
        self.write("通知", text)
        self.write("转载", text)
        self.write("排版副本", text.replace("：", ": "))
        self.assertEqual(self.groups(), [])
        body = "签到表。项目A的截止日：2026-12-18。项目A的负责人：甲。"
        rid = self.write(
            "纪要", body, segments=[{"label": "第 3 页", "start": 0, "end": len(body)}]
        )
        before = counts()
        groups = {g["field"]: g for g in self.groups()}
        self.assertEqual(counts(), before)
        self.assertEqual(groups["截止日"]["status"], "conflict")
        early, late = groups["截止日"]["values"]
        self.assertEqual(len(early["sources"]), 1)
        (source,) = late["sources"]
        self.assertEqual(
            source,
            {
                "source_id": rid,
                "title": "纪要",
                "version": 1,
                "revision": 1,
                "location": "第 3 页 · 字符 1",
                "quote": "项目A的截止日：2026-12-18",
            },
        )
        self.assertEqual(groups["负责人"]["status"], "agreement")
        self.assertEqual(len(groups["负责人"]["values"][0]["sources"]), 2)
        self.assertEqual(self.groups(query="项目A的工期"), [])
        self.assertEqual(self.groups(query="项目Z"), [])

    def test_shared_other_space_and_non_owner_records_are_excluded(self):
        from fairy import home_spaces
        from fairy.store import Record

        self.write("本地", "项目A的预算：12万元")
        other = self.write("共享", "项目A的预算：13万元", "life")
        foreign = self.write("其他范围", "项目A的预算：14万元")
        with self.db.tx() as s:
            home_spaces.grant(
                self.db,
                s,
                s.get(Record, other),
                "life",
                home_spaces.Grant(target="work", allow=True),
            )
            s.get(Record, foreign).scope = "other"
        for space in ["work", "research", "life"]:
            self.assertEqual(self.groups(space=space), [])
        self.assertEqual(
            self.client.post(
                "/home/compare/work", json={"query": "项目A", "shared": other}
            ).status_code,
            422,
        )

    def test_chunk_end_cannot_change_a_value(self):
        assertion = "项目A的地点：北楼会议室"
        self.write("甲", assertion)
        self.write("乙", "序" * (512 - len(assertion) + 1) + "。" + assertion)
        (group,) = self.groups()
        self.assertEqual(group["status"], "agreement")
        self.assertEqual(group["values"][0]["value"], "北楼会议室")

    def test_replacement_revocation_and_inflight_revision_change(self):
        from fairy import home_library
        from fairy.store import Record

        self.write("甲", "项目A的地点：北楼")
        self.write("乙", "项目A的地点：南楼")
        self.assertEqual(self.groups()[0]["status"], "conflict")
        current = self.write("乙", "修订。项目A的地点：北楼")
        groups = self.groups()
        self.assertNotIn("南楼", str(groups))
        self.assertEqual(groups[0]["status"], "agreement")
        self.assertEqual(
            sorted(x["version"] for x in groups[0]["values"][0]["sources"]), [1, 2]
        )
        search = home_library.search

        def during_search(*args, **kwargs):
            rows = search(*args, **kwargs)
            with self.db.tx() as writer:
                writer.get(Record, current).revision += 1
            return rows

        with patch.object(home_library, "search", during_search):
            self.assertEqual(self.groups(), [])
        self.assertEqual(len(self.groups()), 1)
        with self.db.tx() as s:
            home_library.revoke(s, s.get(Record, current))
        self.assertEqual(self.groups(), [])

    def test_owner_policy_home_and_parameter_boundaries(self):
        from fairy import home_spaces
        from fairy.store import Record
        from sqlalchemy import select

        self.assertEqual(self.read(headers={"Authorization": "guest"}).status_code, 403)
        self.assertEqual(self.read(space="all").status_code, 422)
        self.assertEqual(self.client.get("/home/compare/work").status_code, 405)
        self.assertEqual(self.client.post("/home/compare/work").status_code, 422)
        self.assertEqual(self.read(params={"query": "ignored"}).status_code, 422)
        self.assertEqual(
            self.client.post(
                "/home/compare/work", json={"query": "甲", "all": True}
            ).status_code,
            422,
        )
        for query in (
            "",
            "  ",
            "?",
            "_",
            "甲\0乙",
            "A\nB",
            "甲" * 121,
            "㍿" * 31,
            ["甲", "乙"],
        ):
            self.assertEqual(self.read(query).status_code, 422, query)
        self.assertEqual(self.read("甲" * 120).status_code, 200)
        with self.db.tx() as s:
            home_spaces.configure(
                self.db,
                s,
                "work",
                home_spaces.Policy(revision=0, goal="暂停", tools=[]),
            )
        self.assertEqual(self.read().status_code, 403)
        with self.db.tx() as s:
            s.scalar(
                select(Record).where(Record.kind == "home_preferences")
            ).status = "revoked"
        self.assertEqual(self.read(space="life").status_code, 409)
