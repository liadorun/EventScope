"""Optional internal study view for 实验评测. Input is an existing 研究后端 feed, never a dataset."""
from copy import deepcopy

from common.bridge import digest, require
from common.handoff import verify_feed
from .engine import seal
from .lead import notebook
from .cooperation import shared_notes, verify_cooperation
from .delivery import verify_delivery
from .explanations import engineering_trace


def study_rows(feed):
    """Expose decisions and their provenance in disclosure order, with no scoring or labels."""
    previous = {}
    rows = []
    for frame in verify_feed(feed)["frames"]:
        r = frame["report"]
        stream = frame["stream"]
        team = r["orchestration"]["team"]
        require(team.get("profile")=="agents" and r["report_sha256"]==seal(r) and
                r["meta"]["policy_sha256"]==digest(feed["policy"]),"需要同一策略的新版研究记录")
        event = r.get("research",{}).get("event")
        state = r.get("memory",{})
        before = previous.get(stream,{})
        if event:
            require(event["parent"]==before.get("head") and event["document"]==frame["trigger_id"],
                    "同一交易的前后研究记录不连续")
            previous[stream] = state
        if team.get("workflow") in ("basic_team","workflow_base","team_workflow"):
            from ..workflow_base.study import project
            row=project(frame,before)
            if team["workflow"]=="team_workflow":
                from ..team_workflow.team import study_fields
                row.update(study_fields(frame))
            rows.append(row)
            continue
        events = team["events"]
        def responses(role):
            return [e["output"] for e in events if e["role"]==role and e["status"]=="ok"
                    and e["job"]!="read"]
        lead = team.get("workflow")=="v4.1"
        authors = ([e["output"] for e in events if e["role"]=="master" and
                    e["job"] in ("compose","revise") and e["status"]=="ok"]
                   if lead else responses("research"))
        facilitated = team.get("workflow") in ("v6.0","v6.1")
        six = facilitated or team.get("workflow") in ("v5.0","v5.1")
        work = shared_notes(events) if six else notebook(events) if lead else []
        if six:
            (verify_delivery if facilitated else verify_cooperation)(r)
            authors = [e["output"] for e in events if e["role"]=="research" and
                       e["job"] in ("draft","revise") and e["status"]=="ok"]
        drafts = team.get("submissions",authors)
        require(len(team["reviews"])<=len(drafts) and all(digest(draft)==review["draft"]
                for draft,review in zip(drafts,team["reviews"])),"草稿与复审记录不符")
        decisions = [e["output"] for e in events if e["job"]=="decide" and e["role"]=="master"
                     and e["status"]=="ok" and isinstance(e["output"],dict)]
        suggestion = None
        if six and (team["status"]=="approved" or (facilitated and r.get("delivery"))):
            suggestion = next((e.get("method_suggestion") for e in reversed(events)
                               if e["role"]=="tracking" and e["job"] in ("compare","reflect")),None)
        if (lead or team.get("workflow")=="v4.0") and team["status"]=="approved":
            require(team["reviews"] and team["reviews"][-1]["decision"]=="pass"
                    and len(team["reviews"])==len(drafts) and decisions and
                    decisions[-1]["action"].strip().lower()=="publish","缺少审稿或发布记录")
            suggestion = (drafts[-1].get("recap") or {}).get("method_suggestion")
        rows.append(dict(stream=stream,trigger=frame["trigger_id"],as_of=frame["as_of"],
            policy=feed["policy"]["id"],mode=r["mode"],category=r["category"],status=team["status"],
            previous=before.get("last_view"),judgment=(event or {}).get("judgment"),
            changes=r["changes"],evidence=r["evidence"],risks=r["risks"],missing=r["missing"],
            assignments=[e["output"] for e in events if e["job"]=="decide" and isinstance(e["output"],dict)],
            drafts=drafts,workflow=team.get("workflow","v2"), document=frame["document"],
            readings=([e["output"] for e in events if e["role"]=="data" and e["job"]=="inspect"
                       and e["status"]=="ok"] if six else responses("data")),
            author_drafts=authors,recap_drafts=([e["recap"] for e in events if "recap" in e]
                                              if six else responses("recap")),
            working_memory=work,author_role=("master" if lead else "research") if authors else None,
            work_access=[dict(stage=e["inputs"]["stage"],role=e["role"],job=e["job"],**e["inputs"]["work_access"])
                         for e in events if "work_access" in e["inputs"]],
            research_notes=[entry for entry in work if entry["role"]=="research"],
            research_facts=[e["facts"] for e in events if "facts" in e],
            master_decisions=decisions,checks=responses("check"),method_suggestion=suggestion,
            incomplete=[dict(role=e["role"],job=e["job"],stage=e["inputs"].get("stage"),**e["incomplete"])
                        for e in events if "incomplete" in e],
            independent_review=[e["output"] for e in events if e["job"]=="blind" and e["status"]=="ok"],
            lookups=[e["output"] for e in events if e["job"]=="lookup" and e["status"]=="ok"],
            reader_drafts=[e["submitted"] for e in events if "submitted" in e and
                           (not six or e["role"]=="data")],
            history_access=[dict(stage=e["inputs"]["stage"],**e["inputs"]["history"])
                            for e in events if "history" in e["inputs"]],
            history=before.get("history",[]),terms=r["terms"],next_checks=r["next_checks"],
            recap=((event or {}).get("judgment") or {}).get("recap"),
            approved_entry=(state.get("history") or [None])[-1] if (event or {}).get("judgment") else None,
            reviews=team["reviews"],failure=team.get("failure"),error=r.get("error"),
            event=event,usage=r["usage"],report_sha256=r["report_sha256"],
            config_sha256=r["meta"]["config_sha256"],card_sha256=r["meta"]["card_sha256"],
            engine_commit=r["meta"].get("engine_commit")))
        if six:
            if facilitated:
                rows[-1].update(engineering_trace=engineering_trace(team),
                    delivered_entry=rows[-1].get("approved_entry"),approved_entry=None,
                    delivery=r.get("delivery"),coordination=[n for n in work if n["job"]=="coordinate"],
                    checkpoints=team.get("checkpoints",[]))
            rows[-1].update(case_memory=r.get("case_memory"),
                retrievals=[dict(id=e["id"],**e["inputs"],**e["output"]) for e in events if e["job"]=="retrieve"],
                consultations=[n for n in work if n["job"] in ("consult","advice")],
                checks=[n["result"] for n in work if n["role"]=="data" and n["job"]=="advice"])
    return deepcopy(rows)
