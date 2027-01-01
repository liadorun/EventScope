"""Compact event memory. Only reviewed reports call record(); no shared global memory."""
from copy import deepcopy

from common.bridge import require
from .thesis import shape,read_refs
from .language import grounded


def recall_queue(state):
    """Bound model input and rotate older questions without dropping them from storage."""
    rows=state.get("queue",[])
    if len(rows)<=5:
        return rows
    # The queue can grow every period. Rank by the last real review instead
    # of taking a modulo of its changing length. Ties keep creation order.
    seen=state.get("question_seen",{})
    return rows[-2:]+sorted(rows[:-2],key=lambda row:seen.get(row["id"],0))[:3]


def check_answers(raw,req,opened,result):
    """Only a cited response to an earlier visible question can close it."""
    require(isinstance(raw,list) and len(raw)<=3,"本期最多回答三个旧问题")
    state=(req.get("previous") or {}).get("memory",{})
    prior={q["id"]:q for q in recall_queue(state)}
    done={}
    for row in raw:
        shape(row,"id answer refs")
        key=row["id"]
        require(isinstance(key,str) and key in prior and key not in done,"待查问题编号重复或不属于可见前情")
        refs=read_refs(row["refs"],opened,req["trigger_id"],result)
        answer=grounded(row["answer"],"answers.answer",[x["quote"] for x in refs],terms=result.get("terms"))
        require(not answer.endswith(("?","？")),"回答须有明确结论及本期证据")
        done[key]=dict(question=prior[key]["text"],answer=answer,refs=refs)
    return done


def record(old,state,event,proposal,changes,ending):
    """Persist all pending questions, a rolling filing summary and latest verified fact origins."""
    from .semantics import norm
    trigger=event["document"]
    filing=event["kind"]=="filing"
    state.update(queue=deepcopy(old.get("queue",[])),question_count=old.get("question_count",0),
                 recent=deepcopy(old.get("recent",[])),origins=deepcopy(old.get("origins",{})),
                 filing_count=old.get("filing_count",0)+int(filing))
    state["question_seen"]=dict(old.get("question_seen",{}))
    event.update(questions=[],changes=deepcopy(changes))
    for change in changes:
        key=change["key"]
        if change["after"] in (None,"unknown"):
            state["origins"].pop(key,None)
        else:
            state["origins"][key]=dict(document=trigger,as_of=event["as_of"])
    if not filing:
        return
    answers=(proposal or {}).get("answers",{})
    partial=(proposal or {}).get("partial",{})
    observations=(proposal or {}).get("observations",{})
    remaining=[]
    for row in state["queue"]:
        key=row["id"]
        if key in partial:
            row["last_partial"]=deepcopy(partial[key])
        if key in observations:
            row["last_observation"]=deepcopy(observations[key])
        if key in answers:
            answer=answers[key]
            require(row["text"]==answer["question"] and answer["refs"] and
                    all(x["id"]==trigger for x in answer["refs"]),"待查问题缺少本期依据")
            event["questions"].append(dict(row,status="answered",answer=answer["answer"],
                                           refs=deepcopy(answer["refs"])))
        elif ending:
            event["questions"].append(dict(row,status="retired"))
        else:
            if key in partial:
                event["questions"].append(dict(row,status="partial"))
            elif key in observations:
                event["questions"].append(dict(row,status="open"))
            remaining.append(row)
    require(len(answers)==sum(x["status"]=="answered" for x in event["questions"]),"回答了不存在的问题")
    # Preserve distinctions such as 1.5 vs 15 in free-form research questions.
    identity=str.strip if (proposal or {}).get("reviewed_sources") else norm
    known={identity(q["text"]) for q in state["queue"]}
    for text in (proposal or {}).get("questions",[]):
        if identity(text) in known:
            continue
        require(not ending,"结案不能增加待查问题")
        known.add(identity(text))
        state["question_count"]+=1
        q=dict(id="Q"+str(state["question_count"]),text=text,origin=trigger,created_at=event["as_of"])
        if proposal.get("reviewed_sources"):
            q["kind"]=proposal["kinds"][text]
        remaining.append(q)
        event["questions"].append(dict(q,status="opened"))
    seen=state["question_seen"]
    if proposal is not None:
        for row in recall_queue(old):
            seen[row["id"]]=state["filing_count"]
    state["question_seen"]={row["id"]:seen.get(row["id"],state["filing_count"]) for row in remaining}
    state["queue"]=remaining
    history=dict(document=trigger,as_of=event["as_of"],changes={r["key"]:r["after"] for r in changes},
                 updates={r["id"]:r["retired"] or r["effect"] for r in event["updates"]})
    if event["judgment"]:
        history.update(view=event["judgment"]["view"][:80])
    if history["changes"] or history["updates"] or history.get("view"):
        state["recent"]=(state["recent"]+[history])[-3:]


def reconcile_queue(report,old,state,event):
    """Absence in the new draft, quote ticks and reworded tasks are not evidence of resolution."""
    track=report["tracking"]
    prior=[q["text"] for q in old.get("queue",[])]
    pending=[q["text"] for q in state["queue"]]
    answered=[q["text"] for q in event["questions"] if q["status"]=="answered"]
    retired=[q["text"] for q in event["questions"] if q["status"]=="retired"]
    report["next_checks"]=list(dict.fromkeys(
        [q for q in report["next_checks"] if q not in prior]+pending))
    if pending:
        report["research_questions"]=pending
    track["pending"]=list(report["next_checks"])
    track["resolved"]=list(dict.fromkeys([q for q in track["resolved"] if q not in prior]+answered))
    track["retired"]=list(dict.fromkeys([q for q in track["retired"] if q not in prior]+retired))
    for q in event["questions"]:
        if q["status"]=="answered":
            report["summary"]+=" 待查问题更新（"+q["id"]+"）"+q["text"]+q["answer"]

