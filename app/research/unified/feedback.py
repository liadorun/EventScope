"""Optional downstream adapter. No prompts, models, storage or user state in 研究后端."""

from copy import deepcopy
from typing import Protocol
from common.handoff import public_frame


# 历史回执中的工作流名受原始校验值保护。只在读取处接受旧标识。
RESEARCH_WORKFLOWS = ("team_workflow",)
REVIEW_WORKFLOWS = ("workflow_base", "v7.1", *RESEARCH_WORKFLOWS)


class FeedbackAgent(Protocol):
    def __call__(self, *, frame: dict, profile: dict, feedback: list) -> dict:
        """工作台 interprets one user's preferences and choices at the current cutoff."""
        ...


def for_investor(frame, agent: FeedbackAgent = None, *, profile=None, feedback=None):
    """Usable with a full feed frame or an already public 工作台 frame, one user at a time."""
    public = public_frame(frame)
    # Only the explicitly public narrative travels with a full team_workflow frame.
    # An already filtered frame can still use the original summary.
    report = frame["report"]
    if report.get("orchestration", {}).get("team", {}).get("workflow") in RESEARCH_WORKFLOWS:
        for key in (
            "event_research",
            "category_scope",
            "export_status",
            "gross_spread_pct",
            "recap",
        ):
            if key in report:
                public["report"][key] = deepcopy(report[key])
    personal = None
    if agent is not None and public["report"]["category"] != "failed":
        personal = agent(
            frame=deepcopy(public),
            profile=deepcopy(profile or {}),
            feedback=deepcopy(feedback or []),
        )
    result = {"frame": public, "personal": deepcopy(personal)}
    # Public positions are independent of the assessment made by the coordinator.
    details = frame["report"].get("delivery")
    if details:
        result["delivery"] = {
            k: deepcopy(details[k])
            for k in (
                "status",
                "as_of",
                "unclassified",
                "revised",
                "report_sources",
                "submitted_sources",
                "differences",
                "basis",
                "unverified",
                "held_fields",
                "caveat",
                "note",
            )
            if k in details
        }
        if frame["report"].get("orchestration", {}).get("team", {}).get("workflow") in REVIEW_WORKFLOWS:
            result["delivery"].update(
                {
                    k: deepcopy(details[k])
                    for k in (
                        "exchanges",
                        "author_notes",
                        "unmatched_responses",
                        "unmatched_differences",
                        "review_reason",
                        "review_evidence",
                        "author_category",
                        "hypotheses",
                        "checks",
                        "supplemental_reviews",
                        "field_holds",
                        "unlinked_count",
                        "item_updates",
                        "unlinked_notes",
                    )
                    if k in details
                }
            )
    return result
