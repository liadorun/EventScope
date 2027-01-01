"""Local jobs with disjoint responsibilities. No agent can open a different document."""
from dataclasses import dataclass,field
from copy import deepcopy
import re

from common.bridge import require
from ..model import compact
from ..evidence import BLANK
from ..research.agent import MAX_BYTES
from .facts import extract, expected, QUERY

# Routing hints are not evidence. Only extract() or the narrow checks below decide fields.
TOPICS={
    "cash": ("对价复核", r"\bin cash\b|per share|agreement and plan of merger|definitive (?:merger|purchase|acquisition) agreement|cash consideration"),
    "ballot": ("表决核对", r"vote|voting|proposal|adoption|special meeting|(?:stock|share)holders? (?:have )?approved"),
    "conditions": ("交割条件", r"injunction|HSR Act|waiting period|second request|regulatory approvals"),
    "timing": ("期限复核", r"no longer expect|(?:expect|anticipat|project)\w*.{0,90}(?:clos|complet|consummat)|outside date|termination date|(?:clos|complet)\w*.{0,65}expected"),
    "outcome": ("结案核对", r"consummat|merger (?:has been |was )?completed|(?:transaction|acquisition) (?:has |was )?closed|terminat.{0,35}merger agreement|merger agreement.{0,40}terminat")
}
MATCH={k:re.compile(v,re.I) for k,(_,v) in TOPICS.items()}
# Explicit events only. A possible injunction, a suit seeking relief, or a forecast is insufficient.
ORDER = re.compile(r"\bcourt (?:has )?(?:granted|issued|entered) (?:a |an |the )?(?:preliminary |permanent )?injunction (?:blocking|enjoining|prohibiting) (?:the )?(?:merger|transaction|acquisition|closing)\b",re.I)
LIFT = re.compile(r"\bcourt (?:has )?(?:lifted|vacated|dissolved) (?:the )?(?:preliminary |permanent )?injunction (?:blocking|enjoining|prohibiting) (?:the )?(?:merger|transaction|acquisition|closing)\b",re.I)
EXPIRE = re.compile(r"\b(?:waiting period (?:under (?:the )?HSR Act|under (?:the )?Hart-Scott-Rodino Act)|HSR (?:Act )?waiting period) (?:has |had )?expired\b",re.I)
WITHDRAW = re.compile(r"\bno longer expect\w*\b[^.;]{0,80}\b(?:merger|transaction|acquisition|deal)\b[^.;]{0,48}\b(?:clos|complet|consummat)\w*",re.I)
HYPOTHETICAL = re.compile(r"\b(if|whether|unless|might|would|could|may|not|denied|assuming|previously|possible)\b",re.I)


def confirmed(pattern,text):
    return any(pattern.search(s) and not HYPOTHETICAL.search(s)
               for s in re.split(r"(?<=[.?!])\s+",text))


@dataclass
class Desk:
    req: dict
    tools: object
    opened: dict
    limit: int
    offline: bool
    byte_limit: int=MAX_BYTES
    candidates: dict=field(default_factory=dict)
    alerts: dict=field(default_factory=dict)
    signals: dict=field(default_factory=dict)

    def __post_init__(self):
        self.doc=self.req["visible"][-1]
        self.before=(self.req["previous"] or {}).get("terms",BLANK)
        self.alerts=deepcopy((self.req["previous"] or {}).get("watch",{}))
        self.candidates={k:[] for k in TOPICS}
        self.seed=[]
        for i,p in enumerate(self.doc["passages"]):
            matched=[k for k,rx in MATCH.items() if rx.search(p)]
            for k in matched:
                self.candidates[k].append(i)
            if not matched and any(t in p.lower() for t in QUERY):
                self.seed.append(i)
        if self.offline:
            self.read(self.seed)
        self.refresh()

    def refresh(self):
        self.result,self.refs=extract(self.req,self.tools,self.opened)

    def read(self,indices):
        added=[]
        for i in indices:
            if i in self.opened:
                continue
            if not self.offline and len(self.opened)>=self.limit:
                break
            p=self.tools.passage(self.doc["id"],i)
            if not self.offline:
                p=p[:1800]
                if len(compact({**self.opened,i:p}).encode())>self.byte_limit:
                    self.tools.trace[-1].update(returned_chars=0,reason="byte_limit")
                    continue
                self.tools.trace[-1].update(returned_chars=len(p),truncated=len(self.doc["passages"][i])>len(p))
            self.opened[i]=p
            added.append(i)
        return added

    def observe(self,topic,expand):
        candidates=self.candidates[topic]
        # Highest-quality indications first when the model has only a few slots left.
        def rank(i):
            p=self.doc["passages"][i]
            if topic=="cash":
                return not re.search(r"\$[0-9,.]+ .{0,24}cash|entered into",p,re.I)
            if topic=="ballot":
                return not re.search(r"adoption of|proposal .{0,8}(?:approved|rejected)|holders approved",p,re.I)
            return False
        ordered=sorted(candidates,key=rank)
        added=self.read(ordered) if expand else []
        if added:
            self.refresh()
        observed=[i for i in candidates if i in self.opened]
        self.tools.trace.append(dict(tool="specialist",job=topic,id=self.doc["id"],hits=len(candidates),
                                     opened=added,checked=observed))
        return added,observed

    def flag(self,name,i):
        text=self.tools.passage(self.doc["id"],i)
        self.signals[name]=dict(field=name,id=self.doc["id"],index=i,quote=text)

    def conditions(self):
        for i in self.candidates["conditions"]:
            p=self.doc["passages"][i]
            for key,rx in (("injunction",ORDER),("lifted",LIFT),("hsr_expired",EXPIRE)):
                if confirmed(rx,p):
                    self.flag(key,i)
        require(not {"injunction","lifted"}<=self.signals.keys(),"同一期含禁令与解除证据，需要人工核对次序")

    def timing(self):
        for i in self.candidates["timing"]:
            p=self.doc["passages"][i]
            if confirmed(WITHDRAW,p):
                withdrawn=expected(re.sub(r"no longer ","",p,flags=re.I))
                if not withdrawn or not self.before["latest_date"] or withdrawn==self.before["latest_date"]:
                    self.flag("withdrawn",i)

    def dispatch(self,name,expand):
        added,checked=self.observe(name,expand)
        before=set(self.signals)
        if name=="conditions":
            self.conditions()
        elif name=="timing":
            self.timing()
        fields={"cash":["phase","offer_usd"],"ballot":["vote"],"conditions":["regulator"],
                "timing":["latest_date"],"outcome":["phase","closed_at"]}[name]
        found={k:self.result["terms"][k] for k in fields if k in self.refs}
        seen={k:v["index"] for k,v in self.signals.items() if k not in before}
        return dict(opened=added,checked=checked,confirmed=found,signals=seen,
                    unread=len(self.candidates[name])-len(checked))

    def finalize(self):
        r=self.result
        signals=self.signals
        alerts=self.alerts
        # Field corrections must precede TrackingAgent's diff and carry a current citation.
        def clear(key,value,ev):
            r["terms"][key]=value
            r["evidence"]=[x for x in r["evidence"] if x["field"]!=key]
            r["evidence"].append(dict(ev,field=key))
            if key not in r["missing"]:
                r["missing"].append(key)
        if "latest_date" in self.refs:
            alerts.pop("withdrawn",None)
        elif "withdrawn" in signals and self.before["latest_date"]:
            clear("latest_date",None,signals["withdrawn"])
            alerts["withdrawn"]=signals["withdrawn"]
        if "hsr_expired" in signals and self.before["regulator"]=="extended" and "regulator" not in self.refs:
            # The source may concern a different jurisdiction. Avoid equating HSR and all approvals.
            if any(e["field"]=="regulator" and "hsr" in e["quote"].lower()
                   for e in r["evidence"]):
                clear("regulator","unknown",signals["hsr_expired"])
        if "injunction" in signals:
            alerts["injunction"]=signals["injunction"]
        if "lifted" in signals:
            alerts.pop("injunction",None)
        if "injunction" in alerts and r["category"]=="candidate":
            r["category"]="pending"
        if r["category"] in ("closed","exclude"):
            alerts.clear()
        r["evidence"].extend(signals.values())
        r["watch"]=alerts
        r["changes"]=[dict(key=k,before=self.before[k],after=v) for k,v in r["terms"].items() if self.before[k]!=v]
        return signals


NOTES={"withdrawn":"公司撤回原交割时间预期，旧期限失效。","injunction":"法院禁令阻碍交割，暂停列为候选。",
       "lifted":"披露法院解除禁令，仍需核实其他交割条件。","hsr_expired":"HSR 等待期已届满，不能据此推断全部监管批准。"}
TASKS={"withdrawn":"查公司是否给出新的交割时间预期","injunction":"查禁令是否解除、协议是否终止"}


def explain(result,signals):
    if result["category"] in ("closed","exclude"):
        return
    if "injunction" in result["watch"]:
        result["summary"]="交割受到禁令阻碍，保留已核实条款，等待新证据。"
    for key in signals:
        if key!="injunction" and (key!="withdrawn" or "withdrawn" in result["watch"]):
            result["summary"]+=NOTES[key]


def keep_watch(req,r):
    old=req["previous"] or {}
    if r["category"]=="failed":
        return
    r.setdefault("watch",deepcopy(old.get("watch",{})))
    for key in r["watch"]:
        if NOTES[key] not in r["risks"]:
            r["risks"].append(NOTES[key])
        if TASKS[key] not in r["next_checks"]:
            r["next_checks"].append(TASKS[key])
    tracking=r["tracking"]
    tracking["pending"]=list(r["next_checks"])
    if r["category"] not in ("closed","exclude"):
        tracking["resolved"]=[x for x in old.get("next_checks",[]) if x not in r["next_checks"]]

