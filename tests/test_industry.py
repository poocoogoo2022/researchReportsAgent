from datetime import date

import pytest

from conftest import FakeAk, SAMPLE_ROWS, report_row
from rra.cache import NullCache
from rra.data import DataError, MarketData, board_key
from rra.industry import build_industry

TODAY = date(2026, 11, 23)
WULIANGYE = [
    report_row("2026-11-20", "东吴证券", "买入", 8.1, 8.6, "三季报点评", "H3_E", code="000858", name="五粮液"),
    report_row("2026-11-05", "国信证券", "增持", 7.9, 8.3, "渠道调整", "H3_F", code="000858", name="五粮液"),
]


def make_market(rows=None):
    return MarketData(NullCache(), ak=FakeAk(rows or SAMPLE_ROWS + WULIANGYE))


def test_board_key_strips_sw_suffix():
    assert board_key("白酒Ⅱ") == "白酒"
    assert board_key(" 银行 ") == "银行"


def test_peers_matches_board_and_puts_target_first():
    name, peers = make_market().peers("600519", limit=2)
    assert name == "白酒"
    assert [p["code"] for p in peers] == ["600519", "000858"]
    assert peers[0]["name"] == "贵州茅台"


def test_peers_accepts_explicit_board_name():
    name, peers = make_market().peers("600519", limit=1, board="白酒")
    assert name == "白酒"
    assert [p["code"] for p in peers] == ["600519"]


def test_peers_requires_known_industry():
    class NoIndustry(FakeAk):
        def stock_individual_info_em(self, symbol):
            df = super().stock_individual_info_em(symbol)
            df.loc[df["item"] == "行业", "value"] = ""
            return df

    market = MarketData(NullCache(), ak=NoIndustry())
    with pytest.raises(DataError, match="--industry"):
        market.peers("600519")


def test_peers_accepts_explicit_board_when_industry_missing():
    class NoIndustry(FakeAk):
        def stock_individual_info_em(self, symbol):
            df = super().stock_individual_info_em(symbol)
            df.loc[df["item"] == "行业", "value"] = ""
            return df

    name, peers = MarketData(NullCache(), ak=NoIndustry()).peers("600519", limit=1, board="白酒")
    assert name == "白酒" and [p["code"] for p in peers] == ["600519"]


def test_peers_failure_from_interface_suggests_explicit_list():
    class Limited(FakeAk):
        def stock_board_industry_name_em(self):
            raise RuntimeError("Push2RateLimitError")

    market = MarketData(NullCache(), ak=Limited())
    with pytest.raises(DataError, match="--peers"):
        market.peers("600519")


def test_boards_and_constituents_are_cached(tmp_path):
    class Counting(FakeAk):
        calls = 0

        def stock_board_industry_cons_em(self, symbol):
            type(self).calls += 1
            return super().stock_board_industry_cons_em(symbol)

    from rra.cache import FileCache

    market = MarketData(FileCache(tmp_path), ak=Counting())
    first = market.peers("600519", limit=2)
    second = market.peers("600519", limit=2)
    assert first == second
    assert Counting.calls == 1


def test_peers_failure_suggests_explicit_list():
    class NoBoards(FakeAk):
        def stock_board_industry_name_em(self):
            return super().stock_board_industry_name_em().iloc[0:0]

    market = MarketData(NullCache(), ak=NoBoards())
    with pytest.raises(DataError, match="--peers"):
        market.peers("600519")


def test_build_industry_table_lists_peers_and_coverage():
    text = build_industry(make_market(), "600519", 30, TODAY, limit=2, peers=["600519", "000858"])
    assert "# 指定股票 研报覆盖对比 — 2026-11-23" in text
    assert "样本为指定的 2 只股票" in text
    assert "| 600519 | 贵州茅台 | 2 | 2 | 买入 1 / 增持 1 |" in text
    assert "| 000858 | 五粮液 | 2 | 2 | 买入 1 / 增持 1 |" in text
    assert "覆盖密度：2/2 只股票在窗口内有研报" in text
    assert "各股票评级计数合计：买入 2 / 增持 2" in text
    assert "不同公司 EPS 不可加总" in text


def test_build_industry_marks_stocks_without_reports():
    text = build_industry(make_market(SAMPLE_ROWS), "600519", 30, TODAY,
                          peers=["600519", "000858"])
    assert "| 000858 | - | 0 | — | — | — | — |" in text
    assert "覆盖密度：1/2 只股票在窗口内有研报" in text


def test_build_industry_with_prices_uses_latest_report():
    text = build_industry(make_market(), "600519", 30, TODAY, peers=["600519"], prices=True)
    assert "| 1 日 | 5 日 |" in text
    assert "| 2026-11-19 | 1.75 | 缺数据 |" in text
    assert "腾讯前复权日线" in text


def test_one_stock_failure_does_not_abort_comparison():
    class Flaky(FakeAk):
        def stock_research_report_em(self, symbol):
            if symbol == "000858":
                raise DataError("行情接口限流")
            return super().stock_research_report_em(symbol)

    market = MarketData(NullCache(), ak=Flaky(SAMPLE_ROWS + WULIANGYE))
    text = build_industry(market, "600519", 30, TODAY, peers=["600519", "000858"])
    assert "| 600519 | 贵州茅台 | 2 |" in text
    assert "| 000858 | - | — | — | — | — | — |" in text
    assert "获取失败：000858" in text
    assert "覆盖密度：1/2" in text


def test_price_failure_degrades_to_missing_data():
    market = make_market()

    def boom(*args, **kwargs):
        raise ValueError("缓存损坏")

    market.price_history_for_reports = boom
    text = build_industry(market, "600519", 30, TODAY, peers=["600519"], prices=True)
    assert "| 缺数据 | 缺数据 |" in text


@pytest.mark.parametrize("prices", [False, True])
def test_table_header_width_matches_rows(prices):
    text = build_industry(make_market(), "600519", 30, TODAY, peers=["600519", "000858"], prices=prices)
    lines = [ln for ln in text.splitlines() if ln.startswith("|")]
    headers = lines[0].strip("|").split("|")
    for row in lines[2:]:
        assert len(row.strip("|").split("|")) == len(headers)


def test_build_industry_by_board_uses_market_peers():
    text = build_industry(make_market(), "600519", 30, TODAY, limit=2)
    assert "# 白酒 研报覆盖对比 — 2026-11-23" in text
    assert "样本为白酒按成交额取前 2 只，包含目标股票 600519" in text
