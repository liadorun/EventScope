"""Optional SQLite research history. Explicit namespaces keep experimental runs separate."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import timezone
import json
from pathlib import Path
import sqlite3

from common.bridge import digest,require,timestamp,validate_report
from ..evidence import check_request
from .config import policy_check
from .engine import seal
from .continuation import owner


def utc(value):
    return timestamp(value).astimezone(timezone.utc).isoformat(timespec="microseconds")


def public_document(row):
    keys=["id","kind","ticker","available_at","seq","source"]
    keys+=["passages"] if row.get("kind")=="filing" else ["price","unit"]
    require(all(k in row for k in keys) and isinstance(row["id"],str) and
            type(row["seq"]) is int and row["source"],"缺少有效的公开材料标识、序号或来源")
    return {k:deepcopy(row[k]) for k in keys}


class ResearchSession:
    """One event, one policy, one run. No global state or implicit fallback to another run."""

    def __init__(self,engine,path,*,namespace,stream,policy):
        require(all(isinstance(v,str) and v.strip() for v in (namespace,stream)),"需明确实验空间和事件编号")
        self.engine=engine
        self.path=Path(path)
        self.policy=deepcopy(policy_check(policy))
        if engine.plan:
            require(engine.plan["policy"]==self.policy and
                    engine.plan.get("continuation",{}).get("stream",stream)==stream,"计划与跟踪事件或策略不一致")
        self.ident=self.identity(namespace,stream)
        self.partition=digest(self.ident)
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.database() as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS periods(
                space TEXT NOT NULL, seq INTEGER NOT NULL, document TEXT NOT NULL,
                instant TEXT NOT NULL, body TEXT NOT NULL, checksum TEXT NOT NULL,
                PRIMARY KEY(space,seq), UNIQUE(space,document));
              CREATE TABLE IF NOT EXISTS pending(
                space TEXT PRIMARY KEY, seq INTEGER NOT NULL, input_hash TEXT NOT NULL);
            """)

    def identity(self,namespace,stream):
        e=self.engine
        return dict(namespace=namespace,stream=stream,policy=digest(self.policy),
                    scope=(e.plan or {}).get("continuation",{}).get("root",e.scope),
                    mode=e.mode,profile=digest(e.analyst.config),
                    card=digest(e.analyst.pack["card"]))

    @contextmanager
    def database(self):
        db=sqlite3.connect(str(self.path),timeout=5)
        try:
            with db:
                yield db
        finally:
            db.close()

    def _records(self,as_of):
        require(digest(self.identity(self.ident["namespace"],self.ident["stream"]))==self.partition,
                "运行范围或配置已变化，拒绝读取原有记忆")
        docs,records=[],[]
        previous=None
        with self.database() as db:
            rows=db.execute("""SELECT seq,document,instant,body,checksum FROM periods
                               WHERE space=? AND instant<=? ORDER BY seq""",(self.partition,utc(as_of)))
            for seq,key,instant,body,checksum in rows:
                item=json.loads(body)
                d,r=item["document"],item["report"]
                require(seq==len(records)+1 and key==d["id"] and instant==utc(d["available_at"])
                        and digest([self.partition,seq,item])==checksum and seal(r)==r["report_sha256"],
                        "历史文件损坏或顺序异常")
                docs.append(d)
                req=dict(schema="request.v1",trigger_id=key,as_of=d["available_at"],visible=docs,
                         previous=previous,policy=self.policy)
                check_request(req)
                validate_report(req,r)
                event=r["research"]["event"]
                state=dict(r["memory"])
                head=state.pop("head")
                if self.engine.plan:
                    require(self.engine.plan["prefixes"].get(key)==digest(docs),"历史记录不在当前计划范围")
                require(r["category"]!="failed" and r["meta"]["scope"]==owner(self.engine,key)
                        and r["meta"]["visible_sha256"]==digest(docs)
                        and r["meta"]["policy_sha256"]==self.ident["policy"]
                        and r["meta"]["config_sha256"]==self.ident["profile"]
                        and r["meta"]["card_sha256"]==self.ident["card"]
                        and event["document"]==key and event["sequence"]==seq==state["sequence"]
                        and event["parent"]==(previous["memory"]["head"] if previous else None)
                        and head==digest(dict(event=event,snapshot=state)),
                        "历史摘要、事件链或版本不符")
                previous=r
                records.append(item)
        return records

    def history(self,*,as_of):
        """Point-in-time views are read-only. Exclude future and failed periods."""
        return [item["report"] for item in self._records(as_of)]

    def research_at(self, document, *, as_of):
        """Reopen one original research note and its cited paragraphs, without a model call."""
        from .history import materialize
        for row in self._records(as_of):
            doc = row["document"]
            if doc["id"] == document and doc["kind"] == "filing":
                entries = row["report"]["memory"].get("history", [])
                if entries and entries[-1]["document"] == document:
                    return materialize(entries[-1], {document:doc})
        return None

    def review(self,hypothesis_id,*,as_of):
        """Return the original claim, subsequent evidence and any replacement links."""
        events=[]
        for r in self.history(as_of=as_of):
            event=r["research"]["event"]
            for op in ("opened","updates"):
                for entry in event[op]:
                    if entry["id"]==hypothesis_id or (hypothesis_id and hypothesis_id in (entry.get("ref"), entry.get("replaces"))):
                        events.append(dict(as_of=event["as_of"],document=event["document"],
                                           action=op,record=entry))
        return events

    def snapshot(self,*,as_of):
        """Inspectable memory, including superseded decisions, at a precise historical cutoff."""
        rows=self._records(as_of)
        if not rows:
            return None
        last=rows[-1]["report"]
        state=last["memory"]
        timeline=[]
        for row in rows:
            r=row["report"]
            e=r["research"]["event"]
            timeline.append(dict(document=e["document"],as_of=e["as_of"],kind=e["kind"],
                                changes=r["changes"],judgment=e["judgment"],questions=e.get("questions",[]),
                                **({"notes":e["notes"]} if "notes" in e else {}),
                                opened=e["opened"],updates=e["updates"],head=r["memory"]["head"]))
        return deepcopy(dict(as_of=as_of,sequence=state["sequence"],head=state["head"],
                             terms=last["terms"],origins=state.get("origins",{}),last_view=state["last_view"],
                             first_view=state.get("first_view"),missing=last["missing"],
                             hypotheses=state["active"],questions=state.get("queue",[]),
                             assessments=state.get("assessments",[]),
                             history=state.get("history",[]),
                             pending=last["next_checks"],totals=state["totals"],timeline=timeline))

    def question_history(self,question_id,*,as_of):
        return [dict(document=e["document"],as_of=e["as_of"],record=q)
                for r in self.history(as_of=as_of) for e in [r["research"]["event"]]
                for q in e.get("questions",[]) if q["id"]==question_id]

    @contextmanager
    def _writer(self):
        # One separate lock file per partition. No DB-wide write lock during requests.
        # SQLite drops this transient reservation if a worker exits unexpectedly.
        folder=self.path.parent/(self.path.name+".writers")
        folder.mkdir(exist_ok=True)
        lock=sqlite3.connect(str(folder/(self.partition+".lock")),timeout=0)
        try:
            try:
                lock.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                raise ValueError("本事件已有研究任务运行，拒绝重复提交") from exc
            yield
        finally:
            lock.close()

    def advance(self,document):
        """Only one worker may issue a new request for the same stream."""
        require(document.get("stream",self.ident["stream"])==self.ident["stream"],"材料属于其他事件流")
        if self.engine.plan:
            require(document.get("split",self.engine.plan["split"])==self.engine.plan["split"],
                    "材料分区与当前计划不一致")
        with self._writer():
            return self._advance(document)

    def _advance(self,document):
        d=public_document(document)
        records=self._records(d["available_at"])
        previous=records[-1]["report"] if records else None
        req=dict(schema="request.v1",trigger_id=d["id"],as_of=d["available_at"],policy=self.policy,
                 visible=[x["document"] for x in records]+[d],previous=previous)
        check_request(req)
        if self.engine.plan:
            require(self.engine.plan["prefixes"].get(d["id"])==digest(req["visible"]) and
                    owner(self.engine,d["id"])==self.engine.scope,"须先恢复父计划记录或核对当前材料")
        require(not previous or previous["tracking"]["active"],"本事件已结束")
        seq=len(records)+1
        key=digest([d,(previous or {}).get("report_sha256")])
        with self.database() as db:
            db.execute("BEGIN IMMEDIATE")
            size=db.execute("SELECT COUNT(*) FROM periods WHERE space=?",(self.partition,)).fetchone()[0]
            require(size==seq-1,"禁止向历史插入材料，或已有并发提交")
            db.execute("INSERT OR IGNORE INTO pending VALUES(?,?,?)",(self.partition,seq,key))
            current=db.execute("SELECT seq,input_hash FROM pending WHERE space=?",(self.partition,)).fetchone()
            require(current==(seq,key),"上期未完成，必须先恢复相同输入")
        # No database write lock during model work. The final compare-and-swap prevents double commits.
        r=self.engine(req)
        if r["category"]=="failed":
            return r
        require(r["report_sha256"]==seal(r) and r["memory"]["sequence"]==seq,
                "引擎没有返回有效的本期状态")
        event=r["research"]["event"]
        state=dict(r["memory"])
        head=state.pop("head")
        require(event["parent"]==(previous["memory"]["head"] if previous else None)
                and event["document"]==d["id"] and head==digest(dict(event=event,snapshot=state))
                and r["meta"]["scope"]==self.engine.scope
                and r["meta"]["visible_sha256"]==digest(req["visible"]),
                "提交前发现历史链或当前材料不匹配")
        data=dict(document=d,report=r)
        with self.database() as db:
            db.execute("BEGIN IMMEDIATE")
            guard=db.execute("DELETE FROM pending WHERE space=? AND seq=? AND input_hash=?",
                             (self.partition,seq,key))
            require(guard.rowcount==1,"记录已由其他进程提交")
            db.execute("INSERT INTO periods VALUES(?,?,?,?,?,?)",
                       (self.partition,seq,d["id"],utc(d["available_at"]),
                        json.dumps(data,ensure_ascii=False,allow_nan=False),digest([self.partition,seq,data])))
        return r

