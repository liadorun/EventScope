"""Company and submission lookups, filtered by Eastern filing date and caller clock."""
import re
from datetime import datetime, date, time
from zoneinfo import ZoneInfo
from ._http import Problem

NY = ZoneInfo("America/New_York")
MAPPING = "https://www.sec.gov/files/company_tickers_exchange.json"
SUBMISSIONS = "https://data.sec.gov/submissions/"
ACC = re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}")
CIK = re.compile(r"[0-9]{10}")
# SEC lists some XML filings under a single stylesheet directory. This is
# catalogue metadata only. Document retrieval still requires an indexed file.
_XSL_XML = re.compile(r"xsl[A-Za-z0-9_-]+/[A-Za-z0-9_][A-Za-z0-9._-]*\.[xX][mM][lL]")


def moment(s):
    t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("timezone")
    return t


def day_end(d):
    return datetime.combine(date.fromisoformat(d), time(23, 59, 59), NY)


def note(out, code, message):
    if code not in out["coverage"]["gaps"]:
        out["coverage"]["gaps"].append(code)
    if message not in out["warnings"]:
        out["warnings"].append(message)
    out["status"] = "partial"


def narrowing(out, fetched):
    prev = moment(out["coverage"]["through"])
    out["coverage"]["through"] = min(prev, fetched).astimezone(NY).isoformat(timespec="seconds")


def company_json(client, cik):
    d, stamp = client.json(SUBMISSIONS + "CIK" + cik + ".json", 45)
    if not d.get("name") or str(d.get("cik", "")).zfill(10) != cik:
        raise Problem("WRONG_COMPANY", "SEC 主体与请求不匹配。")
    return d, stamp


def resolve(client, args, out):
    key = args["query"].strip().casefold()
    exchange = args.get("exchange", "").strip().casefold()
    out["coverage"]["scope"] = "current_sec_company_map"
    if re.fullmatch(r"(?:cik\s*)?[0-9]{1,10}", key):
        cik = re.sub("[^0-9]", "", key).zfill(10)
        try:
            d, stamp = company_json(client, cik)
        except Problem as e:
            if e.code == "SEC_HTTP_404":
                return []
            raise
        narrowing(out, stamp)
        stocks, venues = d.get("tickers") or [], d.get("exchanges") or []
        candidates = [(s, venues[i] if i < len(venues) else None) for i, s in enumerate(stocks)]
        candidates = [(s, v) for s, v in candidates if not exchange or (v or "").casefold() == exchange]
        if exchange and not candidates:
            return []
        t, v = candidates[0] if len(candidates) == 1 else (None, None)
        return [dict(cik=cik, name=d["name"], ticker=t, exchange=v, sic=d.get("sic"),
                     tickers=[a for a, b in candidates], mapping_basis="SEC submissions CIK")]
    raw, stamp = client.json(MAPPING, 21600)
    narrowing(out, stamp)
    if not raw.get("data") or not {"cik","name","ticker","exchange"}.issubset(raw["fields"]):
        raise Problem("BAD_MAPPING", "SEC 公司映射格式异常。")
    hits = {}
    fmt = lambda x: re.sub(r"[\s.,'-]+", "", x.casefold())
    for values in raw["data"]:
        r = dict(zip(raw["fields"], values))
        ticker, title, venue = r["ticker"] or "", r["name"] or "", r["exchange"] or ""
        if exchange and exchange != venue.casefold():
            continue
        if key == ticker.casefold():
            rank = 0
        elif key == title.casefold():
            rank = 1
        elif key in title.casefold() or (fmt(key) and fmt(key) in fmt(title)):
            rank = 2
        else:
            continue
        cik = str(r["cik"]).zfill(10)
        if not CIK.fullmatch(cik) or not title:
            raise Problem("BAD_MAPPING", "SEC 公司映射缺少主体或 CIK。")
        hits.setdefault(rank, {})[(cik, ticker, venue)] = dict(
            cik=cik, name=title, ticker=ticker or None, exchange=venue or None, sic=None,
            mapping_basis="SEC company_tickers_exchange")
    return list(hits[min(hits)].values()) if hits else []


def filing_clock(day, value):
    accepted = None
    if value:
        try:
            accepted = moment(value).astimezone(NY)
        except (ValueError, TypeError, AttributeError):
            pass
    if accepted and accepted.date().isoformat() == day:
        return (accepted.isoformat(), accepted.isoformat(),
                "SEC Submissions 已列入，同日 Accepted 美东时间，非精确首发秒")
    if accepted and accepted > day_end(day):
        raise Problem("BAD_TIME", "SEC 接收时间晚于申报日。")
    return (accepted.isoformat() if accepted else None, day_end(day).isoformat(),
            "SEC 仅有申报日或跨日接收，美东申报日日终")


def parse_columns(columns, issuer, cik, start, end, forms, limit, out):
    keys = ("accessionNumber", "form", "filingDate", "primaryDocument")
    if not all(isinstance(columns.get(k), list) for k in keys):
        raise Problem("BAD_COLUMNS", "申报列不完整。")
    n = len(columns["filingDate"])
    if any(len(columns[k]) != n for k in keys):
        note(out, "columns", "申报列长度不一致，仅返回可核对条目。")
    for i, day in enumerate(columns["filingDate"]):
        try:
            date.fromisoformat(day)
            if not start <= day <= end:
                continue
            def at(k):
                values = columns.get(k) or []
                return (values[i] or "") if i < len(values) else ""
            form = at("form")
            if not form:
                raise ValueError("missing form")
            if forms and form not in forms:
                continue
            acc, main = at("accessionNumber"), at("primaryDocument")
            if (not ACC.fullmatch(acc) or not main or "\\" in main or
                    ("/" in main and (".." in main or not _XSL_XML.fullmatch(main)))):
                raise ValueError("invalid accession or primary")
            accepted, available, basis = filing_clock(day, at("acceptanceDateTime"))
            if moment(available) > limit:
                continue
            root = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/"
            names = issuer.get("tickers") or []
            yield dict(accession=acc, ciks=[cik], issuer_name=issuer["name"],
                       ticker=names[0] if len(names) == 1 else None, form=form, filing_date=day,
                       report_date=at("reportDate") or None, accepted_at=accepted,
                       available_at=available, time_basis=basis, index_url=root+acc+"-index.htm",
                       primary_document=main, primary_description=at("primaryDocDescription"),
                       item_codes=[v.strip() for v in at("items").split(",") if v.strip()])
        except (Problem, ValueError, TypeError, IndexError, AttributeError, OverflowError):
            note(out, "metadata", "有申报缺关键字段或日期异常，未纳入。")


def listing(client, args, limit, out):
    ciks = sorted(args.get("ciks", ()))
    if not ciks:
        raise Problem("SCOPE_REQUIRED", "本版只支持已选公司，请先传入 ciks。")
    if len(ciks) > 20:
        raise Problem("SCOPE_LIMIT", "单次最多 20 家公司，请分批处理。")
    start, end = args["start_date"], args["end_date"]
    if date.fromisoformat(start) > date.fromisoformat(end):
        raise Problem("BAD_REQUEST", "起始日期不能晚于结束日期。")
    end = min(end, limit.astimezone(NY).date().isoformat())
    out["coverage"].update(scope="sec_submissions_selected_ciks", start_date=start, end_date=end)
    narrowing(out, day_end(end))
    if start > end:
        return []
    forms = args.get("forms")
    by_acc, issues, valid = {}, [], 0
    for cik in ciks:
        try:
            issuer, stamp = company_json(client, cik)
            narrowing(out, stamp)
            filing = issuer["filings"]
            columns = [filing["recent"]]
            for block in filing.get("files", []):
                if (block.get("filingFrom") or "") > end or (block.get("filingTo") or "9999") < start:
                    continue
                filename = block["name"]
                if not re.fullmatch("CIK" + cik + r"-submissions-[0-9]+\.json", filename):
                    note(out, "archive", "未读取非标准 SEC 历史索引。")
                    continue
                if len(columns) >= 5:
                    note(out, "archive", "单次最多读取四份历史分卷，建议缩短日期区间。")
                    break
                try:
                    columns.append(client.json(SUBMISSIONS+filename, 3600)[0])
                except Problem as e:
                    note(out, "archive", "部分历史分卷不可用，"+e.code)
            for group in columns:
                for r in parse_columns(group, issuer, cik, start, end, forms, limit, out):
                    old = by_acc.setdefault(r["accession"], r)
                    if any(old[k] != r[k] for k in ("form","primary_document","filing_date","available_at")):
                        note(out, "conflict", "同一申报的关联主体元数据有差异。")
                    elif cik not in old["ciks"]:
                        old["ciks"].append(cik)
                valid += 1
        except Problem as e:
            issues.append(e)
            note(out, "submissions:"+cik, str(e))
        except (KeyError, IndexError, TypeError, AttributeError, ValueError):
            issues.append(Problem("BAD_SUBMISSIONS", "SEC 申报索引格式异常。"))
            note(out, "submissions:"+cik, str(issues[-1]))
    if not valid and issues:
        raise issues[0]
    if issues:
        out["coverage"]["through"] = None
    rows = sorted(by_acc.values(), key=lambda r: (moment(r["available_at"]), r["accession"]), reverse=True)
    client.remember(rows)
    return rows

