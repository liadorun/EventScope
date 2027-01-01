"""Session adapter. Only the dedicated CLI can enable the live two-filing trial."""
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from common.bridge import digest, read, require
from ..client import BASE, MODEL, Session, Settings, ModelError, Throttle
from ..learning.run import enter_key, store
from .data import DOCUMENTS

SETTINGS = Settings(BASE, MODEL, max_calls=8, output=3200, timeout=240)


def stage_label(stage):
    if stage.startswith("team_workflow_extract_"):
        return "实验字段提取"
    if stage.startswith(("v5_","v6_","workflow_base_","team_workflow_")):
        return {"master":"研究分工","select":"选读公告","data":"核实原文","tracking":"跟踪及复盘",
                "search":"设计案例检索","case":"案例类比","research":"独立撰稿",
                "review":"事实审查"}[stage.replace("team_workflow_", "team_", 1).replace("workflow_base_", "base_", 1).split("_")[1]]
    if stage.startswith(("v4_","v41_")):
        role = stage.removesuffix("_repair").split("_")[1]
        if stage.startswith("v41_") and role in ("research","author"):
            return {"research":"独立研究","author":"Master 综合撰稿"}[role]
        return {"master":"Master 规划与调度","research":"解读与投研","check":"独立专项核查",
                "recap":"复盘与经验提炼","blind":"主管独立研读","review":"主管审稿",
                "select":"超长公告选择原段"}[role]
    names = {"select":"超长公告选择原段","reader":"解读公告及变化","reader_again":"复核事实",
            "analyst":"分析投资价值","analyst_again":"修订研究意见",
            "recap":"独立复盘","recap_again":"复核独立复盘",
            "review":"主管审稿","review_again":"主管复审",
            "master_fix":"Master 纠正无效派单","replan_fix":"Master 纠正重查派单","master": "Master 按初读结果派单", "critic":"Review 独立审稿",
            "replan":"Master 根据退回意见重新派单", "revise":"投研分析修订",
            "recheck":"Review 独立复审", "plan": "制定检索计划", "read": "选择原文段落", "report": "形成研究判断"}
    return names[stage.removesuffix("_repair")]


class MissingReplay(ModelError):
    """There is no verifiable record for this request."""


class Channel:
    allowed = DOCUMENTS

    def __init__(self, directory, *, live=False, simulation=None):
        require(not (live and simulation is not None), "测试和实测不可混用")
        self.folder = Path(directory)
        self.live = live
        self.mock = simulation is not None
        self.session = simulation
        self.settings = SETTINGS if not self.mock else simulation.settings
        if self.mock:
            require(simulation.mock, "模拟调用必须使用无网络的测试接口")
        self.throttle = Throttle(self.folder/"quota.sqlite3")
        self.journal = []
        # Only the product workspace opts in, on a newly authorized live request.
        self.retry_interruptions = False
        self.authorization_failed = False

    def mode(self, log):
        if self.mock:
            return "fixture"
        return "live_model" if any(not x["cached"] for x in log) else "saved_model_run"

    def turn(self, slot, scope, stage, messages, log):
        require(self.mock or slot in self.allowed, "本轮不可调用其他公告")
        if self.authorization_failed:
            raise ModelError("模型授权失败，本次操作已停止。")
        cap = self.settings.per_filing
        if len(log) >= cap:
            raise ModelError("本期已达请求上限")
        key = digest(dict(id=slot, scope=scope, stage=stage, messages=messages,
                          settings=self.settings.public(), test=self.mock))
        path = self.folder/(key+".json")
        if not self.mock and path.is_file():
            try:
                packet = read(path)
                result = packet["result"]
                require(packet["key"] == key and digest(result) == packet["digest"],"回执不符")
                entries = [dict(x, cached=True) for x in result["usage"]]
                require(isinstance(result.get("text"),str) or
                        (stage.startswith(("v6_","workflow_base_","team_workflow_")) and result.get("interrupted") is True),"缺少结果")
            except (KeyError,TypeError,ValueError,AttributeError):
                raise MissingReplay("已存响应与回执不符") from None
            if not 0 < len(entries) <= cap-len(log):
                raise MissingReplay("回放次数异常")
            if (result.get("interrupted") is True and self.live and self.retry_interruptions
                    and not any(row.get("message_sha256") == key for row in self.journal)):
                # Keep the original receipt as audit evidence. A fresh attempt below
                # still needs its own reservation on the same persistent ledger.
                store(self.folder / ("interrupted-" + digest(packet) + ".json"), packet)
            else:
                log.extend(entries)
                self.journal.extend(entries)
                if result.get("interrupted") is True:
                    raise ModelError("已记录的请求中断。")
                return result["text"]
        if not self.mock:
            if not self.live:
                raise MissingReplay("本机未找到匹配的已存模型响应。回放不会联网。")
            if self.throttle.remaining(slot) <= getattr(self,"reserve_for_later",0):
                raise ModelError("本机试跑次数已用完")
            if not self.session:
                self.session = Session(replace(self.settings, key=enter_key()), self.folder)
                self.session.throttle = self.throttle
            print(slot, stage_label(stage),
                  "（重取 JSON）" if stage.endswith("_repair") else "",
                  "· 该公告剩余请求上限", self.throttle.remaining(slot), flush=True)
        start = len(log)
        interrupted = False
        now = datetime.now(timezone.utc).isoformat()
        try:
            text = self.session.turn(messages, log, slot)
        except (ModelError, TimeoutError):
            # Replay the interruption at this precise turn without storing error text or credentials.
            if self.live and stage.startswith(("v6_","workflow_base_","team_workflow_")) and len(log)>start:
                interrupted = True
                if self.retry_interruptions and log[-1].get("status") in ("HTTP 401", "HTTP 403"):
                    self.authorization_failed = True
            raise
        finally:
            for row in log[start:]:
                row.update(cached=False, stage=stage, message_sha256=key, started_at=now, document=slot)
                self.journal.append(row)
            if not self.mock and len(log) > start:
                store(self.folder/("usage-"+digest(log[start:])+".json"), log[start:])
                if interrupted:
                    result = dict(interrupted=True,usage=log[start:])
                    store(path,dict(key=key,result=result,digest=digest(result)))
        if not self.mock:
            result = dict(text=text, usage=log[start:])
            store(path, dict(key=key, result=result, digest=digest(result)))
        return text
