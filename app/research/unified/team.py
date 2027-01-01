"""One request, six bounded roles. Only trusted code can register a handler."""
from copy import deepcopy
import re
import json
from datetime import date

from common.bridge import digest,require
from ..research.methods import instructions,TITLES
from ..research.agent import lookup,open_selected,valid_query
from ..tracking.agent import TrackingAgent
from ..tracking.sources import learned
from ..model import read_indices,compact
from .facts import QUERY
from .specialists import Desk,TOPICS
from .thesis import observe,shape
from .language import grounded,normal

# The allow-list is executable. Model orders are a still smaller subset (orders below).
ROLES={
    "master": ("Master 调度","根据时点、核查缺口和预算安排任务，不能代写判断或自行放行。",
               "事件、任务回执、退回意见","有序任务或停止原因",("route","assign","decide","repair_quote")),
    "case": ("案例学习","准备时提炼或核对方法。运行时只读指定版本，不把前案事实带到新事件。",
             "学习记录或方法编号","方法、出处与检索重点",("prepare","focus")),
    "data": ("数据处理","只搜索当期公告。原文段落与摘要分开，引用必须可定位。",
             "可见公告、检索词或段号","已读原文、证据位置与字段",("search","read","inspect","lookup","verify")),
    "research": ("投研分析","提出问题并形成可推翻的假设。只可修订研究判断，不能写入事实或历史。",
                 "方法、原文、已核实变化、退回意见","研究问题、草稿或修订稿",("plan","draft","revise")),
    "tracking": ("持续跟踪","检查前情、对照检验条件，保留未决项。只有通过后才能提交。",
                 "上一期有效记录和当期增量","假设变化、前后差异、记忆版本",("check_history","assess","reconcile","commit")),
    "review": ("Review 审查","独立核对事实与引用。完整团队另审研究深度、关键风险、反面证据与投资者价值，无权修改评分或事实。",
               "草稿、可见证据、既有检验条件","通过或带依据的退回意见",("inspect","audit")),
}


def catalog():
    return {key:dict(name=v[0],instruction=v[1],inputs=v[2],outputs=v[3],tools=list(v[4]))
            for key,v in ROLES.items()}


class Team:
    """No model-supplied method name, arguments or callable can be executed directly."""
    def __init__(self,**members):
        self.members={}
        self.events=[]
        self.round=1
        self.parent=None
        for role,member in members.items():
            self.bind(role,member)

    def bind(self,role,member):
        require(role in ROLES and role not in self.members,"未知或重复的角色")
        self.members[role]={job:getattr(member,job) for job in ROLES[role][4]}

    def send(self,role,job,reason,inputs,*args,summary=lambda x:x,source="local",**kwargs):
        require(job in self.members.get(role,{}) and len(self.events)<54,"无该角色权限或超出任务上限")
        row=dict(id=len(self.events)+1,parent=self.parent,round=self.round,role=role,
                 job=job,reason=reason,inputs=deepcopy(inputs),source=source,status="failed")
        self.events.append(row)
        value=self.members[role][job](*args,**kwargs)
        row.update(output=deepcopy(summary(value)),status="ok")
        return value


class CaseMethods:
    """Boundary to learning.agent via the existing controlled book replay."""
    @staticmethod
    def prepare(replay=False):
        pack,receipt=learned(replay)
        return pack,dict(receipt,agent="案例学习",card=digest(pack["card"]),
                         output=[x["id"] for x in pack["lineage"]])

    @staticmethod
    def focus(pack,ids):
        rules=instructions(pack)
        require(ids and len(ids)==len(set(ids)) and set(ids)<=set(rules),"无效的方法选择")
        basis={r["id"]:r["basis"] for r in pack["lineage"]}
        return {key:dict(question=TITLES[key],instruction=rules[key],basis=basis[key]) for key in ids}


class DataProcessingAgent:
    def __init__(self,req,tools,limit,offline,full=False):
        self.full=full
        self.req=req
        self.tools=tools
        self.doc=req["visible"][-1]
        self.limit=limit
        self.offline=offline

    def search(self,queries,rules):
        if self.offline:
            self.tools.search(self.doc["id"],QUERY,limit=100)
        if self.full and not self.offline:
            from .queries import literal_queries
            adapted=literal_queries(queries,rules,self.doc["passages"])
            if adapted!=queries:
                self.tools.trace.append(dict(tool="literal_queries",id=self.doc["id"],
                                             requested=deepcopy(queries),executed=deepcopy(adapted)))
            queries=adapted
        return lookup(self.tools,self.doc,queries,rules)

    def read(self,selection,cap):
        if selection is None:
            require(cap==len(self.doc["passages"]),"全文读取范围不完整")
            opened={i:self.tools.passage(self.doc["id"],i) for i in range(cap)}
            self.tools.trace.append(dict(tool="selection",strategy="full_text",id=self.doc["id"],
                                         read=list(opened),truncated=[]))
            return opened
        chosen=read_indices(selection(),self.doc,None)
        subset=open_selected(self.tools,self.doc,dict(indices=chosen[:cap]))
        if self.full:
            # Reserve context for later evidence, earlier hypotheses and the independent critic.
            while len(subset)>1 and len(compact(subset).encode())>7600:
                subset.popitem()
        self.tools.trace.append(dict(tool="selection",requested=chosen,read=list(subset),limit=cap))
        return subset

    def inspect(self,opened):
        self.desk=Desk(self.req,self.tools,opened,self.limit,self.offline)
        if self.full:
            self.desk.byte_limit=9400
        return self.desk

    def verify(self,topic,expand):
        require(topic in TOPICS,"未知核查工具")
        return self.desk.dispatch(topic,expand)

    def lookup(self,query):
        """Free retrieval is not restricted to a pre-defined event taxonomy."""
        desk=self.desk
        if isinstance(query,list):
            ids=query
            require(1<=len(ids)<=10 and all(type(i) is int and 0<=i<len(self.doc["passages"]) for i in ids)
                    and (len(ids)<=3 or set(ids)<=set(desk.opened)),
                    "补读段号越界")
        else:
            require(valid_query(query),"补查仅接受简短英文或段号")
            ids=self.tools.search(self.doc["id"],[query],limit=40)
        unread=[i for i in ids if i not in desk.opened]
        added=desk.read(unread if isinstance(query,list) else unread[:2])
        if added:
            desk.refresh()
        seen=[i for i in ids if i in desk.opened]
        for i in (seen if isinstance(query,list) else seen[:3]):
            require(self.tools.passage(self.doc["id"],i).startswith(desk.opened[i]),"补读与原文不一致")
        checked=seen if isinstance(query,list) else seen[:3]
        return dict(hits=len(ids),opened=added,checked=checked,remaining=len(ids)-len(seen),
                    outcome="new" if added else "no_hits" if not ids else "limit" if unread else "reread")


class TeamTracker(TrackingAgent):
    @staticmethod
    def assess(req,result):
        old=req["previous"] or {}
        verdicts=observe(old,result,req["trigger_id"])
        return dict(previous=old.get("trigger_id"),pending=old.get("next_checks",[])[:6],
                    changes=result["changes"],tests={x["id"]:verdicts.get(x["id"],{}).get("effect","open")
                    for x in old.get("memory",{}).get("active",[])})

    @staticmethod
    def commit(req,result,approved):
        from .memory import publish
        require(approved and result["category"]!="failed","未通过审查，禁止写入记忆")
        return publish(req,result)


DISPATCH_FIX="""上一次派单被本地拒绝。根据 dispatch_error 重写 tasks、brief 和 basis。
每项必须有 reason，再且只选 lookup、method、compare 中的一个键。禁止 role 和 arg。补读段号用整数数组。投研问题单独放在 brief，理由写在 basis。
若报数值或单位错误，用定性问题替代未经核实的数值，保留要核查的事项，不得只删除单位或百分号。
只核对截至 as_of 已可见的资料，禁止要求查询之后发生的事实。将未来可能发生的事写成待核条件。禁止输出操作建议。"""


def check_horizon(text,as_of):
    if not as_of:
        return
    text=normal(text)
    cutoff=date.fromisoformat(as_of[:10])
    for m in re.finditer(r"(?<!\d)(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?",text):
        try:
            day=date(*map(int,m.groups()))
        except ValueError:
            raise ValueError("派单中的日期无效") from None
        if day>=cutoff:
            require(not re.match(r"\s*(?:之|以)?后",text[m.end():]),"不能调查截止日之后发生的事实")
    require(not re.search(r"(?:查阅|查找|检索|读取|调查|获取|核查|调取).{0,10}(?:未来|下期|截止日后|后续)(?:的)?(?:公告|文件|披露|材料|进展|结果)",text),
            "当期调查不能调取未来材料")


def task_text(text,terms,opened=(),field="派单"):
    """An order may reference documents already open, never the whole filing or future data."""
    return grounded(text,field,opened.values() if isinstance(opened,dict) else (),
                    terms=terms,limit=320,dispatch=True)


def orders(obj,methods,count,required=(),as_of=None,opened=(),terms=None):
    rows=shape(obj,"jobs")["jobs"]
    require(isinstance(rows,list) and 1<=len(rows)<=4,"需要 1 至 4 项角色任务")
    clean=[]
    for i,row in enumerate(rows):
        require(isinstance(row,dict) and (set(row)=={"role","arg","reason"} or
                (row.get("role")=="data" and set(row)=={"role","arg","reason","otherwise"})),
                "每一项派单必须包含 role、arg、reason，不能省略最后一项的理由")
        role,arg=row["role"],row["arg"]
        require(role in ("case","data","tracking","research") and
                (role=="research")==(i==len(rows)-1),"越权派单或未以投研任务收尾")
        field="basis" if role=="research" else f"tasks[{i}].reason"
        reason=task_text(row["reason"],terms,opened,field)
        check_horizon(reason,as_of)
        if role=="case":
            require(isinstance(arg,str) and arg in methods,"方法未登记")
        elif role=="tracking":
            require(arg=="delta","跟踪只能核对本期变化")
        elif role=="data":
            if isinstance(arg,str) and len(arg)<=64 and re.fullmatch(r"\[\s*[0-9]+(?:\s*,\s*[0-9]+){0,2}\s*\]",arg.strip()):
                arg=json.loads(arg)
            require((isinstance(arg,list) and 1<=len(arg)<=10 and
                     all(type(x) is int and 0<=x<count for x in arg) and len(set(arg))==len(arg)
                     and (len(arg)<=3 or set(arg)<=set(opened)))
                    or valid_query(arg),"非法段号或检索词")
        else:
            arg=task_text(arg,terms,opened,"brief")
            check_horizon(arg,as_of)
        require(not any(r["role"]==role and r["arg"]==arg for r in clean),"重复任务")
        entry=dict(role=role,arg=arg,reason=reason)
        if "otherwise" in row:
            # Validate both routes at the same boundary, even if one will not be used.
            alternative=orders(dict(jobs=[dict(role="data",arg=row["otherwise"],reason=row["reason"]),
                dict(role="research",arg="核对证据",reason="核对证据")]),methods,count,
                as_of=as_of,opened=opened,terms=terms)[0]["arg"]
            require(alternative!=arg,"备用检索不得重复主检索")
            entry["otherwise"]=alternative
        clean.append(entry)
    require(set(required)<={r["role"] for r in clean},"重新派单遗漏审查要求")
    return clean

