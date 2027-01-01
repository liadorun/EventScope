"""Prepare a bounded dev-only input. Never use market.csv, evaluation labels or later disclosures."""
import csv
from hashlib import sha256
from pathlib import Path

from common.bridge import digest, read, require, validate_materials

# 早期双公告试验使用冻结样本键。该试验不计入正式实验的 33 期。
DOCUMENTS = ("N004", "N005")
INPUT = "594297e5aa49176cdd6ed498dcbf5e48611b7345487bf00857547d4532fc7d44"
LOCATOR = "1f0f784c52aedc2cba470364a976a2da5739e888fffd021cfe544700ad559fa9"
ORIGINALS = {"D02-1.htm": "227729c31b3c3f110360f2922597b72af5c5035941d32b7ab5b8b423cc49f498",
             "D02-2.htm": "863c2096440b95b44e0a6ed1ed1bfbdada57d75c7100e3b8f19613eb76109eba"}


def checked_pair(folder):
    folder = Path(folder)
    files = folder/"out"
    manifest = read(files/"manifest.json")
    for name in ("materials.json", "locator.csv"):
        require(sha256((files/name).read_bytes()).hexdigest() == manifest["files"][name],
                "请检查 数据集 数据版本及清单")
    rows = [x for x in read(files/"materials.json")["items"]
            if x["split"] == "dev" and x["id"] in DOCUMENTS]
    batch = dict(schema="materials.v1", items=rows)
    require(digest(batch) == INPUT and validate_materials(batch) == rows, "范围限于已核对的两份开发公告")
    with (files/"locator.csv").open(encoding="utf-8-sig", newline="") as source:
        selected = [r for r in csv.DictReader(source) if r["id"] in DOCUMENTS]
    require(digest(selected) == LOCATOR, "原文位置已变化")
    index = {(r["id"], int(r["index"])): r for r in selected}
    for name, expected in ORIGINALS.items():
        require(sha256((folder/"raw"/name).read_bytes()).hexdigest() == expected, "原件校验失败")
    for doc in rows:
        for n, text in enumerate(doc["passages"]):
            loc = index[doc["id"], n]
            require(loc["file"] in ORIGINALS and sha256(text.encode()).hexdigest() == loc["passage_sha256"],
                    "段落和原件定位表不一致")
    return batch, index



def check_scope(req):
    pins = {DOCUMENTS[0]: "f2ce8eb5f984cb6cbd2a55455b9f3a101287834a6c14d3a404aeab0ff60d9ff7",
            DOCUMENTS[1]: "ae1418080ab72ac8b018c0c25a4e8db943a4fd165986c2b1cde57029d1c641da"}
    require(req["policy"] == {"id": "B0", "instruction": ""}
            and req["as_of"] == req["visible"][-1]["available_at"]
            and digest(req["visible"]) == pins.get(req["trigger_id"]), "当前请求超出本次试跑范围")

