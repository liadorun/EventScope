"""Assemble one filing from validated sec_tools.v1 responses. No event inference."""

from copy import deepcopy

from common.bridge import require, validate_materials
from .storage import RequestError


class FileChoiceNeeded(RequestError):
    """There is a directory to show, but no source text for a research call."""

    def __init__(self, row, directory, plan, missing, warnings):
        super().__init__("本次没有取得可读正文。请从目录补选其他原件，或稍后重试。")
        self.choice = dict(
            accession=row["accession"],
            primary_document=row.get("primary_document"),
            documents=directory,
            file_plan=plan,
            missing_documents=missing,
            selected_document_ids=[],
            warnings=warnings,
            message=str(self),
        )


def _lines(body):
    """Preserve the text and the original positions, including gaps left by blank lines."""
    if body.get("parse_status") not in ("ok", "partial") or not isinstance(body.get("passages"), list):
        return []
    return [(i, p) for i, p in enumerate(body["passages"]) if isinstance(p, str) and p.strip()]


def _directory(docs, bodies, missing):
    directory = []
    for key, original in docs.items():
        entry = dict(original)
        if key in bodies:
            entry["parse_status"] = bodies[key].get("parse_status")
        if _lines(bodies.get(key, {})):
            entry["availability"] = "available"
        elif key in missing or key in bodies:
            entry["availability"] = "not_obtained"
        directory.append(entry)
    return directory


def _additional(selector, row, directory, main, warnings):
    # The selector can read the current directory and primary, never replace
    # the validated filing, publish time, passages or file locations.
    plan = {}
    try:
        args = deepcopy((row, directory, [p for _, p in _lines(main)]))
        reply = selector(*args)
        if isinstance(reply, dict):
            for key in ("reason", "gap"):
                if isinstance(reply.get(key), str):
                    plan[key] = reply[key]
            later = reply.get("deferred_document_ids")
            if isinstance(later, list):
                allowed = {d["document_id"] for d in directory}
                plan["deferred_document_ids"] = [k for k in later if isinstance(k, str) and k in allowed]
            chosen = reply.get("document_ids")
        else:
            chosen = reply
        if isinstance(chosen, list):
            usable = [k for k in chosen if isinstance(k, str) and k.strip()]
            if len(usable) != len(chosen):
                warnings.append("部分选件标识无法读取，已保留其余选择。")
            return dict(plan, document_ids=list(dict.fromkeys(usable)))
    except RequestError as exc:
        warnings.append(str(exc))
    except Exception:
        # Optional selection failure must not discard a readable primary or
        # expose the provider's raw exception to a user.
        pass
    warnings.append("附件选择未完成，可在原件清单中手动选择。")
    return dict(plan, document_ids=[])


def _extend(initial, extra, requested, bodies):
    """Never mix versions if the catalogue changed between the two reads."""
    before, after = initial["filing"], extra["filing"]
    for field in ("accession", "available_at", "filing_date", "form", "primary_document", "ciks"):
        require(before.get(field) == after.get(field), "主文和附件的申报信息不一致")
    expected = {doc["document_id"]: doc for doc in initial["documents"]}
    for doc in extra["documents"]:
        key = doc["document_id"]
        if key in requested:
            require(
                all(doc.get(k) == expected[key].get(k) for k in ("filename", "url", "doc_type")),
                "附件来源与原件清单不一致",
            )
    bodies.update((p["document_id"], p) for p in extra.get("contents", []))


def read_filing(fetch, document_ids, include_primary, selector, *, split="dev"):
    """Read explicit files directly, or preview the primary and fetch additional files once."""
    explicit = document_ids is not None
    primary = not explicit if include_primary is None else include_primary
    require(primary or explicit or selector, "请选择要读取的原件")
    direct = explicit and not primary
    warnings = []
    try:
        result = fetch(document_ids if direct else None)
    except OSError:
        if direct or not explicit:
            raise
        result = None
    available = result and result["status"] in ("ok", "partial") and "filing" in result["data"]
    if not available and explicit and primary:
        # Some sources can retrieve a selected exhibit even when the default
        # primary lookup fails. Do not retry the failed primary request.
        direct = True
        warnings.append("主文请求未完成，以下内容仅来自可读的指定文件。")
        result = fetch(document_ids)
    if result["status"] not in ("ok", "partial"):
        raise ValueError((result.get("error") or {}).get("message") or "当前范围内暂无可读原件")
    data = result["data"]
    require("filing" in data, "未返回申报信息")
    row = data["filing"]
    docs = {d["document_id"]: d for d in data["documents"]}
    bodies = {p["document_id"]: p for p in data.get("contents", [])}
    mains = [k for k, d in docs.items() if d.get("filename") and d["filename"] == row.get("primary_document")]
    main = mains[0] if len(mains) == 1 else None
    warnings.extend(result.get("warnings", []))
    missing = list(data.get("missing_documents", []))
    coverage = deepcopy(result["coverage"])
    chosen = document_ids or []
    plan = None
    if not explicit and selector and any(k != main for k in docs):
        plan = _additional(selector, row, _directory(docs, bodies, missing), bodies.get(main, {}), warnings)
        chosen = plan["document_ids"]
    wanted = list(dict.fromkeys(([main] if primary and main else []) + chosen))
    if primary and main is None:
        missing.append(row.get("primary_document") or "主文")
        warnings.append("目录中无法唯一识别主文。")

    # An unknown file proposed by a selector never becomes a request. A
    # default response may already carry some of the selected exhibits.
    pending = [k for k in chosen if k in docs and k != main and k not in bodies]
    if not direct and pending:
        try:
            more = fetch(pending)
        except OSError:
            more = None
        if more:
            warnings.extend(more.get("warnings", []))
            gaps = more["coverage"].get("gaps", [])
            if gaps:
                coverage.setdefault("gaps", []).extend(gaps)
            if more["status"] in ("ok", "partial") and "filing" in more["data"]:
                _extend(data, more["data"], pending, bodies)
                missing.extend(more["data"].get("missing_documents", []))

    readable = {}
    for key in wanted:
        doc, body = docs.get(key, {}), bodies.get(key, {})
        lines = _lines(body)
        if not lines or not doc.get("url") or not doc.get("filename"):
            missing.append(key)
            continue
        if body["parse_status"] == "partial" or len(lines) < len(body["passages"]):
            warnings.append(f'{doc["filename"]} 仅部分段落可读。')
        readable[key] = lines
    missing = list(dict.fromkeys(k for k in missing if k not in readable))
    if not readable:
        raise FileChoiceNeeded(row, _directory(docs, bodies, missing), plan, missing, warnings)
    if missing:
        names = []
        for k in missing:
            filename = docs.get(k, {}).get("filename") or k
            names.append(f"主文 {filename}" if k == main else filename)
        warnings.append("以下文件未纳入本次研究：" + "、".join(names))
    material = _material(row, docs, main, readable, missing, coverage, warnings, split)
    if plan is not None:
        material["file_plan"] = plan
    return material


def _material(row, docs, main, readable, missing, coverage, warnings, split):
    """Mark each file boundary without altering the original paragraph count."""
    passages, source_map = [], []
    for key, lines in readable.items():
        doc = docs[key]
        for j, (index, text) in enumerate(lines):
            prefix = ""
            if j == 0 and len(readable) > 1:
                label = "主文" if key == main else doc.get("doc_type") or "附件"
                prefix = f'【文件来源 · {label} · {doc["filename"]}】\n'
            passages.append(prefix + text)
            source_map.append(
                dict(document_id=key, filename=doc["filename"], url=doc["url"], index=index, prefix=prefix)
            )

    # A historical filing need not name a unique time-valid security.
    ticker = row.get("ticker") or "CIK:" + ",".join(row["ciks"])
    material = dict(
        row,
        id=row["accession"],
        stream=row["accession"],
        seq=1,
        kind="filing",
        split=split,
        ticker=ticker,
        issuer_name=row.get("issuer_name"),
        display_name=row.get("issuer_name") or ticker,
        source=source_map[0]["url"],
        passages=passages,
        source_map=source_map,
        documents=list(docs.values()),
        selected_document_ids=list(readable),
        missing_documents=missing,
        coverage=coverage,
        warnings=list(dict.fromkeys(warnings)),
    )
    return validate_materials({"schema": "materials.v1", "items": [material]})[0]
