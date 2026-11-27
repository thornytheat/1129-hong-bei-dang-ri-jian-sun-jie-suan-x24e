"""折价预算组合试算：错折、柜台资格与共预算混合方案。"""

from dataclasses import replace

import pytest

from bakerylot.budget_trial.analysis import decide_stations, wrong_discount
from bakerylot.budget_trial.contracts import LotTrial, StationDecision
from bakerylot.budget_trial.live import live_blend
from bakerylot.shelf_action.contracts import MarkdownRequest


def request(lot, station, sku, *, available, at_risk, priority=1.0,
            price=1000, markdown_pct=20, decision="可申请折价"):
    return MarkdownRequest.parse({
        "lot": lot, "decision": decision, "sku": sku, "station": station,
        "available": available, "at_risk": at_risk, "priority": priority,
        "price_cents": price, "markdown_pct": markdown_pct,
    })


def trial(station, lot, *, day=20, remaining=10, late_sales=5,
          old_units=0, new_units=0, at_risk=5):
    return LotTrial(
        day=day, station=station, sku="青麦", lot=lot,
        remaining=remaining, late_sales=late_sales, at_risk=at_risk,
        old_units=old_units, new_units=new_units,
        old_wrong=wrong_discount(old_units, remaining, late_sales),
        new_wrong=wrong_discount(new_units, remaining, late_sales),
        unit_discount_cents=200,
    )


def test_wrong_discount_is_markdown_absorbed_by_real_sales():
    # 余货 10、实销 8：真正滞销 2 件；折 6 件时 4 件本可原价卖出。
    assert wrong_discount(6, remaining=10, late_sales=8) == 4
    # 折价不超过真正滞销件数时没有错折。
    assert wrong_discount(2, 10, 8) == 0
    # 全部原价售罄时，任何折价都是错折。
    assert wrong_discount(3, remaining=5, late_sales=5) == 3
    # 一件没卖出时，折价件全部对应真实滞销，错折为零。
    assert wrong_discount(4, remaining=9, late_sales=0) == 0


def test_station_with_rising_wrong_discount_keeps_legacy_strategy():
    rows = (
        trial("北柜", "L1", remaining=10, late_sales=9, old_units=1, new_units=4),
        trial("北柜", "L2", day=21, remaining=8, late_sales=7, old_units=1, new_units=2),
    )
    decision, = decide_stations(rows)
    assert isinstance(decision, StationDecision)
    assert decision.eligible is False
    assert decision.reason == "新组合错折件增加"
    assert decision.old_wrong == 0
    assert decision.new_wrong == 4  # (4+9-10) + (2+7-8)


def test_equal_wrong_discount_with_no_coverage_loss_adopts_new_combo():
    rows = (
        trial("南柜", "L1", remaining=10, late_sales=4, old_units=3, new_units=5, at_risk=6),
        trial("南柜", "L2", day=21, remaining=10, late_sales=4, old_units=3, new_units=5, at_risk=6),
    )
    decision, = decide_stations(rows)
    assert decision.eligible is True
    assert decision.new_covered >= decision.old_covered


def test_coverage_shrink_blocks_adoption_even_with_same_wrong_discount():
    rows = (
        trial("东柜", "L1", remaining=20, late_sales=2, old_units=8, new_units=2, at_risk=10),
    )
    decision, = decide_stations(rows)
    assert decision.eligible is False
    assert decision.reason == "新组合滞销覆盖减少"


def test_station_without_comparable_sales_keeps_legacy_strategy():
    # 没有任何同批可比炉次时，不产生资格结论；调用方据此让全部柜台沿用旧策略。
    assert decide_stations(()) == ()


def _requests():
    return (
        request("L-A", "旧柜", "青麦", available=20, at_risk=10, priority=0.4),
        request("L-B", "新柜", "碱水", available=20, at_risk=10, priority=9.0),
        request("L-C", "新柜", "全麦", available=20, at_risk=10, priority=8.0),
    )


def test_legacy_counter_keeps_its_allowance_before_new_combo_spends():
    decisions = (
        StationDecision("旧柜", False, "新组合错折件增加", 2, 4, 3, 5, 4, 4, 20),
        StationDecision("新柜", True, "错折不增加且覆盖不减少", 2, 4, 1, 1, 6, 9, 20),
    )
    # 预算只够旧柜先留 5 件（每件 200 分），新柜拿不到剩余预算。
    counters, blended, legacy_used, trial_used, _ = live_blend(
        _requests(), decisions, budget_cents=1000, per_counter_sku=18
    )
    by_station = {row.station: row for row in counters}
    assert by_station["旧柜"].eligible is False
    assert legacy_used == 1000
    assert trial_used == 1000
    # 旧柜的钱必须先足额保留，新柜在剩余 0 分里安排 0 件。
    new_rows = [row for row in blended if row["station"] == "新柜"]
    assert sum(row["units"] for row in new_rows) == 0
    assert all(row["reason"] == "试算新组合" for row in new_rows)
    legacy_rows = [row for row in blended if row["station"] == "旧柜"]
    assert sum(row["reserved"] for row in legacy_rows) == 1000


def test_blend_is_deterministic_and_conserves_budget():
    decisions = (
        StationDecision("旧柜", False, "新组合错折件增加", 2, 4, 3, 5, 4, 4, 20),
        StationDecision("新柜", True, "错折不增加且覆盖不减少", 2, 4, 1, 1, 6, 9, 20),
    )
    first = live_blend(_requests(), decisions, 1000, 18)
    second = live_blend(_requests(), decisions, 1000, 18)
    assert first == second
    assert first[3] <= 1000
    # 同一预算重算，柜台资格与试算件数保持一致。
    assert [row.station for row in first[0]] == [row.station for row in second[0]]
    assert [row.trial_units for row in first[0]] == [row.trial_units for row in second[0]]


def test_missing_comparable_sales_defaults_every_counter_to_legacy():
    counters, blended, legacy_used, trial_used, _ = live_blend(
        _requests(), (), budget_cents=4000, per_counter_sku=18
    )
    assert all(row.eligible is False for row in counters)
    assert {row.reason for row in counters} == {"缺少同批可比实销"}
    # 没有任何柜台进入新组合，混合方案等于全量旧授权。
    assert trial_used == legacy_used
    assert all(row["reason"] != "试算新组合" for row in blended)
    assert all(row["reason"] in {"已批准", "折扣额度不足", "柜台同品限量",
                                  "预期可原价售完", "批次重复待核对"} for row in blended)


def test_when_all_eligible_legacy_reservation_is_zero():
    decisions = (
        StationDecision("旧柜", True, "错折不增加且覆盖不减少", 1, 1, 0, 0, 1, 1, 1),
        StationDecision("新柜", True, "错折不增加且覆盖不减少", 1, 1, 0, 0, 1, 1, 1),
    )
    counters, _, legacy_used, trial_used, _ = live_blend(
        _requests(), decisions, 4000, 18
    )
    assert legacy_used == 0
    assert all(row.eligible for row in counters)
    assert trial_used > 0


@pytest.mark.parametrize("budget", [200, 400, 800, 1000, 2000, 4000])
def test_new_combo_only_spends_residual_budget_after_legacy_hold(budget):
    decisions = (
        StationDecision("旧柜", False, "新组合错折件增加", 2, 4, 3, 5, 4, 4, 20),
        StationDecision("新柜", True, "错折不增加且覆盖不减少", 2, 4, 1, 1, 6, 9, 20),
    )
    counters, blended, legacy_used, trial_used, _ = live_blend(
        _requests(), decisions, budget, 18
    )
    new_spend = sum(row["reserved"] for row in blended if row["station"] == "新柜")
    # 旧柜额度先照留，新组合只能花剩余预算；总支出不超过原预算。
    assert new_spend <= budget - legacy_used
    assert trial_used == legacy_used + new_spend <= budget
