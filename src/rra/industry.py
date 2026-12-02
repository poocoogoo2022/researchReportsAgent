"""同行业多股研报覆盖对比：只做程序统计，不调用模型。"""

from __future__ import annotations

from collections import Counter
from typing import Any

from . import analysis
from .data import DataError, MarketData, normalize_code
from .markdown import inline as _inline, table as _table


def _eps_text(consensus: dict[str, dict[str, Any]]) -> str:
    if not consensus:
        return "—"
    year = min(consensus)
    fy = consensus[year]
    cv = fy.get("cv")
    return f"{year} {fy['mean']:.2f}" + (f"（CV {cv:.3f}）" if cv is not None else "")


def _rating_text(counter: Counter) -> str:
    order = {name: i for i, name in enumerate(analysis.RATING_ORDER)}
    return " / ".join(f"{k} {v}" for k, v in sorted(counter.items(), key=lambda kv: order.get(kv[0], 99)))


def _notes(covered: int, total: int, totals: Counter, prices: bool, failed: list[str]) -> list[str]:
    notes = [
        "## 说明",
        f"- 覆盖密度：{covered}/{total} 只股票在窗口内有研报；无研报不等于零覆盖。",
        f"- 各股票评级计数合计：{_rating_text(totals) or '—'}（同一机构在不同股票上分别计数）。",
        "- 评级按东财口径；EPS 为各机构窗口内最新一份的均值，FY1 指最早有预测的年份；"
        "不同公司 EPS 不可加总，未计算行业均值。",
    ]
    if failed:
        notes.append(f"- 获取失败：{'、'.join(failed)}（接口错误，本次未纳入统计）。")
    if prices:
        notes.append("- 1/5 日涨跌幅按最新一份研报发布日后的交易日计算，使用腾讯前复权日线；"
                     "不足 N 个交易日显示缺数据。")
    return notes


def _returns(market: MarketData, code: str, reports: list[dict[str, Any]], today) -> tuple[str, str]:
    """最新一份研报发布后 1/5 个交易日的涨跌幅；只用腾讯日线，避免东财限流。"""
    latest = reports[0]
    try:
        prices = market.price_history_for_reports(code, [latest], today, source="tx")
        row = analysis.post_report_performance([latest], prices)[0]
    except Exception:  # 行情失败只影响这一列，不中断整份对比
        return "缺数据", "缺数据"
    return tuple("缺数据" if row[key] is None else f"{row[key]:.2f}" for key in ("ret_1d", "ret_5d"))


def build_industry(
    market: MarketData,
    code: str,
    days: int,
    today,
    limit: int = 10,
    peers: list[str] | None = None,
    board: str | None = None,
    prices: bool = False,
) -> str:
    if peers:
        targets = [{"code": normalize_code(c), "name": ""} for c in peers]
        title = board or "指定股票"
        selection = f"样本为指定的 {len(targets)} 只股票。"
    else:
        board_name, targets = market.peers(code, limit=limit, board=board)
        title = board_name
        selection = f"样本为{board_name}按成交额取前 {len(targets)} 只，包含目标股票 {normalize_code(code)}。"

    rows, totals, covered, failed = [], Counter(), 0, []
    for target in targets:
        try:
            reports = market.list_reports(target["code"], days, today=today)
        except DataError:
            # 单只股票的接口失败不影响其他行。
            failed.append(target["code"])
            rows.append((target["code"], target.get("name") or "-", "—", "—", "—", "—", "—",
                         *(["—", "—"] if prices else [])))
            continue
        name = target.get("name") or (reports[0]["name"] if reports else "")
        if not reports:
            rows.append((target["code"], name or "-", 0, "—", "—", "—", "—", *(["—", "—"] if prices else [])))
            continue
        covered += 1
        summary = analysis.rating_summary(reports)
        totals.update(summary["distribution"])
        rows.append((
            target["code"], name or target["code"], len(reports), summary["org_count"],
            _rating_text(Counter(summary["distribution"])) or "—",
            _eps_text(analysis.eps_consensus(reports)), max(r["date"] for r in reports),
            *(_returns(market, target["code"], reports, today) if prices else []),
        ))

    return "\n\n".join([
        f"# {_inline(title)} 研报覆盖对比 — {today}",
        f"回看窗口：截至 {today}，最近 {days} 天（按 akshare 研报列表日期）。{selection}",
        "## 覆盖概况",
        _table(["股票", "简称", "研报数", "覆盖机构", "评级分布", "FY1 EPS 均值", "最新研报"]
               + (["1 日", "5 日"] if prices else []), rows),
        "\n".join(_notes(covered, len(targets), totals, prices, failed)),
        "## 数据来源与免责声明",
        "统计由程序根据 akshare 的研报列表生成。本文不构成投资建议。",
    ])
