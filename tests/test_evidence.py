import json

import pytest

from rra.digest import _render_findings
from rra.evidence import index_passages, single_period


# 简化的测试夹具，保留线上错比涉及的报告期、方向和数值。
PACIFIC = "26Q1-Q3经营活动现金流为 840.59 亿元，\n同比增长 120.07%。"
KAIYUAN = "26Q3经营性现金流为 133.68 亿元，同比下降 46.69%。"
EXCERPTS = {
    "pacific": {"org": "太平洋", "date": "2026-11-13", "pdf_url": "https://pdf.dfcfw.com/p.pdf", "text": PACIFIC},
    "kaiyuan": {"org": "开源证券", "date": "2026-11-03", "pdf_url": "https://pdf.dfcfw.com/k.pdf", "text": KAIYUAN},
}


def render(section, sources, excerpts=EXCERPTS, log=None):
    payload = {"themes": [], "differences": [], "risks": []}
    payload[section].append({"text": "待检验的要点", "sources": sources})
    return "\n".join(_render_findings(json.dumps(payload), excerpts, index_passages(excerpts), log=log))


@pytest.mark.parametrize(("text", "expected"), [
    ("26Q3单季", "2026Q3"),
    ("2026 年第三季度", "2026Q3"),
    ("2026年三季度单季", "2026Q3"),
    ("2026年三季度", None),
    ("2026年三季度累计", "2026Q1-Q3"),
    ("2026Q1–Q3", "2026Q1-Q3"),
    ("26Q1-3", "2026Q1-Q3"),
    ("2026 年前三季度", "2026Q1-Q3"),
    ("2026年前9个月", "2026Q1-Q3"),
    ("2026年上半年", "2026Q1-Q2"),
    ("2026年度", "2026FY"),
    ("2026全年", "2026FY"),
    ("FY2026", None),
    ("2026FY", "2026FY"),
    ("26Q3相较26Q2改善", None),
    ("26Q2-Q3", None),
    ("2026年前三季度经营现金流增加，但Q3同比下降", None),
    ("Q3单季", None),
    ("2026年发布的研报", None),
    # 实跑节选：PDF 在汉字间插空格，残留“前三季度”不能被忽略。
    ("1、前三季 度毛利率约 89.6%，同比-1.7pp；26Q3 毛利率约 89.8%", None),
    ("单 季 度 看 ， 2026Q3 实 现 营 收 1652.21 亿 元", "2026Q3"),
    ("26Q3 公司单季度归母净利率同比-4.4pct", "2026Q3"),
    ("2026Q3 收入增长，较上半年提速", None),
    ("2026Q3 收入增长，年初以来累计增长", None),
])
def test_period_requires_unambiguous_scope_and_year(text, expected):
    assert single_period(text) == expected


@pytest.mark.parametrize(("text", "expected"), [
    ("单 Q3 公司营收+3.08%", "2026Q3"),
    ("前三季度手续费净收入586亿元", "2026Q1-Q3"),
    ("公司上半年产能利用率基本饱和", "2026Q1-Q2"),
    ("Q3单季", "2026Q3"),
    ("三季度息差保持稳定", None),        # 中文季度不带“单/第/累计”仍有歧义
    ("全年预计超过 3000 座", None),      # 年度口径不借用年份
    ("Q3营收增速较Q2进一步提高", None),  # 两个期间
    # 实跑节选：比较基准和“其中…单季”说明句中还有别的期间。
    ("贷款总额年化不良生成率1.07%，较上半年提升1bp", None),
    ("Q3末合同负债 20.84亿元，较年初减少 59.22亿元", None),
    ("公司披露的净息差1.83%，同比下降5bps；其中三季度单季净息差1.82%，环比持平", None),
])
def test_default_year_fills_only_missing_year(text, expected):
    assert single_period(text, default_year="2026") == expected


def test_year_inferred_only_when_report_has_one_explicit_year():
    one_year = index_passages({"x": {"text": "26Q3收入增长 3%。单 Q3 毛利率下降 1.6pct。去年同期 Q3 基数较高。"}})
    assert [(p.period, p.year_inferred) for p in one_year.values()] == [
        ("2026Q3", False), ("2026Q3", True), (None, False),
    ]
    two_years = index_passages({"x": {"text": "26Q3收入增长 3%。25Q3收入下降 2%。单 Q3 毛利率下降。"}})
    assert [p.period for p in two_years.values()] == ["2026Q3", "2025Q3", None]


def test_inferred_year_is_labelled_and_still_isolates_scope():
    excerpts = {
        "a": {"org": "甲证券", "date": "2026-11-10", "pdf_url": "https://pdf.dfcfw.com/a.pdf",
              "text": "26Q3收入增长 3%。单 Q3 毛利率同比下降 1.6pct。"},
        "b": {"org": "乙证券", "date": "2026-11-11", "pdf_url": "https://pdf.dfcfw.com/b.pdf",
              "text": "26Q3收入增长 3%。前三季度毛利率同比下降 1.7pct。"},
    }
    logs = []
    assert "待检验的要点" not in render("differences", ["P002", "P004"], excerpts, log=logs.append)
    assert any("报告期不一致 1" in line for line in logs)
    # 实跑误报：推定年份的“净利率”被拿去和明确 26Q3 的“归母净利率”比较。
    same = {**excerpts, "b": {**excerpts["b"], "text": "26Q3收入增长 3%。单 Q3 毛利率同比下降 1.7pct。"}}
    logs = []
    assert "待检验的要点" not in render("differences", ["P002", "P004"], same, log=logs.append)
    assert any("报告期年份为推定 1" in line for line in logs)
    assert "待检验的要点" in render("differences", ["P001", "P003"], same)
    out = render("themes", ["P002"], excerpts)
    assert "（报告期：2026Q3，年份据同篇推定）" in out


def test_real_cash_flow_regression_rejects_year_to_date_vs_single_quarter():
    logs = []
    result = render("differences", ["P001", "P002"], log=logs.append)
    assert "待检验的要点" not in result
    assert any("分歧点：保留 0/1（报告期不一致 1）" in line for line in logs)


def test_same_period_comparison_renders_matched_quotes_and_period():
    first = "2026 年第三季度经营性现金流为 140.00 亿元，\n同比下降 44.00%。"
    excerpts = {**EXCERPTS, "pacific": {**EXCERPTS["pacific"], "text": first}}
    result = render("differences", ["P001", "P002"], excerpts)
    assert "待检验的要点" in result
    assert "（报告期：2026Q3）：「2026 年第三季度经营性现金流为 140.00 亿元， 同比下降 44.00%。」" in result
    assert "[开源证券（2026-11-03）](https://pdf.dfcfw.com/k.pdf)（报告期：2026Q3）" in result


@pytest.mark.parametrize(("sources", "reason"), [
    (["P003"], "引文编号无法定位"),
    (["P001", "P001"], "重复引用编号"),
    ([], "来源不足"),
    ([{"id": "P001", "period": "2026Q3"}], "无效引用格式"),
    ([{"report_id": "pacific", "quote": PACIFIC, "period": "2026Q3"}], "无效引用格式"),
    (["P001", "P002", "P003", "P004", "P005"], "无效引用格式"),
])
def test_rejects_invalid_numbered_sources(sources, reason):
    logs = []
    assert "待检验的要点" not in render("themes", sources, log=logs.append)
    assert any(f"核心逻辑：保留 0/1（{reason} 1）" in line for line in logs)


def test_no_dated_period_allowed_for_a_risk_but_not_a_comparison():
    risk = "风险提示：终端需求或不及预期。"
    excerpts = {id_: {**data, "text": risk} for id_, data in EXCERPTS.items()}
    sources = ["P001", "P002"]
    assert "报告期：未识别" in render("risks", sources, excerpts)
    logs = []
    assert "待检验的要点" not in render("differences", sources, excerpts, log=logs.append)
    assert any("报告期无法识别 1" in line for line in logs)


def test_real_same_period_same_metric_difference_is_accepted():
    """实跑节选：太平洋与华安对 26Q3 归母净利率的数值不同，同期间同指标应可进入分歧。"""
    excerpts = {
        "pacific": {"org": "太平洋", "date": "2026-11-13", "pdf_url": "https://pdf.dfcfw.com/p.pdf",
                    "text": "26Q3归母净利率约 49.55%， 较上年同期基本持平。"},
        "huaan": {"org": "华安证券", "date": "2026-11-08", "pdf_url": "https://pdf.dfcfw.com/h.pdf",
                  "text": "26Q3 公司归母净利率 48.7%（同比+0.4pct），税金率下降是主要影 响因素。"},
    }
    payload = {"themes": [], "differences": [
        {"text": "两家的 26Q3 归母净利率相差约 0.85 个百分点。", "sources": ["P001", "P002"]},
    ], "risks": []}
    out = "\n".join(_render_findings(json.dumps(payload), excerpts, index_passages(excerpts)))
    assert "两家的 26Q3 归母净利率相差约 0.85 个百分点" in out
    assert out.count("（报告期：2026Q3）") == 2


def test_difference_admitting_different_definitions_is_rejected():
    same_period = {id_: {**data, "text": "26Q3费用率同比上升。"} for id_, data in EXCERPTS.items()}
    payload = {"themes": [], "differences": [
        {"text": "两家费用率口径不同：销管研费率 11.58%，期间费用率 12.6%。", "sources": ["P001", "P002"]},
    ], "risks": []}
    logs = []
    out = "\n".join(_render_findings(json.dumps(payload), same_period, index_passages(same_period), log=logs.append))
    assert "口径不同" not in out
    assert any("口径不同非分歧 1" in line for line in logs)


def test_comparison_requires_two_distinct_institutions():
    excerpts = {id_: {**data, "org": "同一机构", "text": KAIYUAN} for id_, data in EXCERPTS.items()}
    logs = []
    assert "待检验的要点" not in render("differences", ["P001", "P002"], excerpts, log=logs.append)
    assert any("来源不足 1" in line for line in logs)


def test_passages_do_not_inherit_period_across_sentences_or_pdf_newlines():
    passages = index_passages({"x": {"text": f"{PACIFIC}\n本季度收入数据同比增加。{KAIYUAN}"}})
    assert [(p.report_id, p.period) for p in passages.values()] == [
        ("x", "2026Q1-Q3"), ("x", None), ("x", "2026Q3"),
    ]
    assert "840.59 亿元， 同比增长 120.07%" in passages["P001"].quote


def test_repeated_number_does_not_count_as_two_evidence_items():
    logs = []
    assert "待检验的要点" not in render("differences", ["P001", "P001"], log=logs.append)
    assert any("重复引用编号 1" in line for line in logs)
