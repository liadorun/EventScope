"""Public team_workflow research view adapter for 工作台's server.

Source attribution:
    Adapted from 研究后端 team_workflow handoff reference `view.py`, maintained as a
    self-contained module inside `archive_view/` with zero runtime dependency on any
    external handoff directory, zero network access, and zero model requests.

Call `investor_extension(frame)` with one released, complete frame.
Legacy 5.1 frames (without `report["category_scope"]`) return `None`.
team_workflow frames always return a sanitized public dict and never fall back to `None`
on adapter errors or version mismatches.
"""

from decimal import Decimal, InvalidOperation
import importlib
import re

from common.bridge import timestamp

VALID_SCOPES = ("not_requested", "fixed_cash")

RESEARCH_KEYS = (
    "body",
    "event",
    "sources",
    "tags",
    "observations",
    "changes",
    "note",
)

RECAP_KEYS = ("summary", "sources")

DELIVERY_KEYS = (
    "status",
    "exchanges",
    "differences",
    "review_reason",
    "review_evidence",
    "checks",
    "unclassified",
    "note",
    "unverified",
    "report_sources",
    "revised",
    "caveat",
)

EXCHANGE_KEYS = (
    "claim",
    "reason",
    "text",
    "sources",
    "issue",
    "responses",
    "response",
    "open",
    "impact",
    "position",
)

RESPONSE_KEYS = ("position", "reason", "text", "sources")

SOURCE_KEYS = ("id", "index", "as_of")

_UNSAFE_SCHEME_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])"
    r"(?:(?:javascript|vbscript)\s*:[^\s\"'<>，。；、]*"
    r"|data\s*:\s*(?:text/html|application/xhtml\+xml|image/svg\+xml)[^\s\"'，。；、]*)"
)

_LOCAL_PATH_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])file:(?://)?[^\s\"'<>（）()\[\]{}，。；、]*"
    r"|(?<!\\)\\\\[^\s\\\"'<>，。；、]+(?:\\[^\s\"'<>，。；、]*)*"
    r"|(?<![A-Za-z0-9_])[A-Za-z]:(?:\\[^\s\"'<>，。；、]*|/(?!/)[^\s\"'<>，。；、]+)"
    r"|(?<![A-Za-z0-9_:/])/(?:Users|home|etc|var|tmp|opt|root|private|mnt|proc|srv|Volumes|Applications|Library)"
    r"(?:/[^\s\"'<>，。；、]*|(?=$|[\s\"'<>，。；、]))"
)


def sanitize_text(value):
    """Redact local filesystem paths and unsafe URL schemes from public text."""
    if not isinstance(value, str) or not value:
        return value
    cleaned = _UNSAFE_SCHEME_RE.sub("[已拦截不安全链接]", value)
    cleaned = _LOCAL_PATH_RE.sub("[本地路径已隐藏]", cleaned)
    return cleaned


def _degraded(frame, raw_scope, err_msg):
    doc = frame.get("document") if isinstance(frame, dict) else None
    quote_only = isinstance(doc, dict) and doc.get("kind") == "quote"
    scope = sanitize_text(str(raw_scope or "unknown"))
    msg = sanitize_text(str(err_msg or "公开研究接口异常"))
    return dict(
        scope=scope,
        quote_only=quote_only,
        allow_spread=False,
        gross_spread_pct=None,
        export_status="error",
        research={},
        recap=None,
        delivery={"status": "unavailable", "caveat": msg},
        steps=[],
        extension_error=msg,
    )


def _sanitize_sources(items, cutoff):
    if not isinstance(items, list):
        raise ValueError("sources 结构异常")
    out = []
    for src in items:
        if not isinstance(src, dict):
            continue
        src_id = src.get("id")
        if not isinstance(src_id, str) or not src_id:
            continue
        src_as_of = src.get("as_of")
        if src_as_of is not None:
            if not isinstance(src_as_of, str):
                continue
            if cutoff is not None and src_as_of:
                try:
                    if timestamp(src_as_of) > cutoff:
                        continue
                except ValueError:
                    continue
        if "index" in src:
            idx = src["index"]
            if idx is not None and type(idx) is not int:
                continue
        entry = {}
        for key in SOURCE_KEYS:
            if key not in src:
                continue
            val = src[key]
            entry[key] = sanitize_text(val) if isinstance(val, str) else val
        out.append(entry)
    return out


def _sanitize_notes_list(items, cutoff):
    if not isinstance(items, list):
        raise ValueError("研究列表结构异常")
    out = []
    for row in items:
        if not isinstance(row, dict):
            raise ValueError("研究条目结构异常")
        entry = {}
        if "text" in row:
            if not isinstance(row["text"], str):
                raise ValueError("研究条目文本类型异常")
            entry["text"] = sanitize_text(row["text"])
        if "sources" in row:
            entry["sources"] = _sanitize_sources(row["sources"], cutoff)
        out.append(entry)
    return out


def _sanitize_research(raw_research, cutoff):
    if raw_research is None:
        return {}
    if not isinstance(raw_research, dict):
        raise ValueError("研究正文结构损坏")
    out = {}
    for key in RESEARCH_KEYS:
        if key not in raw_research:
            continue
        val = raw_research[key]
        if key in ("body", "event", "note"):
            if not isinstance(val, str):
                raise ValueError(f"研究字段 {key} 类型异常")
            out[key] = sanitize_text(val)
        elif key == "tags":
            if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                raise ValueError("研究标签结构异常")
            out[key] = [sanitize_text(x) for x in val]
        elif key == "sources":
            out[key] = _sanitize_sources(val, cutoff)
        elif key in ("observations", "changes"):
            out[key] = _sanitize_notes_list(val, cutoff)
    return out


def _sanitize_recap(raw_recap, cutoff):
    if raw_recap is None:
        return None
    if not isinstance(raw_recap, dict):
        raise ValueError("研究复盘结构损坏")
    if not raw_recap:
        return None
    out = {}
    for key in RECAP_KEYS:
        if key not in raw_recap:
            continue
        val = raw_recap[key]
        if key == "summary":
            if not isinstance(val, str):
                raise ValueError("研究复盘摘要类型异常")
            out[key] = sanitize_text(val)
        elif key == "sources":
            out[key] = _sanitize_sources(val, cutoff)
    return out or None


def _sanitize_response(resp, cutoff):
    if resp is None:
        return None
    if not isinstance(resp, dict):
        return None
    out = {}
    for key in RESPONSE_KEYS:
        if key not in resp:
            continue
        val = resp[key]
        if key == "sources":
            out[key] = _sanitize_sources(val, cutoff)
        elif isinstance(val, str):
            out[key] = sanitize_text(val)
    return out


def _sanitize_exchange(item, cutoff):
    if not isinstance(item, dict):
        raise ValueError("审稿交流条目结构异常")
    out = {}
    for key in EXCHANGE_KEYS:
        if key not in item:
            continue
        val = item[key]
        if key in ("claim", "reason", "text", "impact", "position"):
            if isinstance(val, str):
                out[key] = sanitize_text(val)
        elif key == "issue":
            if type(val) is int:
                out[key] = val
            elif isinstance(val, str):
                out[key] = sanitize_text(val)
        elif key == "open":
            if isinstance(val, bool):
                out[key] = val
        elif key == "sources":
            out[key] = _sanitize_sources(val, cutoff)
        elif key == "responses":
            if not isinstance(val, list):
                raise ValueError("回应列表结构异常")
            out[key] = [
                cleaned
                for cleaned in (_sanitize_response(x, cutoff) for x in val)
                if cleaned is not None
            ]
        elif key == "response":
            if val is None:
                out[key] = None
            elif isinstance(val, dict):
                out[key] = _sanitize_response(val, cutoff)
    return out


def _sanitize_delivery(raw_delivery, cutoff):
    if raw_delivery is None:
        return {}
    if not isinstance(raw_delivery, dict):
        raise ValueError("交付状态结构损坏")
    out = {}
    for key in DELIVERY_KEYS:
        if key not in raw_delivery:
            continue
        val = raw_delivery[key]
        if key in ("status", "review_reason", "note", "caveat"):
            if not isinstance(val, str):
                raise ValueError(f"交付字段 {key} 类型异常")
            out[key] = sanitize_text(val)
        elif key == "checks" and isinstance(val, list):
            # Expose only typed, locally evaluated quotations, never a raw model message.
            checked = []
            for row in val:
                if not isinstance(row, dict) or row.get("verdict") not in (
                        "matched", "empty", "paragraph", "length", "mismatch"):
                    continue
                quote, p, words = row.get("quote"), row.get("paragraph"), row.get("words")
                if isinstance(quote, str) and type(words) is int:
                    checked.append(dict(paragraph=p if type(p) is int else None,
                                        quote=sanitize_text(quote), words=words, verdict=row["verdict"]))
            if checked:
                out[key] = checked
        elif key == "review_evidence":
            if val in ("matched", "missing", "mismatch"):
                out[key] = val
        elif key == "revised":
            if not isinstance(val, bool):
                raise ValueError("交付修订标志类型异常")
            out[key] = val
        elif key == "report_sources":
            out[key] = _sanitize_sources(val, cutoff)
        elif key == "unverified":
            if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                raise ValueError("待核列表结构异常")
            out[key] = [sanitize_text(x) for x in val]
        elif key in ("exchanges", "differences"):
            if not isinstance(val, list):
                raise ValueError(f"交付字段 {key} 类型异常")
            out[key] = [_sanitize_exchange(x, cutoff) for x in val]
        elif key == "unclassified":
            if not isinstance(val, list):
                raise ValueError("未归纳列表结构异常")
            out[key] = [
                _sanitize_exchange(x, cutoff) if isinstance(x, dict) else sanitize_text(x)
                for x in val
                if isinstance(x, (dict, str))
            ]
    return out


def _sanitize_steps(raw_report):
    orch = raw_report.get("orchestration")
    team = orch.get("team") if isinstance(orch, dict) else None
    events = team.get("events") if isinstance(team, dict) else []
    if not isinstance(events, list):
        return []
    return [
        {k: sanitize_text(e[k]) for k in ("role", "job", "status")}
        for e in events
        if isinstance(e, dict)
        and all(isinstance(e.get(k), str) for k in ("role", "job", "status"))
    ]


def investor_extension(frame):
    """Extract the sanitized public team_workflow extension from one released, complete frame.

    Returns `None` for legacy 5.1 frames (`"category_scope"` absent from `report`).
    For team_workflow frames, returns the 9-key public extension dict on success, or a safe
    degraded dict with `allow_spread=False` and `extension_error` on any adapter
    or structural failure. Never calls any online agent or network endpoint.
    """
    if not isinstance(frame, dict):
        return None
    raw = frame.get("report")
    if not isinstance(raw, dict) or "category_scope" not in raw:
        return None  # legacy 5.1 frame

    raw_scope = raw.get("category_scope")

    cutoff = None
    frame_as_of = frame.get("as_of")
    if isinstance(frame_as_of, str) and frame_as_of:
        try:
            cutoff = timestamp(frame_as_of)
        except ValueError:
            return _degraded(frame, raw_scope, "帧时间戳格式异常")

    try:
        unified = importlib.import_module("research.unified")
        for_investor = getattr(unified, "for_investor", None)
        if not callable(for_investor):
            return _degraded(frame, raw_scope, "公开研究接口 research.unified.for_investor 不可用")
    except Exception as exc:
        return _degraded(frame, raw_scope, f"公开研究接口 research.unified 不可用：{exc}")

    try:
        view = for_investor(frame)
    except Exception as exc:
        return _degraded(frame, raw_scope, f"公开研究接口调用失败：{exc}")

    if not isinstance(view, dict):
        return _degraded(frame, raw_scope, "公开研究接口返回结构异常")
    v_frame = view.get("frame")
    if not isinstance(v_frame, dict):
        return _degraded(frame, raw_scope, "公开研究接口缺少 frame 结构")
    r = v_frame.get("report")
    if not isinstance(r, dict):
        return _degraded(frame, raw_scope, "公开研究接口缺少 report 结构")
    if "category_scope" not in r:
        return _degraded(frame, raw_scope, "研究版本和公开接口不匹配，请核对配套的 研究后端 目录")

    scope = r.get("category_scope")
    if not isinstance(scope, str) or scope not in VALID_SCOPES:
        return _degraded(frame, raw_scope, f"未知研究口径：{scope}")

    doc = frame.get("document")
    if not isinstance(doc, dict) or "kind" not in doc:
        return _degraded(frame, scope, "帧文档结构异常")
    terms = r.get("terms")
    if not isinstance(terms, dict) or "phase" not in terms or not isinstance(r.get("category"), str):
        return _degraded(frame, scope, "研究报告缺少必要条款或分类字段")

    export_status = r.get("export_status")
    if export_status is not None and not isinstance(export_status, str):
        return _degraded(frame, scope, "实验导出状态类型异常")
    if isinstance(export_status, str):
        export_status = sanitize_text(export_status)

    try:
        research = _sanitize_research(r.get("event_research"), cutoff)
        recap = _sanitize_recap(r.get("recap"), cutoff)
        delivery = _sanitize_delivery(view.get("delivery"), cutoff)
        steps = _sanitize_steps(raw)
    except Exception as exc:
        return _degraded(frame, scope, str(exc))

    raw_spread = r.get("gross_spread_pct")
    # A non-null percentage only makes calculation eligible. Keep 工作台's own
    # ticker, evidence, positive quote and unrounded Decimal comparisons.
    allowed = (
        scope == "fixed_cash"
        and r["category"] == "candidate"
        and terms["phase"] == "signed"
        and raw_spread is not None
    )
    if allowed:
        if not isinstance(raw_spread, str):
            return _degraded(frame, scope, "价差字段格式异常")
        try:
            if not Decimal(raw_spread).is_finite():
                return _degraded(frame, scope, "价差数值无效")
        except InvalidOperation:
            return _degraded(frame, scope, "价差数值无效")

    return dict(
        scope=scope,
        quote_only=(doc["kind"] == "quote"),
        allow_spread=allowed,
        gross_spread_pct=raw_spread if allowed else None,
        export_status=export_status,
        research=research,
        recap=recap,
        delivery=delivery,
        steps=steps,
    )
