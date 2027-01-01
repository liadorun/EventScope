"""Exercise the desktop entry point with synthetic source bytes. All sockets are disabled."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import providers
from start import Workspace
from user.secdesk.vendor.sec_tools import _http


ROUTE = "/api/user-agent/v1"
ACC = "0000071359-25-000026"
CIK = ACC[:10]
EXHIBIT = ACC + "/details.htm"


def filings():
    """Fictional issuer, announcement and sales table, never retrieved from EDGAR."""
    base = f"/Archives/edgar/data/{int(CIK)}/{ACC.replace('-', '')}/"
    index = f"""<html><body><div>Accession No. {ACC}</div><div>Filing Date 2025-03-17</div>
       <table><tr><td>1</td><td>Press notice</td>
       <td><a href="{base}notice.htm">notice.htm</a></td><td>8-K</td></tr>
       <tr><td>2</td><td>Sales details</td>
       <td><a href="{base}details.htm">details.htm</a></td><td>EX-99.1</td></tr></table></body></html>"""
    recent = dict(accessionNumber=[ACC], form=["8-K"], filingDate=["2025-03-17"],
                  primaryDocument=["notice.htm"], reportDate=["2025-03-14"], items=["2.02,9.01"],
                  acceptanceDateTime=["2025-03-17T16:00:00.000Z"])
    return {
        "company_tickers_exchange.json": json.dumps(
            dict(fields=["cik", "name", "ticker", "exchange"],
                 data=[[int(CIK), "Paper Ginkgo Labs", "PGKL", "NYSE"]])),
        "CIK" + CIK + ".json": json.dumps(dict(cik=CIK, name="Paper Ginkgo Labs", tickers=["PGKL"],
                                              filings=dict(recent=recent))),
        ACC + "-index.htm": index,
        "notice.htm": "<html><body><p>Sales results appear in Exhibit 99.1.</p></body></html>",
        "details.htm": "<html><body><p>Shipment data</p><table><tr><td>Units shipped</td>"
                       "<td>987654</td></tr></table></body></html>",
    }


class LocalResearch(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="Local research ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.key = "offline-only-test-credential"
        self.files = filings()
        self.fetches = []
        for guard in (
            patch.dict(os.environ, {"EVENTSCOPE_SEC_REFRESH": "1"}),
            patch.object(providers, "_profile", None), patch.object(providers, "_ledger", None),
            patch.object(providers, "_daily", 0),
            patch("socket.getaddrinfo", side_effect=AssertionError("DNS disabled")),
            patch("socket.socket.connect", side_effect=AssertionError("sockets disabled")),
            patch.object(_http, "request", self.fake_sec),
            patch.object(_http.Client, "throttle", lambda *_: None),
        ):
            guard.start()
            self.addCleanup(guard.stop)
        transport = patch("research.client.http.client.HTTPSConnection")
        self.https = transport.start()
        self.addCleanup(transport.stop)
        self.request = self.https.return_value.request
        response = self.https.return_value.getresponse.return_value
        response.status = 200
        self.answers = ['{"tasks":[{"role":"review","task":"核对发货量"}]}',
                        "附件中列出发货量。", '{"query":"销售"}', "本期未披露订单增速。", "首期记录。",
                        "模拟研究结论：发货量为 987654 件。", '{"questions":[],"reason":"已核对发货量"}']
        response.read.side_effect = self._replies(["OK", json.dumps(dict(document_ids=[EXHIBIT])), *self.answers])
        self.trace = StringIO()
        for redirect in (redirect_stdout(self.trace), redirect_stderr(self.trace)):
            redirect.__enter__()
            self.addCleanup(redirect.__exit__, None, None, None)
        self.workspace = Workspace(self.root)
        self.addCleanup(lambda: self.workspace.close())

    def _replies(self, answers):
        return [json.dumps(dict(choices=[dict(message=dict(content=text))])).encode() for text in answers]

    def fake_sec(self, url, agent):
        self.assertIn(urlsplit(url).hostname, {"data.sec.gov", "www.sec.gov"})
        self.assertIn("desk@example.invalid", agent)
        self.assertNotIn(self.key, url + agent)
        filename = urlsplit(url).path.split("/")[-1]
        self.fetches.append(filename)
        return self.files[filename].encode(), ""

    def api(self, path, data=None, *, approved=False):
        result = self.workspace.handle(path, data, approved=approved, revision=self.workspace.revision)
        self.assertNotIn(self.key, json.dumps(result))
        return result

    def test_live_filing_restart_and_approval(self):
        initial = self.api("/api/settings")
        self.assertFalse(initial["has_key"])
        settings = self.api("/api/settings", dict(source="sec", mode="live", contact="desk@example.invalid",
                                                  provider="openai", model="offline-example", base_url="",
                                                  key=self.key, limit=9, action_limit=8))
        self.assertTrue(settings["has_key"])
        self.assertFalse(self.fetches)
        self.assertFalse(self.https.called)
        with self.assertRaises(ValueError):
            self.workspace.handle("/api/probe", {}, True, initial["revision"])
        with self.assertRaises(PermissionError):
            self.api("/api/probe", {})
        self.assertTrue(self.api("/api/probe", {}, approved=True)["ok"])
        self.assertEqual(self.request.call_count, 1)
        items = self.api(ROUTE, dict(action="search", company="PGKL", start_date="2025-03-14",
                                     end_date="2025-03-18"))
        self.assertTrue(items["ok"], items.get("message"))
        self.assertEqual(items["result"]["data"]["items"][0]["accession"], ACC)
        research = dict(action="research", accession=ACC, auto_documents=True)
        with self.assertRaises(PermissionError):
            self.api(ROUTE, research)
        self.assertEqual(self.request.call_count, 1)
        result = self.api(ROUTE, research, approved=True)
        self.assertTrue(result["ok"], (result.get("message"), self.trace.getvalue()))
        self.assertIn(EXHIBIT, result["selected_document_ids"])
        self.assertIn("details.htm", self.fetches)
        self.assertIn("Units shipped | 987654", result["document"]["passages"])
        self.assertIn("987654", result["report"]["body"])
        self.assertEqual(self.api("/state")["calls"], 9)
        self.assertEqual(self.request.call_count, 9)
        self.assertIn("987654", str(self.request.call_args_list[2].args[2]))
        for call in self.https.call_args_list:
            self.assertEqual(call.args[0], "api.openai.com")
        for call in self.request.call_args_list:
            method, path, body, headers = call.args
            self.assertEqual((method, path), ("POST", "/v1/chat/completions"))
            self.assertEqual(headers["Authorization"], "Bearer " + self.key)
            self.assertEqual(json.loads(body)["model"], "offline-example")
            self.assertNotIn("desk@example.invalid", body.decode())
            self.assertNotIn(self.key.encode(), body)
        self.workspace.close()
        self.workspace = Workspace(self.root)
        fresh = self.api("/api/settings")
        self.assertEqual((fresh["mode"], fresh["has_key"], fresh["calls"]), ("browse", False, 9))
        report_query = dict(action="report", report_id=result["record"]["report_id"])
        reopened = self.api(ROUTE, report_query)
        self.assertTrue(reopened["ok"], reopened.get("message"))
        self.assertEqual(reopened["report"]["body"], result["report"]["body"])
        self.assertFalse(self.api(ROUTE, dict(action="chat", text="未授权的测试提问"), approved=True)["ok"])
        self.assertEqual(self.request.call_count, 9)
        with self.assertRaises(PermissionError):
            self.api("/api/probe", {}, approved=True)
        with self.assertRaises(ValueError):
            self.api("/api/settings", dict(mode="live"))
        self.api("/api/settings", dict(mode="live", key=self.key))
        saved = self.api(ROUTE, report_query)
        self.assertEqual(saved["report"]["body"], result["report"]["body"])
        with self.assertRaises(ValueError):
            self.api("/api/probe", {}, approved=True)
        self.assertEqual(self.request.call_count, 9)
        self.workspace.close()
        self.assertNotIn(self.key, self.trace.getvalue())
        for file in self.root.rglob("*"):
            if file.is_file():
                self.assertNotIn(self.key.encode(), file.read_bytes(), file.name)

    def test_open_monitor_filing_after_locator_expiry(self):
        import time
        import sqlite3
        from contextlib import closing
        self.api("/api/settings", dict(source="sec",mode="browse",contact="desk@example.invalid"))
        self.workspace.watch._clock = lambda: "2025-03-18T17:00:00-04:00"
        self.api("/api/monitor", dict(action="add",symbols="PGKL"))
        for _ in range(200):
            result = self.api("/api/monitor")
            if not result["busy"]:
                break
            time.sleep(.01)
        self.assertEqual(result["items"][0]["accession"],ACC)
        self.workspace.close()
        with closing(sqlite3.connect(self.root/"sec_cache"/"edgar-v1.sqlite3")) as db, db:
            db.execute("UPDATE filings SET saved=0")
        self.workspace = Workspace(self.root)
        self.fetches.clear()
        data = self.api(ROUTE, dict(action="filing",accession=ACC))["result"]["data"]
        self.assertIn("CIK"+CIK+".json",self.fetches)
        self.assertIn("Exhibit 99.1",data["contents"][0]["passages"][0])
        self.assertEqual(self.api("/state")["calls"],0)
        self.assertFalse(self.https.called)

    def _tracked_candidate(self):
        self.api("/api/settings", dict(source="sec", mode="live", contact="desk@example.invalid",
                                       provider="openai", model="offline-example", base_url="", key=self.key,
                                       limit=20, action_limit=8))
        self.api("/api/probe", {}, approved=True)
        self.api(ROUTE, dict(action="search", company="PGKL", start_date="2025-03-14", end_date="2025-03-18"))
        first = self.api(ROUTE, dict(action="research", accession=ACC, auto_documents=True), approved=True)
        self.assertTrue(first["ok"])
        self.assertEqual(self.request.call_count, 9)
        self.rid, self.body = first["record"]["report_id"], first["report"]["body"]
        self.event = first["event"]["event_id"]
        self.api(ROUTE, dict(action="track", event_id=self.event, report_id=self.rid, from_start=True))
        self.second = CIK + "-25-000027"
        self.catalog = "CIK" + CIK + ".json"
        self.files[self.second + "-index.htm"] = (self.files[ACC + "-index.htm"]
            .replace(ACC, self.second).replace(ACC.replace("-", ""), self.second.replace("-", ""))
            .replace("2025-03-17", "2025-03-18"))
        self._list([ACC, self.second])
        self.assertEqual(self._poll()["candidates"][0]["accession"], self.second)

    def _list(self, accessions):
        data = json.loads(filings()[self.catalog])
        cols = data["filings"]["recent"]
        for key, values in cols.items():
            cols[key] = [a if key == "accessionNumber" else values[0].replace("2025-03-17",
                         "2025-03-17" if a == ACC else "2025-03-18") for a in accessions]
        self.files[self.catalog] = json.dumps(data)

    def _poll(self):
        before = self.request.call_count
        self.api(ROUTE, dict(action="poll"))
        view = self.api(ROUTE, dict(action="event", event_id=self.event))
        self.assertTrue(view["ok"])
        self.assertEqual(before, self.request.call_count)
        self.assertNotIn("issuer_inventory", view["updates"])
        return view

    def _compared_candidate(self):
        # Simulate elapsed time between operations without sleeping for the RPM window.
        clock = patch.object(providers, "time")
        time = clock.start()
        self.addCleanup(clock.stop)
        time.time.return_value = 1750000000
        self._tracked_candidate()
        pair = dict(event_id=self.event, accessions=[self.second])
        response = self.https.return_value.getresponse.return_value
        response.getheader.return_value = ""
        answer = dict(items=[dict(accession=self.second, relation="uncertain", reason="仅供核对")])
        response.read.side_effect = self._replies([json.dumps(answer)])
        compared = self.api(ROUTE, dict(action="compare", bind_confirmation=True, **pair), approved=True)
        self.assertTrue(compared["ok"], compared.get("message"))
        self.assertEqual(self.request.call_count, 10)
        time.time.return_value += 65
        return dict(action="attach", expected_comparison=compared["items"][0]["comparison_id"], **pair), response

    def test_resume_after_401_reuses_successes_and_charges_only_new_attempts(self):
        attach, response = self._compared_candidate()
        partial = self._replies(self.answers[:2])
        def expire_key(*args):
            body = partial.pop(0)
            if not partial:
                response.status = 401
            return body
        response.read.side_effect = expire_key
        failed = self.api(ROUTE, attach, approved=True)
        self.assertIn("密钥", failed["warning"])
        self.assertEqual(len(failed["timeline"]), 1)
        self.assertEqual(self.request.call_count, 13)  # two successes, one denial, immediate stop
        self.assertEqual(self.api("/state")["calls"], 13)
        self.workspace.close()
        self.workspace = Workspace(self.root)
        replacement = "offline-replacement-credential"
        self.api("/api/settings", dict(mode="live", key=replacement, limit=13))
        response.status = 200
        response.read.side_effect = self._replies(self.answers[2:])
        retry = dict(action="resume", event_id=self.event)
        with self.assertRaises(PermissionError):
            self.api(ROUTE, retry)
        limited = self.api(ROUTE, retry, approved=True)
        self.assertEqual(len(limited["timeline"]), 1)
        self.assertTrue(limited.get("warning"))
        self.assertEqual(self.request.call_count, 13)  # a new key cannot reset daily charges
        self.api("/api/settings", dict(limit=20))
        resumed = self.api(ROUTE, retry, approved=True)
        self.assertEqual(len(resumed["timeline"]), 2, resumed.get("warning"))
        self.assertEqual(resumed["timeline"][0]["report_id"], self.rid)
        self.assertEqual(self.request.call_count, 18)
        self.assertEqual(self.api("/state")["calls"], 18)
        for call in self.request.call_args_list[13:]:
            self.assertEqual(call.args[3]["Authorization"], "Bearer " + replacement)
        receipts = list(self.root.rglob("interrupted-*.json"))
        self.assertEqual(len(receipts), 1)
        self.assertEqual(json.loads(receipts[0].read_text())["result"]["usage"][0]["status"], "HTTP 401")
        for file in self.root.rglob("*"):
            if file.is_file():
                self.assertNotIn(replacement.encode(), file.read_bytes(), file.name)

    def test_changed_model_or_provider_requires_original_profile_to_resume(self):
        attach, response = self._compared_candidate()
        retry = dict(action="resume", event_id=self.event)
        for provider, model, action in [("openai", "other-model", attach),
                                        ("deepseek", "offline-example", retry)]:
            self.api("/api/settings", dict(provider=provider, model=model, base_url="", key="offline-other"))
            blocked = self.api(ROUTE, action, approved=True)
            self.assertEqual(len(blocked["timeline"]), 1)
            self.assertEqual(blocked["timeline"][0]["report_id"], self.rid)
            for term in ("OpenAI", "offline-example", "切回", "设置"):
                self.assertIn(term, blocked["warning"])
            self.assertEqual(self.request.call_count, 10)
        self.api("/api/settings", dict(provider="openai", model="offline-example", base_url="", key=self.key))
        response.read.side_effect = self._replies(self.answers)
        resumed = self.api(ROUTE, retry, approved=True)
        self.assertEqual(len(resumed["timeline"]), 2, resumed.get("warning"))
        self.assertEqual(resumed["timeline"][0]["report_id"], self.rid)
        self.assertEqual(self.request.call_count, 17)

    def test_live_candidate_missing_restored_without_changing_old_research(self):
        self._tracked_candidate()
        pair = dict(event_id=self.event, accessions=[self.second])
        self._list([ACC])
        missing = self._poll()["candidates"][0]["directory_missing_since"]
        self.assertEqual(self._poll()["candidates"][0]["directory_missing_since"], missing)
        for operation in ("compare", "attach"):
            blocked = self.api(ROUTE, dict(action=operation, **pair), approved=True)
            self.assertFalse(blocked["ok"])
            self.assertIn("目录未列出", blocked["message"])
        self.assertEqual(self.request.call_count, 9)
        self.workspace.close()
        self.workspace = Workspace(self.root)
        self.assertEqual(self._poll()["candidates"][0]["directory_missing_since"], missing)
        self._list([])
        empty = self._poll()
        self.assertEqual(empty["updates"]["coverage"]["unlisted_reports"], [ACC])
        self.assertEqual(empty["timeline"][0]["report_id"], self.rid)
        self.assertEqual(self.api(ROUTE, dict(action="report", report_id=self.rid))["report"]["body"], self.body)
        self._list([ACC, self.second])
        restored = self._poll()
        self.assertFalse(restored["updates"]["coverage"]["unlisted_reports"])
        self.assertEqual(len(restored["candidates"]), 1)
        self.assertNotIn("directory_missing_since", restored["candidates"][0])
        self.assertEqual(self.request.call_count, 9)
        self.api("/api/settings", dict(mode="live", key=self.key))
        answer = dict(items=[dict(accession=self.second, relation="uncertain", reason="仅供重新核对")])
        result = dict(choices=[dict(message=dict(content=json.dumps(answer)))])
        self.https.return_value.getresponse.return_value.read.side_effect = [json.dumps(result).encode()]
        compared = self.api(ROUTE, dict(action="compare", **pair), approved=True)
        self.assertTrue(compared["ok"], compared.get("message"))
        self.assertEqual(compared["items"][0]["accession"], self.second)
        self.assertEqual(self.request.call_count, 10)
        self._list([ACC])
        missing_again = self._poll()["candidates"][0]
        self.assertTrue(missing_again["directory_missing_since"])
        self.assertNotIn("assessment", missing_again)

    def test_incomplete_catalog_never_removes_or_restores_candidate(self):
        self._tracked_candidate()
        self._list([ACC, "malformed"])
        partial = self._poll()
        self.assertEqual(partial["updates"]["status"], "partial")
        self.assertNotIn("directory_missing_since", partial["candidates"][0])
        self._list([])
        missing = self._poll()["candidates"][0]["directory_missing_since"]
        for files in ([ACC, self.second, "malformed"], None):
            if files:
                self._list(files)
            else:
                self.files[self.catalog] = "{}"
            incomplete = self._poll()
            self.assertIn(incomplete["updates"]["status"], ("partial", "error"))
            self.assertEqual(incomplete["candidates"][0]["directory_missing_since"], missing)
            self.assertEqual(incomplete["updates"]["coverage"]["unlisted_reports"], [ACC])
        self.assertEqual(self.request.call_count, 9)

    def test_full_issuer_scan_requires_all_pages_before_flagging_missing(self):
        self._tracked_candidate()
        live = self.workspace.host._live
        original = live.api
        accessions = [CIK + "-25-" + str(i) for i in range(100000, 100101)]
        self._list([ACC, *accessions])
        # A good final page cannot override a gap on the first page.
        def incomplete(name, args, *, context):
            result = original(name, args, context=context)
            if name == "list_filings" and result.get("next_cursor"):
                result["status"] = "partial"
                result["coverage"]["gaps"].append("archive")
            return result
        with patch.object(live, "api", incomplete):
            first = self._poll()
            self.assertEqual(first["updates"]["status"], "partial")
            self.assertFalse(any(c.get("directory_missing_since") for c in first["candidates"]))
        complete = self._poll()
        self.assertEqual(complete["updates"]["status"], "ok")
        self.assertEqual(len(complete["candidates"]), 102)
        missing = [c["accession"] for c in complete["candidates"] if c.get("directory_missing_since")]
        self.assertEqual(missing, [self.second])
        self.assertEqual(self.request.call_count, 9)
