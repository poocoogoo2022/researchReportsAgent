"""同行业多股研报覆盖对比：只做程序统计，不调用模型。"""

from __future__ import annotations

import re
from collections import Counter
from html import escape
from typing import Any

from . import analysis
from .data import MarketData, normalize_code


def _inline(value: Any) -> str:
    text = escape(" ".join(str(value).split()), quote=False)
    return re.sub(r"([\\`*_\[\]|~])", r"\\\1", text)


def _table(headers, rows) -> str:
    return "\n".join("| " + " | ".join(_inline(v) for v in row) + " |"
                     for row in (headers, ["---"] * len(headers), *rows))


def _eps_text(consensus: dict[str, dict[str, Any]]) -> str:
    for year in sorted(consensus):
        fy = consensus[year]
        cv = fy.get("cv")
        return f"{year} {fy['mean']:.2f}" + (f"（CV {cv:.3f}）" if cv is not None else "")
    return "—"


def _rating_text(counter: Counter) -> str:
    order = {name: i for i, name in enumerate(analysis.RATING_ORDER)}
    return " / ".join(f"{k} {v}" for k, v in sorted(counter.items(), key=lambda kv: order.get(kv[0], 99)))


def build_industry(
    market: MarketData,
    code: str,
    days: int,
    today,
    limit: int = 10,
    peers: list[str] | None = None,
    board: str | None = None,
) -> str:
    if peers:
        targets = [{"code": normalize_code(c), "name": ""} for c in peers]
        title = board or "指定股票"
        selection = f"样本为指定的 {len(targets)} 只股票。"
    else:
        board_name, targets = market.peers(code, limit=limit, board=board)
        title = board_name
        selection = f"样本为{board_name}按成交额取前 {len(targets)} 只，包含目标股票 {normalize_code(code)}。"

    rows, totals, covered = [], Counter(), 0
    for target in targets:
        reports = market.list_reports(target["code"], days, today=today)
        name = target.get("name") or (reports[0]["name"] if reports else "")
        if not reports:
            rows.append((target["code"], name or "-", 0, "—", "—", "—", "—"))
            continue
        covered += 1
        summary = analysis.rating_summary(reports)
        totals.update(summary["distribution"])
        rows.append((
            target["code"], name or target["code"], len(reports), summary["org_count"],
            _rating_text(Counter(summary["distribution"])) or "—",
            _eps_text(analysis.eps_consensus(reports)), max(r["date"] for r in reports),
        ))

    return "\n\n".join([
        f"# {_inline(title)} 研报覆盖对比 — {today}",
        f"回看窗口：截至 {today}，最近 {days} 天（按 akshare 研报列表日期）。{selection}",
        "## 覆盖概况",
        _table(["股票", "研报数", "覆盖机构", "评级分布", "FY1 EPS 均值", "最新研报"], rows),
        "\n".join([
            "## 说明",
            f"- 覆盖密度：{covered}/{len(targets)} 只股票在窗口内有研报；无研报不等于零覆盖。",
            f"- 各股票评级计数合计：{_rating_text(totals) or '—'}（同一机构在不同股票上分别计数）。",
            "- 评级按东财口径；EPS 为各机构窗口内最新一份的均值，FY1 指最早有预测的年份；"
            "不同公司 EPS 不可加总，未计算行业均值。",
        ]),
        "## 数据来源与免责声明",
        "统计由程序根据 akshare 的研报列表生成。本文不构成投资建议。",
    ])
