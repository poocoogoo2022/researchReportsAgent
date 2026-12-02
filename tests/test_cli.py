import json
from datetime import date

import openai
import pytest

# OpenAI SDK 3 uses httpx2, while SDK 1 and 2 use httpx.
if int(openai.__version__.split(".")[0]) >= 3:
    import httpx2 as httpx
else:
    import httpx

from rra import cli
from rra.cache import NullCache
from rra.data import DataError, MarketData
from rra.pdf import ReportReader


def test_reports_command(fake_ak, capsys, monkeypatch):
    market = MarketData(NullCache(), ak=fake_ak)
    monkeypatch.setattr(market, "list_reports", lambda code, days: market.all_reports(code))
    cli.cmd_reports(market, "600519", 365)
    out = capsys.readouterr().out
    assert "贵州茅台(600519)" in out
    assert "中邮证券 上调：增持 → 买入" in out
    assert "2026: 均值" in out


@pytest.mark.parametrize("dotenv", [None, "RRA_API_KEY=sk-xxxxxxxxxxxxxxxxxxxxxxxx\n"])
def test_digest_requires_real_api_key(monkeypatch, tmp_path, capsys, dotenv):
    monkeypatch.delenv("RRA_API_KEY", raising=False)
    monkeypatch.setenv("RRA_CACHE_DIR", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    if dotenv is not None:
        (tmp_path / ".env").write_text(dotenv, encoding="utf-8")
    assert cli.main(["digest", "600519"]) == 2
    assert "RRA_API_KEY" in capsys.readouterr().err
    # load_dotenv writes to os.environ; remove the value it loaded in this test.
    monkeypatch.delenv("RRA_API_KEY", raising=False)


@pytest.fixture
def model_transport(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RRA_API_KEY", "test-key")
    monkeypatch.setenv("RRA_BASE_URL", "https://model.example.test")
    monkeypatch.setenv("RRA_MODEL", "test-model")
    monkeypatch.setenv("RRA_CACHE_DIR", str(tmp_path / "cache"))
    actual_openai = openai.OpenAI

    def install(handler):
        http = httpx.Client(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(openai, "OpenAI", lambda **kwargs: actual_openai(http_client=http, **kwargs))
        return http

    return install


def completion(message):
    return httpx.Response(200, json={
        "id": "test-response", "object": "chat.completion", "created": 1, "model": "test-model",
        "choices": [{"index": 0, "message": message,
                     "finish_reason": "tool_calls" if message.get("tool_calls") else "stop"}],
    })


@pytest.fixture
def digest_data(fake_ak, monkeypatch):
    market = MarketData(NullCache(), ak=fake_ak)
    monkeypatch.setattr(cli, "MarketData", lambda cache: market)
    monkeypatch.setattr(ReportReader, "full_text", lambda self, url: "研报正文节选：直销增长。")

    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 11, 23)

    monkeypatch.setattr(cli, "date", FixedDate)
    return market


def test_industry_runs_without_api_key(fake_ak, monkeypatch, capsys):
    market = MarketData(NullCache(), ak=fake_ak)
    monkeypatch.setattr(cli, "MarketData", lambda cache: market)
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)
    monkeypatch.delenv("RRA_API_KEY", raising=False)

    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 11, 23)

    monkeypatch.setattr(cli, "date", FixedDate)
    assert cli.main(["industry", "600519", "--days", "30", "--peers", "600519,000858", "--prices"]) == 0
    out = capsys.readouterr().out
    assert "# 指定股票 研报覆盖对比 — 2026-11-23" in out
    assert "| 1 日 | 5 日 |" in out and "| 2026-11-19 | 1.75 | 缺数据 |" in out
    assert "| 600519 | 贵州茅台 | 2 | 2 |" in out
    assert "| 000858 | - | 0 | — |" in out


def test_industry_peers_are_normalized_and_deduplicated():
    args = cli.build_parser().parse_args(["industry", "600519", "--peers", "sh600519,600519,000858"])
    assert args.peers == ["600519", "000858"]


def test_industry_saves_output_file(fake_ak, monkeypatch, tmp_path, capsys):
    market = MarketData(NullCache(), ak=fake_ak)
    monkeypatch.setattr(cli, "MarketData", lambda cache: market)
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)

    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 11, 23)

    monkeypatch.setattr(cli, "date", FixedDate)
    output = tmp_path / "industry.md"
    assert cli.main(["industry", "600519", "--days", "30", "--peers", "600519", "-o", str(output)]) == 0
    assert output.read_text(encoding="utf-8").startswith("# 指定股票 研报覆盖对比")
    assert "已保存到" in capsys.readouterr().err


@pytest.mark.parametrize("flag, value", [("--peers", "abc"), ("--peers", "600519,abc"),
                                         ("--limit", "0"), ("--limit", "51")])
def test_industry_rejects_invalid_arguments(flag, value, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.build_parser().parse_args(["industry", "600519", flag, value])
    assert exc.value.code == 2
    assert flag in capsys.readouterr().err


def test_ask_still_executes_model_tools(model_transport, digest_data, capsys):
    calls = []
    question = "最近机构怎样看盈利？"
    answer = "# 模拟解读\n中邮证券（2026-11-19）发布研报。"

    def handler(request):
        assert request.url.path == "/chat/completions"
        body = json.loads(request.content)
        calls.append(body)
        assert body["model"] == "test-model"
        assert any(t["function"]["name"] == "list_reports" for t in body["tools"])
        if len(calls) == 1:
            assert question in body["messages"][-1]["content"]
            return completion({"role": "assistant", "tool_calls": [{
                "id": "call_1", "type": "function", "function": {
                    "name": "list_reports", "arguments": '{"code":"600519","days":30}',
                },
            }]})
        message = body["messages"][-1]
        assert message["role"] == "tool" and message["tool_call_id"] == "call_1"
        assert [r["org"] for r in json.loads(message["content"])] == ["中邮证券", "太平洋"]
        return completion({"role": "assistant", "content": answer})

    with model_transport(handler):
        assert cli.main(["ask", "600519", question, "--days", "30", "-q"]) == 0
    captured = capsys.readouterr()
    assert len(calls) == 2
    assert captured.out == answer + "\n"
    assert not captured.err


def test_ask_reports_citation_check(model_transport, digest_data, capsys):
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        if len(calls) == 1:
            return completion({"role": "assistant", "tool_calls": [{
                "id": "call_1", "type": "function", "function": {
                    "name": "read_report", "arguments": '{"code":"600519","report_id":"H3_A_1"}',
                },
            }]})
        message = body["messages"][-1]
        assert message["role"] == "tool" and "P001" in message["content"]
        return completion({"role": "assistant", "content": "结论 [P001]，另一处 [P999]。"})

    with model_transport(handler):
        assert cli.main(["ask", "600519", "问题", "--days", "30"]) == 0
    captured = capsys.readouterr()
    assert "结论 [P001]，另一处 [P999]。" in captured.out
    assert "引文校验：2 处编号引用（2 个），1 个无法定位：P999" in captured.err


def test_digest_renders_its_own_tables_and_resolves_citations(model_transport, digest_data, tmp_path, capsys):
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        assert "tools" not in body
        payload = json.loads(body["messages"][-1]["content"])
        [excerpt] = payload["reports"]
        assert payload["comparisons"] == []
        assert excerpt["org"] == "中邮证券"
        [passage] = excerpt["passages"]
        assert passage == {"id": "P001", "period": None, "year_inferred": False, "text": "研报正文节选：直销增长。"}
        assert "forecasts" not in excerpt and "pdf_url" not in excerpt
        source = "P001"
        findings = {"themes": [
            {"text": "直销增长。", "sources": [source]},
            {"text": "未读报告的结论", "sources": ["P999"]},
            {"text": "杜撰链接：https://example.test", "sources": [source]},
            {"text": "无引用的结论", "sources": []},
        ], "differences": [], "risks": []}
        return completion({"role": "assistant", "content": json.dumps(findings)})

    output = tmp_path / "reports" / "out.md"
    with model_transport(handler):
        assert cli.main(["digest", "600519", "--days", "30", "--max-reads", "1", "-o", str(output)]) == 0
    assert len(calls) == 1
    captured = capsys.readouterr()
    out = captured.out
    assert "核心逻辑：保留 1/4" in captured.err
    assert "引文编号无法定位 1" in captured.err and "来源不足 1" in captured.err
    assert "要点含外部链接 1" in captured.err
    assert "example.test" not in captured.err and "研报正文节选" not in captured.err
    assert output.read_text(encoding="utf-8") == out
    assert "区间内有 2 家机构发布 2 份研报" in out
    assert "| 买入 | 1 |" in out and "| 增持 | 1 |" in out
    assert "| 2026 | 2 | 66.95 |" in out
    assert "| 中邮证券 | 2026-11-19 | 1.75 | 缺数据 | 缺数据 |" in out
    assert "## 正文数值对照（程序提取）" in out and "本次未提取到同期间" in out
    assert "- 直销增长。" in out
    assert "[中邮证券（2026-11-19）](https://pdf.dfcfw.com/pdf/H3_A_1.pdf?1.pdf)（报告期：未识别）：「研报正文节选：直销增长。」" in out
    assert "未读报告的结论" not in out and "无引用的结论" not in out and "example.test" not in out


def test_digest_renders_program_metric_comparison(model_transport, digest_data, monkeypatch, capsys):
    texts = {
        "https://pdf.dfcfw.com/pdf/H3_A_1.pdf?1.pdf": "26Q3 归母净利率 48.7%，经营平稳。",
        "https://pdf.dfcfw.com/pdf/H3_B_1.pdf?1.pdf": "26Q3 归母净利率约 49.55%，较上年同期基本持平。",
    }
    monkeypatch.setattr(ReportReader, "full_text", lambda self, url: texts[url])

    seen = {}

    def handler(request):
        seen.update(json.loads(json.loads(request.content)["messages"][-1]["content"]))
        return completion({"role": "assistant", "content": json.dumps({"themes": [], "differences": [], "risks": []})})

    with model_transport(handler):
        assert cli.main(["digest", "600519", "--days", "30", "--max-reads", "2"]) == 0
    [comparison] = seen["comparisons"]
    assert comparison["period"] == "2026Q3" and comparison["metric"] == "归母净利率"
    assert comparison["values"] == [
        {"org": "太平洋", "value": 49.55, "source": "P002"},
        {"org": "中邮证券", "value": 48.7, "source": "P001"},
    ]
    captured = capsys.readouterr()
    assert "| 2026Q3 | 归母净利率 | 太平洋 | 49.55% |" in captured.out
    assert "| 2026Q3 | 归母净利率 | 中邮证券 | 48.7% |" in captured.out
    assert "来源：[中邮证券（2026-11-19）](https://pdf.dfcfw.com/pdf/H3_A_1.pdf?1.pdf) · [太平洋（2026-11-13）](https://pdf.dfcfw.com/pdf/H3_B_1.pdf?1.pdf)" in captured.out
    assert "正文数值：1 组同期间指标相对差超过 1%" in captured.err


def test_digest_stats_only_without_key_or_prices(digest_data, monkeypatch, capsys):
    monkeypatch.delenv("RRA_API_KEY", raising=False)
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)

    def no_prices(*args, **kwargs):
        raise DataError("行情限流")

    def unexpected_call(*args, **kwargs):
        pytest.fail("纯统计不应读取 PDF 或构建模型客户端")

    monkeypatch.setattr(digest_data, "price_history", no_prices)
    monkeypatch.setattr(ReportReader, "full_text", unexpected_call)
    monkeypatch.setattr(openai, "OpenAI", unexpected_call)
    assert cli.main(["digest", "600519", "--days", "30", "--max-reads", "0"]) == 0
    out = capsys.readouterr().out
    assert "66.95" in out and "日线行情暂不可用" in out
    assert "本次只生成统计，未读取研报正文" in out


def test_digest_no_pdf_does_not_call_model(digest_data, model_transport, monkeypatch, capsys):
    attempts = []

    def no_pdf(self, url):
        attempts.append(url)
        raise DataError("扫描件")

    def unexpected_call(request):
        pytest.fail("没有可用正文时不应调用模型")

    monkeypatch.setattr(ReportReader, "full_text", no_pdf)
    with model_transport(unexpected_call):
        assert cli.main(["digest", "600519", "--days", "30", "--max-reads", "1"]) == 0
    assert len(attempts) == 1
    captured = capsys.readouterr()
    assert "未能读取可用的研报正文" in captured.out
    assert "跳过正文：中邮证券（2026-11-19）扫描件" in captured.err


def test_digest_logs_reports_without_quotable_passages(digest_data, model_transport, monkeypatch, capsys):
    monkeypatch.setattr(ReportReader, "full_text", lambda self, url: "收" * 600)

    def unexpected_call(request):
        pytest.fail("没有合格节选时不应调用模型")

    with model_transport(unexpected_call):
        assert cli.main(["digest", "600519", "--days", "30", "--max-reads", "1"]) == 0
    captured = capsys.readouterr()
    assert "无合格节选：中邮证券（2026-11-19）" in captured.err
    assert "未能读取可用的研报正文" in captured.out


def test_digest_empty_window_does_not_fetch_prices_or_call_model(digest_data, model_transport, monkeypatch, capsys):
    def unexpected_call(*args, **kwargs):
        pytest.fail("区间无研报时不应查行情、读 PDF 或调用模型")

    monkeypatch.setattr(digest_data, "price_history", unexpected_call)
    monkeypatch.setattr(ReportReader, "full_text", unexpected_call)
    with model_transport(unexpected_call):
        assert cli.main(["digest", "600519", "--days", "1"]) == 0
    assert "区间内没有可用研报" in capsys.readouterr().out


@pytest.mark.parametrize("flag, value", [("--days", "0"), ("--days", "731"), ("--max-reads", "-1"), ("--max-reads", "21")])
def test_digest_rejects_out_of_range_arguments(flag, value, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.build_parser().parse_args(["digest", "600519", flag, value])
    assert exc.value.code == 2
    assert flag in capsys.readouterr().err


@pytest.mark.parametrize("status, expected", [(401, "鉴权失败"), (402, "HTTP 402"), (200, "未返回正文"), (201, "正文结构不符合要求")])
def test_digest_does_not_write_output_on_model_failure(status, expected, model_transport, digest_data, tmp_path, capsys):
    def handler(request):
        if status == 200:
            return completion({"role": "assistant", "content": " "})
        if status == 201:
            return completion({"role": "assistant", "content": '{"themes": [], "statistics": "伪造表格"}'})
        return httpx.Response(status, json={"error": {"message": "provider error details"}})

    output = tmp_path / "out.md"
    output.write_text("旧报告", encoding="utf-8")
    with model_transport(handler):
        assert cli.main(["digest", "600519", "-o", str(output)]) == 1
    captured = capsys.readouterr()
    assert expected in captured.err
    assert "provider error details" not in captured.err
    assert not captured.out
    assert output.read_text(encoding="utf-8") == "旧报告"
