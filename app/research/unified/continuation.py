"""Explicit development-only continuation. No changes to approved reports or earlier calls."""
from copy import deepcopy
import re

from common.bridge import digest,read,require,replay,validate_materials
from .config import OUT,validate_plan


def extend(plan,parent,materials):
    """A new plan charges only the new filings. A missing prior journal cannot be regenerated here."""
    require(plan["split"]==parent["split"]=="dev" and not plan["release"] and not parent["release"],
            "仅支持开发分区的连续跟踪，正式实验必须按既定计划运行")
    validate_plan(parent)
    require(plan["input_sha256"]==digest(materials) and all(plan[k]==parent[k] for k in
            ("policy","config","version")),"续接不能更换策略、输入、模型、方法或代码")
    rows=validate_materials(materials)
    old=parent["prefixes"]
    require(len({r["stream"] for r in rows})==1 and len(rows)==len(materials["items"]) and
            len(rows)>len(old) and {r["id"] for r in rows[:len(old)]}==set(old) and
            all(plan["prefixes"].get(k)==v for k,v in old.items()),"续接只能在同一条完整事件流末尾追加材料")
    prefix=dict(materials,items=[r for r in materials["items"] if r["id"] in old])
    require(digest(prefix)==parent["input_sha256"],"原计划的材料或顺序变化")
    prior=digest(parent)
    lineage=parent.get("continuation",{})
    inherited={k:lineage.get("inherited",{}).get(k,prior) for k in old}
    out=deepcopy(plan)
    out["filings"]=[k for k in plan["filings"] if k not in old]
    out["request_limit"]=len(out["filings"])*plan["config"]["calls_per_filing"]
    out["continuation"]=dict(parent=prior,root=lineage.get("root",prior),
                             stream=rows[0]["stream"],inherited=inherited)
    validate_plan(out)
    return out


def parent_of(plan):
    key=plan["continuation"]["parent"]
    require(isinstance(key,str) and re.fullmatch("[0-9a-f]{64}",key),"父计划标识无效")
    p=read(OUT/"plans"/(key+".json"))
    require(digest(p)==key,"缺少匹配的原始父计划")
    return p


def owner(engine,doc_id):
    return (engine.plan or {}).get("continuation",{}).get("inherited",{}).get(doc_id,engine.scope)


def persistent_replay(batch,policy,engine,path,namespace):
    """Read committed periods verbatim. Report original costs and current invocation separately."""
    from .journal import public_document
    plan=engine.plan or {}
    link=plan.get("continuation",{})
    rows=validate_materials(batch)
    if plan:
        require(digest(batch)==plan["input_sha256"] and policy==plan["policy"],"档案与运行计划不匹配")
    sessions={}
    prefix={}
    reused=[]
    streams={d["id"]:d["stream"] for d in rows}
    for row in rows:
        stream=row["stream"]
        require(not link or stream==link["stream"],"接续事件流不符")
        if stream in sessions:
            continue
        session=engine.session(path,namespace=namespace,stream=stream,policy=policy)
        sessions[stream]=session
        planned=[r for r in rows if r["stream"]==stream]
        existing=session._records(planned[-1]["available_at"])
        require(len(existing)<=len(planned) and all(stored["document"]==public_document(planned[i])
                for i,stored in enumerate(existing)),"档案已有不同版本材料，请分开保存")
        prefix.update({e["document"]["id"]:e["report"] for e in existing})
    require(set(link.get("inherited",{}))<=set(prefix),"父计划尚未全部交付，或未打开原档案")
    def step(req):
        key=req["trigger_id"]
        if key in prefix:
            reused.append(key)
            return deepcopy(prefix[key])
        if len(req["visible"])>1 and (req["previous"] or {}).get("trigger_id")!=req["visible"][-2]["id"]:
            # Preserve the usual missing-predecessor failure without opening a new job.
            return engine(req)
        return sessions[streams[key]].advance(req["visible"][-1])
    feed=replay(batch,policy,step)
    feed["journal"]=dict(reused=reused,new_calls=sum(f["report"]["usage"]["calls"]
        for f in feed["frames"] if f["trigger_id"] not in prefix))
    return feed


def verify_lineage(plan):
    """Every carried scope must descend from an identical approved development prefix."""
    child=plan
    while "continuation" in child:
        link=child["continuation"]
        require(isinstance(link,dict) and set(link)=={"parent","root","stream","inherited"} and
                isinstance(link["stream"],str) and link["stream"],"接续计划缺少事件或来源")
        prior=parent_of(child)
        prefixes=prior["prefixes"]
        previous=prior.get("continuation",{})
        require(child["split"]==prior["split"]=="dev" and not child["release"] and
                all(prior[k]==child[k] for k in ("version","config","policy","release")) and
                previous.get("stream",link["stream"])==link["stream"] and
                link["root"]==previous.get("root",link["parent"]) and
                0<len(prefixes)<len(child["prefixes"]) and
                all(child["prefixes"].get(k)==v for k,v in prefixes.items()) and
                set(child["filings"]).isdisjoint(prefixes) and
                link["inherited"]=={k:previous.get("inherited",{}).get(k,link["parent"]) for k in prefixes},
                "原运行计划、事件前缀或授权范围发生变化")
        child=prior

