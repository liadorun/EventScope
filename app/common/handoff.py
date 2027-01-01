"""Cross-module checks for saved reports. No network, model calls or view of future frames."""
from copy import deepcopy
from .bridge import require, timestamp, validate_report, validate_materials, digest


def verify_feed(feed, *, formal=False, release=None, materials=None):
    """Check that the event timeline, evidence and change log can be reconstructed."""
    require(feed.get("schema") == "feed.v1" and feed.get("frames"), "feed.v1 为空或不兼容")
    if formal:
        from .bridge import validate_release
        require(release and release.get("mode") == "frozen", "需要正式冻结版本")
        require(feed["policy"] == validate_release(release) and feed.get("release_hash")==digest(release),
                "演示包与冻结版本不符")
        require(materials and feed["input_hash"] == digest(materials), "演示输入摘要不匹配")
        expected=validate_materials(materials)
        require(len(expected)==len(feed["frames"]), "演示包丢帧或增帧")
    by_stream, previous, seen = {}, {}, set()
    order = None
    for pos,f in enumerate(feed["frames"]):
        d, rep, stream = f["document"], f["report"], f["stream"]
        require(d["id"] == f["trigger_id"] and d["available_at"] == f["as_of"]
                and d["seq"] == f["seq"], "帧和文档不符")
        require(d["id"] not in seen and stream, "帧重复或缺少事件编号")
        seen.add(d["id"])
        key=(timestamp(f["as_of"]), f["seq"], d["id"])
        require(order is None or order < key, "非时序输入")
        order=key
        history=by_stream.setdefault(stream,[])
        history.append(d)
        req={"trigger_id":d["id"], "visible":history, "as_of":d["available_at"]}
        validate_report(req,rep)
        before=previous.get(stream)
        if before and rep["category"]!="failed":
            delta={k:(v,rep["terms"][k]) for k,v in before.items() if k in rep["terms"] and rep["terms"][k]!=v}
            changes={x["key"]:(x["before"],x["after"]) for x in rep["changes"]}
            require(changes==delta and len(changes)==len(rep["changes"]), "更新字段或前值不一致")
        if rep["category"]!="failed":
            previous[stream]=rep["terms"]
        if formal:
            row=expected[pos]
            require(row["split"]=="demo" and row["stream"]==stream and
                    f["display_name"]==row.get("display_name",row["ticker"]), "非演示材料或事件错配")
            fields={"id","kind","ticker","available_at","source","seq"}
            fields.update({"passages"} if row["kind"]=="filing" else {"price","unit"})
            require(d=={k:row[k] for k in fields} and not d["source"].startswith("classroom://")
                    and "教学" not in row.get("time_basis",""),
                    "演示资料被替换或仍含练习材料")
            require(rep["category"]!="failed","真实回放出现失败节点")
            if not (d["kind"]=="quote" and rep["mode"]=="offline_rules"):
                require(rep["mode"] in ("live_model","saved_model_run"), "正式公告缺模型来源")
                meta=rep.get("meta",{})
                require(all(meta.get(k)==release["manifest"][k] for k in
                            ("model","config_sha256","card_sha256")) and meta.get("run_id"),
                        "运行记录与冻结模型、方法卡或配置不符")
    return feed


def public_frame(frame):
    """Only public document fields and the research result go to the preview."""
    report=frame["report"]
    doc=frame["document"]
    item={k:frame[k] for k in ("stream","as_of","seq","trigger_id","display_name")}
    item["document"]={k:doc[k] for k in ("id","kind","ticker","available_at","source","seq","passages","price","unit") if k in doc}
    item["report"]={k:report[k] for k in ("trigger_id","mode","category","summary","terms","changes",
                                        "risks","missing","next_checks","evidence")}
    return deepcopy(item)
