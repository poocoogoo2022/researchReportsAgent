from rra.evidence import index_passages
from rra.metrics import divergences, extract_values

PACIFIC = "26Q3归母净利率约 49.55%， 较上年同期基本持平。"
HUAAN = "26Q3 公司归母净利率 48.7%（同比+0.4pct），税金率下降是主要影 响因素。"
HUAAN_SEGMENT = "1）毛利率：26Q3 汽车业务毛利率 21.5%，同比+0.9pct。"
HUAAN_TOTAL = "26Q3 毛利率 18.01%，同环比+0.39/-0.87pct。"


def excerpts(*reports):
    return {f"r{i}": {"org": org, "date": "2026-11-10", "pdf_url": "u", "text": text}
            for i, (org, text) in enumerate(reports)}


def analyse(*reports):
    data = excerpts(*reports)
    return extract_values(index_passages(data), data), divergences(index_passages(data), data)


def test_extracts_labelled_values_from_real_quotes():
    values, _ = analyse(("太平洋", PACIFIC), ("华安证券", HUAAN))
    assert [(v.org, v.metric, v.period, v.value) for v in values] == [
        ("太平洋", "归母净利率", "2026Q3", 49.55),
        ("华安证券", "归母净利率", "2026Q3", 48.7),
    ]


def test_same_period_same_metric_gap_is_reported():
    _, groups = analyse(("太平洋", PACIFIC), ("华安证券", HUAAN))
    assert len(groups) == 1
    group = groups[0]
    assert (group.period, group.metric) == ("2026Q3", "归母净利率")
    assert [v.value for v in group.values] == [49.55, 48.7]
    assert round(group.relative_spread, 4) == 0.0175


def test_segment_and_company_metric_are_not_grouped():
    _, groups = analyse(("华安证券", HUAAN_SEGMENT), ("国金证券", HUAAN_TOTAL))
    assert groups == []


def test_rounding_difference_is_not_reported():
    _, groups = analyse(
        ("华安证券", "26Q3 毛利率 89.6%（同比-1.6pct）。"),
        ("国信证券", "2026Q3毛利率 89.64% ， 同比 下降 1.64pcts 。"),
    )
    assert groups == []


def test_org_with_two_values_in_one_group_is_excluded():
    _, groups = analyse(
        ("甲证券", "26Q3 毛利率 89.6%，同比-1.6pct。另口径 26Q3 毛利率 90.1%。"),
        ("乙证券", "26Q3 毛利率 85.0%，同比-3.0pct。"),
    )
    assert groups == []


def test_inferred_year_values_are_not_compared():
    values, groups = analyse(
        ("甲证券", "26Q3收入增长 3%。Q3归母净利率 48.7%。"),
        ("乙证券", "26Q3归母净利率 49.55%。"),
    )
    assert [(v.org, v.period) for v in values] == [("乙证券", "2026Q3")]
    assert groups == []
