"""固定流程生成研报解读：程序计算统计，模型只归纳已读正文。"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date
from html import escape
from typing import Any, Callable
from urllib.parse import quote

from . import analysis, metrics
from .data import DataError, MarketData, normalize_code
from .evidence import Evidence, index_passages, resolve_sources
from .llm import LLMClient
from .pdf import ReportReader
from .prompts import DIGEST_SYSTEM

_SECTIONS = {"themes": "核心逻辑", "differences": "分歧点", "risks": "风险提示"}


def _inline(value: Any) -> str:
    text = escape(" ".join(str(value).split()), quote=False)
    return re.sub(r"([\\`*_\[\]|~])", r"\\\1", text)


def _table(headers, rows) -> str:
    return "\n".join("| " + " | ".join(_inline(v) for v in row) + " |"
                     for row in (headers, ["---"] * len(headers), *rows))


def _citation(report: dict) -> str:
    label = _inline(f"{report['org']}（{report['date']}）")
    url = quote(report["pdf_url"], safe=":/?=&%+@,;#")
    return f"[{label}]({url})"


def _render_statistics(reports: list[dict], returns: list[dict] | None) -> list[str]:
    ratings = analysis.rating_summary(reports)
    sections = [
        "## 覆盖概况",
        f"区间内有 {ratings['org_count']} 家机构发布 {ratings['report_count']} 份研报。评级分布按各机构的最新东财评级统计。",
        _table(["东财评级", "机构数"], ratings["distribution"].items()),
        "评级变化仅比较同机构在区间内最新两份研报；不可比较不代表首次覆盖。",
        _table(["机构", "列表日期", "最新评级", "前次评级", "区间内变化"], [
            (c["org"], c["date"], c["rating"] or "无评级", c["prev_rating"] or "—",
             "无前次可比较" if c["action"] == "首次覆盖(区间内)" else c["action"])
            for c in ratings["changes"]
        ]),
        "## 盈利预测一致预期",
    ]
    eps = analysis.eps_consensus(reports)
    if eps:
        sections.extend([
            "每家机构只取区间内最新一份研报，EPS 单位为元/股。预测值不代表已实现业绩。",
            _table(["年份", "样本数", "均值", "中位数", "最高（机构）", "最低（机构）", "变异系数"], [
                (year, s["n"], s["mean"], s["median"],
                 f"{s['max']['eps']}（{s['max']['org']}）", f"{s['min']['eps']}（{s['min']['org']}）",
                 s["cv"] if s["cv"] is not None else "—")
                for year, s in eps.items()
            ]),
        ])
    else:
        sections.append("区间内没有可用的 EPS 预测。")
    sections.append("## 研报发布后股价表现")
    if returns is None:
        sections.append("日线行情暂不可用，未计算研报发布后的涨跌幅。")
    else:
        sections.extend([
            "前复权累计涨跌幅（%），基准为列表日期当天或此前最近交易日的收盘价。缺数据不视为零；价格变化不代表研报导致。",
            _table(["机构", "列表日期", "1 个交易日", "5 个交易日", "20 个交易日"], [
                (r["org"], r["date"], *(
                    "缺数据" if r[key] is None else f"{r[key]:.2f}" for key in ("ret_1d", "ret_5d", "ret_20d")
                ))
                for r in returns
            ]),
        ])
    return sections


def _render_findings(content: str | None, excerpts: dict[str, dict], passages: dict[str, Evidence],
                     log: Callable[[str], None] | None = None) -> list[str]:
    if not content or not content.strip():
        raise DataError("模型未返回正文，未生成报告")
    text = content.strip()
    fence = re.fullmatch(r"```(?:json)?\s*\n(.*?)\n```", text, re.DOTALL | re.IGNORECASE)
    try:
        data = json.loads(fence[1] if fence else text)
    except ValueError as exc:
        raise DataError("模型未返回有效的正文 JSON，未生成报告") from exc
    if not isinstance(data, dict) or set(data) != set(_SECTIONS) or any(not isinstance(v, list) for v in data.values()):
        raise DataError("模型返回的正文结构不符合要求，未生成报告")

    rendered = []
    for key, heading in _SECTIONS.items():
        lines = []
        rejected = Counter()
        total = len(data[key])
        if total > 4:
            rejected["超过要点上限"] = total - 4
        for item in data[key][:4]:
            text = item.get("text") if isinstance(item, dict) else None
            if not isinstance(text, str) or not text.strip() or len(text) > 240 or len(text.splitlines()) != 1:
                rejected["无效要点文本"] += 1
                continue
            if re.search(r"https?://", text, re.IGNORECASE):
                rejected["要点含外部链接"] += 1
                continue
            if key == "differences" and re.search(r"口径(?:不同|差异|不一致)|定义(?:不同|有差异)|指标不同", text):
                # 模型自述口径不同，说明比的是两套指标，不是券商分歧。
                rejected["口径不同非分歧"] += 1
                continue
            sources, reason = resolve_sources(item.get("sources"), passages, excerpts, comparison=key == "differences")
            if reason is not None:
                rejected[reason] += 1
                continue
            lines.append(f"- {_inline(text.strip())}")
            for source in sources:
                citation = _citation(excerpts[source.report_id])
                period = source.period or "未识别"
                if source.year_inferred:
                    period += "，年份据同篇推定"
                lines.append(f"  - {citation}（报告期：{period}）：「{_inline(source.quote)}」")
        if log:
            reasons = "，".join(f"{reason} {count}" for reason, count in sorted(rejected.items()))
            log(f"  引文校验 · {heading}：保留 {total - sum(rejected.values())}/{total}" + (f"（{reasons}）" if reasons else ""))
        empty = "没有通过引文与报告期校验的要点。" if total else "模型未从已读节选提取该类要点。"
        rendered.extend([f"### {heading}", "\n".join(lines) or empty])
    return rendered


def _render_metric_comparison(groups: list[metrics.Divergence], excerpts: dict[str, dict]) -> list[str]:
    lines = ["## 正文数值对照（程序提取）"]
    if not groups:
        lines.append("本次未提取到同期间、同指标且相对差超过 1% 的数值。")
        return lines
    lines.append("按报告期与原文指标名称（含“归母”“汽车业务”等紧邻前缀）分组，仅列不同机构相对差超过 1% 的数值。程序不核验口径，数值差不一定代表观点分歧。")
    rows = [(g.period, g.metric, value.org, f"{value.value:g}%") for g in groups for value in g.values]
    lines.append(_table(["报告期", "指标", "机构", "数值"], rows))
    report_ids = {value.report_id for group in groups for value in group.values}
    links = " · ".join(_citation(excerpts[rid]) for rid in sorted(report_ids, key=lambda rid: excerpts[rid]["date"], reverse=True))
    lines.append(f"来源：{links}")
    return lines


def build_digest(
    market: MarketData,
    reader: ReportReader,
    make_llm: Callable[[], LLMClient],
    code: str,
    days: int,
    today: date,
    max_reads: int,
    log: Callable[[str], None] | None = None,
) -> str:
    code = normalize_code(code)
    reports = market.list_reports(code, days, today=today)
    name = reports[0]["name"] if reports else ""
    label = f"{_inline(name)}（{code}）" if name else code
    sections = [f"# {label} 研报解读 — {today}", f"回看窗口：截至 {today}，最近 {days} 天（按 akshare 研报列表日期）。"]
    if not reports:
        return "\n\n".join([*sections, "区间内没有可用研报。"])

    try:
        prices = market.price_history_for_reports(code, reports, today)
    except DataError:
        prices = []
    returns = analysis.post_report_performance(reports, prices) if prices else None
    sections.extend(_render_statistics(reports, returns))

    excerpts = {}
    attempts = 0
    # 每个机构只挑最新一份；代码选择样本，模型无法扩大请求范围。
    candidates = sorted(analysis.latest_by_org(reports).values(), key=lambda r: r["date"], reverse=True)
    for r in candidates:
        if attempts >= max_reads:
            break
        if not r["pdf_url"].startswith("https://pdf.dfcfw.com/"):
            continue
        attempts += 1
        try:
            # 引文只允许来自抽取文本，不把截断提示混入可引用原文。
            text = reader.full_text(r["pdf_url"])[:5000]
        except DataError as exc:
            if log:
                log(f"  跳过正文：{r['org']}（{r['date']}）{exc}")
            continue
        excerpts[r["report_id"]] = {**r, "text": text}

    passages = index_passages(excerpts)
    if log:
        used = {p.report_id for p in passages.values()}
        for report_id, excerpt in excerpts.items():
            if report_id not in used:
                log(f"  无合格节选：{excerpt['org']}（{excerpt['date']}）正文未形成合格句子（过短、过长或无句末标点）")
    groups = metrics.divergences(passages, excerpts) if passages else []
    if passages:
        sections.extend(_render_metric_comparison(groups, excerpts))
        if log:
            log(f"  正文数值：{len(groups)} 组同期间指标相对差超过 1%")

    sections.append("## 正文归纳（AI）")
    if max_reads == 0:
        sections.append("本次只生成统计，未读取研报正文。")
    elif not passages:
        sections.append("未能读取可用的研报正文，本次仅展示统计。")
    else:
        used_reports = {p.report_id for p in passages.values()}
        sections.append(f"仅依据 {len(used_reports)} 份研报的 {len(passages)} 段正文节选（尝试 {attempts} 份），不代表全部研报。")
        by_report: dict[str, list[dict]] = {}
        for id_, passage in passages.items():
            by_report.setdefault(passage.report_id, []).append({
                "id": id_, "period": passage.period, "year_inferred": passage.year_inferred, "text": passage.quote,
            })
        payload = {
            "reports": [
                {"org": excerpts[id_]["org"], "date": excerpts[id_]["date"], "passages": group}
                for id_, group in by_report.items()
            ],
            # 数值由程序提取，模型只做解释；source 指向对应节选编号。
            "comparisons": [
                {"period": group.period, "metric": group.metric, "values": [
                    {"org": value.org, "value": value.value, "source": value.passage_id}
                    for value in group.values
                ]}
                for group in groups
            ],
        }
        result = make_llm().chat([
            {"role": "system", "content": DIGEST_SYSTEM},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ], None)
        if log:
            log(f"  正文归纳：{len(excerpts)} 份节选，token 用量 {result.usage}")
        sections.extend(_render_findings(result.content, excerpts, passages, log=log))

    sections.extend([
        "## 数据来源与免责声明",
        "统计由程序根据 akshare 的研报列表和前复权日线生成；正文数值对照由程序从已读节选提取。正文归纳为 AI 对所引节选的整理。本文不构成投资建议。",
    ])
    return "\n\n".join(sections)
