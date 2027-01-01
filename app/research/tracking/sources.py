"""Development-split boundary for the CLI. Agents receive only the visible prefix."""
import csv
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from common.bridge import digest, read, require, validate_materials
from ..research.methods import load_card
from ..evidence import HERE

ROOT = HERE/"out"/"tracking"
DATA_DIGEST = "a63c2a9b86d682418bbe36eae52324bed10a0526298f66b0e04b40f0f3317548"
LOCATOR_DIGEST = "0fb3e3c46b696018fce60c2936986d9b5e5620ef30b4a284a5da079a055e8462"
# 早期跟踪试验的冻结文件名和摘要，仅供还原历史样本。
PINS = {"N007": "1b6996999a3fad02a213ea619bdce14612515ef78a6fb1a786d76fb17923a13f",
        "N008": "15d3fe463a5e1b67fea8c576424e00f5d0fbe0e3ca33d65f74c1c83f5f873dcd",
        "N009": "1991840727ca34650bcefc977099a2e37117056e29d3d410ff53b7e51cb66a42"}


def sources(folder):
    folder = Path(folder)
    base = folder/"out"
    files = read(base/"manifest.json")["files"]
    for name in ("materials.json", "locator.csv"):
        require(sha256((base/name).read_bytes()).hexdigest() == files[name], "数据集 文件摘要不一致")
    rows = [d for d in read(base/"materials.json")["items"] if d["split"] == "dev"]
    batch = dict(schema="materials.v1", items=rows)
    require(digest(batch) == DATA_DIGEST and rows == validate_materials(batch), "只允许已核对的 数据集 开发集")
    ids = {d["id"] for d in rows}
    with (base/"locator.csv").open(encoding="utf-8-sig", newline="") as src:
        records = [r for r in csv.DictReader(src) if r["id"] in ids]
    require(digest(records) == LOCATOR_DIGEST, "定位表已改变")
    loc = {(r["id"], int(r["index"])):r for r in records}
    for row in rows:
        for i, text in enumerate(row["passages"]):
            r = loc[row["id"], i]
            require((folder/"raw"/r["file"]).is_file() and sha256(text.encode()).hexdigest()==r["passage_sha256"],
                    "原件缺失或原文位置不一致")
    return batch, loc


def learned(replay_learning):
    if not replay_learning:
        return load_card(), dict(mode="reviewed_snapshot", calls=0)
    from ..learning.source import load, OUT
    from ..learning.run import BookTrial, RUN
    from ..learning.handoff import trial_card
    with TemporaryDirectory() as temp:
        book = load()
        trial = BookTrial(RUN, live=False)
        record = trial.execute(book, Path(temp))
        pack = trial_card(record, book, read(Path(temp)/"候选方法卡.json"), read(OUT/"本轮复核意见.json"))
    require(not trial.new and pack == load_card(), "学习结果和复核版本不一致")
    return pack, dict(mode="saved_model_run", calls=0, source=record["signature"],
                      cases=len(record["readings"]), methods=len(pack["lineage"]))

