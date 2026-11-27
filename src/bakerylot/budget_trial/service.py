"""折价预算组合试算的编排入口。"""

from __future__ import annotations

from .analysis import (
    decide_stations,
    replay_day,
    replay_window,
    wrong_discount,
)
from .contracts import AcceptanceRow, LotTrial, StationDecision
from .live import LiveCounter, live_blend


def run_trial(
    history,
    live_requests,
    official_rows,
    *,
    cutoff_day: int,
    days: int,
    price_by_sku: dict,
    markdown_pct: int,
    per_counter_sku: int,
    budget_cents: int,
    coverage: float,
    min_training: int = 12,
):
    """跑完逐日盲评并给出当班混合试算。

    ``history`` 为 ``DailyFinish`` 元组；``live_requests`` 为当班
    ``MarkdownRequest`` 序列；``official_rows`` 为旧授权链路的批准行。
    返回可直接进入运行证据的字典。
    """

    trials, decisions, acceptance, suspended = replay_window(
        history,
        cutoff_day=cutoff_day,
        days=days,
        price_by_sku=price_by_sku,
        markdown_pct=markdown_pct,
        per_counter_sku=per_counter_sku,
        budget_cents=budget_cents,
        coverage=coverage,
        min_training=min_training,
    )
    counters, blended_rows, legacy_used, trial_used, optimum = live_blend(
        live_requests, decisions, budget_cents, per_counter_sku
    )
    official_used = sum(row["reserved"] for row in official_rows)
    return {
        "trials": trials,
        "decisions": decisions,
        "acceptance": acceptance,
        "suspended": suspended,
        "counters": counters,
        "blended_rows": blended_rows,
        "legacy_reserved": legacy_used,
        "trial_reserved": trial_used,
        "official_reserved": official_used,
        "optimum": optimum,
    }


__all__ = [
    "AcceptanceRow",
    "LiveCounter",
    "LotTrial",
    "StationDecision",
    "decide_stations",
    "live_blend",
    "replay_day",
    "replay_window",
    "run_trial",
    "wrong_discount",
]
