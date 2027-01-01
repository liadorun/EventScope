"""Research quality review, separate from the proof of each claim."""
from common.bridge import require
from .language import qualitative
from .semantics import adjudicate, conflicting_verdict, norm
from .thesis import shape


AXES = {"depth": "研究深度", "risks": "关键风险", "counterevidence": "反面证据",
        "investor_value": "投资者研究价值"}
IMPACTS = {"priority": "研究优先级", "risk": "主要风险判断", "next": "下一步核查"}

SUPERVISION = """
第二部分，从整篇报告和已读原文独立反查重要遗漏。结合本期变化、研究阶段、旧判断和 questions。原文只供质疑和发现遗漏，不能替代任何主张自己的来源。按以下四项分别写出与本稿有关的具体判断。
depth 关键事实为什么改变或维持优先级？有无条件和因果解释，还是仅复述公告？
risks 找出最能改变结论的可见风险或例外。是否交代触发条件、影响和仍需核实之处？
counterevidence 主动寻找最强相反证据或替代解释。正反证据权重是否恰当，什么会推翻结论？没有发现时限定在已读范围。
investor_value 投资者能否据此决定继续、降低优先级或停止研究？下一项可观察信息能否区分不同结果？待查问题是否有用且未偷带未经证实的前提？
supervision 恰含 depth、risks、counterevidence、investor_value 四个键。每项用 {"status":"pass","target":"view","reason":"针对本稿的具体理由"}。target 选 draft 的一个实际键，涉及非空待查问题可用 questions。各项理由应有区别，点明具体条件或判断。reason、fix、follow_up 各用一句简短定性文字，不超过一百字，不写编号、数字、交易指令或收益预测。
pass 表示足够，limited 表示已如实界定材料局限且仍有合理处置，suggest 表示可选改进并在理由里写建议。三者均不退稿。证据稀少、没有新变化、没有行情、结案或排除都可以合格。不得强求预测、假设、反证、全套风险清单或结案后继续跟踪。未读部分不能当作遗漏证据。避免用措辞、篇幅、数量或偏好退稿。
只有可具体定位、实质误导研究决策的问题才用 revise。此时 reason 说明缺陷及其后果，另加 impact（priority、risk、next 选一）、fix（可执行的修订要求）、quote（已读原文中连续且能唯一定位到一段的短引，十二至一百六十字符，逐字摘录）。risks 或 counterevidence 退稿必须有此原文。depth 或 investor_value 仅针对稿内分析缺陷时 quote 可为空串。相同问题集中在最相关的一项，初审一次列齐重大问题。
复审逐一核对 previous_issues。只对其中有 axis 的主管项额外填写 follow_up，说明如何解决原问题或为何仍未解决，未解决仍用 revise。若已撤回问题主张可指向 view。不得因作者仅换说法放行，亦不得把建议升级为新门槛。"""


def objections(raw):
    """Retain negative codes even if another part of the response is malformed."""
    if not isinstance(raw, dict):
        return []
    codes = []
    # Also recognize a list returned in place of a mapping, or a single row.
    for key in ("assessments", "supervision"):
        rows = raw.get(key)
        if isinstance(rows, dict):
            rows = [rows, *rows.values()]
        if isinstance(rows, list):
            for row in rows:
                status = row.get("status") if isinstance(row, dict) else row
                if key == "assessments" and isinstance(row, dict) and conflicting_verdict(row):
                    codes.append("evidence")
                if status in ("inference", "evidence", "method", "history"):
                    codes.append(status)
                if status == "revise" and "research_quality" not in codes:
                    codes.append("research_quality")
    return codes


def locate(quote, opened, axis):
    """Locate an omission in the text actually shown, never in a search preview."""
    if quote == "" and axis in ("depth", "investor_value"):
        return []
    require(isinstance(quote, str) and 0 < len(quote) <= 160 and norm(quote),
            axis + " 退稿缺少可核查的当期原文")
    indices = [i for i, text in opened.items()
               if quote in text and len(quote.strip()) >= min(12, len(text.strip()))]
    require(len(indices) == 1, axis + " 退稿依据须在已读原文中唯一定位到一段")
    return indices


def evaluate(raw, units, terms, opened, questions, prior):
    """Both gates must pass. Only required corrections enter the revision queue."""
    require(isinstance(raw, dict) and set(raw) == {"assessments", "supervision"},
            "审稿须同时返回 assessments 和 supervision")
    verdict = adjudicate({"assessments": raw["assessments"]}, units, terms)
    panel = raw["supervision"]
    require(isinstance(panel, dict) and set(panel) == set(AXES),
            "supervision 须完整覆盖 " + ", ".join(AXES))
    targets = set(units) | ({"questions"} if questions else set())
    pending = {issue["axis"] for issue in prior if "axis" in issue}
    reviews = {}
    reasons = set()
    for axis, title in AXES.items():
        row = panel[axis]
        require(isinstance(row, dict) and row.get("status") in ("pass", "limited", "suggest", "revise"),
                axis + " 审查结论无效")
        revise = row["status"] == "revise"
        fields = "status target reason" + (" impact fix quote" if revise else "")
        if axis in pending:
            require("follow_up" in row, axis + " 复审须填写 follow_up")
            fields += " follow_up"
        shape(row, fields)
        target = row["target"]
        require(isinstance(target, str) and target in targets, axis + " 未指向当前稿件的有效项目")
        reason = qualitative(row["reason"], axis + ".reason")
        require(norm(reason) and norm(reason) not in reasons, axis + " 须给出独立的具体理由")
        reasons.add(norm(reason))
        review = dict(status=row["status"], target=target, reason=reason)
        if axis in pending:
            review["follow_up"] = qualitative(row["follow_up"], axis + ".follow_up")
            require(norm(review["follow_up"]), axis + " 复审须解释原问题的处置")
        if revise:
            impact = row["impact"]
            require(isinstance(impact, str) and impact in IMPACTS, axis + " 未说明影响哪项研究决策")
            fix = qualitative(row["fix"], axis + ".fix")
            require(norm(fix) and norm(fix) != norm(reason), axis + " 需要明确的修订要求")
            indices = locate(row["quote"], opened, axis)
            review.update(impact=impact, fix=fix, indices=indices, quote=row["quote"])
            # Do not send a critic's quote back as a new source. The writer must
            # obtain a direct citation independently, from its own current text.
            verdict["issues"].append(dict(code="research_quality", axis=axis, target=target,
                impact=impact, indices=indices, fix=fix,
                reason=f"{title}（{target}）影响{IMPACTS[impact]}。{reason}"))
        reviews[axis] = review
    verdict["supervision"] = reviews
    verdict["decision"] = "return" if verdict["issues"] else "pass"
    return verdict
