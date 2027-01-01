"""Investor-facing evidence and disagreements. No parsing of financial prose."""
from .filing import indices, strings
from .follow_up import rows, words


def references(team, values):
    """Resolve only document positions. Do not trust a model-supplied quote, URL or date."""
    refs = []
    for item in values if isinstance(values,list) else [values]:
        key = words(item.get("id")) if isinstance(item,dict) else team.doc["id"]
        doc = team.doc if key==team.doc["id"] else team.archive.get(key)
        if not doc:
            continue
        source = dict(id=key,as_of=doc["available_at"])
        if doc["kind"]=="quote":
            source.update(price=doc["price"],unit=doc["unit"])
        else:
            passages = team.passages if key==team.doc["id"] else dict(enumerate(doc["passages"]))
            found = indices(item,passages,key)
            if not found:
                continue
            source["index"] = found[0]
        if source not in refs:
            refs.append(source)
    return refs


def opinion(team, reply):
    """One issue per reported concern. Old return/pass values carry no authority."""
    issues = []
    concerns = rows(reply.get("issues"))
    if not concerns and isinstance(reply.get("issues"),list):
        concerns = [dict(reason=text) for text in strings(reply["issues"])]
    if not concerns and reply.get("decision") in ("return","revise"):
        concerns = [reply]
    for concern in concerns:
        reason = words(concern.get("reason")) or words(concern.get("opinion")) or words(reply.get("reason"))
        if not reason:
            continue
        target = words(concern.get("target")) or "research"
        issues.append(dict(issue=len(issues)+1,code="review",claim=words(concern.get("claim")),
                           reason=reason,target=target,fields=strings(concern.get("fields")),
                           sources=references(team,concern.get("sources",reply.get("sources")))))
    return dict(reason=words(reply.get("reason")),caveat=words(reply.get("caveat")),
                sources=references(team,reply.get("sources")),issues=issues)


def positions(team):
    """Keep both accounts. An absent answer is never counted as agreement."""
    answers = {}
    for draft in team.drafts[1:]:
        for answer in rows(draft.get("responses")):
            if words(answer.get("reason")):
                answers[str(answer.get("issue"))] = dict(position=words(answer.get("position")),
                    reason=words(answer["reason"]),sources=references(team,answer.get("sources")))
    disputes = []
    for item in team.reviews[-1]["issues"] if team.reviews else []:
        response = answers.get(str(item["issue"]))
        owner = item["target"]
        shared = owner in ("data","tracking") or bool(item["fields"])
        corrected = bool(response and response["position"]=="corrected")
        if shared:
            corrected &= ("tracking" if owner=="tracking" else "data") in team.updated
        disputes.append(dict(item,response=response,open=not corrected))
    return disputes


def basis(team, draft):
    result = []
    for item in rows(draft.get("basis")):
        claim = words(item.get("claim"))
        if not claim:
            continue
        refs = references(team,item.get("sources"))
        result.append(dict(claim=claim,kind=words(item.get("kind")) if refs else "待核",
                           assumption=words(item.get("assumption")),sources=refs))
    return result


def cite(refs):
    def location(r):
        if "index" in r:
            return f'{r["id"]} §{r["index"]}'
        return f'{r["id"]} {r["as_of"]} 报价 {r["price"]} {r["unit"]}'
    return "（"+"、".join(map(location,refs))+"）" if refs else "（未定位原文）"


LABELS = {"partial":"材料记录，未形成完整投研稿", "unreviewed":"投研稿，独立核查未完成",
          "disputed":"附不同意见，争议部分仍待核实", "updated":"作者已回应，修订稿未经复审",
          "delivered":"已附独立核查意见"}


def public_summary(body, delivery):
    """工作台's existing public frame retains summary, even without the optional adapter."""
    lines = [f'截至 {delivery["as_of"]}　{LABELS[delivery["status"]]}',body]
    if delivery["report_sources"]:
        lines.append("本稿引用"+cite(delivery["report_sources"]))
    if delivery["held_fields"]:
        lines.append("本期暂不更新以下条款，已有值仅代表前期记录　"+"、".join(delivery["held_fields"]))
    for item in delivery["basis"]:
        text = (item["kind"] or "研究依据")+"　"+item["claim"]+cite(item["sources"])
        if item["assumption"]:
            text += "　假设为"+item["assumption"]
        lines.append(text)
    lines.extend("待核线索　"+text for text in delivery["unverified"])
    if delivery.get("caveat"):
        lines.append("核查提醒　"+delivery["caveat"])
    for issue in delivery["differences"]:
        answer = issue["response"]
        lines.append(("待核分歧" if issue["open"] else "作者已更正")+"　"+issue["claim"])
        lines.append("核查意见　"+issue["reason"]+cite(issue["sources"]))
        lines.append("投研回应　"+(answer["reason"]+cite(answer["sources"]) if answer else
                       "尚无单独回应，请对照上文及送审依据"+cite(delivery["submitted_sources"])))
    if delivery.get("note"):
        lines.append("协调说明　"+delivery["note"])
    if delivery["gaps"]:
        lines.append("本期未完整执行　"+"、".join(s["step"] for s in delivery["gaps"]))
    return "\n\n".join(lines)
