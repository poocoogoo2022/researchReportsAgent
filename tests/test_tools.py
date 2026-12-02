import json
from datetime import date

from rra.cache import NullCache
from rra.data import MarketData
from rra.pdf import ReportReader
from rra.tools import TOOL_SCHEMAS, Toolkit


def make_toolkit(fake_ak, max_reads=6):
    reader = ReportReader(NullCache(), downloader=lambda u: b"")
    reader.full_text = lambda url: "正文内容：直销占比提升，渠道结构优化。"
    return Toolkit(MarketData(NullCache(), ak=fake_ak), reader, today=date(2026, 11, 23), max_reads=max_reads)


def test_schemas_match_methods(fake_ak):
    tk = make_toolkit(fake_ak)
    for s in TOOL_SCHEMAS:
        assert callable(getattr(tk, s["function"]["name"]))


def test_list_and_read(fake_ak):
    tk = make_toolkit(fake_ak)
    reports = json.loads(tk.call("list_reports", '{"code": "600519", "days": 30}'))
    assert [r["report_id"] for r in reports] == ["H3_A_1", "H3_B_1"]
    got = json.loads(tk.call("read_report", {"code": "600519", "report_id": "H3_A_1"}))
    assert got["pdf_url"] == "https://pdf.dfcfw.com/pdf/H3_A_1.pdf?1.pdf"
    assert got["passages"] == [{"id": "P001", "period": None, "text": "正文内容：直销占比提升，渠道结构优化。"}]


def test_passage_ids_continue_across_reports_and_repeat_reads(fake_ak):
    tk = make_toolkit(fake_ak)
    first = json.loads(tk.call("read_report", {"code": "600519", "report_id": "H3_A_1"}))
    second = json.loads(tk.call("read_report", {"code": "600519", "report_id": "H3_B_1"}))
    again = json.loads(tk.call("read_report", {"code": "600519", "report_id": "H3_A_1"}))
    assert [p["id"] for p in first["passages"]] == ["P001"]
    assert [p["id"] for p in second["passages"]] == ["P002"]
    assert again["passages"] == first["passages"] and "编号与首次读取相同" in again["note"]
    assert tk.reads == 2


def test_citation_check_finds_unassigned_ids(fake_ak):
    tk = make_toolkit(fake_ak)
    tk.call("read_report", {"code": "600519", "report_id": "H3_A_1"})
    check = tk.citation_check("结论一 [P001]，结论二（P001），结论三 [P099]。")
    assert check == {"citations": 3, "unique": 2, "invalid": ["P099"], "available": 1,
                     "quotes": 0, "quotes_checked": 0, "unmatched_quotes": 0}


def test_read_limit(fake_ak):
    tk = make_toolkit(fake_ak, max_reads=1)
    tk.call("read_report", {"code": "600519", "report_id": "H3_A_1"})
    assert "上限" in tk.call("read_report", {"code": "600519", "report_id": "H3_B_1"})


def test_errors_returned_as_text(fake_ak):
    tk = make_toolkit(fake_ak)
    assert "未知工具" in tk.call("rm_rf", "{}")
    assert "参数错误" in tk.call("list_reports", "not json")
    assert "参数错误" in tk.call("list_reports", '{"symbol": "600519"}')
    assert "无效" in tk.call("get_stock_info", '{"code": "abc"}')
    assert "找不到" in tk.call("read_report", '{"code": "600519", "report_id": "zzz"}')


def test_citation_check_compares_quoted_text(fake_ak):
    tk = make_toolkit(fake_ak)
    tk.call("read_report", {"code": "600519", "report_id": "H3_A_1"})
    answer = "原文“正文内容：直销占比提升” [P001]，另一处“编造的内容在这里” [P001]。"
    check = tk.citation_check(answer)
    assert (check["quotes"], check["quotes_checked"], check["unmatched_quotes"]) == (2, 2, 1)
    # 省略号拼接与术语标签没有连续原文，不计入可核对数。
    abbreviated = tk.citation_check("“税金…费用率下行” [P001]，“直销占比/市场份额” [P001]。")
    assert (abbreviated["quotes"], abbreviated["quotes_checked"], abbreviated["unmatched_quotes"]) == (2, 0, 0)


def test_performance_and_consensus(fake_ak):
    tk = make_toolkit(fake_ak)
    perf = json.loads(tk.call("get_post_report_performance", '{"code": "600519", "days": 30}'))
    assert perf[0]["report_id"] == "H3_A_1"
    assert perf[0]["ret_1d"] == round((1485.75 / 1460.21 - 1) * 100, 2)
    cons = json.loads(tk.call("get_eps_consensus", '{"code": "600519"}'))
    assert cons["2026"]["n"] == 2
