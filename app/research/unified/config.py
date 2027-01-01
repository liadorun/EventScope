"""Declarative tuning shared by both arms. No credentials or executable plugins in JSON."""
from copy import deepcopy
from pathlib import Path
import providers

from common.bridge import digest, read, require, validate_materials, validate_release
from ..client import BASE, MODEL, DEFAULT_WIRE_BYTES, FULL_WIRE_BYTES, Settings
from ..evidence import HERE
from ..research.methods import load_card
from ..research.agent import valid_query

DEFAULT = Path(__file__).with_name("default.json")
BASELINE = {"id":"B0","instruction":""}
OUT = HERE / "out" / "unified"
MODEL_PLANNERS = {"team_workflow":7, "workflow_base":7, "explained":7, "facilitated":7, "collaborative":7, "master_author":5, "autonomous":6}
DIRECT = ("agents", *MODEL_PLANNERS)


def settings(config):
    target = providers.current()
    return Settings(target.base_url if target else BASE, config["model"], profile=target,
                    max_calls=config["calls_per_filing"],
                    planned=config["planner"] in MODEL_PLANNERS,
                    per_filing=config["calls_per_filing"] if config["planner"] in DIRECT else
                               (8 if config["planner"]=="team" else 4),
                    max_wire_bytes=FULL_WIRE_BYTES,
                    rpm=config["rpm"], output=config["output"], timeout=config["timeout"])


def configure(overrides=None):
    cfg = read(DEFAULT)
    target = providers.current()
    expected_model = target.model if target else MODEL
    cfg["model"] = expected_model
    cfg["review_intake"] = False
    if isinstance(overrides, (str, Path)):
        overrides = read(overrides)
    if overrides is not None:
        if isinstance(overrides,dict) and overrides.get("planner", cfg["planner"]) != "team_workflow":
            cfg.update(read(DEFAULT.with_name("legacy_search.json")))
        require(isinstance(overrides, dict) and set(overrides) <= set(cfg) | {"read_limit"}, "含未知配置项")
        cfg.update(deepcopy(overrides))
        if isinstance(cfg["planner"],str) and cfg["planner"] not in MODEL_PLANNERS:
            cfg["calls_per_filing"] = overrides.get("calls_per_filing", 4 if cfg["planner"]=="agents" else 3)
            cfg["output"] = overrides.get("output", 2200)
    require(cfg["research_protocol"]=="research.v1","研究协议版本错误")
    require(cfg["schema"] == "research_config.v1" and cfg["model"] == expected_model, "配置或模型版本错误")
    for k, lo, hi in (("output",512,4096), ("timeout",1,300), ("rpm",1,10),
                      ("full_text_max_chars",1,100_000)):
        require(type(cfg[k]) is int and lo<=cfg[k]<=hi, "配置超出范围 "+k)
    if "read_limit" in cfg:
        require(type(cfg["read_limit"]) is int and 1<=cfg["read_limit"]<=10, "配置超出范围 read_limit")
    cap = cfg["calls_per_filing"]
    require(type(cap) is int and isinstance(cfg["planner"],str) and
            (cap>=MODEL_PLANNERS[cfg["planner"]] if cfg["planner"] in MODEL_PLANNERS else cap in
             {"agents":range(3,9),"local":(3,4),"model":(4,),"team":(8,)}.get(cfg["planner"],())),
            "调度模式或预算不匹配，需覆盖当前流程的最短研究与审稿路径")
    require(type(cfg["show_spread"]) is bool, "show_spread 需为布尔值")
    require(isinstance(cfg["recap_ids"],list) and all(isinstance(i,str) and i.strip()
            for i in cfg["recap_ids"]), "指定复盘需提供公告编号列表")
    require(type(cfg["review_intake"]) is bool and (not cfg["review_intake"] or cfg["planner"]=="team_workflow"), "意见收件只供 team_workflow 使用")
    focus = cfg["review_focus"]
    require(isinstance(focus,str), "核查重点需要文字")
    require(type(cfg["cash_experiment"]) is bool and
            (not cfg["cash_experiment"] or (cfg["planner"]=="team_workflow" and cap>=8)),
            "现金实验需要 team_workflow 和至少一次额外字段提取额度")
    if cfg["planner"] in DIRECT:
        return cfg
    require(0 < len(focus.strip()) <= 240, "旧版核查重点长度应为 1–240")
    groups = cfg["search_terms"]
    require(isinstance(groups,dict) and set(groups)=={"core","L02","L03","L04","L05"}, "缺少检索分组")
    for terms in groups.values():
        require(isinstance(terms,list) and 1<=len(terms)<=8 and all(valid_query(t) for t in terms),
                "每组需 1–8 个英文短语")
    return cfg


def policy_check(policy):
    require(isinstance(policy,dict) and set(policy)=={"id","instruction"}, "策略只包含 id 和 instruction")
    text = policy["instruction"]
    require(policy==BASELINE or (policy["id"]=="K1" and isinstance(text,str) and
            text.strip()), "B0 保持原样，K1 仅加一项核查补充")
    return policy


def reading_policy(cfg, doc):
    """Choose once per filing. Do not count JSON, prior reports or paragraph delimiters."""
    size=sum(map(len,doc["passages"]))
    threshold=cfg["full_text_max_chars"]
    return dict(strategy="full_text" if size<=threshold else "selective",
                characters=size,max_chars=threshold,paragraphs=len(doc["passages"]))


def profile(cfg, mode):
    # Report provenance is independent of the policy, time and response source (new/cache).
    if cfg["planner"]=="team_workflow":
        from ..team_workflow.prompts import instructions
        from ..learning.library import INDEX_DIGEST
        return dict(engine="eventscope-backend-team_workflow",workflow="team_workflow",settings=deepcopy(cfg),
                    prompts_sha256=digest(instructions(cfg)),endpoint=settings(cfg).public()["endpoint_sha256"],
                    max_wire_bytes=settings(cfg).max_wire_bytes,reading="full_text_first.v3",
                    semantic_review="attributed",research_protocol="research.v1",
                    memory="notes.team_workflow",working_memory="workspace.team_workflow",
                    retrieval=dict(index_sha256=INDEX_DIGEST,method="BM25.page_section.v1"),
                    retrospective="agent_updates.v2",
                    experiment="fixed_cash" if cfg["cash_experiment"] else None)
    if cfg["planner"]=="workflow_base" and mode!="offline_rules":
        from ..workflow_base.prompts import PROMPTS
        from ..learning.library import INDEX_DIGEST
        return dict(engine="eventscope-backend-workflow_base",workflow="workflow_base",settings=deepcopy(cfg),
                    prompts_sha256=digest(PROMPTS),endpoint=settings(cfg).public()["endpoint_sha256"],
                    max_wire_bytes=settings(cfg).max_wire_bytes,reading="full_text_first.v3",
                    semantic_review="attributed",research_protocol="research.v1",
                    memory="items.v2",working_memory="workspace.workflow_base",
                    retrieval=dict(index_sha256=INDEX_DIGEST,method="BM25.page_section.v1"),
                    retrospective="agent_updates.v2")
    if cfg["planner"]=="explained" and mode!="offline_rules":
        from .explanations import PROMPTS
        variant = profile(dict(cfg,planner="facilitated"),mode)
        return dict(variant,engine="eventscope-backend-v6.1",workflow="explained",settings=deepcopy(cfg),
                    prompts_sha256=digest(PROMPTS),engineering_trace="decision_note.v1")
    if cfg["planner"]=="facilitated" and mode!="offline_rules":
        from .delivery_prompts import PROMPTS
        from ..learning.library import INDEX_DIGEST
        return dict(engine="eventscope-backend-v6.0",workflow="facilitated",settings=deepcopy(cfg),
                    prompts_sha256=digest(PROMPTS),endpoint=settings(cfg).public()["endpoint_sha256"],
                    max_wire_bytes=settings(cfg).max_wire_bytes,reading="full_text_first.v2",
                    semantic_review="advisory.v1",research_protocol="research.v1",
                    memory="delivery_timeline.v1",working_memory="role_workspace.v2",
                    retrieval=dict(index_sha256=INDEX_DIGEST,method="BM25.page_section.v1"),
                    retrospective="tracking.v2",max_json_repairs=1)
    if cfg["planner"]=="collaborative" and mode!="offline_rules":
        from .cooperation_prompts import PROMPTS
        from ..learning.library import INDEX_DIGEST
        return dict(engine="eventscope-backend-v5.1",workflow="collaborative",settings=deepcopy(cfg),
                    prompts_sha256=digest(PROMPTS),endpoint=settings(cfg).public()["endpoint_sha256"],
                    max_wire_bytes=settings(cfg).max_wire_bytes,reading="full_text_first.v2",
                    semantic_review="independent_source_check.v1",research_protocol="research.v1",
                    memory="approved_timeline.v5",working_memory="role_workspace.v1",
                    retrieval=dict(index_sha256=INDEX_DIGEST,method="BM25.page_section.v1"),
                    retrospective="tracking.v2",max_json_repairs=1)
    if cfg["planner"]=="master_author" and mode!="offline_rules":
        from .lead_prompts import PROMPTS
        return dict(engine="eventscope-backend-v4.1",workflow="master_author",settings=deepcopy(cfg),
                    prompts_sha256=digest(PROMPTS),endpoint=settings(cfg).public()["endpoint_sha256"],
                    max_wire_bytes=settings(cfg).max_wire_bytes,reading="full_text_first.v2",
                    semantic_review="blind_then_review.v1",research_protocol="research.v1",
                    memory="approved_timeline.v4",working_memory="filing_notebook.v1",
                    retrospective="independent.v2",max_json_repairs=1)
    if cfg["planner"]=="autonomous" and mode!="offline_rules":
        from .autonomous_prompts import PROMPTS
        return dict(engine="eventscope-backend-v4.0",workflow="autonomous",settings=deepcopy(cfg),
                    prompts_sha256=digest(PROMPTS),endpoint=settings(cfg).public()["endpoint_sha256"],
                    max_wire_bytes=settings(cfg).max_wire_bytes,reading="full_text_first.v2",
                    semantic_review="blind_then_review.v1",research_protocol="research.v1",
                    memory="approved_timeline.v4",retrospective="independent.v2",max_json_repairs=1)
    if cfg["planner"]=="agents" and mode!="offline_rules":
        from .prompts import PROMPTS
        return dict(engine="eventscope-backend-v3.0",workflow="agents",settings=deepcopy(cfg),
                    prompts_sha256=digest(PROMPTS),endpoint=settings(cfg).public()["endpoint_sha256"],
                    max_wire_bytes=settings(cfg).max_wire_bytes,reading="full_text_first.v2",
                    semantic_review="independent_model",research_protocol="research.v1",
                    memory="approved_timeline.v3",retrospective="independent.v1",max_json_repairs=1)
    return dict(engine="eventscope-backend-v1.4.3", text_validation="role-evidence.v1", workflow="master-rules" if mode=="offline_rules" else
                ("team-model" if cfg["planner"]=="team" else "master-model" if cfg["planner"]=="model" else "master-local-with-model"),
                team_protocol="team.v1",semantic_review="claim.v2+supervision.v1" if mode!="offline_rules" and cfg["planner"]=="team" else "local",research_protocol="research.v1",memory_protocol="research_memory.v1",question_tracking="queue.v1",
                settings=deepcopy(cfg), endpoint=settings(cfg).public()["endpoint_sha256"],
                max_wire_bytes=settings(cfg).max_wire_bytes,
                reading="full_text_first.v1",
                selective_limits=dict(read_bytes=9400 if cfg["planner"]=="team" else 13300,
                                      review_max_wire_bytes=FULL_WIRE_BYTES if cfg["planner"]=="team" else None,
                                      max_wire_bytes=DEFAULT_WIRE_BYTES,max_chars_per_passage=1800),
                top_per_group=5)


def method_pack(cfg):
    if cfg["planner"]=="team_workflow":
        from ..team_workflow.prompts import CARD
        return dict(card=deepcopy(CARD),origin="general_research_guide.team_workflow")
    return load_card()


def manifest(config=None):
    from hashlib import sha256
    cfg = configure(config)
    # Bind the saved responses to the actual engine code, independent of packaging scripts.
    root = Path(__file__).resolve().parents[1]
    files = {p.relative_to(root).as_posix(): sha256(p.read_bytes()).hexdigest()
             for p in root.rglob("*.py")
             if not {"private", "out", "tests", "__pycache__"}.intersection(p.relative_to(root).parts)}
    return dict(model=cfg["model"], config_sha256=digest(profile(cfg,"live_model")),
                card_sha256=digest(method_pack(cfg)["card"]), engine_commit="sha256:" + digest(files))


def export_folder(cfg):
    if cfg["planner"]!="team_workflow":
        return OUT/"legacy"/cfg["planner"]
    return OUT/"cash" if cfg["cash_experiment"] else OUT


def card_path(cfg):
    # The two team_workflow profiles share a research guide, not the archived method card.
    parent=HERE/"out" if cfg["planner"]=="team_workflow" else export_folder(cfg)
    return parent/"B0方法卡.json"


def prepare(config=None):
    from ..learning.run import store
    cfg = configure(config)
    dest = export_folder(cfg)
    from .master import MasterAgent
    if cfg["planner"]=="team_workflow":
        pack=method_pack(cfg)
        receipt=dict(origin=pack["origin"],card_sha256=digest(pack["card"]))
    else:
        pack, receipt = MasterAgent.methods()
    card = pack["card"]
    path = card_path(cfg)
    if path.exists():
        require(read(path)==card, "已有其他方法卡，请核实版本后再导出")
    store(dest/"methods.json",receipt)
    store(path,card)
    version = manifest(cfg)
    store(dest/"manifest.json",version)
    store(dest/"config.json",cfg)
    store(dest/"profile.json",profile(cfg,"live_model"))
    if cfg["planner"]=="team_workflow":
        from ..team_workflow.prompts import prompt_guide
        (dest/"六角色提示词与协作示例.md").write_text(prompt_guide(cfg),encoding="utf8")
    elif cfg["planner"]=="workflow_base":
        from ..workflow_base.prompts import prompt_guide
        (dest/"六角色提示词与协作示例.md").write_text(prompt_guide(),encoding="utf8")
    elif cfg["planner"]=="explained":
        from .explanations import prompt_guide
        (dest/"六角色提示词与协作示例.md").write_text(prompt_guide(),encoding="utf8")
    elif cfg["planner"]=="facilitated":
        from .delivery_prompts import prompt_guide
        (dest/"六角色提示词与协作示例.md").write_text(prompt_guide(),encoding="utf8")
    elif cfg["planner"]=="collaborative":
        from .cooperation_prompts import prompt_guide
        (dest/"六角色提示词与协作示例.md").write_text(prompt_guide(),encoding="utf8")
    return version


def scoped_rows(materials, split):
    require(split in ("dev","validation","demo","holdout"), "未知分区")
    rows=[r for r in materials["items"] if r["split"]==split]
    batch=dict(schema=materials["schema"],items=rows)
    checked=validate_materials(batch)
    return dict(batch,items=checked) if split=="validation" else batch


def frozen_arm(release, split, policy):
    require(release and release.get("mode")=="frozen","需要 实验评测 已冻结的 release.v1")
    chosen=validate_release(release)
    if split=="holdout":
        require(release["policies"].get(policy["id"])==policy,"终检策略未在发布清单登记")
    else:
        require(chosen==policy,"演示只可使用 实验评测 选中策略")


def make_plan(materials, policy, *, config=None, release=None):
    """Prepare outside analyze. Only prefix hashes, never future text, enter a run plan."""
    cfg=configure(config)
    version=manifest(cfg)
    rows=validate_materials(materials)
    split=rows[0]["split"]
    require(all(r["split"]==split for r in rows), "每份计划只能处理一个分区")
    require(all(not r["source"].startswith("classroom://") and "教学" not in r.get("time_basis","")
                for r in rows), "教学节录只可离线演练")
    if split in ("demo","holdout") or release is not None:
        frozen_arm(release,split,policy)
        require(all(release["manifest"].get(k)==v for k,v in version.items()), "本机代码、方法卡或配置与冻结版不符")
    policy_check(policy)
    prefixes, by_stream, slots = {}, {}, []
    for row in rows:
        keys=["id","kind","ticker","available_at","source","seq"]
        if row["kind"]=="filing":
            if cfg["planner"] in DIRECT:
                # Direct authorship needs a delegation decision as well as the requested recap.
                extra = int(reading_policy(cfg,row)["strategy"]!="full_text")
                extra += int(cfg["cash_experiment"])
                if row["id"] in cfg["recap_ids"] and cfg["planner"] not in ("team_workflow","workflow_base","collaborative","facilitated","explained"):
                    extra += 2 if cfg["planner"]=="master_author" else 1
                initial = MODEL_PLANNERS.get(cfg["planner"],3)
                require(cfg["calls_per_filing"]>=initial+extra, "现有额度不足以覆盖初审及已知的选段或复盘。")
            keys+=["passages"]
            slots.append(row["id"])
        else:
            keys+=["price","unit"]
        history=by_stream.setdefault(row["stream"],[])
        history.append({k:row[k] for k in keys})
        prefixes[row["id"]]=digest(history)
    require(slots,"没有公告")
    return dict(schema="research_plan.v1",split=split,version=version,config=cfg,policy=deepcopy(policy),
                prefixes=prefixes,filings=slots,request_limit=len(slots)*cfg["calls_per_filing"],
                input_sha256=digest(materials),release=deepcopy(release))


def validate_plan(plan, config=None):
    require(plan.get("schema")=="research_plan.v1","缺少有效研究计划")
    cfg=configure(plan["config"] if config is None else config)
    require(cfg==plan["config"] and manifest(cfg)==plan["version"],"运行计划与当前代码、方法卡或配置不符")
    slots=plan["filings"]
    if "continuation" in plan:
        from .continuation import verify_lineage
        verify_lineage(plan)
    require(plan["split"] in ("dev","validation","demo","holdout") and (slots or "continuation" in plan) and
            len(set(slots))==len(slots) and set(slots)<=set(plan["prefixes"]) and
            plan["request_limit"]==len(slots)*cfg["calls_per_filing"],"计划分区或额度异常")
    release=plan["release"]
    if plan["split"] in ("demo","holdout") or release is not None:
        frozen_arm(release,plan["split"],plan["policy"])
        require(all(release["manifest"].get(k)==v for k,v in plan["version"].items()),"冻结版本变动")
    path=card_path(cfg)
    if path.exists():
        require(digest(read(path))==plan["version"]["card_sha256"],"本机导出的方法卡不符，请检查后执行 prepare")
    policy_check(plan["policy"])
    return cfg
