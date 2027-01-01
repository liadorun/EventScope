"""Conservative evidence checks for an explicit merger vote in an English filing."""
import re

HOLDERS = r"\b(?:stockholders|shareholders)(?: of (?:the )?company)?\b"
AGREEMENT = r"(?:the |an )?(?:agreement and plan of merger|merger agreement)\b"
PROPOSAL = r"(?:(?:the )?(?:adoption of |approval of |proposal to (?:approve|adopt) ))?"
# Require the voting subject, action and object to belong to the same statement.
ACTIVE = HOLDERS + r"(?: \(\d+\))? (?:have |had )?"
PASSIVE = AGREEMENT + r" (?:was|has been|had been) "
BY = r" by (?:the )?(?:company['’]s )?" + HOLDERS
PATTERNS = {
    "approved": (
        ACTIVE + r"(?:approved|adopted|voted to (?:adopt|approve)) " + PROPOSAL + AGREEMENT,
        PASSIVE + r"(?:approved|adopted)" + BY,
    ),
    "rejected": (
        ACTIVE + r"(?:rejected|failed to approve|did not approve|voted against) " + PROPOSAL + AGREEMENT,
        PASSIVE + r"rejected" + BY,
    ),
}
COMPILED = [(value,re.compile(pattern,re.I)) for value,patterns in PATTERNS.items() for pattern in patterns]
CONDITIONAL = re.compile(r"\b(?:if|unless|whether|assuming|hypothetically|no evidence that|untrue that)\b",re.I)


def vote_results(paragraph):
    for value,pattern in COMPILED:
        for match in pattern.finditer(paragraph):
            # Check the source outside the quote as well. A quote can omit a leading "if".
            prefix=re.split(r"[.!?;\n]",paragraph[:match.start()])[-1]
            if not CONDITIONAL.search(prefix):
                yield value,match


def supports_vote(value,quote,paragraph):
    found=list(vote_results(paragraph))
    if {outcome for outcome,_ in found}!={value}:
        return False
    return any(match.group() in quote for _,match in found)

