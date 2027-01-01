"""From a clean, offline workspace through four releases and a restart."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from start import Workspace, PAID
import providers


class FirstRun(unittest.TestCase):
    def setUp(self):
        root=TemporaryDirectory(prefix="示例工作区 ")
        self.addCleanup(root.cleanup)
        self.root=Path(root.name)
        for guard in (patch.dict(os.environ,{}), patch.object(providers,"_ledger",None),
                      patch.object(providers,"_profile",None), patch.object(providers,"_daily",0),
                      patch("socket.getaddrinfo",side_effect=AssertionError("No DNS")),
                      patch("socket.socket.connect",side_effect=AssertionError("No connections"))):
            guard.start()
            self.addCleanup(guard.stop)
        self.w=Workspace(self.root)
        self.addCleanup(lambda:self.w.close())

    def request(self, action, **kw):
        result=self.w.handle("/api/user-agent/v1",dict(action=action,**kw),revision=self.w.revision)
        self.assertTrue(result["ok"],result.get("message"))
        return result

    def advance(self, **change):
        current = self.w.handle("/state")["as_of"]
        return self.w.handle("/api/clock",dict(expected_as_of=current, **change),revision=self.w.revision)

    def test_paginated_monitor_read_and_validation(self):
        from urllib.parse import urlencode
        self.assertEqual(self.w.handle("/api/monitor?page=3")["page"],1)
        query = urlencode(dict(page=1,label="持有人表决线索"))
        out = self.w.handle("/api/monitor?"+query)
        self.assertEqual((out["label"],out["matched"],out["page_size"]),("持有人表决线索",0,50))
        for arg in ("page=-1","page=0","page=1.2","page=1&page=2","x=1","label="+"a"*65):
            with self.assertRaises(ValueError):
                self.w.handle("/api/monitor?"+arg)
        self.assertEqual(self.w.handle("/state")["calls"],0)

    def test_read_while_research_waits_and_recover_on_error(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        self.w.handle("/api/monitor",dict(action="add", symbols="ALTO"),revision=self.w.revision)
        with self.w.watch._condition:
            self.assertTrue(self.w.watch._condition.wait_for(lambda: not self.w.watch.state()["busy"],timeout=3))
        saved = self.w.handle("/state")
        self.assertFalse(saved["processing"])
        def delay(data):
            entered.set()
            if not release.wait(8):
                raise TimeoutError("reader waited for writer")
            if fail:
                raise ValueError("模拟中断")
            return original(data)
        original = self.w.host.submit
        with ThreadPoolExecutor(max_workers=3) as pool, patch.object(self.w.host,"submit",side_effect=delay):
            for fail in (True, False):
                entered, release = Event(), Event()
                listing = self.w.handle("/api/monitor")["items"]
                job = pool.submit(self.request, "research", accession=listing[0]["accession"])
                try:
                    self.assertTrue(entered.wait(2))
                    for path in ("/api/monitor?page=1", "/state", "/api/settings"):
                        out = pool.submit(self.w.handle,path).result(timeout=2)
                        self.assertFalse(release.is_set())
                        if path.startswith("/api/monitor"):
                            self.assertEqual(out["items"],listing)
                        elif path == "/state":
                            self.assertTrue(out["processing"])
                            self.assertEqual(out["records"],saved["records"])
                        else:
                            self.assertEqual(out["calls"],0)
                            self.assertTrue(out["processing"])
                    # Never execute a queued authorization or swap profile while a writer is active.
                    with self.assertRaisesRegex(ValueError,"本次未执行"):
                        self.w.handle("/api/settings",dict(limit=72),revision=self.w.revision)
                finally:
                    release.set()
                if fail:
                    with self.assertRaisesRegex(ValueError,"模拟中断"):
                        job.result(timeout=3)
                else:
                    job.result(timeout=3)
                after = self.w.handle("/state")
                self.assertFalse(after["processing"])
                self.assertEqual(len(after["records"]),int(not fail))
                self.assertEqual(after["calls"],0)

    def test_two_tabs_cannot_advance_from_one_date_twice(self):
        before = self.w.handle("/state")["as_of"]
        second = self.advance(next=True)["as_of"]
        self.assertGreater(second,before)
        for old in (dict(expected_as_of=before,next=True),dict(expected_as_of=before,as_of=self.w.dates[-1]),
                    dict(next=True)):
            with self.assertRaisesRegex(ValueError,"未推进"):
                self.w.handle("/api/clock",old,revision=self.w.revision)
            self.assertEqual(self.w.handle("/state")["as_of"],second)
        self.assertEqual(self.advance(as_of=self.w.dates[2])["as_of"][:10], self.w.dates[2])

    def test_personal_note_revision_survives_restart_and_clear(self):
        listing = self.request("search",company="ALTO")["result"]["data"]["items"]
        first = self.request("research",accession=listing[0]["accession"])["record"]
        rid = first["report_id"]
        stale = dict(action="decision",report_id=rid,conclusion="保留意见",
                     expected_conclusion_revision=first["conclusion_revision"])
        self.request(**stale)
        self.w.close()
        self.w=Workspace(self.root)
        for invalid in (0, True, "1", None):
            reply = self.w.handle("/api/user-agent/v1",dict(stale,conclusion="覆盖",
                                  expected_conclusion_revision=invalid),revision=self.w.revision)
            self.assertFalse(reply["ok"])
            self.assertIn("未保存", reply["message"])
        current = self.request("report",report_id=rid)["record"]
        self.assertEqual((current["conclusion"],current["conclusion_revision"]),("保留意见",1))
        self.advance(next=True)
        self.request("decision",report_id=rid,conclusion="",expected_conclusion_revision=1)
        reply = self.w.handle("/api/user-agent/v1",stale,revision=self.w.revision)
        self.assertFalse(reply["ok"])
        final = self.request("report",report_id=rid)["record"]
        self.assertEqual((final["conclusion"],final["conclusion_revision"]),("",2))
        self.assertEqual(self.w.handle("/state")["calls"],0)

    def test_backfill_links_the_prior_edition_without_implicit_recheck(self):
        initial = self.request("search", company="ALTO")["result"]["data"]["items"][0]["accession"]
        first = self.request("research", accession=initial)["record"]
        event = first["event_id"]
        self.request("track", event_id=event, report_id=first["report_id"], from_start=True)
        preview = self.request("watch_question", event_id=event, text="交割条件变了吗？")
        self.request("confirm", proposal_id=preview["proposal_id"])
        self.advance(as_of=self.w.dates[2])
        self.request("poll")
        found = self.request("event", event_id=event)["candidates"]
        earlier, later = [r["accession"] for r in sorted(found, key=lambda r: r["filing_date"])]
        before = self.request("attach", event_id=event, accessions=[later])["event"]["latest_report_id"]
        [old] = self.request("report", report_id=before)["personal_research"]
        self.assertTrue(old["answer"])
        with patch("user.timeline.Timeline.question", side_effect=AssertionError("no implicit follow-up")):
            result = self.request("attach", event_id=event, accessions=[earlier])
        [early, late] = result["personal_research"]
        self.assertEqual([early["status"], late["status"]], ["awaiting_confirmation"]*2)
        current = self.request("report", report_id=late["parent_id"])
        self.assertEqual(current["previous_editions"][0]["report_id"], before)
        self.assertNotIn("answer", current["personal_research"][0])
        answer = self.request("retry_inquiry", report_id=early["parent_id"], inquiry_id=early["inquiry_id"])
        [done] = answer["personal_research"]
        self.assertEqual(self.request("report", report_id=done["report_id"])["visible_sources"], [initial, earlier])
        self.assertEqual(self.request("report", report_id=before)["personal_research"], [old])
        self.assertEqual(self.w.handle("/state")["calls"], 0)

    def pending_review(self):
        row = self.request("search", company="ALTO")["result"]["data"]["items"][0]
        report = self.request("research", accession=row["accession"])
        event = report["event"]["event_id"]
        self.request("track", event_id=event, report_id=report["record"]["report_id"], from_start=True)
        self.advance(next=True)
        self.request("poll")
        candidate = self.request("event", event_id=event)["candidates"][0]
        pair = dict(event_id=event, accessions=[candidate["accession"]])
        review = self.request("compare", bind_confirmation=True, **pair)["items"][0]
        return pair, candidate, review["comparison_id"]

    def expect_stale(self, pair, comparison):
        out = self.w.handle("/api/user-agent/v1",
                            dict(action="attach", expected_comparison=comparison, **pair),
                            revision=self.w.revision)
        self.assertFalse(out["ok"])
        self.assertIn("重新核对关联", out["message"])
        self.assertEqual(len(self.w.handle("/state")["records"]), 1)

    def test_relisted_candidate_needs_fresh_confirmation(self):
        from user.timeline import _reconcile_directory
        from user.storage import workspace
        pair, candidate, previous = self.pending_review()
        host = self.w.host
        session = host._session()
        key = workspace(session.user_id, session.context, session.replay)
        now = session.context["as_of"]
        with host.store.edit(key, now) as state:
            event = state["events"][pair["event_id"]]
            for rows in ([], [candidate]):
                _reconcile_directory(event, dict(since=event["initial_at"], rows=rows), now)
        self.expect_stale(pair, previous)
        current = self.request("compare", bind_confirmation=True, **pair)["items"][0]["comparison_id"]
        self.assertNotEqual(current, previous)
        self.expect_stale(pair, previous)
        self.assertEqual(len(self.request("attach", expected_comparison=current, **pair)["timeline"]), 2)
        self.assertEqual(self.w.handle("/state")["calls"], 0)

    def test_changed_original_stops_before_research(self):
        from user.timeline import Timeline
        pair, _, previous = self.pending_review()
        original = Timeline._document
        def replacement(*args):
            doc = original(*args)
            doc["passages"][0] += "（原文已更新）"
            return doc
        with patch.object(Timeline, "_document", replacement), patch.object(
            Timeline, "_run", side_effect=AssertionError("不得发起研究")
        ):
            self.expect_stale(pair, previous)
        self.assertEqual(self.w.handle("/state")["calls"], 0)

    def test_four_releases(self):
        self.assertEqual(self.w.handle("/state")["records"],[])
        self.assertEqual(self.w.handle("/state")["as_of"][:10],"2025-03-03")
        rows=self.request("search",company="ALTO")["result"]["data"]["items"]
        self.assertEqual(len(rows),1)
        r=self.request("research",accession=rows[0]["accession"])
        self.assertIn("签约，尚未交割", r["report"]["body"])
        self.assertNotIn("补交资料",r["report"]["body"])
        event=r["event"]["event_id"]
        rid=r["record"]["report_id"]
        self.request("track",event_id=event,report_id=rid,from_start=True)
        for i,word in enumerate(("监管等待期延长","股东已批准","交易已完成"),1):
            self.advance(next=True)
            self.assertEqual(self.request("poll")["result"]["added"],1)
            self.assertEqual(self.request("poll")["result"]["added"],0)
            detail=self.request("event",event_id=event)
            self.assertEqual(len(detail["timeline"]),i)
            self.assertEqual(len(detail["candidates"]),1)
            acc=detail["candidates"][0]["accession"]
            self.request("compare",event_id=event,accessions=[acc],auto_documents=True)
            self.assertEqual(len(self.w.handle("/state")["records"]),i)
            out=self.request("attach",event_id=event,accessions=[acc])
            latest=out["event"]["latest_report_id"]
            body=self.request("report",report_id=latest)["report"]["body"]
            self.assertIn(word,body)
            self.assertEqual(self.w.handle("/state")["calls"],0)
        self.w.close()
        self.w=Workspace(self.root)
        self.assertEqual(len(self.w.handle("/state")["records"]),4)
        self.assertFalse(self.w.handle("/state")["can_advance"])
        self.assertEqual(self.request("report",report_id=rid)["report"]["body"],r["report"]["body"])
        with self.assertRaises(ValueError):
            self.advance(as_of="2025-03-03")

    def test_no_automatic_charges_or_key_reuse(self):
        settings=dict(source="sec",mode="live",contact="user@example.org",model="chat-test",
                      key="mock-credential-for-local-tests")
        self.w.change(settings)
        before=self.w.revision
        for action in PAID:
            with self.subTest(action=action),self.assertRaises(PermissionError):
                self.w.handle("/api/user-agent/v1",dict(action=action),revision=before)
        self.assertEqual(self.w.handle("/state")["calls"],0)
        for change in [dict(provider="openai",base_url=""),dict(model="chat-next"),
                       dict(provider="custom",base_url="https://service.example.org/v1")]:
            with self.assertRaises(ValueError):
                self.w.change(change)
        self.assertEqual(self.w.revision,before)
        self.w.change(dict(mode="browse"))
        self.assertFalse(self.w.public()["has_key"])
        self.assertEqual(self.w.key,"")
        with self.assertRaises(ValueError):
            self.w.change(dict(mode="live"))
        self.assertNotIn("key",json.loads(self.w.file.read_text(encoding="utf8")))
        self.assertNotIn(settings["key"],self.w.file.read_text(encoding="utf8"))
