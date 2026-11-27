"""折价预算组合试算的不可变领域对象。

试算回答一个问题：当班各柜台能否从旧授权规则切换到按风险加权的
新预算组合。所有结论都来自历史逐日盲评，不直接改写店长审批和现金记录。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class LotTrial:
    """同一炉次（历史批次）在同一业务日下新旧两策略的盲评结果。"""

    day: int
    station: str
    sku: str
    lot: str
    remaining: int
    late_sales: int
    at_risk: int
    old_units: int
    new_units: int
    old_wrong: int
    new_wrong: int
    unit_discount_cents: int

    def evidence(self) -> dict:
        return {
            "业务日": self.day,
            "柜台": self.station,
            "商品": self.sku,
            "炉次": self.lot,
            "复核余货": self.remaining,
            "实销件数": self.late_sales,
            "滞销上界": self.at_risk,
            "旧策略折价件": self.old_units,
            "新组合折价件": self.new_units,
            "旧策略错折件": self.old_wrong,
            "新组合错折件": self.new_wrong,
            "单件折扣（分）": self.unit_discount_cents,
        }


@dataclass(frozen=True, slots=True)
class StationDecision:
    """柜台层面的资格结论，按回放窗口内同批实销聚合。"""

    station: str
    eligible: bool
    reason: str
    fixture_days: int
    fixtures: int
    old_wrong: int
    new_wrong: int
    old_covered: int
    new_covered: int
    at_risk_total: int

    def evidence(self) -> dict:
        return {
            "柜台": self.station,
            "资格结论": "可启用新组合" if self.eligible else "沿用旧策略",
            "判定原因": self.reason,
            "可比业务日": self.fixture_days,
            "可比炉次": self.fixtures,
            "旧策略错折件": self.old_wrong,
            "新组合错折件": self.new_wrong,
            "旧策略覆盖滞销件": self.old_covered,
            "新组合覆盖滞销件": self.new_covered,
            "滞销合计": self.at_risk_total,
        }


@dataclass(frozen=True, slots=True)
class AcceptanceRow:
    """回放当天及之后才记账、或被删失而留作验收的销量，不参与任何拟合与评分。"""

    day: int
    station: str
    sku: str
    lot: str
    remaining: int
    late_sales: int
    observed_day: int
    censored: bool
    reason: str

    def evidence(self) -> dict:
        return {
            "业务日": self.day,
            "柜台": self.station,
            "商品": self.sku,
            "炉次": self.lot,
            "复核余货": self.remaining,
            "验收销量": self.late_sales,
            "记账日": self.observed_day,
            "右删失": self.censored,
            "留用原因": self.reason,
        }
