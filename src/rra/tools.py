"""暴露给 LLM 的工具：JSON schema 定义 + 执行分发。"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from . import analysis
from .data import DataError, MarketData
from .evidence import Evidence, index_passages
from .pdf import ReportReader

MAX_RESULT_CHARS = 12000


def _schema(name: str, description: str, props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": props, "required": required},
        },
    }


_CODE = {"type": "string", "description": "6 位 A 股代码，如 600519"}
_DAYS = {"type": "integer", "description": "回看自然日天数，默认 90", "minimum": 1, "maximum": 730}

TOOL_SCHEMAS = [
    _schema("list_reports", "列出近期券商研报元数据（标题、机构、评级、日期、EPS 预测、report_id），不含正文。",
            {"code": _CODE, "days": _DAYS}, ["code"]),
    _schema("read_report", "读取一份研报的正文节选（按句编号，可在回答中用 [P001] 标注）及原始 PDF 链接。"
            "report_id 来自 list_reports；重复读取同一份研报返回同一批编号。",
            {"code": _CODE, "report_id": {"type": "string"},
             "max_chars": {"type": "integer", "description": "最多返回字数，默认 6000", "minimum": 500, "maximum": 20000}},
            ["code", "report_id"]),
    _schema("get_stock_info", "获取股票基本信息：最新价、市值、行业。", {"code": _CODE}, ["code"]),
    _schema("get_rating_summary", "统计评级分布（按机构最新评级）与各机构评级变化。", {"code": _CODE, "days": _DAYS}, ["code"]),
    _schema("get_eps_consensus", "按年份计算各机构最新 EPS 预测的一致预期：均值、中位数、最高、最低、变异系数。",
            {"code": _CODE, "days": _DAYS}, ["code"]),
    _schema("get_post_report_performance", "每份研报发布后 1/5/20 个交易日的累计涨跌幅（%，前复权）。",
            {"code": _CODE, "days": _DAYS}, ["code"]),
]


def _brief(r: dict[str, Any]) -> dict[str, Any]:
    return {k: r[k] for k in ("report_id", "date", "org", "rating", "title", "forecasts")}


_CITATION = re.compile(r"[\[【（(]\s*(P\d{3,4})\s*[\]】）)]")
_QUOTE = re.compile(r"“([^”]{8,})”")
_QUOTE_SPLIT = re.compile(r"…+|\.{3,}|/")
_SPACE = re.compile(r"\s+")


def _squash(text: str) -> str:
    return _SPACE.sub("", text)


class Toolkit:
    def __init__(self, market: MarketData, reader: ReportReader, today: date | None = None, max_reads: int = 6):
        self.market = market
        self.reader = reader
        self.today = today or date.today()
        self.max_reads = max_reads
        self.reads = 0
        # 本次运行分配的节选编号，供回答引用与事后校验。
        self.passages: dict[str, Evidence] = {}
        self._report_passages: dict[str, list[dict[str, Any]]] = {}

    # --- 工具实现 ---
    def list_reports(self, code: str, days: int = 90) -> list[dict[str, Any]]:
        return [_brief(r) for r in self.market.list_reports(code, days, today=self.today)]

    def read_report(self, code: str, report_id: str, max_chars: int = 6000) -> dict[str, Any]:
        if self.reads >= self.max_reads:
            return {"error": f"本次已读取 {self.max_reads} 份研报，达到上限，请基于已有信息作答"}
        r = self.market.find_report(code, report_id)
        if report_id in self._report_passages:
            return {**_brief(r), "pdf_url": r["pdf_url"], "passages": self._report_passages[report_id],
                    "note": "该研报已读取过，编号与首次读取相同"}
        text = self.reader.read(r["pdf_url"], max_chars=max_chars)
        self.reads += 1
        indexed = index_passages({report_id: {"text": text}})
        start = len(self.passages)
        passages = []
        for offset, passage in enumerate(indexed.values(), start=1):
            passage_id = f"P{start + offset:03d}"
            self.passages[passage_id] = passage
            passages.append({"id": passage_id, "period": passage.period, "text": passage.quote})
        self._report_passages[report_id] = passages
        result = {**_brief(r), "pdf_url": r["pdf_url"], "passages": passages}
        if not passages:
            result["note"] = "正文未形成可引用节选，只能概括，不要标注编号"
        return result

    def citation_check(self, answer: str) -> dict[str, Any]:
        """统计节选编号引用、未分配的编号，以及引号内容是否出现在所引节选中。

        引号比对只去空白后做逐字包含，不判断语义；同一行有多个编号时任一命中即可。
        """
        cited = _CITATION.findall(answer)
        quotes = checked = unmatched = 0
        for line in answer.splitlines():
            ids = [pid for pid in _CITATION.findall(line) if pid in self.passages]
            if not ids:
                continue
            texts = [_squash(self.passages[pid].quote) for pid in ids]
            for quote in _QUOTE.findall(line):
                quotes += 1
                # 省略号拼接和“A/B”式的术语标签不是连续原文，只核对 6 字以上的片段。
                parts = [p for p in _QUOTE_SPLIT.split(quote) if len(_squash(p)) >= 6]
                if not parts:
                    continue
                checked += 1
                if not all(any(_squash(p) in text for text in texts) for p in parts):
                    unmatched += 1
        return {
            "citations": len(cited),
            "unique": len(set(cited)),
            "invalid": sorted({pid for pid in cited if pid not in self.passages}),
            "available": len(self.passages),
            "quotes": quotes,
            "quotes_checked": checked,
            "unmatched_quotes": unmatched,
        }

    def get_stock_info(self, code: str) -> dict[str, Any]:
        return self.market.stock_info(code)

    def get_rating_summary(self, code: str, days: int = 90) -> dict[str, Any]:
        return analysis.rating_summary(self.market.list_reports(code, days, today=self.today))

    def get_eps_consensus(self, code: str, days: int = 90) -> dict[str, Any]:
        return analysis.eps_consensus(self.market.list_reports(code, days, today=self.today))

    def get_post_report_performance(self, code: str, days: int = 90) -> list[dict[str, Any]]:
        reports = self.market.list_reports(code, days, today=self.today)
        prices = self.market.price_history_for_reports(code, reports, self.today)
        return analysis.post_report_performance(reports, prices)

    # --- 分发 ---
    def call(self, name: str, arguments: str | dict[str, Any]) -> str:
        """执行工具并返回字符串结果。所有错误都转为文本返回给模型。"""
        fn = getattr(self, name, None) if name in {s["function"]["name"] for s in TOOL_SCHEMAS} else None
        if fn is None:
            return json.dumps({"error": f"未知工具 {name}"}, ensure_ascii=False)
        try:
            args = json.loads(arguments) if isinstance(arguments, str) else dict(arguments)
            if not isinstance(args, dict):
                raise ValueError("参数必须是 JSON 对象")
            result = fn(**args)
        except DataError as e:
            return json.dumps({"error": str(e)}, ensure_ascii=False)
        except (TypeError, ValueError) as e:
            return json.dumps({"error": f"参数错误：{e}"}, ensure_ascii=False)
        text = json.dumps(result, ensure_ascii=False)
        if len(text) > MAX_RESULT_CHARS:
            text = text[:MAX_RESULT_CHARS] + "…（结果过长已截断，可缩小 days）"
        return text
