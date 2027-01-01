"""Transfer only the approved-for-trial text, never book pages or the draft B0 card."""
from pathlib import Path

from common.bridge import digest, read, require

PATH = Path(__file__).with_name("learned.json")
PIN = "72498a4e6bb3c9bda40fc89cbf909b149f5c9fa5d36c3fb692edfd8b4db74a24"
TITLES = {"L02": "谁支持交易，谁有表决权", "L03": "交易失败后，价值依据在哪里",
          "L04": "哪些条件有了新进展", "L05": "能否比较成功价差与失败损失"}


def load_card():
    pack = read(PATH)
    require(digest(pack) == PIN and pack["status"] == "preview_only"
            and [r["id"] for r in pack["lineage"]] == list(TITLES)
            and len(pack["card"]["checks"]) == len(TITLES), "案例方法版本变化，请重新核读并从头回放")
    return pack


def verify_origin():
    # A separate local audit. The analyst never opens the learning directory.
    from ..learning.handoff import trial_card
    from ..learning.source import load, OUT
    pack = trial_card(read(OUT/"案例学习记录.json"), load(),
                      read(OUT/"候选方法卡.json"), read(OUT/"本轮复核意见.json"))
    require(pack == read(OUT/"试用方法卡.json") == load_card(), "学习输出与分析输入不一致")
    return pack["origin"]


def instructions(pack):
    return {row["id"]: text for row, text in zip(pack["lineage"], pack["card"]["checks"])}


if __name__ == "__main__":
    print("两案原句定位、提炼记录、复核稿和投研输入均已核对", verify_origin())

