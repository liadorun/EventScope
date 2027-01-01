"""Deterministic unit-consistent calculations. No externally supplied free-form model price."""
from decimal import Decimal
from common.bridge import require, timestamp


def calculate(req, terms, reference_id=None):
    # reference_id can explicitly opt into a *historical scenario*, never a base-case forecast.
    quotes = [x for x in req["visible"] if x["kind"] == "quote" and x["unit"] == "USD/share"
              and x["ticker"] == req["visible"][-1]["ticker"]
              and timestamp(x["available_at"]) <= timestamp(req["as_of"])]
    last = quotes[-1] if quotes else None
    require(terms["price_usd"] == (last["price"] if last else None), "没有匹配的最新同股报价")
    out = dict(price_id=last["id"] if last else None, unit="USD/share", reference=None, gross_spread_pct=None,
               upside_usd=None, downside_usd=None, reward_to_risk=None, missing=[])
    if terms["phase"] != "signed":
        out["missing"].append("尚无生效中的已签固定现金交易")
        return out
    for name, label in (("offer_usd", "每股现金对价"), ("price_usd", "同股可见报价")):
        if terms[name] is None:
            out["missing"].append(label)
    if reference_id is None:
        out["missing"].append("有依据的失败情景参考价")
    else:
        base = next((x for x in quotes if x["id"] == reference_id), None)
        filing = next((x for x in req["visible"] if x["kind"] == "filing"), None)
        require(base and filing and timestamp(base["available_at"]) < timestamp(filing["available_at"])
                and timestamp(base["available_at"]) < timestamp(last["available_at"]),
                "历史情景只能使用早于首份公告及当前报价的可见同股报价")
        out["reference"] = dict(id=base["id"], source=base["source"], at=base["available_at"],
                                value=base["price"], assumption="仅假设回到此前报价，未验证独立价值")
    if not last or not terms["offer_usd"]:
        return out
    price, offer = Decimal(last["price"]), Decimal(terms["offer_usd"])
    out["upside_usd"] = str(offer-price)
    out["gross_spread_pct"] = str((offer/price-1)*100)
    if out["reference"]:
        loss = price-Decimal(out["reference"]["value"])
        out["downside_usd"] = str(loss)
        if loss > 0:
            out["reward_to_risk"] = str((offer-price)/loss)
        else:
            out["missing"].append("情景损失不为正，不计算比值")
    return out

