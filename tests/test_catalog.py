"""SEC filing metadata is not a document download permit."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from monitor import Monitor
from user.secdesk.vendor.sec_tools import _catalog, _http, live


DAY = "2025-06-02"
AS_OF = DAY + "T23:59:59-04:00"
CIK = "0009900001"
XML = ["xslF345X06/form4.xml", "xsl144X01/primary_doc.xml"]


def columns(paths):
    return dict(accessionNumber=[f"{CIK}-25-{i:06}" for i in range(1, len(paths) + 1)],
                form=["4", "144"] + ["8-K"] * (len(paths) - 2),
                filingDate=[DAY] * len(paths), primaryDocument=paths)


class CompanyDirectory(unittest.TestCase):
    def test_inline_visibility_and_overrides(self):
        from user.secdesk.vendor.sec_tools._parse import content
        doc = dict(filename="notice.htm", document_id="notice")
        for hidden in ("display:none", "display : none", "VISIBILITY : hidden",
                       "display\t: nOnE ! important;display:block",
                       "color:red; visibility /*source*/ : hidden;"):
            with self.subTest(style=hidden):
                text = ('<body><div style="'+hidden+'"><p>Transaction terminated.</p></div>'
                        '<p style="--display:none">Transaction completed.</p>'
                        '<p style="display:none;display:block">Sale approved.</p>'
                        '<p style="content:&quot;;display:none;&quot;">Per share $120.</p></body>')
                out = content(doc, text.encode())
                self.assertEqual(out["parse_status"], "ok")
                self.assertEqual(out["passages"], ["Transaction completed.", "Sale approved.", "Per share $120."])

    def test_xml_directory_in_monitor_does_not_enable_document_fetch(self):
        def response(url, agent):
            self.assertTrue(url.endswith("CIK" + CIK + ".json"))
            data = dict(name="Alto Systems", cik=CIK, tickers=["ALTO"], filings=dict(recent=columns(XML)))
            return json.dumps(data).encode(), ""

        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {
            "SEC_USER_AGENT": "Demo local@example.com", "EVENTSCOPE_SEC_CACHE": root
        }), patch.object(_http, "request", response), patch.object(_http.Client, "throttle"):
            watch = Monitor(root, clock=lambda: AS_OF)
            try:
                watch.action({"action": "add", "symbols": [CIK]})
                until = time.monotonic() + 3
                while watch.state()["busy"] and time.monotonic() < until:
                    time.sleep(.01)
                result = watch.state()
                self.assertEqual(result["status"], "ok")
                self.assertCountEqual([row["primary_document"] for row in result["items"]], XML)
                for row in result["items"]:
                    path = row["primary_document"]
                    self.assertFalse(_http.allowed(row["index_url"].rsplit("/", 1)[0] + "/" + path))
                    with self.assertRaises(ValueError):
                        live._check("get_filing", dict(accession=row["accession"],
                                                       document_ids=[row["accession"] + "/" + path]))
            finally:
                watch.close()

    def test_other_subfolders_and_malformed_paths_are_rejected(self):
        invalid = ["other/file.xml", "xslF345X06/doc.htm", "xsl144X01/other/file.xml",
                   "xsl144X01/../file.xml", "xsl144X01/a..b.xml", "xsl144X01/%2e.xml",
                   "/xsl144X01/doc.xml", "xsl144X01/abc.xml?x=y", r"xsl144X01\abc.xml"]
        out = dict(status="ok", coverage={"gaps": []}, warnings=[])
        rows = _catalog.parse_columns(columns(XML + ["report.htm"] + invalid), {"name": "Alto Systems"},
                                      CIK, DAY, DAY, None, _catalog.moment(AS_OF), out)
        self.assertEqual([row["primary_document"] for row in rows], XML + ["report.htm"])
        self.assertEqual(out["status"], "partial")
        self.assertIn("metadata", out["coverage"]["gaps"])
