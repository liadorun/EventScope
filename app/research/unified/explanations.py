"""Opt-in engineering records. Explanations are attributed model statements, never evidence."""
from copy import deepcopy

from .delivery import FacilitatedTeam
from .delivery_prompts import PROMPTS as BASE_PROMPTS, prompt_guide as base_guide
from .disclosure import references
from .follow_up import words
from .filing import CATEGORIES

COMMON = """工程核对附注。先按本岗位原有格式交付结果。在同一个 JSON 的顶层另附 decision_note，简要解释这次最影响结论的一项判断或选择，便于复核。写可检查的理由、事实依据、关键假设、计算口径与局限，按需取舍。无需内心独白或思考过程。说明只进工程记录，同事和投资者需要知道的依据仍应写在原有成果里。
可以用自然语言，也可用对象。例如 {"decision_note":{"point":"一次性收入可能夸大增长","basis":"当期原文给出了处置收入，未提供可比口径利润","assumption":"剔除该项后再比较，其余口径是否一致仍待核对","check":"查上年同口径数据","sources":[2]}}。这是虚构的格式示例。sources 可用本期原段号或 {"id":"旧材料编号","index":原段号}。引用书页请在 basis 说明分节、页码和能支持的观点。意见、检索线索和类比均需与已披露事实区分。"""

FOCUS = dict(
    master="解释为什么提出这项委托或决定停止补查。若是自主联想到的案例或外部资料，标为待查线索，说明本轮能否获得。",
    data="说明哪处原文和限定支持关键字段。category 代表报告分类，交易阶段写在 updates.phase。不能仅因未摘录某段就断言全文没有提及。",
    search="说清当前事件中的哪个问题促使你选择这一检索方向。此时尚未调阅书页。",
    case="说明哪项启发确有已读书页支持、如何适用于当前问题、差异在哪里。书外数据缺来源时明确说明。",
    tracking="选出一个此前实际提出的判断，说明本期证据能否检验它。无旧判断时可说明本期观察重点。",
    research="说明一个结论的支撑和最重要的反证。涉及计算可写公式、各输入来源和缺口。若有改稿，说明哪一项依据促使你修改或保留判断。",
    review="解释对关键主张的核查结论及引用位置。已核实一致的内容归入 reason。issues 仅列需要作者回应的疑点。核对公告编号与段号是否属于同一期。",
    select="说明为何优先阅读这些段落。预览仅供选段。")
PROMPTS = {role:text+"\n\n"+COMMON+"\n"+FOCUS[role] for role,text in BASE_PROMPTS.items()}


def prompt_guide():
    return base_guide(PROMPTS, "v6.1")


class ExplainedTeam(FacilitatedTeam):
    workflow = "v6.1"
    prompts = PROMPTS

    def interpret(self, reading):
        # Preserve the submitted JSON. A bad label must not discard independent sourced fields.
        if words(reading.get("category")).lower() not in CATEGORIES:
            original = reading.get("category")
            reading = dict(reading,category="pending")
            self.events[-1]["category_adjustment"] = dict(submitted=original,initial="pending")
        finding = super().interpret(reading)
        if "category_adjustment" in self.events[-1]:
            self.events[-1]["category_adjustment"]["derived"] = finding["category"]
        return finding

    def ask(self, agent, payload, **kwargs):
        result = super().ask(agent,payload,**kwargs)
        # A JSON retry returns through this hook twice. Only the original response carries the field.
        if "decision_note" not in result:
            return result
        value = result.pop("decision_note")
        note = {"basis":words(value)} if isinstance(value,str) else {}
        if isinstance(value,dict):
            note = {k:words(value.get(k)) for k in ("point","basis","assumption","calculation","check")
                    if words(value.get(k))}
            if agent!="select" and value.get("sources"):
                note["located"] = references(self,value["sources"])
                note["submitted_sources"] = deepcopy(value["sources"])
        if any(note.values()):
            self.events[-1]["decision_note"] = note
        return result


def engineering_trace(team):
    """Trace observable handoffs separately from any model-supplied explanation."""
    steps = []
    for e in team["events"]:
        inputs = e["inputs"]
        access = inputs.get("work_access") or {}
        step = dict(id=e["id"],role=e["role"],job=e["job"],round=e["round"],
                    source=e["source"],status=e["status"],stage=inputs.get("stage"),
                    task=inputs.get("task",e["reason"]),attempts=inputs.get("attempts",0),
                    attached_events=access.get("entries",[]),attachments=access.get("attachments",[]),
                    history=inputs.get("history"),in_reply_to=inputs.get("in_reply_to"),
                    decision_note=e.get("decision_note"),category_adjustment=e.get("category_adjustment"))
        if not inputs.get("stage"):
            step["note_status"]="local"
        elif e["status"]!="ok":
            step["note_status"]="interrupted"
        elif e.get("decision_note"):
            step["note_status"]="model_statement"
        else:
            step["note_status"]="absent"
        steps.append(step)
    return deepcopy(steps)
