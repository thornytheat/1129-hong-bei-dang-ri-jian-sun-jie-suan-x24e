"""当班折价结算页的混合预算试算。

两套策略共用同一份原预算：

1. 资格判定为「沿用旧策略」的柜台，先按旧授权规则保留其原有折扣额度；
2. 剩余预算只在「可启用新组合」的柜台之间，按风险加权前沿重新分配；
3. 同一预算重算结果确定且可复现，柜台资格与试算件数保持一致。

试算不直接改写店长审批和现金记录，只输出对照证据。
"""

from __future__ import annotations

from dataclasses import dataclass

from ..shelf_action.analysis import authorize, per_unit_discount
from ..shelf_action.scenarios import estimate_combinations
from .contracts import StationDecision


@dataclass(frozen=True, slots=True)
class LiveCounter:
    station: str
    eligible: bool
    reason: str
    old_units: int
    trial_units: int
    old_reserved: int
    trial_reserved: int
    at_risk: int
    available: int

    def evidence(self) -> dict:
        return {
            "柜台": self.station,
            "柜台资格": "可启用新组合" if self.eligible else "沿用旧策略",
            "判定原因": self.reason,
            "旧策略核准件": self.old_units,
            "试算核准件": self.trial_units,
            "旧策略预留（分）": self.old_reserved,
            "试算预留（分）": self.trial_reserved,
            "滞销预测合计": self.at_risk,
            "可售合计": self.available,
        }


def live_blend(requests, decisions: tuple[StationDecision, ...], budget_cents: int,
               per_counter_sku: int):
    """在同一份预算上重算旧策略柜台与新组合柜台的混合方案。

    ``requests`` 为当班折价申请（``MarkdownRequest`` 序列）；
    ``decisions`` 为逐日回放产出的柜台资格结论。
    返回 ``(counters, blended_rows, legacy_used, trial_used, optimum)``。
    """

    eligible_stations = {item.station for item in decisions if item.eligible}
    decision_by_station = {item.station: item for item in decisions}
    legacy_requests = tuple(req for req in requests if req.station not in eligible_stations)
    candidate_requests = tuple(req for req in requests if req.station in eligible_stations)

    # 旧策略在全部柜台上的授权，仅用于逐柜台对照展示，不占用混合方案的钱。
    full_old_rows, _ = authorize(tuple(requests), budget_cents, per_counter_sku)

    # 第一步：旧策略柜台沿用旧授权规则，先把钱照留。
    legacy_rows, legacy_used = authorize(legacy_requests, budget_cents, per_counter_sku)

    # 第二步：剩余预算只在合格柜台间做风险加权组合。
    remaining_budget = budget_cents - legacy_used
    optimum = estimate_combinations(candidate_requests, remaining_budget, per_counter_sku)
    new_by_lot = dict(optimum.selections)
    new_rows = []
    trial_used = legacy_used
    for req in sorted(candidate_requests, key=lambda item: (item.station, item.sku, item.lot)):
        units = new_by_lot.get(req.lot, 0)
        unit_cost = per_unit_discount(req.price_cents, req.markdown_pct)
        reserved = units * unit_cost
        trial_used += reserved
        new_rows.append({
            "lot": req.lot, "station": req.station, "sku": req.sku,
            "available": req.available, "at_risk": req.at_risk,
            "units": units, "discount_cents": unit_cost,
            "reserved": reserved, "reason": "试算新组合",
        })

    blended_rows = sorted(
        legacy_rows + new_rows, key=lambda row: (row["station"], row["sku"], row["lot"])
    )

    counters = []
    stations = sorted({req.station for req in requests})
    for station in stations:
        decision = decision_by_station.get(station)
        station_requests = [req for req in requests if req.station == station]
        old_rows = [row for row in full_old_rows if row["station"] == station]
        trial_rows = [row for row in blended_rows if row["station"] == station]
        eligible = decision is not None and decision.eligible
        reason = decision.reason if decision is not None else "缺少同批可比实销"
        counters.append(LiveCounter(
            station=station,
            eligible=eligible,
            reason=reason,
            old_units=sum(row["units"] for row in old_rows),
            trial_units=sum(row["units"] for row in trial_rows),
            old_reserved=sum(row["reserved"] for row in old_rows),
            trial_reserved=sum(row["reserved"] for row in trial_rows),
            at_risk=sum(req.at_risk for req in station_requests),
            available=sum(req.available for req in station_requests),
        ))
    return tuple(counters), blended_rows, legacy_used, trial_used, optimum
