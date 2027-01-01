"""Validate a role's text without treating prose, instructions and evidence as interchangeable."""
from fractions import Fraction
import re
import unicodedata

from common.bridge import require


# A literal match is a necessary condition, never a decision that a claim is supported.
# Percentages are percentage points throughout. No conversion from ratios or rounded values.
_N = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_SCALE = r"(?:万亿|亿|万|千|trillion|billion|million|thousand)"
_WEIGHT = {"":1, "千":1000, "万":10000, "亿":10**8, "万亿":10**12,
           "thousand":1000, "million":10**6, "billion":10**9, "trillion":10**12}
_DOLLAR = r"(?:US\s*\$|\$|USD|U\.S\.\s*dollars?|dollars?|美元|美金)"
_PCT = r"(?:%|percent(?:age)?(?![a-z]|\s+points?\b))"
_MIXED = r"(?:(?:\d+\s+)?\d+\s*/\s*\d+|"+_N+r")"
_AMOUNTS = re.compile(
    r"(?<![\d./a-z])(?:"
    rf"(?P<pct>{_MIXED})\s*{_PCT}|百分之\s*(?P<cnpct>{_MIXED})|"
    rf"(?P<prefix>{_DOLLAR})\s*(?P<money>{_N})(?!\d|[,.]\d)(?:\s*(?P<scale>{_SCALE}))?(?:\s*(?:美元|美金|dollars?))?|"
    rf"(?P<value>{_N})\s*(?P<size>{_SCALE})?\s*(?P<unit>{_DOLLAR}|shares?(?![a-z])|股(?!东)|倍|times(?![a-z])))",
    re.I)
_MARK = re.compile(r"[$%£€¥]|百分之|(?:\d|千|万|亿)\s*(?:美元|美金|元|USD|percent|成(?!交))|USD\s*\d|"
                   r"(?:门槛|比例|占比|每股(?:现金)?|对价|金额|交易价格|收购价格)[约为是达:\s]*[+-]?\d",re.I)
_TRADE = re.compile(r"买入|卖出|加仓|减仓|建仓|清仓|做空|做多|抄底|稳赚|保证收益|保本保收益|"
                    r"(?<![a-z])(?:buy|sell|short(?![- ](?:term|form)\b))(?![a-z])",re.I)
_PREDICTION = re.compile(
    r"(?:收益|回报|概率|成功率|可能性|(?<!每)股价|现价|市价|目标价|年化|胜率|预期利润|预计赚|"
    r"(?<!收购)(?<!交易)(?<!每股)(?<!现金)价格|\b(?:returns?|yield|probability|profit|target price)\b)"
    r"[^，。；,;]{0,10}?(?:[$]|USD\s*\d|(?<![a-z\d])\d+(?![\d年月日]))|"
    r"(?:%|美元|美金|成)\s*的?\s*(?:概率|成功率|可能性|收益|回报|年化|胜率|利润|returns?|yield)",re.I)
_SHARE = re.compile(r"每股\s*(?:普通股)?\s*(?:现金)?\s*(?:对价|收购价|报价|价格)?\s*(?:约为|为|是|达|:)?\s*$")
_PER = re.compile(r"^\s*(?:现金|in cash)?\s*(?:每股|/股|per\s+(?:common\s+)?share\b)",re.I)
_PAR = re.compile(r"\bpar\s+value(?:\s+of)?\s*[:=]?\s*$",re.I)
_PAR_CLAUSE = re.compile(r"\bpar\s+value(?:\s+of)?\s*[:=]?\s*"+_DOLLAR+r"\s*"+_N+
                         r"(?:\s+per\s+share)?(?=\s|,|\)|$)",re.I)
_EACH = re.compile(r"\beach\s+(?:(?:common|ordinary|outstanding)\s+)?share\b",re.I)
_RECEIPT = re.compile(
    r"\b(?:(?:shall|will)\s+receive|"
    r"(?:(?:shall|will)\s+be|is|was|has\s+been)\s+(?:automatically\s+)?"
    r"(?:converted\s+into|exchanged\s+for)(?:\s+(?:the|a)\s+right\s+to\s+receive)?)"
    r"(?:\s+from\s+(?:the\s+)?(?:parent|buyer|purchaser))?$",re.I)
_SHARE_DESCRIPTION = re.compile(
    r"(?:of (?:the )?(?:(?:company|issuer)(?:'s|’s)? )?(?:common stock|ordinary stock|capital stock) )?"
    r"(?:of (?:the )?(?:company|issuer) )?"
    r"(?:(?:issued (?:and )?)?outstanding )?"
    r"(?:(?:immediately )?(?:before|prior to|at|as of) (?:the )?(?:effective time|closing) )?",re.I)
_CONTROLS = re.compile(r"[<>\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2066-\u2069\ufeff]")


def normal(value):
    # NFKC alone joins '12⅓' into '121/3'. Separate the integer first.
    value=re.sub(r"(?<=\d)(?=[¼½¾⅐-⅞])"," ",value)
    return unicodedata.normalize("NFKC",value).replace("⁄","/").replace("−","-")


def clean(value,field,limit):
    require(isinstance(value,str) and value.strip(),f"{field} 需要非空文字")
    require(len(value.strip())<=limit,f"{field} 超过 {limit} 字，请精简后完整重交")
    text=normal(value)
    require(not _CONTROLS.search(text),f"{field} 禁止控制字符或标签")
    require(not _TRADE.search(text),f"{field} 禁止交易指令或收益承诺")
    require(not _PREDICTION.search(text),f"{field} 禁止编报价格、收益或概率")
    return value.strip()


def _share_clause(before):
    # A decimal point in the par value is not a sentence boundary.
    return re.split(r"[.;!?\n。；]",_PAR_CLAUSE.sub(" ",before))[-1]


def _share_description(text):
    """Skip balanced class exclusions and defined names, never intervening payments."""
    if _MARK.search(text) or re.search(_DOLLAR,text,re.I):
        return False
    words=[]
    depth=0
    for i,char in enumerate(text):
        if char=="(":
            if not depth:
                if not re.match(r'\s*(?:(?:excluding|other than|except)\b|(?:the\s+)?["“])',text[i+1:],re.I):
                    return False
                words.append(" ")
            depth+=1
        elif char==")":
            depth-=1
            if depth<0:
                return False
        elif not depth:
            words.append(char)
    phrase=" ".join("".join(words).replace(","," ").split())
    return not depth and (not phrase or bool(_SHARE_DESCRIPTION.fullmatch(phrase+" ")))


def _share_conversion(before,after):
    """Require one share subject and a cash payment predicate in the same excerpt."""
    if not re.match(r"\s+in\s+cash\b",after,re.I) or "each" not in before.lower():
        return False
    clause=_share_clause(before)
    payment=_RECEIPT.search(clause)
    if not payment:
        return False
    subject=clause[:payment.start()]
    shares=list(_EACH.finditer(subject))
    if len(shares)!=1:
        return False
    return _share_description(subject[shares[0].end():])


def _matches(text,*,field=None,evidence=False):
    """Parse one excerpt at a time. Never complete a price or a fraction across sources."""
    end=0
    for m in _AMOUNTS.finditer(text):
        if field:
            require(not _MARK.search(text[end:m.start()]),f"{field} 数字或单位格式不明，请改为定性说明")
        end=m.end()
        before,after=text[:m.start()].rstrip(),text[m.end():]
        if m["money"] and re.match(r"\s*(?:[mbkt]|bn|mm)(?![a-z])",after,re.I):
            # Do not read abbreviated or ambiguous monetary scales as unscaled dollars.
            if field:
                raise ValueError(f"{field} 金额单位不明，写明量级或改为定性说明")
            continue
        pct=m["pct"] or m["cnpct"]
        if pct:
            kind,raw="percent",pct
        else:
            raw=m["money"] or m["value"]
            u=(m["unit"] or "").lower()
            kind=("shares" if u in ("股","share","shares") else
                  "times" if u in ("倍","times") else "usd")
        try:
            parts=raw.replace(",","").split("/")
            if len(parts)==2:
                numbers=parts[0].split()
                amount=Fraction(int(numbers[-1]),int(parts[1]))
                if len(numbers)>1:
                    amount+=int(numbers[0])
            else:
                amount=Fraction(parts[0])
        except (ValueError,ZeroDivisionError):
            if field:
                raise ValueError(f"{field} 无效数值或分母") from None
            continue
        amount*=_WEIGHT[(m["size"] or m["scale"] or "").lower()]
        if before.endswith("-"):
            amount=-amount
        # Keep explicit units, but par value is not consideration. An implicit
        # unit needs the conversion itself, not proximity to an unrelated share.
        per=kind=="usd" and not _PAR.search(before) and bool(
            _SHARE.search(before) or _PER.search(after) or _share_conversion(before,after))
        if kind=="usd" and not evidence and not per:
            # Keep the stricter obligations for a draft even when its wording
            # is too imprecise to establish a payment in a source.
            per=bool(_EACH.search(_share_clause(before)))
        yield (kind,amount,per),m.span()
    if field:
        require(not _MARK.search(text[end:]),f"{field} 数字或单位格式不明，请改为定性说明")


def measures(text,*,evidence=False):
    return (value for value,_ in _matches(normal(text),evidence=evidence))


def grounded(value,field,sources,*,terms=None,limit=100,dispatch=False):
    """Check literal values and units only in the texts supplied by the caller."""
    value=clean(value,field,limit)
    text=normal(value)
    claims=list(_matches(text,field=field))
    if not claims:
        return value
    available={x for s in sources for x in measures(s,evidence=True)}
    for (kind,amount,per),(start,end) in reversed(claims):
        if per and (terms is not None or dispatch):
            price=(terms or {}).get("offer_usd")
            require(price and amount==Fraction(str(price)),f"{field} 每股金额与已核实条款不符")
            if dispatch:
                # An internal instruction may refer to an already verified term.
                # It must never transfer that term to the author as fresh evidence.
                text=text[:start]+"（见已核实条款）"+text[end:]
                continue
        require((kind,amount,per) in available or (not per and (kind,amount,True) in available),
                f"{field} 数值或单位与本项原文不符，请照录原值和分数或改为定性表述")
    return text if dispatch and text!=normal(value) else value


def qualitative(value,field="研究文字"):
    value=clean(value,field,100)
    text=normal(value)
    require(not _MARK.search(text) and not any(measures(value)),
            f"{field} 只写定性判断，金额、比例和数量须附原文并在事实项单列")
    return value
