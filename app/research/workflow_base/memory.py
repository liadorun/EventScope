"""Append-only publication history and agent-maintained research items."""

from copy import deepcopy

from common.bridge import digest
from .records import flag, resolve, rows, text


def fresh():
    return dict(
        schema="research_memory.v1",
        history=[],
        origins={},
        confirmations={},
        sequence=0,
        first_view=None,
        last_view=None,
        queue=[],
        active=[],
        totals={},
    )


def update_items(state, event, w):
    """Link explicit statements, preserving every version and every unresolved reference."""
    prior = {i["id"]: i for i in state["queue"] + state["active"]}
    # Include retired identifiers to detect numbers that lost trailing zeroes.
    ids = {i["id"]: i for e in state["history"] for i in e["opened"]}
    ids.update(prior)
    pending = {i["ref"]: i for i in state.get("unlinked", [])}
    closed = set()
    event["unlinked"] = []
    for change in rows(w.tracking.get("updates"), "note"):
        key = resolve(change.get("id", change.get("ref")), ids)
        close = flag(change.get("close", False))
        note = text(change.get("note"))
        replacement = text(change.get("text"))
        if key not in prior or close is None or not (note or replacement or close):
            w.unlinked("update", change)
            continue
        original = prior[key]
        refs = w.archive.locate(change.get("sources"))
        update = dict(
            id=key,
            ref=original["ref"],
            kind=original["kind"],
            document=event["document"],
            original=original["original"],
            origin=original["origin"],
            original_sources=original["sources"],
            note=note,
            sources=refs,
            close=close,
        )
        if replacement:
            original["text"] = update["text"] = replacement
        if close:
            closed.add(key)
            if not refs:
                w.archive.problems.append(dict(uncited_close=key))
        elif "close" in change:
            closed.discard(key)
        repair = text(change.get("reconciles"))
        if repair in pending:
            update["reconciles"] = pending.pop(repair)["ref"]
        event["updates"].append(update)
        original["latest"] = update
    for key in closed:
        del prior[key]
    for kind, entries in (
        ("question", w.tracking.get("watch")),
        ("hypothesis", w.draft.get("hypotheses")),
    ):
        for proposal in rows(entries):
            if "id" in proposal:
                w.unlinked(kind, proposal)
                continue
            key = f"{event['sequence']}.{len(event['opened']) + 1}"
            row = dict(
                id=key,
                ref="M-" + key.replace(".", "-"),
                proposed_as=proposal["ref"],
                kind=kind,
                origin=event["document"],
                created_at=event["as_of"],
                text=proposal["text"],
                original=proposal["text"],
                basis=text(proposal.get("basis")),
                test=text(proposal.get("test")),
                assumption=text(proposal.get("assumption")),
                sources=w.archive.locate(proposal.get("sources")),
            )
            repair = text(proposal.get("reconciles"))
            if repair in pending:
                row["reconciles"] = pending.pop(repair)["ref"]
            event["opened"].append(row)
            prior[key] = row
    for i, entry in enumerate(w.unlinked_items, 1):
        ref = f"U-{event['sequence']}-{i}"
        pending[ref] = dict(
            entry,
            ref=ref,
            document=event["document"],
            as_of=event["as_of"],
            sources=w.archive.locate(entry["value"].get("sources")),
        )
        event["unlinked"].append(pending[ref])
    state["unlinked"] = list(pending.values())
    state["active"] = [i for i in prior.values() if i["kind"] == "hypothesis"]
    state["queue"] = [i for i in prior.values() if i["kind"] == "question"]
    state["totals"] = dict(questions=len(state["queue"]), hypotheses=len(state["active"]))
    event["questions"] = [
        dict(i, status="opened") for i in event["opened"] if i["kind"] == "question"
    ]
    event["questions"] += [
        dict(i, status="closed" if i["close"] else "updated")
        for i in event["updates"]
        if i["kind"] == "question"
    ]
    return closed


def commit(req, report, workspace=None):
    """An interrupted run advances the document cursor, never the last authored view."""
    old = req["previous"] or {}
    state = deepcopy(old.get("memory") or fresh())
    state["sequence"] += 1
    doc = req["visible"][-1]
    key = doc["id"]
    stamp = dict(document=key, as_of=req["as_of"])
    event = dict(
        **stamp,
        kind=doc["kind"],
        sequence=state["sequence"],
        parent=state.pop("head", None),
        changes=report["changes"],
        opened=[],
        updates=[],
        questions=[],
        judgment=None,
    )
    retired = set()
    for change in report["changes"]:
        if change["key"] not in report.get("field_holds", {}):
            state["origins"][change["key"]] = stamp
    for ev in report["evidence"]:
        if ev["field"] in report["terms"] and ev["id"] == key:
            state["confirmations"][ev["field"]] = stamp
    if workspace is not None:
        w = workspace
        view = text(w.draft.get("summary"))
        event["status"] = report["delivery"]["status"]
        if view:
            retired = update_items(state, event, w)
            report["delivery"]["unlinked_count"] = len(state["unlinked"])
            report["delivery"]["item_updates"] = event["updates"]
            report["delivery"]["unlinked_notes"] = [
                dict(
                    ref=i["ref"],
                    document=i["document"],
                    sources=i["sources"],
                    note=text(i["value"].get("note")) or text(i["value"].get("text")),
                )
                for i in event["unlinked"]
            ]
            checks = [q["text"] for q in state["queue"]]
            report["next_checks"] = checks + [s for s in report["next_checks"] if s not in checks]
            judgment = dict(
                view=view,
                priority=report["category"],
                as_of=req["as_of"],
                recap=report["recap"],
                delivery=report["delivery"],
            )
            event["judgment"] = judgment
            state["last_view"] = dict(document=key, **judgment)
            if not state["first_view"]:
                state["first_view"] = state["last_view"]
            refs = sorted({e["index"] for e in report["evidence"] if e["id"] == key})
            entry = dict(
                **stamp,
                view=view,
                refs=refs,
                event=text(w.reading.get("event")),
                observations=w.observations(),
                proposed_updates=w.reading.get("updates", {}),
                field_holds=report["field_holds"],
                unlinked=event["unlinked"],
                recap=report["recap"],
                terms=report["terms"],
                category=report["category"],
                author_category=report["delivery"]["author_category"],
                changes=report["changes"],
                risks=report["risks"],
                missing=report["missing"],
                next_checks=report["next_checks"],
                opened=event["opened"],
                updates=event["updates"],
                delivery=report["delivery"],
                case_memory=w.case,
                tracking_note=text(w.tracking.get("summary")),
            )
            state["history"].append(deepcopy(entry))
        else:
            report["next_checks"] = list(old.get("next_checks", []))
            state.setdefault("interruptions", []).append(
                dict(
                    **stamp,
                    gaps=report["delivery"]["gaps"],
                    reading=w.reading,
                    tracking=w.tracking,
                    recap=report["recap"],
                )
            )
    if workspace is not None:
        workspace.remember(report, state, event)
    report["tracking"] = dict(
        active=True,
        status=event.get("status", "quote"),
        previous_id=old.get("trigger_id"),
        pending=report["next_checks"],
        resolved=[],
        retired=[u for u in event["updates"] if u["close"] and u["id"] in retired],
    )
    state["head"] = digest(dict(event=event, snapshot=state))
    report.update(
        memory=state,
        research=dict(
            schema="research.v1", event=event, origin=report["mode"] if workspace else "quote_only"
        ),
    )


def context(previous, role):
    """Keep disclosed terms, open questions and authored opinions distinguishable."""
    state = previous.get("memory") or fresh()
    result = dict(
        terms=previous.get("terms", {}),
        origins=state["origins"],
        field_holds=previous.get("field_holds", {}),
        unlinked=state.get("unlinked", []),
        confirmations=state["confirmations"],
        items=state["queue"] + state["active"],
        interruptions=state.get("interruptions", []),
        history=[],
    )
    if role in ("master", "research", "tracking"):
        for entry in reversed(state["history"]):
            result["history"].append(
                {
                    k: entry[k]
                    for k in (
                        "document",
                        "as_of",
                        "view",
                        "author_category",
                        "risks",
                        "missing",
                        "next_checks",
                        "recap",
                        "updates",
                        "opened",
                        "field_holds",
                        "tracking_note",
                        "observations",
                        "refs",
                        "proposed_updates",
                    )
                }
            )
            record = result["history"][-1]
            record["prior_opinions"] = {
                k: entry["delivery"][k]
                for k in (
                    "status",
                    "basis",
                    "unverified",
                    "note",
                    "differences",
                    "exchanges",
                    "unmatched_responses",
                    "author_notes",
                )
            }
            if role == "master" and entry.get("case_memory"):
                record["case"] = entry["case_memory"]
    return result
