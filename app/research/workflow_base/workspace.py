"""One filing. Assemble isolated messages, serve tools, and record observable turns."""

from copy import deepcopy

from common.bridge import digest
from ..client import FULL_WIRE_BYTES, ModelError
from ..learning.library import Library, reference
from ..learning.run import store
from ..model import compact, decode
from ..research.channel import MissingReplay
from .memory import context
from .prompts import PROMPTS, ROLES
from .sources import Archive
from .records import index, items, normalize, rows, strings, text, token


def size(data):
    return len(compact(compact(data)).encode())


def share(result):
    """Internal debugging and study proposals never form part of a colleague's evidence."""
    if isinstance(result, list):
        return [share(v) for v in result]
    if isinstance(result, dict):
        return {
            k: share(v)
            for k, v in result.items()
            if token(k) not in ("decision_note", "method_suggestion")
        }
    return result


class Workspace:
    # Transport and work log hooks shared by the two six-role protocols.
    prompts = PROMPTS
    stage_prefix = "workflow_base"
    reserved = 0
    actions = ("consult", "search", "methods", "lookup", "work")
    actors = {"search": "case", "select": "data"}
    decode = staticmethod(decode)

    def research_facts(self):
        from .sources import project

        out = project(self.old, self.reading, self.archive)
        refs = [{k: e[k] for k in ("id", "index", "field")} for e in out["evidence"]]
        return dict(out, evidence=refs)

    def author_inputs(self):
        from ..research.scenarios import calculate
        from .sources import can_calculate

        terms = self.research_facts()
        estimate = (
            calculate(self.req, terms["terms"])
            if self.cfg["show_spread"] and can_calculate(terms)
            else None
        )
        return dict(terms=terms, calculation=estimate)

    def review_inputs(self):
        return dict(terms=self.research_facts())

    def remember(self, report, state, event):
        """Subclasses can add their own notes before the shared memory is sealed."""

    def previous(self, role):
        return context(self.old, role)

    def interpret(self, role, job, result):
        return normalize(result, self.archive.problems)

    def decode_turn(self, role, job, raw, info):
        return self.decode(raw)

    def __init__(self, analyst, req, log, key):
        self.cfg, self.channel = analyst.cfg, analyst.channel
        self.req, self.old = req, req["previous"] or {}
        self.archive = Archive(req)
        self.doc = self.archive.doc
        self.key, self.log, self.card = key, log, analyst.pack["card"]
        self.events, self.gaps, self.checkpoints = [], [], []
        self.coverage, self.library = {}, None
        self.reading, self.case, self.tracking, self.draft = {}, {}, {}, {}
        self.submissions, self.reviews, self.drafts = [], [], []
        self.coordination, self.round = {}, 1
        self.hits = []
        self.supplemental_reviews = []
        self.replies, self.unlinked_items, self.serial = [], [], 0

    def unlinked(self, kind, value):
        self.unlinked_items.append(dict(kind=kind, value=deepcopy(value)))
        self.archive.problems.append(dict(unlinked=kind, event=len(self.events)))

    def observations(self):
        result = []
        for row in rows(self.reading.get("observations")):
            result.append(dict(row, sources=self.archive.locate(row.get("sources"))))
        return result

    def remaining(self):
        return self.cfg["calls_per_filing"] - len(self.log)

    def gap(self, job, reason):
        self.gaps.append(dict(step=job, reason=reason))

    def record(self, role, job, output, inputs, source="local", status="ok"):
        event = dict(
            id=len(self.events) + 1,
            parent=len(self.events) or None,
            role=role,
            job=job,
            round=self.round,
            reason=inputs.get("task", job),
            status=status,
            source=source,
            inputs=inputs,
            output=deepcopy(share(output)),
            submitted=deepcopy(output),
        )
        if isinstance(output, dict):
            event["decision_note"] = output.get("decision_note")
            recap = output.get("recap")
            event["method_suggestion"] = output.get("method_suggestion") or (
                recap.get("method_suggestion") if isinstance(recap, dict) else None
            )
        self.events.append(event)
        return event

    def save(self):
        self.checkpoints.append(dict(event=len(self.events), attempts=len(self.log)))
        if self.channel.live:
            store(
                self.channel.folder / ("work-" + self.key + ".json"),
                dict(
                    trigger=self.doc["id"],
                    events=self.events,
                    gaps=self.gaps,
                    checkpoints=self.checkpoints,
                ),
            )

    def open_filing(self):
        lines = dict(enumerate(self.doc["passages"]))
        limit = self.cfg["full_text_max_chars"]
        chars = sum(map(len, lines.values()))
        full = chars <= limit and size(lines) < FULL_WIRE_BYTES - 28000
        self.coverage = dict(
            strategy="full_text" if full else "selective",
            characters=chars,
            paragraphs=len(lines),
            max_chars=limit,
        )
        if full:
            self.archive.opened = lines
        else:
            preview = {
                i: s if len(s) <= 140 else s[:90] + " … " + s[-50:] for i, s in lines.items()
            }
            result = self.ask(
                "select", "select", "选择需通读的段落", 7, preview=preview, character_budget=limit
            )
            for i in items(result.get("paragraphs")):
                i = index(i)
                if (
                    type(i) is int
                    and i in lines
                    and i not in self.archive.opened
                    and len(lines[i]) <= limit
                ):
                    self.archive.opened[i] = lines[i]
                    limit -= len(lines[i])
            self.coverage.update(
                opened=sorted(self.archive.opened), unread=len(lines) - len(self.archive.opened)
            )
        return bool(self.archive.opened)

    def packet(self, role, task, reserve, payload):
        previous = self.previous(role)
        history = previous.pop("history")
        msg = dict(
            document=self.doc["id"],
            as_of=self.req["as_of"],
            ticker=self.doc["ticker"],
            passages=self.archive.opened,
            coverage=self.coverage,
            previous=previous,
            task=task,
            extra_turns=max(0, self.remaining() - reserve - 1),
            archive=[
                dict(
                    id=k,
                    kind=d["kind"],
                    as_of=d["available_at"],
                    paragraphs=len(d.get("passages", [])),
                )
                for k, d in self.archive.docs.items()
            ],
            work=[
                dict(event=e["id"], role=e["role"], job=e["job"])
                for e in self.events
                if e["source"] != "local" and e["status"] == "ok"
            ],
            **payload,
        )
        if role in ("master", "research"):
            msg["method_hint"] = self.req["policy"]["instruction"]
        previous.update(history=[], omitted=[], originals={}, coverage={})
        room = FULL_WIRE_BYTES - size(msg) - size(self.prompts[role]) - 3072
        for entry in history:
            cost = size(entry) + 2
            if cost <= room:
                previous["history"].insert(0, entry)
                room -= cost
            else:
                previous["omitted"].append(entry["document"])
        # Current text and authored records take precedence. A past opinion is never an original.
        for doc in reversed(list(self.archive.docs.values())[:-1]):
            if doc["kind"] != "filing":
                continue
            key = doc["id"]
            originals = dict(enumerate(doc["passages"]))
            cost = size(originals) + size(key) + 32
            if cost <= room:
                previous["originals"][key] = originals
                previous["coverage"][key] = "full"
                room -= cost
            else:
                previous["coverage"][key] = "lookup"
        return msg

    def turn(self, role, job, task, reserve, payload):
        if self.remaining() <= reserve:
            self.gap(job, "budget")
            return {}
        msg = self.packet(role, task, reserve, payload)
        system = self.prompts[role]
        messages = [dict(role="system", content=system), dict(role="user", content=compact(msg))]
        stage = f"{self.stage_prefix}_{role}_{len(self.events) + 1}"
        info = dict(
            stage=stage,
            task=task,
            paragraphs=len(self.archive.opened),
            history=dict(
                included=[r["document"] for r in msg["previous"]["history"]],
                omitted=msg["previous"]["omitted"],
                coverage=msg["previous"]["coverage"],
            ),
            attachments=list(payload),
            message_hash=digest(messages),
        )
        for k in ("asked_by", "in_reply_to", "mode"):
            if k in payload:
                info[k] = payload[k]
        start = len(self.log)
        self.channel.reserve_for_later = reserve + self.reserved
        error, result = None, {}
        try:
            raw = self.channel.turn(self.doc["id"], self.key, stage, messages, self.log)
        except MissingReplay:
            raise
        except (ModelError, TimeoutError):
            error = "transport"
        else:
            try:
                result = self.decode_turn(role, job, raw, info)
                compact(result)
                digest(result)
            except (ValueError, RecursionError):
                error, result = "format", {}
        finally:
            self.channel.reserve_for_later = 0
        info["attempts"] = len(self.log) - start
        source = self.channel.mode(self.log[start:]) if info["attempts"] else "local"
        structured = self.interpret(role, job, result)
        actor = self.actors.get(role, role)
        event = self.record(
            actor,
            "request" if token(structured.get("action")) in self.actions else job,
            result,
            info,
            source,
            "failed" if error else "ok",
        )
        if error:
            self.gap(job, error)
            event["incomplete"] = dict(reason=error)
        self.save()
        return share(structured)

    def lookup(self, request):
        key = text(request.get("document"))
        doc = self.archive.docs.get(key)
        if not doc:
            return dict(notice="只能查目录内的可见材料。")
        if request.get("record"):
            entry = next(
                (r for r in self.old.get("memory", {}).get("history", []) if r["document"] == key),
                None,
            )
            return dict(record=entry) if entry else dict(notice="该期没有完整研究稿。")
        if doc["kind"] == "quote":
            return dict(id=key, price=doc["price"], unit=doc["unit"], as_of=doc["available_at"])
        lines = dict(enumerate(doc["passages"]))
        wanted = items(request.get("paragraphs", list(lines)))
        chosen = {i: s for i, s in lines.items() if i in wanted or str(i) in wanted}
        if not chosen or size(chosen) + size(self.archive.opened) > FULL_WIRE_BYTES - 30000:
            return dict(notice="请核对编号，并按需指定少量原段。")
        if key == self.doc["id"]:
            self.archive.opened.update(chosen)
            self.coverage.update(
                opened=sorted(self.archive.opened), unread=len(lines) - len(self.archive.opened)
            )
            return dict(opened=list(chosen))
        return dict(document=key, passages=chosen, as_of=doc["available_at"])

    def search(self, request):
        query = text(request.get("query"))
        ids = strings(request.get("open_ids"))
        hits = self.library.retrieve(query, ids)
        selected, omitted = [], []
        room = FULL_WIRE_BYTES - size(self.archive.opened) - 36000
        for hit in hits:
            if size(hit) > room:
                pages = list(hit["text"])
                while pages and size(pages) + 1500 > room:
                    center = hit["match_page"]
                    pages.pop(0 if center - pages[0]["page"] > pages[-1]["page"] - center else -1)
                if not pages:
                    omitted.append(hit["id"])
                    continue
                hit = dict(
                    hit,
                    complete=False,
                    text=pages,
                    pages=[p["page"] for p in pages],
                    sha256=digest(pages),
                )
            room -= size(hit)
            selected.append(hit)
        refs = [reference(hit) for hit in selected]
        self.hits.extend(refs)
        self.record(
            "case", "retrieve", dict(hits=refs, omitted=omitted), dict(query=query, open_ids=ids)
        )
        return dict(book_hits=selected, omitted_sections=omitted)

    def ask(self, role, job, task, reserve, **payload):
        """A colleague can consult or look up material and resume with a reserved reply."""
        while True:
            result = self.turn(role, job, task, reserve, payload)
            action = token(result.get("action"))
            if action not in self.actions or role in (
                "search",
                "select",
            ):
                return result
            if self.remaining() <= reserve:
                self.gap(job, "budget")
                return {}
            if action == "search" and role == "case" and self.library:
                payload.update(self.search(result))
                continue
            if action == "calculate":
                reply = self.calculate(role, result)
            elif action == "methods" and role == "case":
                reply = self.card
            elif action == "lookup":
                reply = self.lookup(result)
                self.record(role, "lookup", reply, dict(document=result.get("document")))
            elif action == "work":
                i = index(result.get("event"))
                prior = self.events[i - 1] if type(i) is int and 0 < i < len(self.events) else {}
                reply = (
                    prior.get("output")
                    if prior.get("status") == "ok"
                    else dict(notice="无此成果。")
                )
            elif action == "consult":
                target, question = token(result.get("target")), text(result.get("question"))
                if target not in ROLES or target == role or not question:
                    reply = dict(notice="请指定同事与具体问题。")
                else:
                    args = dict(
                        mode="advice",
                        asked_by=role,
                        question=question,
                        in_reply_to=self.events[-1]["id"],
                    )
                    if target == "research" and self.draft:
                        args["current_draft"] = self.draft
                    if target == "data" and self.reading:
                        args["current_reading"] = self.reading
                    if target == "tracking" and self.tracking:
                        args["current_tracking"] = self.tracking
                    reply = (
                        self.read_book(question, reserve + 1, **args)
                        if target == "case"
                        else self.ask(target, "advice", question, reserve + 1, **args)
                    )
            else:
                return result
            if "reply" in payload:
                payload.setdefault("earlier_replies", []).append(payload["reply"])
            payload["reply"] = reply

    def read_book(self, task, reserve, **kwargs):
        if self.library is None:
            try:
                self.library = Library.local()
            except (ValueError, OSError):
                self.gap("case", "library_unavailable")
                return {}
        request = self.ask(
            "search",
            "query",
            task,
            reserve + 1,
            catalog=self.library.catalog,
            reading=self.reading,
            **kwargs,
        )
        if not request:
            return {}
        start = len(self.hits)
        result = self.ask(
            "case",
            "advice" if kwargs else "compare",
            task,
            reserve,
            reading=self.reading,
            tracking=self.tracking,
            **self.search(request),
            **kwargs,
        )
        if not result:
            return {}
        hits = self.hits[start:]
        refs = rows(result.get("references"))
        for ref in refs:
            opened = [p for h in hits if h["id"] == ref.get("id") for p in h["pages"]]
            pages = [index(p) for p in items(ref.get("pages"))]
            ref["located"] = bool(pages and all(type(p) is int and p in opened for p in pages))
        return dict(result, document=self.doc["id"], retrieved=hits, references=refs)
