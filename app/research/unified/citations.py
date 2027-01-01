"""One author-facing citation type. Resolve to literal excerpts before any evaluation."""
from copy import deepcopy
import re
from common.bridge import require


def spans(text):
    """Bound reference length, preserving every character and the original order."""
    offset=0
    while len(text)-offset>200:
        head=text[offset:offset+193]
        # Keep a new sentence and its qualifications together when possible.
        # Never split at a decimal point, a thousands separator or a short initial.
        breaks=[m.end() for m in re.finditer(r"(?<!\b[A-Za-z])[.;!?](?=\s)",head) if m.end()>=32]
        if not breaks:
            breaks=[m.end() for m in re.finditer(r"[,:](?=\s)",head) if m.end()>=108]
        if not breaks:
            breaks=[m.start() for m in re.finditer(r"\s",head) if m.start()>=120]
        end=min(offset+(breaks[-1] if breaks else 188),len(text)-12)
        yield text[offset:end]
        offset=end
    if offset<len(text):
        yield text[offset:]


class DraftCorrections(ValueError):
    """Only fixed local descriptions are carried forward, never rejected model text."""
    def __init__(self,issues):
        self.issues=issues
        super().__init__(issues[0]["reason"])


class Citations:
    """Short IDs refer to one turn's opened text only. No matching against unseen text."""
    def __init__(self,opened):
        self.read={}
        self.by_id={}
        for index,text in opened.items():
            pieces={}
            for n,quote in enumerate(spans(text),1):
                key=f"P{index}_{n}"
                pieces[key]=quote
                self.by_id[key]=dict(index=index,quote=quote)
            self.read[index]=pieces

    def resolve(self,raw,*,terms=None,coverage=None):
        from .semantics import preflight
        from .language import grounded, qualitative
        data=deepcopy(raw)
        require(isinstance(data,dict) and isinstance(data.get("checks"),dict),"缺少检查项")
        issues=[]
        allowed={"checks","judgment","reviews","hypotheses","questions","answers"}
        if not set(data)<=allowed:
            issues.append(dict(code="format",reason="只交 checks、judgment、reviews、hypotheses、questions、answers。输入中的其他字段不能抄回。",indices=[]))
        units={}
        def bind(row,limit,name,method=False):
            def flag(reason,code="format"):
                issues.append(dict(code=code,reason=name+" "+reason,indices=[]))
            if not isinstance(row,dict):
                flag("需要 refs 列表")
                return []
            ids=row.get("refs")
            if not isinstance(ids,list):
                flag("需要 refs 列表，每个元素只填一个原文 P 键。")
                ids=[]
            if len(ids)>limit:
                flag(f"实际选了 {len(ids)} 个片段，最多 {limit} 个。请缩小主张并重选直接依据。")
            usable=all(isinstance(k,str) and k in self.by_id and self.by_id[k]["quote"].strip() for k in ids)
            if not usable:
                flag("存在无法对应到本轮已读原文的片段编号。refs 列表只填原文 P 键，不要拼接解释。","evidence")
            elif len(set(ids))!=len(ids):
                flag("同一项不能重复引用同一个片段。")
            if not method:
                for field in ("view","risk","next","claim","link","support","refute"):
                    if field not in row or (field=="next" and row[field]==""):
                        continue
                    try:
                        qualitative(row[field],field)
                    except ValueError as exc:
                        diagnostic=str(exc)
                        if name=="judgment" and field=="view":
                            diagnostic+="。请重写 why_priority，解释该项证据为何值得继续核查或停止跟踪，不复述条款清单。"
                            if usable:
                                try:
                                    grounded(row[field],"本项引文",[self.by_id[k]["quote"] for k in ids],terms=terms)
                                except ValueError:
                                    diagnostic+="原判断也未通过所选引文的独立校验，须重选直接依据或撤回未获支持的内容。"
                        flag(diagnostic)
            # A bad identifier must not hide a separate problem with the prose.
            # Never make a partial binding from the remaining valid identifiers.
            if not usable:
                return []
            refs=[dict(self.by_id[k]) for k in ids]
            units[name]=dict(claim={k:v for k,v in row.items() if isinstance(v,str)},
                             sources=[dict(index=x["index"],text=x["quote"]) for x in refs])
            return refs
        bound={}
        for i,(key,row) in enumerate(data["checks"].items(),1):
            name=key if re.fullmatch(r"L\d{2}",key) else f"method.{i}"
            bound[key]=bind(row,3,name,method=True)
            if isinstance(row,dict):
                row["refs"]=list(dict.fromkeys(x["index"] for x in bound[key]))
        view=data.get("judgment")
        # The author is asked for a decision rationale. Downstream review and
        # history keep their existing field. Never edit or infer the actual text.
        if isinstance(view,dict) and "why_priority" in view:
            require("view" not in view,"主判断只能提交一份，请使用 why_priority")
            view["view"]=view.pop("why_priority")
        if isinstance(view,dict) and ("anchor" in view or "secondary" in view):
            require("anchor" in view and "refs" not in view,"主判断需要 anchor，不能再混用 refs")
            main=view.pop("anchor")
            second=view.pop("secondary",None)
            require(main is not None or second is None,"补充依据必须与主要依据共同提交")
            view["refs"]=[k for k in (main,second) if k is not None]
        data.setdefault("answers",[])
        for name in ("judgment","reviews","hypotheses","answers"):
            rows=[data.get(name)] if name=="judgment" else data.get(name)
            require(isinstance(rows,list),"缺少判断、假设或历史复核列表")
            for i,row in enumerate(rows,1):
                refs=bind(row,2,name if name=="judgment" else f"{name}.{i}")
                if isinstance(row,dict):
                    row["refs"]=refs
                    if name=="hypotheses":
                        row.setdefault("replaces",None)
        if issues:
            # Report other obvious defects on the same return. Never repair by silently
            # dropping an extra reference, editing the statement or enlarging its scope.
            issues.extend(preflight(units,coverage or {},terms))
            raise DraftCorrections(issues[:12])
        return data,bound


AUTHOR_SCHEMA="""brief 只提供调查方向，里面的陈述和未决状态都需查证。read 内的 P 键分别指向连续原文。terms、changes 和 memory 仅供核对，均不能作本期引文。不要把已核实的旧条款写成未知。
先选证据再写结论。逐字检查片段实际覆盖的主体、前提和结果。若条件或例外在相邻片段，须把相关片段一起引上，切勿单引后半句。引文不够时缩小主张。未获证实的想法只列为待查问题。
只写这六项，严格按此 JSON 结构填写，禁止任何其他顶层字段。
{"checks":{"L02":{},"L03":{},"L04":{},"L05":{}},"judgment":{},"reviews":[],"hypotheses":[],"questions":[],"answers":[]}
原文用于定位，数字由程序核对并单列。判断、风险、推断、假设及检验条件只写定性文字。事实观察优先定性，必要的数字只能照录本项所引原文，保留单位和分数。禁止估算收益或给交易指令。每句尽量在四十字以内。选择最直接的一条证据来回答问题。缺少支持就缩小主张或列为待查。
1. checks 按 L02、L03、L04、L05 逐项填 {"finding":"只写原句能支持的正面事实","gap":"仍需核对的资料名称","revisit":"什么证据会改变判断","refs":[]}。refs 选 1 至 3 个 P 键，缺证留空。finding 不要加“但未披露”等缺失推断。gap 用“待核对…”说明研究需要，不评价公司的披露行为。
2. judgment 用 {"refs":["原文 P 键"],"priority":"monitor","why_priority":"这条证据为何改变或维持研究优先级","risk":"若关键条件不成立，研究判断会如何变化","next":"哪项可验证信息能区分不同结果"}。refs 选 1 至 2 个 P 键，数组内只放编号，不能附加说明。围绕同一个关键条件展开，避免引入无依据的其他情节。why_priority 解释研究含义，数字由程序另外展示。risk 也只写定性条件和后果。整个 judgment 的文字禁止出现价格、比例、数量、日期等数值，不要把数字换写为汉字或删去单位。priority 取 investigate、monitor、reassess、insufficient、stop。确无直接依据用 insufficient，refs 为空数组。结案或排除用 stop，next 为空字符串。
3. reviews 是对 memory.active 每项旧假设的复核数组。每项 {"id":"旧编号","effect":"hold","reason":"变化或维持的依据","refs":[]}。automatic 已给出的 confirmed/refuted 须照录，可空引文。其他只可 hold（无新增，空引文）、strengthen、weaken、challenge（需本期 1 至 2 个 P 键）。没有旧假设填 []。
4. hypotheses 为新假设数组。每项包含 kind、observation、link、claim、support、refute、next、refs、replaces。refs 选 1 至 2 个 P 键。kind 为 vote_passes、vote_fails、completes、terminates 或 open。只允许有方向性依据、尚未发生且可检验的命题。延期不等于否决或终止。replaces 只在修订受质疑或被推翻的旧假设时填旧编号，其余填 null。新增最多两条，未决总数最多三条。investigate 需要未决假设，stop 和 insufficient 禁止新增。
5. questions 为新增待查问句数组，已结束或没有新问题填 []。answers 只回答 memory.queue 中证据充足的旧问题，最多三个，格式 [{"id":"旧问题编号","answer":"当前引文直接支持的结论","refs":["准确的 P 键"]}]。仍未知则不回答。没有答案填 []。
区分董事会意见和股东表决、合同条件和实际进度、公司费用和股东损失、预计完成日和解约期限。引用均选最短的充分证据，不用纯段号、引文对象或后续信息。"""
