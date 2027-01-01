"""No network or model needed. Exercise both the local monitor and SEC's HTTP adapter."""
import json
from datetime import timedelta
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from monitor import Monitor, classify, _now
from user.secdesk.vendor.sec_tools import _http


class Sample:
    """A minimal catalogue with watchable companies and a controllable filing date."""
    def __init__(self):
        self.names = ["ALTO", "BIRK"] + [f"EX{n:02}" for n in range(48)]
        self.day = "2025-06-02"
        self.calls = []
        self.failure = None
        self.wait = None

    def clock(self):
        return self.day + "T23:59:59-04:00"

    def context(self, as_of):
        return dict(mode="offline", catalog="test", contract="sec_tools.v1", as_of=as_of)

    def __call__(self, name, args, *, context):
        self.calls.append((name, dict(args)))
        out = dict(**context, data={}, status="ok", coverage=dict(gaps=[], through=context["as_of"]))
        if name == "resolve_company":
            out["data"]["items"] = [
                dict(cik=str(9900001+i).zfill(10), ticker=ticker, name=ticker+" Systems")
                for i, ticker in enumerate(self.names)
                if args["query"] in (ticker, str(9900001+i).zfill(10), "AMBIGUOUS")]
            return out
        if name != "list_filings":
            raise AssertionError("Unexpected request " + name)
        if self.wait:
            self.wait[0].set()
            self.wait[1].wait(2)
        if self.failure == "offline":
            raise OSError("sensitive details")
        if self.failure == "rate":
            return dict(out, status="error", error=dict(code="RATE_LIMIT"))
        cik, = args["ciks"]
        day = "2025-03-03" if cik.endswith("1") else "2025-06-02"
        row = dict(form="S-4", accession=cik+"-25-000001", ciks=[cik], filing_date=day,
                   available_at=day+"T18:00:00-05:00", item_codes=[])
        out["data"]["items"] = [row] if args["start_date"] <= day <= args["end_date"] else []
        if self.failure == "partial":
            out.update(status="partial", coverage={"gaps": ["missing"]})
        if self.failure == "repeat":
            out["next_cursor"] = "stuck"
        return out


class MonitorTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.sample = Sample()
        block = patch("socket.socket.connect", side_effect=AssertionError("external access"))
        self.addCleanup(block.stop)
        block.start()
        self.open()

    def open(self):
        self.monitor = Monitor(self.root, "history", tools=self.sample, clock=self.sample.clock)
        self.addCleanup(self.monitor.close)
        self.monitor.start()

    def wait(self, monitor=None):
        service = monitor or self.monitor
        end = time.monotonic() + 4
        while time.monotonic() < end:
            status = service.state()
            if not status["busy"]:
                return status
            time.sleep(.01)
        self.fail("Monitor did not finish")

    def add(self, symbols="ALTO BIRK"):
        self.monitor.action(dict(action="add", symbols=symbols))
        return self.wait()

    def test_batch_fifty_companies_duplicate_and_remove(self):
        out = self.add(self.sample.names + ["ALTO", "0009900001"])
        self.assertEqual((len(out["companies"]), out["total"], out["added"]), (50, 50, 50))
        self.assertEqual(out["status"], "ok")
        self.assertEqual({name for name, _ in self.sample.calls}, {"resolve_company", "list_filings"})
        self.monitor.action({"action": "poll"})
        self.assertEqual(self.wait()["added"], 0)
        result = self.monitor.action(dict(action="remove", ciks=[r["cik"] for r in out["companies"]]))
        self.assertEqual((result["companies"], result["items"], result["status"]), ([], [], "idle"))

    def test_error_keeps_cached_filings_and_success_time(self):
        initial = self.add("alto，BIRK")
        for failure, status in (("offline", "error"), ("rate", "error"), ("partial", "partial"),
                                ("repeat", "partial")):
            self.sample.failure = failure
            self.monitor.action({"action": "poll"})
            stale = self.wait()
            self.assertEqual(stale["status"], status)
            self.assertTrue(stale["errors"])
            self.assertNotIn("sensitive", repr(stale))
            self.assertEqual(stale["last_success"], initial["last_success"])
            self.assertEqual(stale["items"], initial["items"])
        self.monitor.close()
        self.open()
        self.assertEqual(self.monitor.state()["items"], initial["items"])
        self.sample.failure = None
        self.monitor.action({"action": "poll"})
        self.assertEqual(self.wait()["errors"], [])

    def test_as_of_and_separate_storage(self):
        self.sample.day = "2025-03-03"
        self.assertEqual([r["ticker"] for r in self.add()["items"]], ["ALTO"])
        self.sample.day = "2025-06-02"
        self.monitor.action({"action": "poll"})
        latest = self.wait()
        self.assertEqual((latest["total"], latest["added"]), (2, 1))
        self.sample.day = "2025-03-03"
        self.assertEqual(self.monitor.state()["total"], 1)
        sec = Monitor(self.root, "sec", tools=self.sample, clock=self.sample.clock)
        self.addCleanup(sec.close)
        self.assertEqual(sec.state()["companies"], [])

    def test_interval_options_persistence_and_due_refresh(self):
        first = self.add("alto")
        self.assertIsNone(first["next_check"])
        for minutes in (15, 30, 60):
            out = self.monitor.action(dict(action="interval", minutes=minutes))
            self.assertEqual(out["minutes"], minutes)
            self.assertTrue(out["next_check"])
        self.monitor.close()
        self.open()
        self.assertEqual(self.monitor.state()["minutes"], 60)
        # Simulate a restart two hours later, without sleeping or enabling external access.
        self.monitor.close()
        self.sample.failure = "rate"
        with patch("monitor._now", return_value=_now()+timedelta(hours=2)):
            self.open()
            end = time.monotonic() + 2
            while self.monitor.state()["status"] != "error" and time.monotonic() < end:
                time.sleep(.01)
            self.assertEqual(self.monitor.state()["status"], "error")
            manual = self.monitor.action(dict(action="interval", minutes=0))
            self.assertIsNone(manual["next_check"])

    def test_removal_during_fetch_does_not_restore_company(self):
        entered, release = threading.Event(), threading.Event()
        self.sample.wait = entered, release
        self.monitor.action(dict(action="add", symbols="ALTO"))
        self.assertTrue(entered.wait(1))
        self.assertTrue(self.monitor.action(dict(action="poll"))["busy"])
        self.monitor.action(dict(action="remove", ciks=["0009900001"]))
        release.set()
        self.assertEqual(self.wait()["items"], [])
        self.assertEqual(sum(name == "list_filings" for name, _ in self.sample.calls), 1)

    def test_validation(self):
        added = self.monitor.action(dict(action="add", symbols="ALTO AMBIGUOUS UNKNOWN"))
        self.assertIn("UNKNOWN", added["message"])
        self.assertEqual(len(self.wait()["companies"]), 1)
        for invalid in (None, {}, dict(action="interval", minutes=True), dict(action="interval", minutes=1),
                        dict(action="add", symbols=[]), dict(action="remove", ciks=["ALTO"])):
            with self.assertRaises(ValueError):
                self.monitor.action(invalid)

    def test_multi_page_and_shared_issuer(self):
        """One filing can belong to both watched companies. Removing one must not erase it."""
        def catalogue(name, args, *, context):
            result = self.sample(name, args, context=context)
            if name == "list_filings":
                item, = result["data"]["items"]
                if "cursor" not in args:
                    result["next_cursor"] = "second"
                else:
                    item.update(ciks=["0009900002", "0009900003"], accession="0009900002-25-000100")
            return result
        watch = Monitor(self.root, "sec", tools=catalogue, clock=self.sample.clock)
        self.addCleanup(watch.close)
        self.sample.day = "2025-06-02"
        # The live scope is recent only. Give both test companies the June filing date.
        self.sample.names = ["UNUSED", "BIRK", "ALTO"]
        watch.action(dict(action="add", symbols="BIRK ALTO"))
        out = self.wait(watch)
        self.assertEqual((out["total"], out["added"], out["status"]), (3, 3, "ok"))
        remaining = watch.action(dict(action="remove", ciks=["0009900002"]))
        self.assertEqual(remaining["total"], 2)

    def test_filter_before_paging_includes_501st_and_shrinking_last_page(self):
        # Six SEC pages; only the oldest item (501st) is tagged. A refresh removes it.
        count = 501
        def directory(name, args, *, context):
            out = self.sample(name, args, context=context)
            if name == "list_filings":
                seed, = out["data"]["items"]
                start = int(args.get("cursor", 0))
                stop = min(start + args["page_size"], count)
                out["coverage"].update(total=count, offset=start)
                if stop < count:
                    out["next_cursor"] = str(stop)
                out["data"]["items"] = [dict(seed, accession=f"0009900002-25-{501-i:06}",
                    form="8-K" if i == 500 else "4", item_codes=["1.03"] if i == 500 else [])
                    for i in range(start, stop)]
            return out
        live = Monitor(self.root, "sec", tools=directory, clock=self.sample.clock)
        self.addCleanup(live.close)
        live.action(dict(action="add",symbols="BIRK"))
        first = self.wait(live)
        self.assertEqual((first["total"],first["matched"],first["pages"],len(first["items"])), (501,501,11,50))
        self.assertEqual(first["labels"],["破产线索"])
        calls = len(self.sample.calls)
        accs = [r["accession"] for i in range(1,12) for r in live.state(page=i)["items"]]
        self.assertEqual(accs, [f"0009900002-25-{n:06}" for n in range(501,0,-1)])
        hit = live.state(label="破产线索",page=7)
        self.assertEqual((hit["matched"],hit["page"],hit["items"][0]["accession"]), (1,1,accs[-1]))
        self.assertEqual(len(self.sample.calls),calls)
        count = 500
        live.action(dict(action="poll"))
        self.wait(live)
        self.assertEqual(live.state(page=11)["page"],10)
        self.assertEqual(live.state(label="破产线索")["items"],[])

    def test_recent_window_pruned_only_after_success(self):
        live = Monitor(self.root, "sec", tools=self.sample, clock=self.sample.clock)
        self.addCleanup(live.close)
        live.action(dict(action="add", symbols="BIRK"))
        self.assertEqual(self.wait(live)["total"], 1)
        self.sample.day = "2025-07-02"
        self.sample.failure = "offline"
        live.action(dict(action="poll"))
        self.assertEqual(self.wait(live)["total"], 1)
        self.sample.failure = None
        live.action(dict(action="poll"))
        self.assertEqual(self.wait(live)["total"], 0)

    def test_complete_snapshot_replaces_same_window_including_empty(self):
        # The clock never moves. One accession disappears, the other is corrected,
        # then the same complete directory becomes empty.
        stage = 0
        def catalogue(name, args, *, context):
            result = self.sample(name, args, context=context)
            if name == "list_filings":
                row, = result["data"]["items"]
                other = dict(row, accession="0009900002-25-000002")
                if stage == 0:
                    result["data"]["items"].append(other)
                elif stage == 1:
                    result["data"]["items"] = [dict(other, form="8-K", item_codes=["5.07"])]
                else:
                    result["status"] = "empty"
                    result["data"]["items"] = []
            return result

        live = Monitor(self.root, "sec", tools=catalogue, clock=self.sample.clock)
        self.addCleanup(live.close)
        live.action(dict(action="add", symbols="BIRK"))
        self.assertEqual(self.wait(live)["added"], 2)
        stage = 1
        live.action(dict(action="poll"))
        one = self.wait(live)
        self.assertEqual((one["total"], one["added"], one["status"]), (1, 0, "ok"))
        self.assertEqual(one["items"][0]["labels"], ["持有人表决线索"])
        self.assertIsNone(live.lookup("0009900002-25-000001"))
        stage = 2
        live.action(dict(action="poll"))
        empty = self.wait(live)
        self.assertEqual((empty["status"], empty["total"], empty["items"]), ("ok", 0, []))
        self.assertIsNone(live.lookup("0009900002-25-000002"))
        live.close()
        reopened = Monitor(self.root, "sec", tools=catalogue, clock=self.sample.clock)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.state()["total"], 0)
        self.assertEqual(len(reopened.state()["companies"]), 1)

    def test_incomplete_snapshots_do_not_clear_previous_filings(self):
        stage = "initial"
        def catalogue(name, args, *, context):
            result = self.sample(name, args, context=context)
            if name != "list_filings" or stage == "initial":
                return result
            row, = result["data"]["items"]
            result["data"]["items"] = []
            if stage == "missing_items":
                result["data"] = {}
            elif stage == "missing_pages":
                result["coverage"].update(total=3, offset=0)
            elif stage == "gap":
                result["coverage"]["gaps"] = ["archive"]
            elif stage == "partial":
                result["status"] = "partial"
            elif stage == "interrupted":
                if "cursor" in args:
                    raise OSError("offline")
                result["data"]["items"] = [dict(row, accession="0009900002-25-000003")]
                result["next_cursor"] = "second"
            return result

        live = Monitor(self.root, "sec", tools=catalogue, clock=self.sample.clock)
        self.addCleanup(live.close)
        live.action(dict(action="add", symbols="BIRK"))
        initial = self.wait(live)
        for stage in ("partial", "gap", "missing_items", "missing_pages", "interrupted"):
            with self.subTest(stage=stage):
                live.action(dict(action="poll"))
                out = self.wait(live)
                self.assertEqual(out["last_success"], initial["last_success"])
                self.assertIn(initial["items"][0], out["items"])
                self.assertIn(out["status"], {"partial", "error"})
                self.assertTrue(out["errors"])
        self.assertEqual((out["total"], out["added"]), (2, 1))
        stage = "recovered"
        live.action(dict(action="poll"))
        self.assertEqual(self.wait(live)["total"], 0)

    def test_shared_filing_survives_one_issuer_withdrawal(self):
        current = {"0009900002", "0009900003"}
        self.sample.names = ["UNUSED", "ALTO", "BIRK"]
        def catalogue(name, args, *, context):
            result = self.sample(name, args, context=context)
            if name == "list_filings":
                cik, = args["ciks"]
                row, = result["data"]["items"]
                row.update(ciks=["0009900002", "0009900003"], accession="0009900002-25-000100")
                if cik not in current:
                    result.update(status="empty", data=dict(items=[]))
            return result

        live = Monitor(self.root, "sec", tools=catalogue, clock=self.sample.clock)
        self.addCleanup(live.close)
        live.action(dict(action="add", symbols="ALTO BIRK"))
        self.assertEqual(self.wait(live)["total"], 1)
        current.remove("0009900002")
        live.action(dict(action="poll"))
        out = self.wait(live)
        self.assertEqual((out["total"], out["added"], out["items"][0]["ticker"]), (1, 0, "BIRK"))
        current.clear()
        live.action(dict(action="poll"))
        self.assertEqual(self.wait(live)["total"], 0)

    def test_classification_reasons(self):
        for document, expected in (
            (dict(form="S-4/A"), "并购线索"), (dict(title="Spin-off of unit"), "分拆线索"),
            (dict(form="8-K", item_codes=["1.03"]), "破产线索"),
            (dict(primary_description="Issuer tender offer"), "要约回购线索"),
            (dict(description="Share repurchase program"), "回购线索"),
            (dict(form="SC TO-T"), "要约收购线索"), (dict(description="Chapter 11"), "破产线索")):
            result = classify(document)
            self.assertEqual(result["labels"], [expected])
            self.assertTrue(result["reasons"])
        self.assertEqual(classify(dict(form="10-K")), dict(labels=[], reasons=[], tier="none"))

    def test_item_specificity_and_amendments(self):
        for code, tag in (("2.04", "债务偿付条件变化"), ("2.05", "退出或处置计划"),
                          ("3.01", "上市资格"), ("3.03", "持有人权利变动"), ("5.07", "持有人表决")):
            doc = dict(form="8-K/A", item_codes=f"{code},8.01,9.01")
            self.assertEqual(classify(doc, legacy=True)["tier"], "none")
            self.assertEqual(classify(doc), dict(labels=[tag + "线索"], tier="specific",
                                                 reasons=["8-K Item " + code]))
        # A registration by itself does not identify the underlying deal.
        self.assertEqual(classify({"form":"10-12B"})["labels"], ["证券注册线索"])
        self.assertEqual(classify({"form":"10-12B"}, legacy=True)["labels"], ["分拆线索"])

    def test_broad_items_are_prompts_not_confirmed_events(self):
        for codes in (["8.01"], ["7.01", "9.01"]):
            doc = dict(form="8-K", item_codes=codes)
            out = classify(doc)
            self.assertEqual(out["tier"], "review")
            self.assertEqual(len(out["labels"]), 1)
            self.assertTrue(out["labels"][0].endswith("待核"))
            self.assertTrue(all(c in out["reasons"][0] for c in codes))
            self.assertEqual(classify(doc, legacy=True)["labels"], [])
            specific = classify(dict(doc, primary_description="Update on proposed separation and distribution"))
            self.assertEqual((specific["tier"], specific["labels"]), ("specific", ["分拆线索"]))
        for doc in (dict(form="8-K"), dict(form="8-K", item_codes=["9.01"]),
                    dict(form="8-K", item_codes=["2.02", "9.01"]),
                    dict(form="10-K", item_codes=["5.07"]), dict(form="4")):
            self.assertEqual(classify(doc), dict(labels=[], reasons=[], tier="none"))

    def test_real_sec_catalogue_with_transport_replaced(self):
        def fake(url, agent):
            if url.endswith("company_tickers_exchange.json"):
                doc = dict(fields=["cik", "ticker", "name", "exchange"],
                           data=[[9900001, "ALTO", "Alto Systems", "Demo"]])
            elif url.endswith("CIK0009900001.json"):
                doc = dict(cik=9900001, name="Alto Systems", tickers=["ALTO"], filings=dict(recent=dict(
                    accessionNumber=["0009900001-25-000001"], form=["8-K"], filingDate=["2025-06-02"],
                    primaryDocument=["ex.htm"], items=["1.03"], acceptanceDateTime=["2025-06-02T16:30:00Z"])))
            else:
                raise AssertionError("Only index requests are allowed")
            return json.dumps(doc).encode(), ""

        config = {"SEC_USER_AGENT": "Demo local@example.com", "EVENTSCOPE_SEC_CACHE": str(self.root / "sec")}
        with patch.dict(os.environ, config), patch.object(_http, "request", fake), patch.object(_http.Client, "throttle"):
            live = Monitor(self.root, "sec", clock=self.sample.clock)
            self.addCleanup(live.close)
            live.action(dict(action="add", symbols="ALTO"))
            out = self.wait(live)
            self.assertEqual(out["status"], "ok")
            self.assertEqual(out["items"][0]["labels"], ["破产线索"])


if __name__ == "__main__":
    unittest.main()
