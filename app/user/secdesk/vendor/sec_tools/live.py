"""EventScope sec_tools.v1 — synchronous live provider for 研究后端."""
import sqlite3
from collections import OrderedDict
from copy import deepcopy
from datetime import datetime, timezone, date
from threading import Lock
from time import monotonic
from uuid import uuid4

from ._catalog import ACC, CIK, NY, listing, moment, resolve
from ._documents import get_filing, search
from ._http import Client, Problem
from ._market import market_listing

_PAGES = OrderedDict()
_LOCK = Lock()
_PARAMETERS = {
    "resolve_company": {"query", "exchange"},
    "list_filings": {"start_date", "end_date", "forms", "ciks"},
    "search_candidates": {"start_date", "end_date", "forms", "ciks", "event_hint", "terms", "item_codes"},
    "get_filing": {"accession", "document_ids"},
}


def _check(name, args):
    if name not in _PARAMETERS:
        raise Problem("UNSUPPORTED", "本次实网版仅支持公司、申报目录、主题检索和按需取件。")
    options = _PARAMETERS[name]
    if name != "get_filing":
        options = options | {"cursor", "page_size"}
    if set(args) - options:
        raise ValueError("unknown arguments")
    for key, value in args.items():
        if key == "page_size":
            if type(value) is not int or not 1 <= value <= 100:
                raise ValueError("page size")
        elif key in ("forms", "ciks", "terms", "item_codes", "document_ids"):
            if (not isinstance(value, list) or not 1 <= len(value) <= 100 or
                    any(not isinstance(v, str) or not v.strip() or len(v)>1024 for v in value)
                    or len(set(value)) != len(value)):
                raise ValueError("list")
        elif not isinstance(value, str) or not value.strip() or len(value) > 1024:
            raise ValueError("value")
    if name == "resolve_company":
        if not args.get("query"):
            raise ValueError("query")
    elif name == "get_filing":
        if not ACC.fullmatch(args["accession"]) or any(
                not v.startswith(args["accession"]+"/") or v.count("/") != 1 or ".." in v
                for v in args.get("document_ids", [])):
            raise ValueError("document")
    else:
        if not all(CIK.fullmatch(x) for x in args.get("ciks", [])):
            raise ValueError("CIK")
        if name == "search_candidates" and not args.get("event_hint"):
            raise ValueError("terms")
        for k in ("start_date", "end_date"):
            if date.fromisoformat(args[k]).isoformat() != args[k]:
                raise ValueError("date")


def _page(out, query, rows, start, size):
    stop = start + size
    out["coverage"].update(total=len(rows), offset=start, page_size=size)
    if not rows and out["status"] == "ok":
        out["status"] = "empty"
    if stop < len(rows):
        token = uuid4().hex
        with _LOCK:
            while len(_PAGES) >= 64:
                _PAGES.popitem(last=False)
            _PAGES[token] = (monotonic()+600, deepcopy(query), rows, stop, deepcopy(out))
        out["next_cursor"] = token
    out["data"] = dict(items=deepcopy(rows[start:stop]))
    return out


def _invoke(name, args, out):
    limit = min(moment(out["as_of"]), datetime.now(timezone.utc))
    out["coverage"]["through"] = limit.astimezone(NY).isoformat(timespec="seconds")
    _check(name, args)
    token = args.pop("cursor", None)
    size = args.get("page_size", 25)
    client = Client()
    query = (client.path, name, out["as_of"], args)
    if token is not None:
        with _LOCK:
            snap = _PAGES.get(token)
        if not snap or snap[0] < monotonic() or snap[1] != query:
            raise Problem("INVALID_CURSOR", "游标已失效或筛选条件、时点、页长发生变化。")
        page = _page(deepcopy(snap[4]), query, snap[2], snap[3], size)
        if page["coverage"]["scope"] == "sec_market":
            client.remember(page["data"]["items"])
        return page
    if name == "get_filing":
        get_filing(client, args, limit, out)
        return out
    if name == "list_filings" and not args.get("ciks"):
        rows = market_listing(client, args, limit, out)
        page = _page(out, query, rows, 0, size)
        client.remember(page["data"]["items"])
        return page
    if name == "resolve_company":
        rows = resolve(client, args, out)
        if len(rows) > 1:
            out["status"] = "ambiguous"
    else:
        rows = listing(client, args, limit, out)
        if name == "search_candidates":
            rows = search(client, args, rows, limit, out)
    return _page(out, query, rows, 0, size)


def call_tool(name, arguments, *, context):
    out = dict(contract="sec_tools.v1", mode=context.get("mode"), catalog=context.get("catalog"),
               as_of=context.get("as_of"), status="ok", data={}, next_cursor=None,
               next_checkpoint=None, coverage=dict(scope="sec-live", through=None, gaps=[]),
               warnings=[], error=None)
    try:
        if (context.get("contract"),out["mode"],out["catalog"]) != ("sec_tools.v1","live","sec-live"):
            raise Problem("UNKNOWN_SOURCE", "工具协议或实时来源不匹配。")
        if not isinstance(arguments, dict):
            raise ValueError("arguments")
        return _invoke(name, dict(arguments), out)
    except Problem as e:
        error = e.info()
    except (OSError, sqlite3.Error):
        error = Problem("CACHE_IO", "无法读写本地缓存，请检查目录和权限。", True).info()
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError):
        error = Problem("BAD_REQUEST", "请核对参数、时区及 SEC 数据格式。").info()
    out.update(status="error", data={}, error=error)
    out["coverage"].update(through=None)
    out["coverage"]["gaps"].append(error["code"])
    return out

