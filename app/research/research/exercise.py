"""Local rehearsal for English excerpts. Fixed choices here are NOT model output."""
import re
from ..model import compact
from ..offline import SIGN, OFFER
from ..votes import vote_results
from .channel import SETTINGS
from common.bridge import digest
import json

PLAN = dict(core=["entered into", "in cash", "agreement and plan of merger", "approved the adoption"],
            L02=["board of directors", "recommended", "stockholders", "special meeting"],
            L03=["prior closing price", "unaffected", "termination fee", "standalone value"],
            L04=["subject to customary conditions", "waiting period", "adoption", "antitrust"],
            L05=["in cash", "closing price", "last sale price", "per share"])


def local_review(lines):
    fields, subjects, timing, fees = {}, [], [], []
    for n, line in lines.items():
        i = int(n)
        if re.search(SIGN, line, re.I):
            fields["phase"] = dict(value="signed", index=i)
        money = re.search(OFFER, line, re.I)
        if money and re.search(r"\bshares?\b", line, re.I):
            fields["offer_usd"] = dict(value=money[1], index=i)
        for value, _ in vote_results(line):
            fields["vote"] = dict(value=value, index=i)
            subjects.append(i)
        if re.search("recommended that .*stockholders", line, re.I):
            subjects.append(i)
        if re.search("waiting period|subject to customary conditions", line, re.I):
            timing.append(i)
        if re.search("termination fee", line, re.I):
            fees.append(i)
    vote = fields.get("vote", {}).get("value")
    if vote:
        timing = [fields["vote"]["index"]]
    def check(refs, finding, gap, revisit):
        return dict(refs=refs[:3], finding=finding, gap=gap, revisit=revisit)
    offer = fields.get("offer_usd")
    checks = dict(
        L02=check(subjects, "本次出现合并协议表决结果。" if vote else "公告有董事会推荐意见，股东表决需另核。",
                  "其他参与方的公开立场待核。", "核对股东大会决议及董事会建议变更。"),
        L03=check(fees, "终止费条款涉及公司责任，不能用作普通股每股损失。", "未建立有来源的独立价值情景。", "取得公告前参考价及最新独立估值后重估。"),
        L04=check(timing, "本期股东表决有新证据。" if vote else "存在待核查的交割条件。", "需另核实监管与实际交割状态。", "跟进等待期、放行文件或交割公告。"),
        L05=check([offer["index"]] if offer else [], "有普通股现金支付条款。", "对价不能替代本股市场报价。", "取得同股报价和失败情景依据后重新计算。"))
    return dict(category="candidate" if offer and "phase" in fields or vote == "approved" else "pending",
                updates=fields, checks=checks, summary="规则演练 · 已定位" + ("、".join(fields) or "待核材料"),
                risks=["表决、监管和交割须分别核查。"], next_checks=["核对后续公告的条件变化。"])


class Exercise:
    settings = SETTINGS

    @staticmethod
    def mode(log):
        return "offline_rules"

    @staticmethod
    def turn(slot, scope, stage, messages, log):
        data = json.loads(messages[-1]["content"])["data"]
        log.append(dict(stage=stage, cached=False, tokens=0, message_sha256=digest(messages)))
        if stage == "plan":
            return compact(PLAN)
        if stage == "read":
            hits = data["by_group"]
            indices = hits["index"] + [n for k in PLAN for n in hits[k][:2]]
            return compact(dict(indices=list(dict.fromkeys(indices))[:10] or [0]))
        return compact(local_review(data["read"]))

