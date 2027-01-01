"""Read-only v1 handoffs. Local Python, no provider calls and no shared database."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write(path, obj):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def digest(obj):
    s = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(s.encode()).hexdigest()


def require(check, message):
    if not check:
        raise ValueError(message)


def timestamp(value):
    d = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(d.tzinfo is not None, "Missing timezone")
    return d.astimezone(timezone.utc)


def validate_materials(doc):
    require(doc["schema"] == "materials.v1" and doc["items"], "Empty or incompatible batch")
    ids, streams, securities, unique = {}, {}, {}, []
    for row in doc["items"]:
        key = row["id"]
        require(key and row["stream"] and row["source"], "Missing input identity or source")
        if key in ids:
            require(ids[key] == row, "Conflicting versions of " + key)
            continue
        ids[key] = row
        split = row["split"]
        require(split in ("dev","validation","demo","holdout"), "Invalid split")
        require(streams.setdefault(row["stream"], split) == split, "Cross-split event")
        timestamp(row["available_at"])
        require(type(row["seq"]) is int and row["seq"] >= 0, "Invalid seq")
        require(row["kind"] in ("filing", "quote"), "Invalid input type")
        if row["kind"] == "filing":
            require(isinstance(row["passages"],list) and row["passages"] and all(isinstance(p,str) and p.strip() for p in row["passages"]), "Empty passage")
        else:
            require(isinstance(row["price"],str), "Price must be a decimal string")
            price = Decimal(row["price"])
            require(price.is_finite() and price > 0 and row["unit"] == "USD/share", "Invalid quotation")
        require(row["ticker"], "Missing ticker")
        require(securities.setdefault(row["stream"],row["ticker"])==row["ticker"], "Unexpected ticker in stream")
        unique.append(row)
    return sorted(unique, key=lambda x:(timestamp(x["available_at"]),x["seq"],x["id"]))


def validate_report(req, report):
    require(report["schema"] == "report.v1" and report["trigger_id"] == req["trigger_id"], "Wrong report")
    require(report["mode"] in ("fixture","offline_rules","live_model","saved_model_run"), "Unknown mode")
    require(report["category"] in ("candidate","pending","exclude","closed","failed"), "Bad category")
    for key in ("evidence","changes","risks","missing","next_checks","trace"):
        require(isinstance(report[key],list), key+" must be a list")
    require(report["summary"] and isinstance(report["usage"]["calls"],int), "Missing summary or usage")
    terms = report["terms"]
    for field in ("offer_usd","latest_date","vote","regulator","closed_at","phase","price_usd"):
        require(field in terms, "Missing "+field)
    docs = {x["id"]:x for x in req["visible"]}
    require(len(docs) == len(req["visible"]) and req["trigger_id"] in docs, "Duplicate or missing material")
    cutoff = timestamp(req["as_of"])
    require(all(timestamp(x["available_at"]) <= cutoff for x in docs.values()), "Future material")
    for ev in report["evidence"]:
        row = docs.get(ev["id"])
        require(row and ev["field"] and ev["quote"], "Invalid evidence")
        if row["kind"] == "filing":
            i = ev["index"]
            require(type(i) is int and 0 <= i < len(row["passages"]) and ev["quote"] in row["passages"][i],
                    "Evidence not in visible text")
        else:
            require(ev["quote"] == row["price"], "Wrong price source")
    require(report["category"] in ("pending","failed") or report["evidence"], "Missing evidence")
    return report


def replay(materials, policy, analyze):
    """Call a supplied function once per new source. Start with empty history on each run."""
    require(policy["id"] in ("B0", "K1") and isinstance(policy["instruction"],str), "Invalid policy")
    batches, previous, frames = {}, {}, []
    for row in validate_materials(materials):
        stream = row["stream"]
        visible = batches.setdefault(stream, [])
        keys = ["id","kind","ticker","available_at","source","seq"]
        keys += ["passages"] if row["kind"] == "filing" else ["price","unit"]
        visible.append({k:row[k] for k in keys})
        req = {"schema":"request.v1","trigger_id":row["id"],"as_of":row["available_at"],
               "visible":deepcopy(visible),"previous":deepcopy(previous.get(stream)),
               "policy":{"id":policy["id"],"instruction":policy["instruction"]}}
        report = validate_report(req, analyze(deepcopy(req)))
        frames.append({"stream":stream,"as_of":req["as_of"],"seq":row["seq"],"trigger_id":row["id"],
                       "display_name":row.get("display_name",row["ticker"]),
                       "document":deepcopy(visible[-1]),"report":deepcopy(report)})
        if report["category"] != "failed":
            previous[stream] = report
    return {"schema":"feed.v1","policy":deepcopy(policy),"input_hash":digest(materials),"frames":frames}


def validate_release(release):
    require(release["schema"]=="release.v1", "Invalid release schema")
    require(release["policies"]["B0"] == {"id":"B0","instruction":""}, "Baseline changed")
    for name,p in release["policies"].items():
        require(name in ("B0","K1") and p["id"]==name and isinstance(p["instruction"],str), "Invalid arm")
    require(release["selected"] in release["policies"] and release["reason"], "Missing release decision")
    require(release["mode"] in ("frozen","fixture"), "Invalid release mode")
    if release["mode"]=="frozen":
        m=release.get("manifest",{})
        require(m.get("model") and m["model"]!="fixture" and m.get("engine_commit"),"Missing release provenance")
        for key in ("config_sha256","card_sha256","validation_sha256","rubric_sha256"):
            value=m.get(key)
            require(isinstance(value,str) and len(value)==64 and all(ch in "0123456789abcdef" for ch in value),
                    "Missing or invalid digest "+key)
    return release["policies"][release["selected"]]
