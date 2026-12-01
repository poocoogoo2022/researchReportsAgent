"""核对模型引用的原文和显式报告期。不做语义蕴含判断。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

_SENTENCE_BOUNDARY = re.compile(r"(?<=[。！？!?])\s*")
_MAX_PASSAGE_CHARS = 480

# 只认常见且带年份的口径，不用研报发布日期猜测年份。
# 先匹配累计（或其它跨度），避免把 26Q1–Q3 的开头识别成单季。
_PERIOD = re.compile(
    r"(?:(?<![0-9])(?P<year>20[0-9]{2}|[0-9]{2})\s*(?:年\s*)?)?(?:"
    r"Q\s*(?P<start>[1-4])\s*[-–—~～至到]\s*Q?\s*(?P<end>[1-4])(?![0-9])"
    r"|(?P<named>上半年|前三季度|前九个月|前[369]个?月|全年|FY(?![A-Za-z0-9])|(?<=年)度)"
    r"|(?:Q\s*(?P<quarter>[1-4])(?![0-9])|(?P<prefix>第|单(?:第)?)?\s*(?P<chinese>[一二三四1-4])\s*季度)"
    r"(?:\s*(?P<scope>累计|单季))?"
    r")",
    re.IGNORECASE,
)
_CUMULATIVE = {"上半年": "Q1-Q2", "前三季度": "Q1-Q3", "前九个月": "Q1-Q3",
               "前3个月": "Q1", "前3月": "Q1", "前6个月": "Q1-Q2", "前6月": "Q1-Q2",
               "前9个月": "Q1-Q3", "前9月": "Q1-Q3", "全年": "FY", "FY": "FY", "度": "FY"}


# PDF 抽取常在汉字间插入空格（如“前三季 度”），只在识别期间时去掉。
_CJK_GAP = re.compile(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])")
# 识别后残留的期间线索说明还有未解析的期间，整段不判定。
_RESIDUAL_CUE = re.compile(r"前[一二三四1-4]季|[上下]半年|年初(?:以来|至今)|累计|季度|Q[1-4]|H[12]", re.IGNORECASE)
# “较上半年”“相比Q2”里的期间是比较基准，句中数字属于另一期间。
_BASELINE = re.compile(
    r"(?:较|比|相比|相较|对比)(?:于)?\s*(?:[0-9]{2,4}\s*年?\s*)?"
    r"(?:Q[1-4]|上半年|下半年|前三季度|年初|[一二三四1-4]季度|H[12])", re.IGNORECASE)
# “……；其中三季度单季……”说明前文还有累计口径的数字。
_SUBSET_SINGLE = re.compile(r"其中.{0,12}单季")
# 相对年份说明节选可能在讲往年，不借用同篇年份。
_RELATIVE_YEAR = re.compile(r"去年|上年|上一年|前一年|往年|同期|历史")


def single_period(text: str, default_year: str | None = None) -> str | None:
    """一个明确期间才返回标准标签。多个期间或不支持的跨度都不推断。

    default_year 只补给缺年份的季度或累计口径，不补“全年”“年度”。
    """
    text = _CJK_GAP.sub("", text)
    if _BASELINE.search(text) or _SUBSET_SINGLE.search(text):
        return None
    periods = set()
    residual = text
    for m in _PERIOD.finditer(text):
        residual = residual.replace(m.group(0), " ", 1)
        if m["year"]:
            year = m["year"] if len(m["year"]) == 4 else "20" + m["year"]
        elif default_year and not (m["named"] and _CUMULATIVE[m["named"].upper()] == "FY"):
            year = default_year
        else:
            return None
        if m["start"]:
            if m["start"] != "1" or m["end"] not in {"2", "3", "4"}:
                return None
            suffix = "FY" if m["end"] == "4" else f"Q1-Q{m['end']}"
        elif m["named"]:
            suffix = _CUMULATIVE[m["named"].upper()]
        else:
            # 中文“2026年三季度”未指明是单季还是截至三季度。
            if m["chinese"] and not (m["prefix"] or m["scope"]):
                return None
            q = m["quarter"] or m["chinese"].translate(str.maketrans("一二三四", "1234"))
            suffix = ({"1": "Q1", "2": "Q1-Q2", "3": "Q1-Q3", "4": "FY"}[q]
                      if m["scope"] == "累计" else f"Q{q}")
        periods.add(f"{year}{suffix}")
    if len(periods) != 1:
        return None
    [period] = periods
    if re.fullmatch(r"20[0-9]{2}Q[1-4]", period):
        # “单季度看，2026Q3……”里的“单季度”与单季口径一致，不算另一个期间。
        residual = re.sub(r"单季度?", " ", residual)
    return None if _RESIDUAL_CUE.search(residual) else period


def normalize_excerpt(text: str) -> str:
    """允许换行与连续空白的差异，其余内容必须逐字匹配。"""
    return " ".join(text.split())


@dataclass(frozen=True)
class Evidence:
    report_id: str
    quote: str
    period: str | None
    year_inferred: bool = False  # 年份取自同篇其他节选，期间口径仍来自本句


def index_passages(excerpts: dict[str, dict]) -> dict[str, Evidence]:
    """为一次运行分配编号；不跨句拼接，不从发布日期或相邻句继承期间。

    句内缺年份时，只有同篇所有带年份的季度／累计期间都在同一年，且本句无“去年”等相对年份，
    才借用该年份；口径（单季、累计）只取自本句。
    """
    passages = {}
    for report_id, report in excerpts.items():
        texts = [t for t in _SENTENCE_BOUNDARY.split(normalize_excerpt(report["text"]))
                 if 8 <= len(t) <= _MAX_PASSAGE_CHARS]
        explicit = [single_period(t) for t in texts]
        years = {p[:4] for p in explicit if p and not p.endswith("FY")}
        report_year = next(iter(years)) if len(years) == 1 else None
        for text, period in zip(texts, explicit):
            inferred = False
            if period is None and report_year and not _RELATIVE_YEAR.search(text):
                period = single_period(text, default_year=report_year)
                inferred = period is not None
            passages[f"P{len(passages) + 1:03d}"] = Evidence(report_id, text, period, inferred)
    return passages


def resolve_sources(value: Any, passages: dict[str, Evidence], excerpts: dict[str, dict], *,
                    comparison: bool) -> tuple[list[Evidence], str | None]:
    """一条要点的任一编号不合格即丢弃整条，并返回首个失败原因。"""
    if not isinstance(value, list) or len(value) > 4 or not all(isinstance(v, str) for v in value):
        return [], "无效引用格式"
    if not value:
        return [], "来源不足"
    if any(v not in passages for v in value):
        return [], "引文编号无法定位"
    if len(set(value)) != len(value):
        return [], "重复引用编号"
    evidence = [passages[v] for v in value]

    if comparison:
        orgs = {excerpts[e.report_id]["org"].strip() for e in evidence} - {""}
        periods = {e.period for e in evidence}
        if len(orgs) < 2:
            return [], "来源不足"
        if None in periods:
            return [], "报告期无法识别"
        if len(periods) != 1:
            return [], "报告期不一致"
        if any(e.year_inferred for e in evidence):
            # 推定年份只用于展示，不作为跨机构比较的依据。
            return [], "报告期年份为推定"
    return evidence, None
