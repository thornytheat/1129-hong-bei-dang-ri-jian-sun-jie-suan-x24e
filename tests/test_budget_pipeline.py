"""折价预算组合试算在当班流水线上的端到端契约。"""

import pytest

from bakerylot.pipeline import run


def test_budget_trial_block_is_present_and_well_formed():
    report = run(40)
    block = report["budget_trial"]
    assert {
        "summary", "counters", "trials", "acceptance",
        "suspended", "blended_rows", "legacy_reserved_cents",
        "trial_reserved_cents",
    } <= set(block)
    # 试算证据同时进入促销限量环节，页面无需新入口即可展开。
    shelf_stage = report["stages"][4]
    assert shelf_stage["title"] == "促销限量"
    assert any(record.get("回放窗口") for record in shelf_stage["records"])
    # 每个柜台都有资格结论。
    live_stations = {row["station"] for row in report["rows"]}
    assert {row["柜台"] for row in block["counters"]} == live_stations


def test_acceptance_holds_back_sales_booked_on_or_after_replay_day():
    block = run(40)["budget_trial"]
    acceptance = block["acceptance"]
    # 样例中业务日 24 的销量在业务日 28（当班日）才记账，必须留作验收。
    late = [row for row in acceptance if row["留用原因"] == "回放当天及之后才记账"]
    assert late
    assert all(row["记账日"] >= 28 for row in late)
    scored_lots = {row["炉次"] for row in block["trials"]}
    assert all(row["炉次"] not in scored_lots for row in acceptance)
    # 右删失行同样不参与评分。
    censored = [row for row in acceptance if row["右删失"]]
    assert censored


def test_trial_and_legacy_share_one_budget_and_conserve_money():
    for budget in (1, 20, 40, 80, 100):
        block = run(budget)["budget_trial"]
        cap = budget * 100
        assert block["legacy_reserved_cents"] <= cap
        assert block["trial_reserved_cents"] <= cap
        # 混合方案逐行预留之和必须等于汇总预留，钱不重不漏。
        blended_total = sum(row["reserved"] for row in block["blended_rows"])
        assert blended_total == block["trial_reserved_cents"]
        # 旧柜台照留的额度是混合方案支出的一部分。
        assert block["legacy_reserved_cents"] <= block["trial_reserved_cents"]


def test_wrong_discount_accounting_uses_same_real_sales_for_both_strategies():
    block = run(40)["budget_trial"]
    for row in block["trials"]:
        slow = max(0, row["复核余货"] - row["实销件数"])
        assert row["旧策略错折件"] == max(0, row["旧策略折价件"] - slow)
        assert row["新组合错折件"] == max(0, row["新组合折价件"] - slow)
        assert row["旧策略错折件"] >= 0 and row["新组合错折件"] >= 0


def test_replay_never_touches_future_information_on_sample():
    block = run(40)["budget_trial"]
    # 评分炉次都落在最近 6 个已结束业务日（22–27），当班日 28 不进评分。
    assert block["trials"]
    assert all(22 <= row["业务日"] <= 27 for row in block["trials"])


def test_trial_is_deterministic_and_changes_with_budget():
    first = run(40)["budget_trial"]
    second = run(40)["budget_trial"]
    assert first == second
    tight = run(1)["budget_trial"]
    # 预算收紧时，混合方案支出不能更宽松。
    assert tight["trial_reserved_cents"] <= first["trial_reserved_cents"]


def test_trial_does_not_rewrite_official_authorization():
    report = run(40)
    official_reserved = sum(row["reserved"] for row in report["rows"])
    block = report["budget_trial"]
    # 试算混合行与正式审批行是两套数据，正式预留不受试算影响。
    assert report["metrics"]["预留折扣（元）"] == pytest.approx(official_reserved / 100)
    blended_lots = {row["lot"] for row in block["blended_rows"]}
    assert blended_lots  # 试算有内容，但正式 rows 的 reason 不被改写
    assert all("试算" not in str(row.get("reason", "")) for row in report["rows"])
