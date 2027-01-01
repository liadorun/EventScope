"""One event per confirmed link set. Keep single-document reports and all later revisions."""

from copy import deepcopy
from datetime import datetime, timezone, timedelta
from common.bridge import timestamp, digest
from .bundle import FileChoiceNeeded
from .storage import ensure, uid, required, RequestError
from .research import public_report
from . import inquiries, memory
from .sec import date_range


def subset(data, keys):
    return {k: data[k] for k in keys.split() if k in data}


def search(gateway, query, context):
    """Searching a directory never loads the research team or the user's profile."""
    args = subset(query, "start_date end_date ciks forms page_size cursor")
    if not ("start_date" in args or "end_date" in args):
        args["start_date"], args["end_date"] = date_range(
            query.get("period", "last_30_days"), context["as_of"]
        )
    if query.get("company_cursor") and "ciks" not in args:
        ensure(query.get("company"), "翻页时请保留要查找的公司名称或代码。")
    if query.get("company") and "ciks" not in args:
        lookup = dict(query=query["company"], **subset(query, "exchange"))
        for field in ("cursor", "page_size"):
            if "company_" + field in query:
                lookup[field] = query["company_" + field]
        resolved = gateway.call("resolve_company", lookup, context=context)
        candidates = resolved["data"].get("items", [])
        # The last page may have only one row even though several companies matched.
        if (
            "cursor" in lookup
            or resolved["status"] != "ok"
            or len(candidates) != 1
            or resolved.get("next_cursor")
        ):
            return dict(
                screen="company",
                result=resolved,
                next_company_cursor=resolved.get("next_cursor"),
                query=dict(query, **subset(args, "start_date end_date")),
            )
        args["ciks"] = [candidates[0]["cik"]]
    tool = "list_filings"
    if query.get("event_hint"):
        tool = "search_candidates"
        args.update(subset(query, "event_hint terms item_codes"))
    result = dict(
        screen="filings",
        tool=tool,
        query=args,
        candidates_only=tool == "search_candidates",
        result=gateway.call(tool, args, context=context),
    )
    if tool == "search_candidates":
        # Preserve the exact scope. Only the user's click fetches this directory.
        result["directory_request"] = dict(
            action="search", **subset(args, "start_date end_date ciks forms page_size")
        )
    return result


def event_for(state, event_id):
    ensure(event_id in state["events"], "当前工作区没有这个事件。")
    return state["events"][event_id]


def record_for(state, report_id):
    ensure(report_id in state["records"], "当前工作区没有这份研究。")
    return state["records"][report_id]


def unread(e):
    # Older workspaces counted unconfirmed same-issuer hints as unread updates.
    confirmed = {d["id"] for d in e["docs"]}
    return [k for k in e["unread"] if k in confirmed and k not in e["candidates"]]


def event_card(e):
    return dict(
        **subset(e, "event_id name company start tracking ended decision latest_report_id"),
        started=bool(e.get("started")),
        unread=len(unread(e)),
        watch_ciks=e["ciks"],
        periods=len(e["main"]),
        pending=bool(e.get("pending")),
        candidates=len(e["candidates"]),
        source_notices=sum(not n.get("read") for n in e.get("source_notices", {}).values()),
    )


def record_card(r):
    return dict(
        **subset(
            r,
            "report_id event_id accession created_at recorded_at origin as_of version conclusion decision parent_id",
        ),
        conclusion_revision=r.get("conclusion_revision", 0),
        mode=r["frame"]["report"]["mode"],
        recorded_playback=bool(r["frame"].get("recorded_playback")),
        recording_notice=r["frame"].get("recording_notice"),
        title=r["title"],
        has_body=bool((r["frame"]["report"].get("event_research") or {}).get("body")),
    )


DATES = "report_date filing_date accepted_at available_at time_basis"
MATERIAL_FIELDS = (
    DATES + " accession issuer_name ticker ciks primary_document display_name form file_plan "
    "source_map documents selected_document_ids missing_documents coverage warnings"
)


def _comparison_hash(doc):
    """Bind advice to the source edition including the dates and gaps shown."""
    return digest(
        subset(doc, DATES + " accession ciks passages source_map selected_document_ids missing_documents")
    )


def _source_info(doc):
    info = subset(
        doc, DATES + " accession display_name ticker ciks selected_document_ids missing_documents warnings"
    )
    files = {}
    for ref in doc.get("source_map", []):
        files.setdefault(ref["document_id"], subset(ref, "document_id filename url"))
    return dict(info, files=list(files.values()))


def _clear_comparison(candidate):
    if candidate.get("comparison_id") or candidate.get("assessment"):
        candidate["requires_new_confirmation"] = True
    for name in (
        "assessment",
        "compared_files",
        "compared_scope",
        "compared_plan",
        "compared_missing",
        "comparison_hash",
        "comparison_id",
        "comparison_parent",
        "file_choice",
    ):
        candidate.pop(name, None)


def _reconcile_directory(e, snapshot, now):
    """Compare only the live interval covered by a complete issuer listing.

    Keep previously read originals and reports immutable. A disappearance
    is not evidence of a withdrawal. A later reappearance needs a new review.
    """
    current = {r["accession"]: r for r in snapshot["rows"]}
    lower = timestamp(snapshot["since"])
    for key, candidate in e["candidates"].items():
        if candidate.get("origin") != "update" or timestamp(candidate["available_at"]) <= lower:
            continue
        if key not in current:
            candidate.setdefault("directory_missing_since", now)
            _clear_comparison(candidate)
        elif candidate.get("directory_missing_since"):
            e["candidates"][key] = dict(
                current[key], origin="update", change="new", requires_new_confirmation=True
            )
    e["coverage"]["coverage"]["unlisted_reports"] = [
        doc["id"] for doc in e["docs"]
        if timestamp(doc["available_at"]) > lower and doc["id"] not in current
    ]


STALE_COMPARISON = "候选公告或核对结果已变化，请刷新后重新核对关联。"


def _require_comparison(e, keys, request):
    # The modal is tied to a single candidate, one review and the timeline it displayed.
    if "expected_comparison" not in request:
        # Direct manual imports have no preview. A superseded review cannot use this path.
        ensure(not any(e["candidates"].get(k, {}).get("requires_new_confirmation") for k in keys),
               STALE_COMPARISON)
        return
    expected = request["expected_comparison"]
    ensure(len(keys) == 1 and isinstance(expected, str) and expected, STALE_COMPARISON)
    current = e["candidates"].get(keys[0], {})
    ensure(current.get("comparison_id") == expected
           and current.get("comparison_parent") == e["latest_report_id"], STALE_COMPARISON)


def _require_listed(e, keys):
    ensure(not any(k in e["dismissed"] for k in keys), "候选公告已排除，请刷新后重新核对关联。")
    ensure(not any(e["candidates"].get(k, {}).get("directory_missing_since") for k in keys),
           "最近一次完整目录未列出此候选。请先检查更新，重新列出后再核对关联。")


def _scan_start(e):
    """数据集's lower bound is exclusive. Include peers with identical disclosure times."""
    instant = timestamp(e["initial_at"]).astimezone(timezone.utc)
    return (instant - timedelta(seconds=1)).isoformat()


def _explicit_selection(options):
    # auto_documents is a default for a new study, not permission to rerun an existing one.
    return (
        "document_ids" in options
        or options.get("refresh") is True
        or (options.get("include_primary") is True and not options.get("auto_documents"))
    )


def material(row):
    """Reconstruct what was actually available for that edition, never the latest timeline."""
    return dict(row["frame"]["document"], **row.get("material", {}),
                stream=row["event_id"], split=row.get("split", "dev"))


def reading(row):
    """The archive reports opened positions. It cannot certify model comprehension."""
    traces = [
        t
        for t in row["frame"]["report"].get("trace", [])
        if isinstance(t, dict)
        and t.get("tool") == "read"
        and t.get("id") == row["accession"]
        and isinstance(t.get("indices"), list)
    ]
    mapping = row.get("material", {}).get("source_map")
    if not mapping or not traces:
        return None
    opened = {i for t in traces for i in t["indices"] if type(i) is int and 0 <= i < len(mapping)}
    files = {}
    for i, part in enumerate(mapping):
        file = files.setdefault(part["document_id"], dict(filename=part["filename"], loaded=0, opened=0))
        file["loaded"] += 1
        file["opened"] += int(i in opened)
    return dict(
        loaded=len(mapping),
        opened=len(opened),
        unopened=len(mapping) - len(opened),
        files=list(files.values()),
        strategy=traces[-1].get("strategy"),
    )


def report_view(state, report_id):
    row = record_for(state, report_id)
    v = public_report(row["frame"])
    meta = row.get("material", {})
    sources = [record_for(state, k) for k in row["prefix"]] + [row]
    return dict(
        screen="report",
        record=record_card(row),
        report=v,
        reading=reading(row),
        event=event_card(event_for(state, row["event_id"])),
        document=dict(row["frame"]["document"], **subset(meta, "ticker issuer_name ciks")),
        materials={r["accession"]: dict(report_id=r["report_id"], **r.get("material", {})) for r in sources},
        attachments=meta.get("documents", []),
        **subset(meta, "selected_document_ids source_map missing_documents coverage warnings file_plan"),
        question=row.get("question"),
        personal_research=inquiries.results(state, row),
        **inquiries.edition_info(state, row),
        visible_sources=[record_for(state, k)["accession"] for k in row["prefix"]] + [row["accession"]],
    )


def event_view(state, event_id):
    e = event_for(state, event_id)
    cards = [record_card(record_for(state, rid)) for rid in e["main"]]
    grouped = inquiries.by_parent(state)
    return dict(
        screen="event",
        event=event_card(e),
        timeline=cards,
        watch_questions=memory.watches(e),
        personal_research=[
            summary for key in e["main"]
            for summary in inquiries.results(state, record_for(state, key), include_body=False, grouped=grouped)
        ],
        candidates=list(e["candidates"].values()),
        associations=e.get("associations", {}),
        source_notices=list(e.get("source_notices", {}).values()),
        unread=unread(e),
        updates=e.get("coverage"),
        history=e.get("history_coverage"),
        incomplete=e.get("pending", {}).get("remaining", []),
        warning=e.get("pending", {}).get("warning"),
    )


class Timeline:
    def __init__(self, state, context, gateway, research, language):
        self.language = language
        self.s, self.ctx, self.gateway, self.research = state, context, gateway, research
        self.now = context["as_of"]

    def _link(self, e, accession):
        links = self.s["links"].setdefault(accession, [])
        if e["event_id"] not in links:
            links.append(e["event_id"])

    def _save(self, e, doc, frame, origin, prefix, **extra):
        key = uid()
        row = dict(
            report_id=key,
            event_id=e["event_id"],
            accession=doc["id"],
            created_at=self.now,
            recorded_at=datetime.now(timezone.utc).isoformat(),
            as_of=frame["as_of"],
            frame=frame,
            split=doc["split"],
            material=deepcopy(subset(doc, MATERIAL_FIELDS)),
            origin=origin,
            prefix=prefix.copy(),
            title=e["name"],
            version=self.research.version,
            conclusion="",
            decision=None,
            **extra,
        )
        self.s["records"][key] = row
        return key

    def _run(self, docs, prefix, question=None):
        ensure(self.research is not None, "尚未接入研究团队，仍可查看原公告。")
        try:
            # team_workflow seals a stream against one focal security. Preserve every filing's own
            # issuer separately for the workspace, evidence map and public views.
            inputs = [dict(d, ticker=docs[0]["ticker"], filing_ticker=d["ticker"]) for d in docs]
            for item in inputs:
                item.pop("file_plan", None)  # Private reading advice is never research evidence.
            frame = self.research.run(
                inputs, previous_frames=[record_for(self.s, x)["frame"] for x in prefix], question=question
            )
        except RequestError:
            raise
        except PermissionError:
            raise RequestError(
                "此请求未取得研究授权。请检查本期或补查的独立授权范围及额度，原报告仍可查看。"
            ) from None
        except Exception:
            if question:
                raise RequestError(
                    "补查未完成。请检查模型服务、本期剩余额度和补查授权。原报告仍可查看。"
                ) from None
            raise RequestError("研究暂未完成。已生成的报告保留在研究记录中，请检查研究服务。") from None
        if frame["report"].get("category") == "failed":
            raise RequestError("本期未产生可续接的研究。已完成各期仍可查看，请从本期重试。")
        if question is None and inquiries.missing_draft(frame):
            # Publishing an empty period would advance the timeline and make
            # the normal retry reopen the incomplete report forever.
            raise RequestError("本期研究尚未形成完整正文，时间线未推进。请检查模型服务或额度后重试。")
        return frame

    def _document(self, acc, options=None):
        options = options or {}
        try:
            auto = options.get("auto_documents", False)
            ensure(type(auto) is bool, "请选择附件阅读模式。")
            ctx = self.ctx
            # A correction notification is not license to replay newly published text at the original date.
            notice = next(
                (
                    n
                    for e in self.s["events"].values()
                    for n in e.get("source_notices", {}).values()
                    if n["accession"] == acc
                ),
                None,
            )
            if notice:
                ctx = dict(self.ctx, as_of=notice["available_at"])

            def select(filing, directory, primary):
                return self.language.file_plan(
                    filing, directory, primary,
                    focus=options.get("research_focus") or options.get("research_question")
                )

            return self.gateway.document(
                acc,
                context=ctx,
                **subset(options, "document_ids include_primary"),
                selector=select if auto else None,
            )
        except FileChoiceNeeded:
            raise
        except (ValueError, OSError):
            raise RequestError(
                "暂时无法读取所选公告文件。请核对主文和附件清单、可见时点及文件覆盖范围。"
            ) from None

    @staticmethod
    def _options(req, key):
        return dict(subset(req, "auto_documents research_focus"), **req.get("files", {}).get(key, {}))

    def _supplement(self, e, row, req):
        """An explicit change in file scope never silently reuses a narrower report."""
        doc = self._document(row["accession"], req)
        doc.update(stream=e["event_id"], seq=row["frame"]["seq"])
        for prior in reversed(list(self.s["records"].values())):
            if (
                prior["event_id"] == e["event_id"]
                and prior["accession"] == doc["id"]
                and prior["prefix"] == row["prefix"]
                and prior["origin"] != "question"
                and self._same(prior.get("material", {}), prior["frame"]["document"], doc)
            ):
                view = (
                    event_view(self.s, e["event_id"])
                    if e["tracking"] and prior["report_id"] == row["report_id"] and row["report_id"] in e["main"]
                    else report_view(self.s, prior["report_id"])
                )
                if "file_plan" in doc:
                    view["current_file_plan"] = doc["file_plan"]
                return dict(view, reused=True)
        prefix = row["prefix"]
        docs = [material(record_for(self.s, x)) for x in prefix] + [doc]
        frame = self._run(docs, prefix)
        rid = self._save(e, doc, frame, "supplement", prefix, parent_id=row["report_id"])
        return dict(report_view(self.s, rid), reused=False)

    @staticmethod
    def _same(meta, previous, doc):
        return (
            all(
                meta.get(k) == doc.get(k)
                for k in ("selected_document_ids", "missing_documents", "source_map", "ticker", "ciks")
            )
            and all(previous[k] == doc[k] for k in ("passages", "available_at", "source"))
            and all(meta[k] == doc.get(k) for k in DATES.split() if k in meta)
        )

    def research_one(self, request):
        """A directed inquiry uses the same filing snapshot and its own private approval."""
        brief = request.get("research_question")
        if brief is not None:
            brief = required(request, "research_question")
        result = self._single(request)
        if not brief or result["screen"] not in ("report", "event"):
            return result
        if result["screen"] == "report":
            key = result["record"]["report_id"]
        else:
            event = event_for(self.s, result["event"]["event_id"])
            key = self._edition(event, request["accession"])
        row = record_for(self.s, key)
        inquiries.address(self, row, brief)
        if result["screen"] == "event":
            # An explicit question belongs to this filing. Normal repeat clicks
            # still open the event and retain its full list of inquiry links.
            return dict(report_view(self.s, key), reused=True)
        result["personal_research"] = inquiries.results(self.s, row)
        return result

    def _edition(self, event, accession):
        # A saved period can still be waiting for the rest of a multi-filing batch.
        ids = event["main"] + event.get("pending", {}).get("prefix", [])
        key = next((rid for rid in ids if record_for(self.s, rid)["accession"] == accession), None)
        ensure(key is not None, "请刷新当前事件，再从研究记录选择这份公告。")
        return key

    def _single(self, request):
        acc = required(request, "accession")
        separate = request.get("separate_event", False)
        ensure(type(separate) is bool, "请确认是否要单独研究该公告。")
        selection = subset(request, "accession document_ids auto_documents include_primary "
                                    "research_question research_focus refresh")
        linked = self.s["links"].get(acc, [])
        if separate:
            # A second click may reopen a stand-alone edition, but it must
            # never attach the candidate to a pre-existing parent timeline.
            linked = [k for k in linked if event_for(self.s, k)["start"] == acc]
        if linked:
            if len(linked) > 1 and request.get("event_id") not in linked:
                return dict(screen="choose_event", **selection,
                            items=[event_card(event_for(self.s, k)) for k in linked])
            e = event_for(self.s, linked[0] if len(linked) == 1 else request["event_id"])
            rid = self._edition(e, acc)
            if _explicit_selection(request):
                return self._supplement(e, record_for(self.s, rid), request)
            if e["tracking"] and rid in e["main"]:
                return dict(event_view(self.s, e["event_id"]), reused=True)
            return dict(report_view(self.s, rid), reused=True)
        pending = [
            event_card(e) for e in self.s["events"].values() if e["tracking"] and acc in e["candidates"]
        ]
        if pending and not separate:
            return dict(
                screen="choose_event",
                **selection,
                items=pending,
                confirmed=False,
                message="这份公告可能属于跟踪中的事件。可先核对关联，也可以单独研究。",
            )
        doc = self._document(acc, request)
        event_id = uid()
        doc.update(stream=event_id, seq=1)
        frame = self._run([doc], [])
        name = public_report(frame).get("event") or doc["display_name"] + " · " + doc["filing_date"]
        e = dict(
            event_id=event_id,
            name=name,
            company=doc["display_name"],
            start=acc,
            docs=[doc],
            tracking=False,
            ended=False,
            decision=None,
            candidates={},
            unread=[],
            dismissed=[],
            checkpoint=None,
            ciks=doc["ciks"],
            initial_at=doc["available_at"],
        )
        self.s["events"][event_id] = e
        rid = self._save(e, doc, frame, "single", [])
        e.update(main=[rid], latest_report_id=rid)
        self._link(e, acc)
        return dict(report_view(self.s, rid), reused=False)

    def question(self, report_id, text):
        r = record_for(self.s, report_id)
        e = event_for(self.s, r["event_id"])
        # Use the *original* report context, even if the event has been backfilled since then.
        docs = [material(record_for(self.s, x)) for x in r["prefix"] + [report_id]]
        for doc in docs:
            doc.setdefault("display_name", e["company"])
        frame = self._run(docs, r["prefix"], text)
        rid = self._save(e, docs[-1], frame, "question", r["prefix"], question=text, parent_id=report_id)
        return report_view(self.s, rid)

    def retry_inquiry(self, report_id, inquiry_id):
        row = record_for(self.s, report_id)
        inquiries.retry(self, row, inquiry_id)
        return report_view(self.s, report_id)

    @staticmethod
    def _watch(e, extra):
        ensure(
            isinstance(extra, list)
            and all(isinstance(k, str) and len(k) == 10 and k.isascii() and k.isdigit() for k in extra),
            "请选择有效的申报主体。",
        )
        subjects = list(dict.fromkeys(e["ciks"] + extra))
        if subjects != e["ciks"]:
            e.update(ciks=subjects, checkpoint=None)
            e.pop("coverage", None)

    def track(self, e, request):
        self._watch(e, request.get("related_ciks", []))
        rid = request.get("report_id")
        if rid and rid not in e["main"]:
            row = record_for(self.s, rid)
            ensure(
                not e.get("started")
                and row["event_id"] == e["event_id"]
                and row["origin"] == "supplement"
                and row["accession"] == e["start"]
                and not row["prefix"],
                "请从当前时间线恢复跟踪。要更改原件范围，请在事件中重新选择文件。",
            )
            # A first subscription can start on the exact expanded edition the user is reading.
            doc = material(row)
            e.update(main=[rid], docs=[doc], latest_report_id=rid, initial_at=doc["available_at"])
            self._watch(e, doc["ciks"])
        if e["tracking"]:
            return dict(event_view(self.s, e["event_id"]), reused=True)
        e.update(tracking=True, decision="continue")
        record_for(self.s, e["latest_report_id"])["decision"] = "continue"
        if request.get("from_start") or e.get("started"):
            e["started"] = True
            return event_view(self.s, e["event_id"])
        e["started"] = True
        try:
            return self.scan(e, request, history=True)
        except (ValueError, OSError):
            return dict(
                event_view(self.s, e["event_id"]), warning="已加入跟踪，历史检索暂未完成，可单独重试。"
            )

    def scan(self, e, request, history=False):
        ensure(e["tracking"], "请先加入跟踪。")
        if history:
            self._watch(e, request.get("related_ciks", []))
            args = dict(seed_accession=e["start"], **subset(request, "since page_size cursor"))
            seed = next(d for d in e["docs"] if d["id"] == e["start"])
            extra = [c for c in e["ciks"] if c not in seed["ciks"]]
            if extra:
                args["related_ciks"] = extra
            name, slot = "trace_history", "history_coverage"
        else:
            ensure(not e["ended"], "此事件已结束，重新开启后可继续同步。")
            args = dict(ciks=e["ciks"], **subset(request, "page_size"))
            needs_rebuild = request.get("rebuild") or (e.get("coverage") or {}).get("rebuilding")
            if e["checkpoint"] and e.get("included_start") and not needs_rebuild:
                args["checkpoint"] = e["checkpoint"]
            else:
                args["since"] = _scan_start(e)
            name, slot = "check_updates", "coverage"
        known = {d["id"] for d in e["docs"]} | set(e["dismissed"])
        added, cursors = [], set()
        rebuilding = not history and "since" in args and bool(e["checkpoint"])
        while True:
            result = self.gateway.call(name, args, context=self.ctx)
            if (
                not history
                and "checkpoint" in args
                and result["status"] == "error"
                and (result.get("error") or {}).get("code") == "CHECKPOINT_EXPIRED"
            ):
                # Restart once on an explicit expiry, never on a transient error. A new
                # checkpoint is committed only after every page of this rescan succeeds.
                args = dict(ciks=e["ciks"], since=_scan_start(e), **subset(request, "page_size"))
                rebuilding = True
                cursors.clear()
                continue
            complete = result["status"] in ("ok", "empty") and not result["coverage"].get("gaps")
            previous = (e.get(slot) or {}).get("coverage", {}).get("unlisted_reports")
            e[slot] = subset(result, "status coverage warnings error next_cursor")
            if not history and previous:
                e[slot]["coverage"]["unlisted_reports"] = previous
            if rebuilding:
                e[slot]["rebuilding"] = True
            for item in result["data"].get("items", []):
                key = item["accession"]
                if (
                    not history
                    and item.get("change", "new") != "new"
                    and (key in known or key in e["candidates"])
                ):
                    # A later correction is not evidence as of the old filing's date.
                    # Keep the source notice separate from the immutable historical version.
                    version = digest(
                        [
                            key,
                            item["change"],
                            item.get("revision"),
                            item.get("change_at"),
                            item.get("content_sha256"),
                        ]
                    )
                    notices = e.setdefault("source_notices", {})
                    if version not in notices:
                        notices[version] = dict(item, observed_at=self.now, read=False)
                        if key in e["candidates"]:
                            _clear_comparison(e["candidates"][key])
                        added.append(key)
                    continue
                if key not in known and key not in e["candidates"]:
                    e["candidates"][key] = dict(item, origin="history" if history else "update")
                    added.append(key)

            cursor = result.get("next_cursor")
            if history or not complete or not cursor:
                if not history and complete and not cursor:
                    next_key = result.get("next_checkpoint")
                    if isinstance(next_key, str) and next_key.strip():
                        if result.get("issuer_inventory") is not None:
                            _reconcile_directory(e, result["issuer_inventory"], self.now)
                        e["checkpoint"] = next_key
                        e["included_start"] = True
                        if rebuilding:
                            e[slot].update(rebuilding=False, rebuilt=True)
                    else:
                        e[slot]["status"] = "partial"
                        e[slot]["coverage"].setdefault("gaps", []).append("checkpoint")
                        e[slot].setdefault("warnings", []).append("未取得本批检查点，下次将重新核对本批。")
                break
            ensure(cursor not in cursors, "公告服务返回重复分页，尚未推进检查点。")
            cursors.add(cursor)
            args["cursor"] = cursor
        return dict(event_view(self.s, e["event_id"]), added=added)

    def compare(self, e, keys, req):
        _require_listed(e, keys)
        # Only the selected candidates are opened. Never infer an event from common CIK alone.
        seed = next(d for d in e["docs"] if d["id"] == e["start"])
        candidates, gaps, choices = [], [], []
        fields = (
            DATES
            + " accession display_name ticker ciks form selected_document_ids source_map missing_documents warnings passages"
        )
        selection = {}
        for key in keys:
            if key in e["candidates"]:
                _clear_comparison(e["candidates"][key])
            try:
                options = self._options(req, key)
                options.setdefault(
                    "research_focus", "核对这份披露与起始事件是否有关，寻找支持或否定关联的原件。"
                )
                doc = self._document(key, options)
                candidates.append(subset(doc, fields))
                if "file_plan" in doc:
                    selection[key] = doc["file_plan"]
            except FileChoiceNeeded as exc:
                gaps.append(key)
                choices.append(exc.choice)
                if key in e["candidates"]:
                    e["candidates"][key]["file_choice"] = exc.choice
            except RequestError:
                gaps.append(key)
        notices = []
        rows = self.language.relate(subset(seed, fields), candidates, notices=notices) if candidates else []
        found = {r["accession"]: r for r in rows}
        for doc in candidates:
            key = doc["accession"]
            if key in found:
                found[key].update(**subset(doc, "selected_document_ids warnings missing_documents"))
                found[key].update(seed_source=_source_info(seed), candidate_source=_source_info(doc))
                if key in selection:
                    found[key]["file_plan"] = selection[key]
                if not found[key].get("reason"):
                    found[key]["warnings"] = [
                        *doc.get("warnings", []),
                        "本次未给出判断依据，请核对双方原件。",
                    ]
            if key in e["candidates"]:
                candidate = e["candidates"][key]
                candidate["assessment"] = deepcopy(found.get(key))
                if key in found:
                    candidate["comparison_id"] = found[key]["comparison_id"] = uid()
                    candidate["comparison_parent"] = e["latest_report_id"]
                    if req.get("bind_confirmation") is True:
                        candidate["requires_new_confirmation"] = True
                candidate["compared_files"] = doc["selected_document_ids"]
                candidate["compared_missing"] = doc["missing_documents"]
                candidate["compared_plan"] = selection.get(key)
                candidate["comparison_hash"] = _comparison_hash(doc)
        return dict(
            screen="association",
            items=rows,
            missing=gaps,
            file_choices=choices,
            file_plans=selection,
            seed_source=_source_info(seed),
            warnings=notices,
            unresolved=[k for k in keys if k not in found],
        )

    def attach(self, e, keys, req):
        _require_listed(e, keys)
        _require_comparison(e, keys, req)
        bound = "expected_comparison" in req
        ensure(e["tracking"], "请先加入跟踪。")
        ensure(not e.get("pending"), "请先继续上次未完成的研究。")
        docs = {doc["id"]: deepcopy(doc) for doc in e["docs"]}
        changed = set()
        for key in keys:
            options = self._options(req, key)
            candidate = e["candidates"].get(key, {})
            refreshing = req.get("refresh") is True or _explicit_selection(options)
            ensure(not (bound and refreshing), STALE_COMPARISON)
            if key in docs and not refreshing:
                continue
            reviewed = not refreshing and candidate.get("compared_files")
            if reviewed:
                # Reopen precisely the previewed files, even if more are now available.
                options = dict(document_ids=reviewed)
            doc = self._document(key, options)
            if reviewed:
                if candidate.get("compared_plan"):
                    doc["file_plan"] = deepcopy(candidate["compared_plan"])
                omitted = [
                    k
                    for k in candidate.get("compared_missing", [])
                    if k not in doc["selected_document_ids"] and k not in doc["missing_documents"]
                ]
                if omitted:
                    doc["missing_documents"].extend(omitted)
                    doc["warnings"].append("沿用核对时的阅读范围，以下文件未读到：" + "、".join(omitted))
            if bound:
                ensure(candidate["comparison_hash"] == _comparison_hash(doc), STALE_COMPARISON)
            if key in docs and self._same(docs[key], docs[key], doc):
                continue
            docs[key] = doc
            changed.add(key)
        if not changed:
            return dict(event_view(self.s, e["event_id"]), reused=True)
        docs = sorted(docs.values(), key=lambda x: (timestamp(x["available_at"]), x["id"]))
        for i, doc in enumerate(docs, 1):
            doc.update(stream=e["event_id"], seq=i)
        start = next(
            i
            for i, d in enumerate(docs)
            if d["id"] in changed or i >= len(e["docs"]) or d["id"] != e["docs"][i]["id"]
        )
        e["pending"] = dict(
            docs=docs,
            prefix=e["main"][:start],
            remaining=[d["id"] for d in docs[start:]],
            changed=sorted(changed),
        )
        if bound:
            e["pending"]["expected_comparison"] = req["expected_comparison"]
        return self.resume(e)

    def cancel_batch(self, e):
        job = e.pop("pending", None)
        if job:
            known = {d["id"] for d in e["docs"]}
            for doc in job["docs"]:
                key = doc["id"]
                if key not in known:
                    links = self.s["links"].get(key, [])
                    if e["event_id"] in links:
                        links.remove(e["event_id"])
            # Completed reports remain in personal history. The public event did not switch.
        return event_view(self.s, e["event_id"])

    def resume(self, e):
        ensure(e["tracking"], "继续研究前请先恢复跟踪。")
        job = e.get("pending")
        ensure(job, "当前没有未完成的分期研究。")
        changed = job.get("changed", job["remaining"])
        _require_listed(e, changed)
        _require_comparison(e, changed, job)
        docs, prefix = job["docs"], job["prefix"]
        known = {d["id"] for d in e["docs"]}
        while job["remaining"]:
            i = len(prefix)
            doc = docs[i]
            try:
                frame = self._run(docs[: i + 1], prefix)
            except RequestError as exc:
                # Reopening the timeline must show the same reason until resume or cancellation.
                job["warning"] = str(exc)
                return event_view(self.s, e["event_id"])
            origin = (
                "revised_context"
                if doc["id"] in known
                else (
                    "backfill"
                    if timestamp(doc["available_at"]) < timestamp(e["docs"][-1]["available_at"])
                    else "update"
                )
            )
            rid = self._save(e, doc, frame, origin, prefix)
            if origin == "update":
                inquiries.on_update(self, e, self.s["records"][rid])
            prefix.append(rid)
            self._link(e, doc["id"])
            job["remaining"].pop(0)
        replaced = known.intersection(job.get("changed", []))
        if e["start"] in replaced:
            for c in e["candidates"].values():
                _clear_comparison(c)
        for acc, association in e.get("associations", {}).items():
            if e["start"] in replaced or acc in replaced:
                if association.get("assessment"):
                    association["prior_assessment"] = association.pop("assessment")
                    association["needs_review"] = True
        e["unread"] = unread(e)
        for doc in docs:
            if doc["id"] not in known and timestamp(doc["available_at"]) >= timestamp(
                e["docs"][-1]["available_at"]
            ):
                e["unread"].append(doc["id"])
            self._watch(e, doc["ciks"])
            self._link(e, doc["id"])
            candidate = e["candidates"].pop(doc["id"], None)
            if doc["id"] not in known:
                association = dict(confirmed_at=self.now, origin=(candidate or {}).get("origin", "manual"))
                if candidate:
                    association.update(subset(candidate, "basis"))
                    if candidate.get("comparison_hash") == _comparison_hash(doc):
                        association.update(subset(candidate, "assessment"))
                    elif candidate.get("assessment"):
                        association.update(needs_review=True, prior_assessment=candidate["assessment"])
                e.setdefault("associations", {})[doc["id"]] = association
        e.update(main=prefix, docs=docs, latest_report_id=prefix[-1])
        del e["pending"]
        return event_view(self.s, e["event_id"])
