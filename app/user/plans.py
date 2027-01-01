"""Opt-in research plans. Product workspaces do not write 实验评测's research archives.

Pass DevPlanFactory(authorize) as ResearchBridge(engine_factory=...). The backend
callback receives the exact plan for the new filing. It is responsible for checking
authorization and returning an engine bound to that plan, or declining the request.
For private questions use DevPlanFactory(authorize, authorize_follow_up=...). Its
separate callback receives (plan, *, question); only the exact accepted question
gets that one filing's budget. Returning None declines. Use preview_follow_up()
to inspect the plan before authorizing it. This module never creates a model
session or obtains credentials.

ReleasePlanFactory uses one explicitly authorized slot per newly visible filing.
The host passes ResearchBridge(engine_factory=factory, policy=factory.policy).
Each callback returns a fresh build_engine(mode=..., plan=plan, key=...) or
declines. A live callback must supply its own key. No fallback to an environment
credential, an interactive prompt or another run's cache.
"""

from copy import copy, deepcopy
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock

from common.bridge import digest, read, require, validate_materials, validate_release, validate_report
from research.evidence import check_request
from research.learning.run import store
from research.unified import BASELINE, configure, continuation, make_plan, manifest
from research.unified.config import policy_check, validate_plan
from research.unified.engine import Engine, MODEL_TEAMS, seal
from research.unified.journal import public_document

from .research import _filing_scope, follow_up_scope
from .storage import RequestError

_RECEIVER = Path(__file__).resolve().parents[1] / "research/unified/receiver.json"
_PLAN_LOCK = Lock()


def _material_rows(documents, split="dev"):
    docs = list(documents)
    ordered = validate_materials({"schema": "materials.v1", "items": docs})
    require(ordered == docs and len({d["stream"] for d in docs}) == 1, "请按披露顺序为同一事件逐期登记计划")
    require(all(d["split"] == split and d["kind"] == "filing" for d in docs),
            "此入口仅供开发公告使用" if split == "dev" else "请使用正式展示分区的公告")
    # Preserve the original teaching-material check before excluding UI metadata.
    require(all("教学" not in d.get("time_basis", "") for d in docs), "教学节录只可离线演练")
    return [dict(public_document(d), stream=d["stream"], split=d["split"]) for d in docs]


class DevPlanFactory:
    def __init__(self, authorize=None, *, policy=None, config=None, authorize_follow_up=None):
        self._authorize = authorize
        self._authorize_follow_up = authorize_follow_up
        self._policy = deepcopy(policy_check(BASELINE if policy is None else policy))
        self._config = configure(_RECEIVER if config is None else config)
        require(self._config["planner"] == "team_workflow", "请选择 team_workflow 配置")
        self._previous = {}

    def preview(self, documents, policy=None):
        """Read-only. Reconstruct lineage on restart without assuming an earlier run succeeded."""
        require(policy is None or policy == self._policy, "切换策略请另建研究计划并从首期开始")
        rows = _material_rows(documents)
        batch = dict(schema="materials.v1", items=rows)
        plan = make_plan(batch, self._policy, config=self._config)
        if len(rows) == 1:
            validate_plan(plan)
            return plan

        # Normal incremental work needs only one new make_plan. A fresh process can
        # derive all predecessor hashes from their immutable public inputs.
        parent = self._previous.get(digest(dict(batch, items=rows[:-1])))
        try:
            if parent is None:
                for stop in range(1, len(rows)):
                    prefix = dict(batch, items=rows[:stop])
                    part = make_plan(prefix, self._policy, config=self._config)
                    parent = part if parent is None else continuation.extend(part, parent, prefix)
            return continuation.extend(plan, parent, batch)
        except FileNotFoundError:
            raise ValueError("找不到对应的前期计划，请按时间逐期重建，不能沿用其他版本的前情。") from None

    def preview_follow_up(self, documents, policy=None, *, question):
        """Bind a question without changing the original plan's lineage or allowance."""
        docs = list(documents)
        plan = self.preview(docs, policy)
        # BatchChannel keys both its quota ledger and its response cache by the
        # entire plan digest. The normal material prefix and parent stay intact.
        plan["follow_up"] = follow_up_scope(docs, question)
        validate_plan(plan)
        return plan

    def follow_up(self, documents, policy, *, question):
        if not callable(self._authorize_follow_up):
            raise PermissionError("未配置补查授权回调。原研究授权和额度保持不变。")
        plan = self.preview_follow_up(documents, policy, question=question)
        engine = self._authorize_follow_up(deepcopy(plan), question=question.strip())
        # Do not publish private plans in the shared parent-plan registry.
        return self._check_engine(plan, engine)

    @staticmethod
    def _check_engine(plan, engine):
        if engine is None:
            raise PermissionError("本期研究尚未获授权。")
        scope = digest(plan)
        require(
            callable(engine)
            and getattr(engine, "plan", None) == plan
            and getattr(engine, "scope", None) == scope,
            "授权引擎与本期计划不匹配",
        )
        return engine

    def __call__(self, documents, policy):
        plan = self.preview(documents, policy)
        if not callable(self._authorize):
            raise PermissionError("未配置授权回调。可用 preview 查看计划，本次没有启动研究。")
        engine = self._check_engine(plan, self._authorize(deepcopy(plan)))
        scope = digest(plan)
        # continuation.parent_of resolves exactly this path. Only hashes, settings
        # and the research policy are saved here, never the source or feedback.
        path = continuation.OUT / "plans" / (scope + ".json")
        with _PLAN_LOCK:
            if path.exists():
                require(read(path) == plan, "已有计划与本期摘要不符")
            else:
                store(path, plan)
        self._previous[plan["input_sha256"]] = plan
        return engine


class ReleasePlanFactory(DevPlanFactory):
    """Server-side adapter for the selected team_workflow release and the rolling SEC desk.

    An approved 实验评测 release always selects the demo split. The core has no live
    split, so a live integration check *without* a release remains a dev run.
    source_mode records where the actual material came from in either case.
    """

    def __init__(self, authorize=None, *, mode="demo", release=None, config=None,
                 authorize_follow_up=None, directory=None):
        require(mode in ("demo", "live"), "请选择正式回放或实时工作区")
        require(release is not None or mode == "live", "正式回放需先取得 实验评测 冻结版本")
        self._mode = mode
        self._release = deepcopy(release)
        self._directory = (Path(directory) if directory is not None else
                           Path(__file__).parent / "out" / "runtime" / "private").resolve()
        policy = BASELINE
        if self._release is not None:
            require(self._release.get("mode") == "frozen", "请提供已冻结的 release.v1")
            policy = validate_release(self._release)
        super().__init__(authorize, policy=policy, config=config, authorize_follow_up=authorize_follow_up)
        if self._release is not None:
            require(all(self._release["manifest"].get(k) == v for k, v in manifest(self._config).items()),
                    "本机研究代码、配置或方法卡与 实验评测 冻结版本不一致")

    @property
    def mode(self):
        return self._mode

    @property
    def config(self):
        return deepcopy(self._config)

    def bind(self, authorize, authorize_follow_up, *, directory):
        """Bind host callbacks per session without mutating the shared frozen release."""
        factory = copy(self)
        factory._authorize = authorize
        factory._authorize_follow_up = authorize_follow_up
        factory._directory = Path(directory).resolve()
        return factory

    @property
    def split(self):
        return "demo" if self._release is not None else "dev"

    @property
    def policy(self):
        return deepcopy(self._policy)

    @property
    def release_hash(self):
        return digest(self._release) if self._release is not None else None

    def preview(self, documents, policy=None):
        """Only the current filing is billable. Bind every prior scope without shared files."""
        require(policy is None or policy == self._policy, "切换策略请另开工作区")
        docs = list(documents)
        rows = _material_rows(docs, self.split)
        batch = dict(schema="materials.v1", items=rows)
        base = make_plan(batch, self._policy, config=self._config, release=self._release)
        # Core continuation is intentionally dev-only. Instead each authorized
        # prefix is a self-contained plan. Derive earlier IDs from the same
        # release and exact source editions, never from caller-provided hashes.
        prefixes, labels = {}, []
        parent = None
        for stop, row in enumerate(rows, 1):
            key = row["id"]
            prefixes[key] = base["prefixes"][key]
            labels.append(_filing_scope(docs[stop - 1]))
            scope = labels if any(d.get("source_map") for d in docs[:stop]) else []
            plan = dict(base, input_sha256=digest(dict(batch, items=rows[:stop])),
                        prefixes=dict(prefixes), filings=[key], request_limit=self._config["calls_per_filing"],
                        source_mode="live" if self.mode == "live" else "offline",
                        parent_scope=parent, labels_sha256=digest(scope))
            parent = digest(plan)
        validate_plan(plan)
        return plan

    def _check_engine(self, plan, engine):
        super()._check_engine(plan, engine)
        require(isinstance(engine, Engine) and engine.mode in ("live_model", "saved_model_run")
                and engine.cfg == plan["config"], "需返回与本期计划匹配的 team_workflow 引擎")
        return _WorkspaceEngine(engine, self._directory)

    def __call__(self, documents, policy):
        plan = self.preview(documents, policy)
        if not callable(self._authorize):
            raise PermissionError("研究尚未授权，仅生成了本期预览。")
        return self._check_engine(plan, self._authorize(deepcopy(plan)))


class _WorkspaceEngine(Engine):
    """Keep team_workflow's team and model channel. Validate an interactive parent, not a batch owner.

    Each filing receives a separate authorization. The predecessor therefore
    carries its own scope; never change a stored report or reseal it to match
    another grant. The product history lives in LocalStore, not the 实验评测 journal.
    """

    def __init__(self, engine, directory):
        self.plan, self.scope = deepcopy(engine.plan), engine.scope
        self.cfg, self.mode = deepcopy(engine.cfg), engine.mode
        self.analyst = copy(engine.analyst)
        channel = self.analyst.channel = copy(engine.analyst.channel)
        require(channel.session is None and not channel.mock and not channel.journal,
                "请为当期授权创建独立引擎")
        if channel.live and not channel.key:
            raise PermissionError("实际研究需由宿主提供已授权的模型凭据。")
        # BatchChannel and Throttle do not open files at construction. Relocate
        # both before any turn, without touching global paths or 实验评测's clients.
        channel.throttle = copy(channel.throttle)
        folder = directory / self.scope
        if channel.throttle.path == channel.folder / "quota.sqlite3":
            channel.throttle.path = folder / "quota.sqlite3"
        channel.folder = folder
        channel.journal = []
        channel.retry_interruptions = channel.live

    def __call__(self, request):
        req = deepcopy(request)
        doc = check_request(req)
        plan = self.plan
        require(digest(plan) == self.scope and plan["config"] == self.cfg == self.analyst.config["settings"]
                and req["as_of"] == doc["available_at"] and req["policy"] == plan["policy"]
                and plan["filings"] == [doc["id"]] and plan["prefixes"][doc["id"]] == digest(req["visible"])
                and plan["labels_sha256"] == digest(req.get("filing_scope", [])),
                "当前请求的材料、文件范围或研究配置与授权不一致")
        question = req.get("user_question")
        require((question is None and "follow_up" not in plan) or
                (isinstance(question, dict) and question.get("evidence") is False
                 and plan.get("follow_up", {}).get("question_sha256") == digest(question.get("text"))),
                "研究和私人补查必须使用各自的授权")
        old = req["previous"]
        channel = self.analyst.channel
        profile = getattr(channel.settings, "profile", None)
        service = None
        if channel.live and profile is not None:
            service = dict(provider=profile.provider, model=profile.model,
                           endpoint_sha256=channel.settings.public()["endpoint_sha256"])
        if plan["parent_scope"] is None:
            require(old is None, "首期不能带入其他研究")
        else:
            require(old and old["trigger_id"] == req["visible"][-2]["id"]
                    and old.get("report_sha256") == seal(old),
                    "前期报告或来源不一致，请核对原工作区")
            original = old["meta"].get("service")
            if service and original and original != service:
                name = {"openai": "OpenAI", "deepseek": "DeepSeek", "custom": "自定义接口"}
                label = name.get(original["provider"], "原服务商")
                raise RequestError(
                    f"上期报告使用 {label} 的 {original['model']}。请在设置中切回原服务商、接口地址和模型，"
                    "重新填写密钥并保存，再确认继续研究。原报告已保留。")
            if old["meta"].get("engine_commit") != plan["version"]["engine_commit"]:
                raise RequestError(
                    "上期使用了其他版本的研究引擎。请在原版本和原工作区继续研究，"
                    "或在本版本从起始公告另建研究。原报告仍可查看。")
            if old["meta"]["scope"] != plan["parent_scope"]:
                raise RequestError(
                    "本期与上期的研究配置或版本不一致。请核对原工作区、服务商、接口地址和模型，"
                    "恢复原配置后再继续研究。原报告已保留。")
        # Same team_workflow entry points as unified.Engine. The new checks above replace
        # only the shared batch-owner lookup. No content grading is done here.
        team_type, status = MODEL_TEAMS["team_workflow"]
        team = team_type(self.analyst)
        report = team.run(req)
        if channel.authorization_failed:
            raise RequestError(
                "模型认证或访问权限校验失败，本次请求已停止。请核对接口地址、密钥和模型权限，"
                "更新密钥后重新确认操作。原报告已保留。")
        meta = report["meta"]
        if service:
            meta["service"] = service
        meta.update(scope=self.scope, teaching=False, status=status, split=plan["split"],
                    source_mode=plan["source_mode"], engine_commit=plan["version"]["engine_commit"])
        if report["usage"].get("cached"):
            meta["replayed_at"] = datetime.now(timezone.utc).isoformat()
        if report["category"] == "failed" and not report["usage"].get("attempts"):
            report["mode"] = "offline_rules"
        team.attach(req, report)
        report["report_sha256"] = seal(report)
        return validate_report(req, report)
