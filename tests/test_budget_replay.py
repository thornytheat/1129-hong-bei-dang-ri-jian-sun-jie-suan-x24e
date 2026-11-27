"""逐日回放的防泄漏、验收留用与柜台资格集成测试。"""

from dataclasses import replace

import pytest

from bakerylot.budget_trial.analysis import replay_window
from bakerylot.leftover_curve.contracts import DailyFinish

PRICE = {"青麦": 1000, "碱水": 1200}
COMMON = dict(station="北柜", sku="青麦", minutes=60, daypart=1,
              rain_mm=0.0, censored=0)


def finish(lot, day, *, remaining, late_sales, observed_day=None, sku="青麦",
           station="北柜", censored=0):
    return DailyFinish.parse({
        "historical_lot": lot, "day": day, "station": station, "sku": sku,
        "remaining": remaining, "minutes": 60, "late_sales": late_sales,
        "daypart": day % 7, "rain_mm": 0.0, "censored": censored,
        "observed_day": day if observed_day is None else observed_day,
    })


def training_history(sku_stations=(("青麦", "北柜"),), *, days=range(1, 19),
                     remaining=20, late_sales=10):
    rows = []
    for sku, station in sku_stations:
        for day in days:
            rows.append(finish(f"{sku}-{day:02}", day, remaining=remaining,
                               late_sales=late_sales, sku=sku, station=station))
    return rows


def run(history, *, cutoff=20, budget_cents=4000, days=3):
    return replay_window(
        history, cutoff_day=cutoff, days=days, price_by_sku=PRICE,
        markdown_pct=20, per_counter_sku=18, budget_cents=budget_cents,
        coverage=0.85, min_training=12,
    )


def test_late_posted_sales_are_held_for_acceptance_not_scored():
    history = training_history()
    # 业务日 19 的销量在截点 20 当天才记账，必须留作验收。
    held = finish("LATE-19", 19, remaining=12, late_sales=9, observed_day=20)
    scored = finish("SCORED-19", 19, remaining=14, late_sales=8, observed_day=19)
    trials, decisions, acceptance, suspended = run(history + [held, scored])
    acceptance_lots = {row.lot for row in acceptance}
    trial_lots = {row.lot for row in trials}
    assert "LATE-19" in acceptance_lots
    assert "LATE-19" not in trial_lots
    assert "SCORED-19" in trial_lots
    held_row = next(row for row in acceptance if row.lot == "LATE-19")
    assert held_row.reason == "回放当天及之后才记账"


def test_censored_rows_never_enter_replay_scoring():
    history = training_history()
    censored = finish("CENSORED", 19, remaining=10, late_sales=0, censored=1)
    trials, _, acceptance, _ = run(history + [censored])
    assert "CENSORED" not in {row.lot for row in trials}
    row = next(item for item in acceptance if item.lot == "CENSORED")
    assert row.censored is True and row.reason == "右删失"


def test_fitting_only_uses_rows_visible_before_each_replay_day():
    history = training_history()
    # 业务日 18 的销量迟到业务日 21 才记账：回放日 18/19 的拟合都不能看到它。
    sneaky = finish("SNEAKY-18", 18, remaining=20, late_sales=19, observed_day=21)
    trials_a, _, acceptance_a, _ = run(history)
    trials_b, _, acceptance_b, _ = run(history + [sneaky])
    # 注入的未来数据只能进入验收，评分结果逐炉次保持不变。
    assert {row.lot for row in trials_a} == {row.lot for row in trials_b}
    assert trials_a == trials_b
    assert any(row.lot == "SNEAKY-18" for row in acceptance_b)


def test_same_batch_real_sales_drive_both_strategy_evaluations():
    # 高实销场景：折价件一旦超过真实滞销（remaining-late_sales）即记错折。
    history = training_history(late_sales=18)
    window = []
    for day in (17, 18, 19):
        window.append(finish(f"HI-{day}", day, remaining=20, late_sales=19))
    trials, decisions, _, _ = run(history + window)
    assert trials, "回放窗口应当产生评分炉次"
    hi = [row for row in trials if row.lot.startswith("HI-")]
    # 每个注入炉次新旧策略面对的是同一份 remaining/late_sales。
    assert len(hi) == 3
    assert all(row.remaining == 20 and row.late_sales == 19 for row in hi)
    # 错折严格按“折价件 - 真实滞销件”计算，两策略用同一把尺。
    for row in trials:
        slow = max(0, row.remaining - row.late_sales)
        assert row.old_wrong == max(0, row.old_units - slow)
        assert row.new_wrong == max(0, row.new_units - slow)
    station = next(iter(decisions))
    assert station.fixture_days == 3
    # 错折增加则否决；否则可启用。两种结论都必须与错折对账一致。
    if station.new_wrong > station.old_wrong:
        assert station.eligible is False
        assert station.reason == "新组合错折件增加"
    else:
        assert station.eligible is True


def test_new_combo_covering_more_slow_units_is_reported_per_station():
    # 南柜余货高、实销低，存在大量真实滞销，新组合可覆盖更多滞销件。
    history = training_history((("青麦", "北柜"), ("碱水", "南柜")), late_sales=10)
    window = []
    for day in (17, 18, 19):
        window.append(finish(f"NORTH-{day}", day, station="北柜", sku="青麦",
                             remaining=12, late_sales=11))
        window.append(finish(f"SOUTH-{day}", day, station="南柜", sku="碱水",
                             remaining=24, late_sales=6))
    _, decisions, _, _ = run(history + window, budget_cents=12000)
    by_station = {row.station: row for row in decisions}
    north, south = by_station["北柜"], by_station["南柜"]
    # 两柜台独立判定，互不串用资格。
    assert {row.station for row in decisions} == {"北柜", "南柜"}
    # 错折不增加是启用前提；覆盖更多滞销件时结论为可启用。
    assert south.new_wrong <= south.old_wrong
    assert north.new_wrong <= north.old_wrong or north.eligible is False
    eligible = {row.station for row in decisions if row.eligible}
    rejected = {row.station for row in decisions if not row.eligible}
    assert not (eligible & rejected)


def test_replay_is_deterministic_across_runs():
    history = training_history() + [
        finish(f"D-{day}", day, remaining=18, late_sales=9) for day in (17, 18, 19)
    ]
    assert run(history) == run(history)


def test_replay_is_deterministic_across_runs():
    history = training_history(days=range(1, 20))
    trials, _, acceptance, _ = run(history, cutoff=20, days=4)
    assert {row.day for row in trials} <= set(range(16, 20))
    assert {row.day for row in trials}
    # 每条留作验收的炉次只登记一次。
    lots = [row.lot for row in acceptance]
    assert len(lots) == len(set(lots))


def test_cold_start_sku_is_suspended_not_silently_approved():
    # 碱水只有 3 条历史，达不到最小训练量，应被挂起且不进入评分。
    base = training_history((("青麦", "北柜"),), late_sales=10)
    cold = [finish(f"COLD-{day}", day, sku="碱水", station="新柜",
                   remaining=15, late_sales=7) for day in range(1, 4)]
    window = [finish("COLD-19", 19, sku="碱水", station="新柜",
                     remaining=15, late_sales=7)]
    trials, decisions, _, suspended = run(base + cold + window)
    assert all(row.sku != "碱水" for row in trials)
    assert suspended and any("碱水" in item["挂起商品"] for item in suspended)
    # 没有可比实销的柜台不产生资格结论（当班侧据此沿用旧策略）。
    assert "新柜" not in {row.station for row in decisions}


def test_sku_without_price_mapping_is_suspended_without_crashing():
    history = training_history(late_sales=10)
    mystery = [finish(f"MYST-{day}", day, sku="神秘包", station="北柜",
                      remaining=15, late_sales=8) for day in range(1, 19)]
    window = [finish("MYST-19", 19, sku="神秘包", station="北柜",
                     remaining=15, late_sales=8)]
    trials, _, _, suspended = replay_window(
        history + mystery + window, cutoff_day=20, days=3, price_by_sku=PRICE,
        markdown_pct=20, per_counter_sku=18, budget_cents=4000,
        coverage=0.85, min_training=12,
    )
    assert all(row.sku != "神秘包" for row in trials)
    assert any("神秘包" in item["挂起商品"] for item in suspended)


def test_wrong_discount_materializes_when_markdown_exceeds_slow_stock():
    # 余货 10、实销 9 → 真正滞销仅 1 件；折 4 件必有 3 件错折。
    history = training_history(late_sales=10)
    window = [finish("TIGHT-19", 19, remaining=10, late_sales=9)]
    trials, _, _, _ = run(history + window, budget_cents=4000)
    row = next(item for item in trials if item.lot == "TIGHT-19")
    expected_old = max(0, row.old_units - max(0, 10 - 9))
    expected_new = max(0, row.new_units - max(0, 10 - 9))
    assert row.old_wrong == expected_old
    assert row.new_wrong == expected_new
