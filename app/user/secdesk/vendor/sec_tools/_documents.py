"""Stable SEC file identities and verbatim excerpts; no investment classifications."""
import re
import os
from copy import deepcopy
from email.utils import parsedate_to_datetime
from ._catalog import moment, day_end, note
from ._http import Problem
from ._market import complete_metadata
from ._parse import parse_index, content

READABLE = (".htm", ".html", ".txt")


def _original(client, url, row, limit):
    data, modified, _ = client.fetch(url, 3600)
    if modified:
        try:
            t = parsedate_to_datetime(modified)
            # Do not attach a later replacement to a filing's first version.
            if t > limit or t > day_end(row["filing_date"]):
                raise Problem("LATER_VERSION", "文件时间较晚，无法核实其首期版本。")
        except (TypeError, ValueError, OverflowError):
            raise Problem("BAD_VERSION", "SEC 文件版本时间无法核对。")
    return data


def directory(client, row, limit):
    link = row["index_url"]
    try:
        body = _original(client, link, row, limit)
    except Problem as e:
        if e.code != "SEC_HTTP_404" or not link.endswith(".htm"):
            raise
        link += "l"
        body = _original(client, link, row, limit)
        row["index_url"] = link
    return parse_index(body, row["accession"], row["filing_date"], row["ciks"])


def read_parts(client, row, requested, limit, out, *, search_exhibits=False):
    row = deepcopy(row)
    issues, found, missing = [], [], []
    try:
        docs = directory(client, row, limit)
    except Problem as exc:
        note(out, "directory", str(exc))
        issues.append(exc.info())
        docs = []
    if not row.get("primary_document"):
        forms = {name.upper() for name in row.get("forms") or [row["form"]]}
        main = next((d for d in docs if d["doc_type"].upper() in forms), None)
        if not main:
            raise Problem("NO_PRIMARY", "尚无法从 SEC 确认此申报主文，请查看原目录或稍后再试。", True)
        row["primary_document"] = main["filename"]
        client.remember([row])
    primary = row["accession"] + "/" + row["primary_document"]
    lookup = {d["document_id"]: d for d in docs}
    wanted = requested if requested is not None else [primary]
    if search_exhibits:
        extra = [d["document_id"] for d in docs
                 if d["doc_type"].upper().startswith("EX-99") and d["filename"].lower().endswith(READABLE)
                 and d["document_id"] != primary]
        wanted = wanted + extra[:3]
        if len(extra) > 3:
            note(out, "exhibit_limit", "每份申报仅扩展检索前三份可读 EX-99。")
            out["coverage"]["files_skipped"] += len(extra)-3
    if primary not in lookup:
        note(out, "primary_directory", "无法从目录确认主文件，仍可读取列出的附件。")
    for key in wanted:
        try:
            doc = lookup.get(key)
            if not doc:
                raise Problem("NOT_LISTED", "指定文件未在本申报目录中找到。")
            if not doc["filename"].lower().endswith(READABLE) or doc["filename"] == row["accession"]+".txt":
                raise Problem("UNSUPPORTED_FORMAT", "仅解析单件 HTML、纯文本，不解析整包或二进制文件。")
            data = _original(client, doc["url"], row, limit)
            part = content(doc, data)
            found.append(part)
            doc["availability"] = "available"
            if part["parse_status"] == "partial":
                note(out, "documents", "存在文本截断、编码异常或分件大小差异。")
        except Problem as exc:
            missing.append(key)
            note(out, "documents", str(exc))
            issues.append(dict(exc.info(), document_id=key))
    result = dict(filing=row, documents=docs, contents=found, missing_documents=missing)
    if issues:
        out["coverage"].setdefault("issues", []).extend(issues)
    return result


def get_filing(client, args, limit, out):
    acc = args["accession"]
    row = client.known(acc)
    if not row or row["accession"] != acc or moment(row["available_at"]) > limit:
        raise Problem("NOT_AVAILABLE", "请在当前时点通过公司目录或主题检索取得可见申报号。")
    if not row.get("primary_document"):
        row = complete_metadata(client, row, limit)
    out["coverage"]["scope"] = "sec_selected_documents"
    out["data"] = read_parts(client, row, args.get("document_ids"), limit, out)


def normalized(value):
    return re.sub(r"[\s\-\u00ad‐‑‒–—―−]+", "", value.casefold())


def excerpt(line, term):
    if len(line) <= 340:
        return line
    # Map normalized positions back to the exact passage, including intervening hyphens.
    start = normalized(line).find(term)
    pos = 0
    left = 0
    for i, ch in enumerate(line):
        if pos <= start:
            left = i
        pos += len(normalized(ch))
        if pos >= start+len(term):
            return line[max(0,left-60):max(i+1,left+260)]
    return line


def search(client, args, rows, limit, out):
    more = os.getenv("EVENTSCOPE_SEC_SEARCH_EX99") == "1"
    terms = [(s, normalized(s)) for s in [args["event_hint"]] + args.get("terms", []) if normalized(s)]
    if not terms and not args.get("item_codes"):
        raise Problem("BAD_REQUEST", "检索表达不能为空。")
    cov = out["coverage"]
    cov.update(scope="selected_filings_primary_plus_ex99" if more else "selected_filings_primary",
               indexed=len(rows), text_checked=0, files_skipped=0, attachments_checked=0,
               text_scope="primary_and_up_to_3_html_text_ex99" if more else "primary_only")
    hits = []
    for number, row in enumerate(rows):
        matches = []
        if number < 12:
            record = read_parts(client, row, None, limit, out, search_exhibits=more)
            cov["files_skipped"] += len(record["missing_documents"])
            for part in record["contents"]:
                cov["text_checked"] += 1
                if part["document_id"] != row["accession"]+"/"+row["primary_document"]:
                    cov["attachments_checked"] += 1
                seen = set()
                for i, line in enumerate(part["passages"]):
                    value = normalized(line)
                    for original, key in terms:
                        if key not in seen and key in value:
                            matches.append(dict(field="body", term=original,
                                                document_id=part["document_id"], index=i,
                                                excerpt=excerpt(line, key)))
                            seen.add(key)
                    if len(seen) == len(terms):
                        break
        else:
            cov["files_skipped"] += 1
            note(out, "search_limit", "仅取最新 12 份申报的文本，请缩小日期范围后补查。")
        for code in row["item_codes"]:
            if code in args.get("item_codes", []):
                matches.append(dict(field="item_code", term=code))
        if matches:
            hits.append(dict(row, matches=matches))
    return hits

