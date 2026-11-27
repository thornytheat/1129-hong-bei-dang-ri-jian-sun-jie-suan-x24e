"""逐日回放与柜台资格判定的纯函数。

防泄漏约定（与 ``leftover_curve.analysis.chronological_sample`` 同口径）：

* 拟合只用 ``day < 业务日`` 且 ``observed_day < 业务日``、未删失、销量不超过
  复核余货的样本；回放当天及之后才记账的销量一律留作验收。
* 校准集同样只取业务日之前的样本，校准桶为空时挂起该商品的折价审批。
* 新旧两套策略在同一批可见炉次、同一份实销上盲评，差异只来自策略本身。

错折定义：折价占用了实销本来能按原价消化的件数。复核余货为 ``R``、
实销为 ``S``、折价件数为 ``M`` 时，原价能消化的折价件为
``max(0, M + S - R)``，即错折件数。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from math import fsum, sqrt

from ..leftover_curve.analysis import chronological_sample, fit, one, points
from ..markdown_bands.analysis import proposal, validate
from ..markdown_bands.contracts import StockForecast
from ..shelf_action.analysis import authorize, per_unit_discount
from ..shelf_action.scenarios import estimate_combinations
from ..shelf_action.contracts import MarkdownRequest
from .contracts import AcceptanceRow, LotTrial, StationDecision


def wrong_discount(markdown_units: int, remaining: int, late_sales: int) -> int:
    """折价件中本可按原价卖出的件数。

    折价后实际成交的折价件不超过 ``markdown_units``，其中
    ``max(0, remaining - late_sales)`` 件是真正滞销、需要折价的部分，
    其余折价件都能被实销按原价消化，记为错折。
    """

    genuinely_slow = max(0, remaining - late_sales)
    return max(0, markdown_units - genuinely_slow)


@dataclass(frozen=True, slots=True)
class _ReplayContext:
    day: int
    fixtures: tuple  # tuple[DailyFinish]
    curves: dict  # sku -> (Curve, Validation)
    price_by_sku: dict
    markdown_pct: int
    per_counter_sku: int
    budget_cents: int
    coverage: float


def _build_requests(ctx: _ReplayContext):
    """把业务日可见炉次重建成折价申请，决策与当班链路完全同构。"""

    requests = []
    forecasts = {}
    for row in ctx.fixtures:
        curve, band = ctx.curves[row.sku]
        vector = points(row)
        estimate = one(curve, vector)
        # 工况标准化距离与当班 pipeline 同公式，超距离样本同样被挂起。
        distance = sqrt(fsum(
            ((value - mean) / scale) ** 2
            for value, (mean, scale) in zip(vector, curve.moments, strict=True)
        ))
        stock_forecast = StockForecast(
            lot=row.historical_lot,
            available=row.remaining,
            forecast=estimate,
            distance=distance,
            shelf_remaining=row.minutes,
            price_cents=ctx.price_by_sku[row.sku],
        )
        decision = proposal(stock_forecast, band)
        at_risk = decision["at_risk"]
        requests.append(MarkdownRequest(
            lot=row.historical_lot,
            decision=decision["decision"],
            sku=row.sku,
            station=row.station,
            available=row.remaining,
            at_risk=at_risk,
            priority=decision["priority"],
            price_cents=ctx.price_by_sku[row.sku],
            markdown_pct=ctx.markdown_pct,
        ))
        forecasts[row.historical_lot] = at_risk
    return tuple(requests), forecasts


def _old_strategy(requests, ctx):
    allocated, _ = authorize(requests, ctx.budget_cents, ctx.per_counter_sku)
    return {row["lot"]: row for row in allocated}


def _new_strategy(requests, ctx):
    optimum = estimate_combinations(requests, ctx.budget_cents, ctx.per_counter_sku)
    return dict(optimum.selections), optimum


def replay_day(ctx: _ReplayContext) -> tuple[tuple[LotTrial, ...], tuple[str, ...]]:
    """对单个业务日做新旧策略盲评，返回炉次明细和被挂起的商品。"""

    requests, at_risk_by_lot = _build_requests(ctx)
    old_plan = _old_strategy(requests, ctx)
    new_plan, _ = _new_strategy(requests, ctx)
    suspended = tuple(sorted({
        req.sku for req in requests if req.decision in ("验证为空", "超出历史工况")
    }))
    actual_by_lot = {row.historical_lot: row for row in ctx.fixtures}
    trials = []
    for req in sorted(requests, key=lambda item: (item.station, item.sku, item.lot)):
        row = actual_by_lot[req.lot]
        old_units = old_plan.get(req.lot, {}).get("units", 0)
        new_units = new_plan.get(req.lot, 0)
        unit_cost = per_unit_discount(req.price_cents, req.markdown_pct)
        trials.append(LotTrial(
            day=ctx.day,
            station=req.station,
            sku=req.sku,
            lot=req.lot,
            remaining=row.remaining,
            late_sales=row.late_sales,
            at_risk=at_risk_by_lot[req.lot],
            old_units=old_units,
            new_units=new_units,
            old_wrong=wrong_discount(old_units, row.remaining, row.late_sales),
            new_wrong=wrong_discount(new_units, row.remaining, row.late_sales),
            unit_discount_cents=unit_cost,
        ))
    return tuple(trials), suspended


def _fit_day(history, day: int, skus, coverage: float, *, min_training: int):
    """业务日开盘前的拟合与校准，全部数据严格早于该业务日。"""

    curves = {}
    for sku in skus:
        try:
            curve = fit(history, day, product=sku)
        except ValueError:
            curves[sku] = None
            continue
        # 校准样本同样双重截断到业务日之前。
        validation_rows = [
            row for row in chronological_sample(history, day, product=sku)
            if row.sku == sku
        ]
        if len(validation_rows) < min_training:
            curves[sku] = None
            continue
        pairs = [(row.late_sales, one(curve, points(row))) for row in validation_rows]
        band = validate(pairs, coverage=coverage)
        curves[sku] = (curve, band) if band.observed else None
    return curves


def replay_window(
    history,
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
    """沿时间轴逐日回放最近 ``days`` 个已结束业务日。

    返回 ``(trials, decisions, acceptance, suspended_days)``：

    * ``trials``：参与评分的炉次级新旧对照；
    * ``decisions``：柜台资格结论；
    * ``acceptance``：回放当天及之后才记账或删失、留作验收的行；
    * ``suspended_days``：每个回放日被挂起折价审批的商品。
    """

    first_day = cutoff_day - days
    skus = sorted({row.sku for row in history})
    all_trials: list[LotTrial] = []
    suspended_days = []
    acceptance: list[AcceptanceRow] = []

    for day in range(first_day, cutoff_day):
        # 最终截点前已可见、且业务日落在回放窗口的炉次。
        visible_earlier = [
            row for row in history
            if row.day == day and row.observed_day < cutoff_day
            and not row.censored and row.late_sales <= row.remaining
        ]
        held = [
            row for row in history
            if row.day == day and not (
                row.observed_day < cutoff_day
                and not row.censored and row.late_sales <= row.remaining
            )
        ]
        for row in held:
            reason = "右删失" if row.censored else (
                "回放当天及之后才记账" if row.observed_day >= cutoff_day
                else "销量超出复核余货"
            )
            acceptance.append(AcceptanceRow(
                day=row.day, station=row.station, sku=row.sku, lot=row.historical_lot,
                remaining=row.remaining, late_sales=row.late_sales,
                observed_day=row.observed_day, censored=bool(row.censored), reason=reason,
            ))
        visible_earlier = [
            row for row in visible_earlier
            if first_day <= row.day < cutoff_day
        ]
        if not visible_earlier:
            continue
        curves = _fit_day(history, day, skus, coverage, min_training=min_training)
        day_skus = {row.sku for row in visible_earlier}
        unpriced = sorted(sku for sku in day_skus if not price_by_sku.get(sku))
        missing = sorted(sku for sku in day_skus if curves.get(sku) is None)
        held_skus = sorted(set(unpriced) | set(missing))
        if held_skus:
            suspended_days.append({"业务日": day, "挂起商品": held_skus})
        usable = tuple(
            row for row in visible_earlier
            if curves.get(row.sku) is not None and price_by_sku.get(row.sku)
        )
        if not usable:
            continue
        ctx = _ReplayContext(
            day=day, fixtures=usable,
            curves={sku: curves[sku] for sku in {row.sku for row in usable}},
            price_by_sku=price_by_sku, markdown_pct=markdown_pct,
            per_counter_sku=per_counter_sku, budget_cents=budget_cents,
            coverage=coverage,
        )
        trials, _suspended = replay_day(ctx)
        all_trials.extend(trials)

    decisions = decide_stations(tuple(all_trials))
    return tuple(all_trials), tuple(decisions), tuple(acceptance), tuple(suspended_days)


def decide_stations(trials: tuple[LotTrial, ...], *, min_fixture_days: int = 1):
    """按柜台聚合同批实销，错折不增加才可启用新组合。"""

    grouped: dict[str, list[LotTrial]] = defaultdict(list)
    for trial in trials:
        grouped[trial.station].append(trial)
    decisions = []
    for station in sorted(grouped):
        rows = grouped[station]
        fixture_days = len({row.day for row in rows})
        old_wrong = sum(row.old_wrong for row in rows)
        new_wrong = sum(row.new_wrong for row in rows)
        old_covered = sum(min(row.old_units, row.at_risk) for row in rows)
        new_covered = sum(min(row.new_units, row.at_risk) for row in rows)
        at_risk_total = sum(row.at_risk for row in rows)
        if fixture_days < min_fixture_days or not rows:
            eligible, reason = False, "缺少同批可比实销"
        elif new_wrong > old_wrong:
            eligible, reason = False, "新组合错折件增加"
        elif new_covered < old_covered:
            eligible, reason = False, "新组合滞销覆盖减少"
        else:
            eligible, reason = True, "错折不增加且覆盖不减少"
        decisions.append(StationDecision(
            station=station, eligible=eligible, reason=reason,
            fixture_days=fixture_days, fixtures=len(rows),
            old_wrong=old_wrong, new_wrong=new_wrong,
            old_covered=old_covered, new_covered=new_covered,
            at_risk_total=at_risk_total,
        ))
    return tuple(decisions)
