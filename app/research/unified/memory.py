"""Immutable per-period research events and a compact next-period state."""
from copy import deepcopy
from common.bridge import digest,require
from .thesis import PRIORITY,VERDICT,observe
from .continuity import record,reconcile_queue


def advance(old,trigger,as_of,kind,category,proposal,automatic,changes=()):
    """Pure reducer. Keep unresolved hypotheses, resolve only on a later observation."""
    prior=deepcopy(old or {})
    number=prior.get("sequence",0)+1
    active=prior.get("active",[])
    assessments=prior.get("assessments",[])
    base={h["id"]:h for h in active}
    totals=prior.get("totals",dict(proposed=0,confirmed=0,refuted=0,unresolved=0,superseded=0))
    event=dict(document=trigger,as_of=as_of,kind=kind,sequence=number,updates=[],opened=[],
               parent=prior.get("head"),judgment=None)
    last=prior.get("last_view")
    ending=category in ("closed","exclude")
    if kind=="quote":
        require(not proposal and not automatic,"报价不能修改公告假设")
    else:
        if proposal:
            last=dict(document=trigger,**deepcopy(proposal["judgment"]))
            event["judgment"]=deepcopy(proposal["judgment"])
        reviews=proposal["reviews"] if proposal else {}
        observations=(proposal or {}).get("observations",{})
        proposed=proposal["hypotheses"] if proposal else []
        replaced={x["replaces"] for x in proposed if x["replaces"] is not None}
        require(set(automatic)<=set(base) and (not proposal or set(reviews)==set(base)),
                "复核对象和上期记忆不一致")
        alive=[]
        for key,h in base.items():
            review=reviews.get(key,dict(effect="hold",reason="没有可用于判定的新证据。",refs=[]))
            verdict=automatic.get(key)
            effect=verdict["effect"] if verdict else review["effect"]
            reviewed=not verdict and proposal and proposal.get("reviewed_sources") and effect in ("confirmed","refuted")
            if verdict:
                require(verdict["refs"] and all(r["id"]==trigger for r in verdict["refs"])
                        and h["origin"]!=trigger,"禁止使用原假设或过去的引用直接结算")
            else:
                require(reviewed or effect in ("hold","strengthen","weaken","challenge"),"主观观察不能记为已验证")
            if effect not in ("hold","confirmed","refuted"):
                require(review["refs"] and all(r["id"]==trigger for r in review["refs"]),"主观修订缺少当期依据")
            closed=effect if verdict or effect in ("confirmed","refuted") else (
                "unresolved" if ending else "superseded" if key in replaced else None)
            update=dict(id=key,origin=h["origin"],effect=effect,reason=review["reason"],
                        basis="observed" if verdict else "interpretation" if effect!="hold" else "no_update",
                        refs=deepcopy((verdict or review)["refs"]),retired=closed)
            if verdict:
                update.update(field=verdict["field"],observed=verdict["observed"])
            elif proposal and proposal.get("reviewed_sources"):
                update["claim"]=h["claim"]
                if review["refs"]:
                    update["basis"]="model_assessment"
            if key in observations:
                h["last_observation"]=deepcopy(observations[key])
                if effect!="hold":
                    update["observation"]=h["last_observation"]
            event["updates"].append(update)
            if closed:
                totals[closed]+=1
                if reviewed:
                    # Keep the model's assessment separate from the observed terms.
                    assessments.append(dict(id=key,origin=h["origin"],claim=h["claim"],basis=h.get("basis",""),
                                            refs=[dict(id=r["id"],index=r["index"]) for r in h["refs"]],
                                            document=trigger,effect=effect,reason=review["reason"],
                                            sources=[r["index"] for r in review["refs"]]))
            else:
                if effect!="hold":
                    h["last_effect"]=dict(document=trigger,effect=effect,reason=review["reason"])
                    if proposal and proposal.get("reviewed_sources"):
                        h["last_effect"]["sources"]=[r["index"] for r in review["refs"]]
                alive.append(h)
        for item in proposed:
            require(not ending,"终态不能提出新假设")
            totals["proposed"]+=1
            h=dict(deepcopy(item),id="H"+str(totals["proposed"]),origin=trigger,
                   created_at=as_of,last_effect=None)
            alive.append(h)
            event["opened"].append(deepcopy(h))
        active=alive
    require(totals["proposed"]==len(active)+sum(totals[k] for k in
            ("confirmed","refuted","superseded","unresolved")),"记忆中存在遗漏或重复的假设")
    snapshot=dict(schema="research_memory.v1",sequence=number,last_view=last,active=active,totals=totals)
    if assessments:
        snapshot["assessments"]=assessments
    if prior.get("first_view") or (proposal and proposal.get("reviewed_sources")):
        snapshot["first_view"]=deepcopy(prior.get("first_view") or last)
    record(prior,snapshot,event,proposal,list(changes),ending)
    if "history" in prior or (proposal or {}).get("entry"):
        snapshot["history"] = prior.get("history", [])
        if (proposal or {}).get("entry"):
            snapshot["history"].append(deepcopy(proposal["entry"]))
    snapshot["head"]=digest(dict(event=event,snapshot=snapshot))
    return snapshot,event


def publish(req,r):
    """Run after fact reconciliation. Extend public strings without changing eligibility."""
    if r["category"]=="failed":
        return
    old=req["previous"] or {}
    doc=req["visible"][-1]
    opinion=r.pop("_proposal",None)
    automatic=observe(old,r,doc["id"]) if doc["kind"]=="filing" else {}
    memory,event=advance(old.get("memory"),doc["id"],req["as_of"],doc["kind"],r["category"],opinion,automatic,r["changes"])
    reconcile_queue(r,old.get("memory",{}),memory,event)
    r["memory"]=memory
    r["research"]=dict(schema="research.v1",origin=r["mode"] if opinion else
                       ("quote_only" if doc["kind"]=="quote" else "facts_only"),
                       plan=opinion["plan"] if opinion else None,event=event)
    r["trace"].append(dict(tool="research_memory",sequence=memory["sequence"],
                           opened=[x["id"] for x in event["opened"]],
                           reviewed=[x["id"] for x in event["updates"]],head=memory["head"]))
    # Old public readers see a labelled interpretation. No raw memory or model log is sent.
    if opinion:
        j=opinion["judgment"]
        r["summary"]+="研究判断（"+PRIORITY[j["priority"]]+"）"+j["view"]
        if j["risk"] not in r["risks"]:
            r["risks"].append("研究风险（推断）"+j["risk"])
        for row in event["updates"]:
            if row["basis"]=="observed":
                earlier=next(x for x in old["memory"]["active"] if x["id"]==row["id"])
                condition=earlier["support"] if row["effect"]=="confirmed" else earlier["refute"]
                r["summary"]+=" "+condition+"，旧假设 "+row["id"]+VERDICT[row["effect"]]+"。"
            elif row["effect"]!="hold":
                r["summary"]+=" "+row["id"]+VERDICT[row["effect"]]+"（研究推断）。"
    if r["category"] not in ("closed","exclude") and (memory["last_view"] or memory["active"]):
        pending=[]
        if memory["last_view"] and memory["last_view"]["next"]:
            pending.append(memory["last_view"]["next"])
        pending.extend(x["id"]+" · "+x["next"] for x in memory["active"])
        r["next_checks"]=list(dict.fromkeys(pending+r["next_checks"]))
        r["tracking"]["pending"]=list(r["next_checks"])
        r["tracking"]["resolved"]=[x for x in r["tracking"]["resolved"] if x not in r["next_checks"]]
    return memory

