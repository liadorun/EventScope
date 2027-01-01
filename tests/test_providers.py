"""Offline tests of the actual model transport, including both research channels."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import providers as p
from eventscope.service_models import clients
from research.client import ModelError, Settings


class ProviderTests(TestCase):
    secret = "example-credential-for-unit-test"

    def setUp(self):
        tmp = TemporaryDirectory()
        self.root = Path(tmp.name)
        self.addCleanup(tmp.cleanup)
        for guard in (
            patch.object(p, "_profile", None), patch.object(p, "_ledger", None),
            patch.object(p, "_daily", 0),
            patch("socket.socket.connect", side_effect=AssertionError("offline only")),
            patch("socket.getaddrinfo", side_effect=AssertionError("offline only")),
        ):
            guard.start()
            self.addCleanup(guard.stop)
        mock = patch("research.client.http.client.HTTPSConnection")
        self.http = mock.start()
        self.addCleanup(mock.stop)
        self.conn = self.http.return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        self.response.read.return_value = self.reply("OK")
        p.set_budget(self.root, 20)

    @staticmethod
    def reply(text):
        return json.dumps({"choices": [{"message": {"content": text}}]}).encode()

    def test_provider_payload_and_probe(self):
        for provider, url, host, path in (
            ("deepseek", "", "api.deepseek.com", "/chat/completions"),
            ("openai", "", "api.openai.com", "/v1/chat/completions"),
            ("custom", "https://gateway.example.org:8443/tool/chat/completions",
             "gateway.example.org", "/tool/chat/completions"),
        ):
            p.configure(provider, "named-model", url, 5)
            result = p.probe(self.secret)
            self.assertEqual(self.http.call_args.args[0], host)
            method, target, body, headers = self.conn.request.call_args.args
            self.assertEqual((method, target), ("POST", path))
            self.assertEqual(headers["Authorization"], "Bearer " + self.secret)
            payload = json.loads(body)
            self.assertNotIn(self.secret, str(payload) + str(result))
            self.assertEqual("thinking" in payload, provider == "deepseek")
            self.assertEqual("max_completion_tokens" in payload, provider == "openai")
            self.assertEqual("max_tokens" in payload, provider != "openai")
            if provider == "custom":
                self.assertEqual(self.http.call_args.kwargs["port"], 8443)
        self.assertEqual(p.usage()["calls"], 3)

    def test_denied_endpoints(self):
        with self.assertRaises(ValueError):
            clients(self.root, "sec", self.secret, 20)
        with self.assertRaises(ValueError):
            p.probe(self.secret)
        for target in ("http://host.example", "https://id@host.example", "https://host.example?q=1",
                       "https://host.example#v1", "https://127.0.0.1", "https://localhost",
                       "https://host.local", "https://host.example:99999", "https://10.0.0.1"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                p.configure("custom", "chat", target, 8)
        with self.assertRaises(ValueError):
            p.configure("openai", "chat", "https://gateway.example.org", 8)
        with patch("socket.getaddrinfo", return_value=[(None, None, None, "", ("127.0.0.1", 443))]):
            with self.assertRaises(OSError):
                p.public_connection(("host.example", 443), 1)
        self.http.assert_not_called()

    def test_retry_charges_both_limits(self):
        p.configure("deepseek", "deepseek-flash", "", 2)
        self.response.status = 503
        self.response.getheader.return_value = "1"
        with patch("research.client.time.sleep"), p.action():
            ask, _, count = clients(self.root, "sec", self.secret, 20)
            with self.assertRaises(ModelError):
                ask([])
            with self.assertRaises(ModelError):
                ask([])
        self.assertEqual(count(), 2)
        self.assertEqual(self.conn.request.call_count, 2)

    def test_budget_survives_restart_and_rolls_over(self):
        p.configure("deepseek", "deepseek-flash", "", 1)
        p.set_budget(self.root, 2)
        ask, _, count = clients(self.root, "sec", self.secret, 2)
        with self.assertRaises(ValueError):
            ask([])
        with p.action():
            self.assertEqual(ask([]), "OK")
            with p.action(), self.assertRaises(ModelError):
                ask([])
        p.probe(self.secret)
        p.set_budget(self.root, 2)
        self.assertEqual(count(), 2)
        with self.assertRaises(ValueError):
            p.probe(self.secret)
        with patch("providers._day", return_value="2099-01-01"):
            self.assertEqual(count(), 0)
            with p.action():
                self.assertEqual(ask([]), "OK")
            self.assertEqual(count(), 1)
        self.assertEqual(self.conn.request.call_count, 3)

    def test_stale_key_never_reaches_new_destination(self):
        p.configure("openai", "model", "", 10)
        profile = p.current()
        ask, _, _ = clients(self.root, "sec", self.secret, 20)
        p.configure("deepseek", "model", "", 10)
        with p.action(), self.assertRaises(ValueError):
            ask([])
        with self.assertRaises(ModelError):
            Settings(profile.base_url, profile.model, self.secret, profile=profile)
        self.http.assert_not_called()

    def test_failure_is_charged_once_without_secret(self):
        p.configure("openai", "model", "", 10)
        self.response.status = 401
        with self.assertRaises(ValueError) as caught:
            p.probe(self.secret)
        self.assertNotIn(self.secret, str(caught.exception))
        self.response.status = 200
        self.response.read.return_value = self.reply(self.secret)
        with self.assertRaises(ValueError) as caught:
            p.probe(self.secret)
        self.assertNotIn(self.secret, str(caught.exception))
        self.assertEqual(p.usage()["calls"], 2)
        self.assertEqual(self.conn.request.call_count, 2)
        self.assertNotIn(self.secret.encode(), next(self.root.glob("*.sqlite3")).read_bytes())

    def test_approved_action_covers_ui_and_report(self):
        p.configure("openai", "sample-model", "", 8)
        doc = dict(id="sample", stream="test", ticker="DEMO", display_name="示例",
                   source="https://example.org/sample", available_at="2025-04-02T16:00:00-04:00",
                   seq=1, split="dev", kind="filing",
                   passages=["Holders will receive a cash payment of $25 per share."])
        ask, bridge, count = clients(self.root, "sec", self.secret, 20)
        self.response.read.side_effect = [self.reply(t) for t in [
            "页面回复", '{"tasks":[{"role":"review","task":"核查交易条件"}]}',
            "数据", '{"query":"合并"}', "案例", "复盘", "初稿", '{"questions":[]}']]
        with p.action():
            self.assertEqual(ask([{"role": "user", "content": "test"}]), "页面回复")
            report = bridge.run([doc], previous_frames=[])["report"]
            self.assertEqual(report["event_research"]["body"], "初稿")
            self.assertEqual(report["delivery"]["status"], "unreviewed")
            self.assertIn("missing_opinion", [g["reason"] for g in report["delivery"]["gaps"]])
            with self.assertRaises(ModelError):
                ask([])
        self.assertEqual(count(), 8)
        self.assertEqual(self.conn.request.call_count, 8)
        for request in self.conn.request.call_args_list:
            payload = json.loads(request.args[2])
            self.assertEqual(payload["model"], "sample-model")
            self.assertNotIn(self.secret, str(payload))
        for item in self.root.rglob("*"):
            if item.is_file():
                self.assertNotIn(self.secret.encode(), item.read_bytes())

    def test_unsubstantiated_review_remains_visible(self):
        from user.research import public_report
        doc = dict(id="sample", stream="test", ticker="DEMO", display_name="示例",
                   source="https://example.org/sample", available_at="2025-04-02T16:00:00-04:00",
                   seq=1, split="dev", kind="filing",
                   passages=["Holders will receive a cash payment of $25 per share."])
        p.configure("openai", "sample-model", "", 7)
        _, bridge, count = clients(self.root, "sec", self.secret, 20)
        self.response.read.side_effect = [self.reply(t) for t in [
            '{"tasks":[{"role":"review","task":"核查交易条件"}]}',
            "数据", '{"query":"合并"}', "案例", "复盘", "初稿",
            '{"questions":[],"reason":"已核实","review_evidence":"matched"}']]
        with p.action():
            frame = bridge.run([doc], previous_frames=[])
        result = public_report(frame)
        self.assertEqual(result["body"], "初稿")
        self.assertEqual(result["delivery"]["review_evidence"], "missing")
        self.assertIn("缺少审稿任务回执", result["delivery"]["caveat"])
        self.assertIn("缺少可核对的原文引句", result["delivery"]["caveat"])
        self.assertEqual(count(), 7)
