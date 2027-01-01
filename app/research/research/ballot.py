"""Read the table attached to an actual merger proposal. Never infer adoption solely from counts."""
import re
from common.bridge import require
from ..evidence import EvidenceTools

HEADER = ["for", "against", "abstain", "broker non-votes"]
TITLE = re.compile(r"^proposal\s+\d+\s*:\s*(?:adoption|approval) of (?:the )?(?:merger agreement|agreement and plan of merger)\s*:?\s*$", re.I)


def read_ballot(tools, doc):
    """Return the one unambiguous four-column row. Unrecognized tables stay unparsed."""
    hits = tools.search(doc["id"], ["proposal "], limit=100)
    tools.trace[-1].update(method="merger_ballot")
    indices = [i for i in hits if TITLE.fullmatch(doc["passages"][i].strip())]
    if len(indices) != 1 or indices[0]+2 >= len(doc["passages"]):
        return None
    first = indices[0]
    refs = list(range(first, first+3))
    title, header, row = [tools.passage(doc["id"], n) for n in refs]
    if [x.strip().casefold() for x in header.split("|")] != HEADER:
        return None
    cells = [x.strip() for x in row.split("|")]
    if len(cells) != 4 or not all(re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d+)", x) for x in cells):
        return None
    counts = [int(x.replace(",", "")) for x in cells]
    if not sum(counts):
        return None
    return dict(title=title, refs=refs, counts=counts, total=sum(counts))


def check_quorum(opened, total):
    for i, text in opened.items():
        m = re.search(r"([\d,]+) shares were represented at the special meeting", text, re.I)
        if m:
            require(int(m[1].replace(",", "")) == total, "议案票数与会议代表股数不一致，需人工核对")
            return i
    return None

