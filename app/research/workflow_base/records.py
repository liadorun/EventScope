"""Protocol conversions only. No interpretation of prose or similarity matching."""

from copy import deepcopy
from decimal import Decimal, InvalidOperation


def text(value):
    return value.strip() if isinstance(value, str) else ""


def token(value):
    return text(value).casefold()


def items(value):
    return value if isinstance(value, list) else ([] if value is None else [value])


def rows(value, key="text"):
    return [
        v if isinstance(v, dict) else {key: text(v)}
        for v in items(value)
        if isinstance(v, dict) or text(v)
    ]


def strings(value):
    return [text(v) for v in items(value) if text(v)]


def normalize(value, problems, path=()):
    """Keep the submitted JSON separately. Do not resolve conflicting field names by order."""
    if isinstance(value, list):
        return [normalize(v, problems, path + (i,)) for i, v in enumerate(value)]
    if not isinstance(value, dict):
        return value
    result, conflicts = {}, set()
    for raw, val in value.items():
        key = token(raw)
        converted = normalize(val, problems, path + (key,))
        if key in result and (type(result[key]) is not type(converted) or result[key] != converted):
            conflicts.add(key)
        result[key] = converted
    for key in sorted(conflicts):
        problems.append(dict(ambiguous_key=list(path + (key,))))
        result[key] = None
    return result


def flag(value):
    """Unknown is distinct from an explicit false."""
    if type(value) is bool:
        return value
    return {"true": True, "false": False}.get(token(value))


def index(value):
    if type(value) is int:
        return value
    if type(value) is float and value.is_integer():
        return int(value)
    raw = text(value)
    if raw.isascii() and raw.isdigit() and len(raw) < 12:
        return int(raw)
    return None


def resolve(value, choices):
    """Use opaque refs first. A legacy JSON number may have lost trailing zeroes."""
    if isinstance(value, str):
        key = text(value)
        if key in choices:
            return key
        matches = [k for k, v in choices.items() if v.get("ref") == key]
    elif type(value) in (int, float):
        matches = []
        for key in choices:
            try:
                if Decimal(key) == Decimal(str(value)):
                    matches.append(key)
            except InvalidOperation:
                continue
    else:
        return None
    return matches[0] if len(matches) == 1 else None


def overlay(base, patch):
    """An absent, null or blank field carries no instruction to erase a value."""
    result = deepcopy(base)
    for key, value in patch.items():
        if value is None or (isinstance(value, str) and not text(value)):
            continue
        if isinstance(result.get(key), str) and not isinstance(value, str):
            continue
        if key in result and isinstance(result[key], list) and not isinstance(value, list):
            value = items(value)
        result[key] = deepcopy(value)
    return result


def proposals(w, prior, incoming, prefix):
    """Local draft identities exist before publication. Only explicit edits change old items."""
    current = {p["ref"]: deepcopy(p) for p in prior}
    for proposal in rows(incoming):
        ref = text(proposal.get("ref"))
        if "ref" in proposal and not ref:
            w.unlinked(prefix, proposal)
            continue
        if ref:
            if ref not in current:
                w.unlinked(prefix, proposal)
            elif flag(proposal.get("withdraw")) is True:
                del current[ref]
            else:
                current[ref] = overlay(current[ref], proposal)
            continue
        if "withdraw" in proposal and flag(proposal.get("withdraw")) is not False:
            w.unlinked(prefix, proposal)
            continue
        if not text(proposal.get("text")):
            w.unlinked(prefix, proposal)
            continue
        # A repeated, identical row from a complete resubmission is idempotent.
        if any(dict(proposal, ref=k) == row for k, row in current.items()):
            continue
        w.serial += 1
        key = f"{prefix}-{w.serial}"
        current[key] = dict(proposal, ref=key)
    return list(current.values())


def revise(w, prior, patch, field, prefix):
    result = overlay(prior, patch)
    if field in prior or field in patch:
        result[field] = proposals(w, prior.get(field, []), patch.get(field), prefix)
    return result
