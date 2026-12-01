"""从已读正文提取同期间、同指标的百分比数值，供程序直接呈现数量差异。

只做字面提取：指标名称保留紧邻原文前缀（如“归母”“汽车业务”），不核验口径。
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

from .evidence import Evidence

_CJK_GAP = re.compile(r"(?<=[一-鿿])\s+(?=[一-鿿])")
_FILLER = re.compile(r"实现|约为|同比|环比|分别|公司|为|约|达|至")
_VALUE = re.compile(
    r"(?P<prefix>[一-鿿A-Za-z]{0,4})"
    r"(?P<metric>净息差|息差|毛利率|净利率|费用率|负债率|市占率|占比|周转率|不良率|股息率|分红率|税率)"
    r"\s*(?:为|约|达|至|：|:)?\s*(?P<value>[-+]?\d+(?:\.\d+)?)\s*%"
)


@dataclass(frozen=True)
class MetricValue:
    period: str
    metric: str
    org: str
    value: float
    report_id: str
    passage_id: str


@dataclass(frozen=True)
class Divergence:
    period: str
    metric: str
    values: tuple[MetricValue, ...]
    relative_spread: float


def extract_values(passages: dict[str, Evidence], excerpts: dict[str, dict]) -> list[MetricValue]:
    """只取报告期明确（非推定）的节选，避免拿推定年份做数量对照。"""
    values = []
    for passage_id, passage in passages.items():
        if not passage.period or passage.year_inferred:
            continue
        text = _CJK_GAP.sub("", passage.quote)
        org = excerpts[passage.report_id]["org"]
        for match in _VALUE.finditer(text):
            values.append(MetricValue(
                period=passage.period,
                metric=_FILLER.sub("", match["prefix"]) + match["metric"],
                org=org,
                value=float(match["value"]),
                report_id=passage.report_id,
                passage_id=passage_id,
            ))
    return values


def divergences(passages: dict[str, Evidence], excerpts: dict[str, dict],
                min_spread: float = 0.01) -> list[Divergence]:
    """同一报告期、同一指标名称下，按机构取唯一数值，返回相对差超过阈值的组。"""
    grouped: dict[tuple[str, str], dict[str, set[tuple[float, str, str]]]] = defaultdict(lambda: defaultdict(set))
    for value in extract_values(passages, excerpts):
        grouped[(value.period, value.metric)][value.org].add((value.value, value.report_id, value.passage_id))

    result = []
    for (period, metric), orgs in grouped.items():
        # 同一机构在同一组给出多个数值时，无法判断该用哪个，整组不计该机构。
        unique = {org: next(iter(vals)) for org, vals in orgs.items() if len(vals) == 1}
        if len(unique) < 2:
            continue
        low = min(value for value, _, _ in unique.values())
        high = max(value for value, _, _ in unique.values())
        if low <= 0:
            continue
        spread = (high - low) / low
        if spread <= min_spread:
            continue
        values = tuple(sorted(
            (MetricValue(period, metric, org, value, report_id, passage_id)
             for org, (value, report_id, passage_id) in unique.items()),
            key=lambda item: item.value, reverse=True,
        ))
        result.append(Divergence(period, metric, values, spread))
    return sorted(result, key=lambda item: (item.period, item.metric, -item.values[0].value))
