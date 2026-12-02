# researchReportsAgent 研报解读 Agent

输入一只 A 股代码，agent 通过 akshare 拉取近期券商研报，阅读 PDF 正文，结合行情和盈利预测，生成一份研报解读：评级分布与变化、EPS 一致预期与分歧、核心逻辑、风险提示、研报发布后股价表现。也支持针对研报自由提问。

> 内容由 AI 基于公开券商研报生成，不构成投资建议。

## 安装

需要 Python 3.11+。

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
source .venv/bin/activate
```

`reports` 和 `digest --max-reads 0` 不需要 API Key。要生成正文归纳或使用 `ask`，请在项目根目录将 `.env.example` 复制为 `.env`（如果已有 `.env`，直接编辑），把 `RRA_API_KEY` 替换为真实的 Key。不要把 Key 粘贴到聊天或提交到 Git。

LLM 使用 OpenAI 兼容接口，默认 DeepSeek（`deepseek-chat`）。改 `RRA_BASE_URL` 和 `RRA_MODEL` 可以换成其他支持 tool calling 的兼容服务。

## 用法

```bash
# 研报列表 + 评级统计 + EPS 一致预期（不调用 LLM，不需要 API Key）
rra reports 600519 --days 30

# 生成完整解读，保存为 Markdown
rra digest 600519 --days 60 -o reports/600519.md

# 只生成统计 Markdown，不读取正文、不调用模型
rra digest 600519 --days 60 --max-reads 0 -o reports/600519-stats.md

# 自由提问
rra ask 600519 "各家对直销渠道占比的判断有什么不同？"

# 同行业多股研报覆盖对比（不调用 LLM）；省略 --peers 时自动按行业板块取成分股
rra industry 600519 --days 30 --peers 000858,000568,000596,600809,603369,002304 -o reports/baijiu.md

# 附带最新研报后 1/5 日涨跌幅（腾讯前复权日线）
rra industry 600519 --days 30 --peers 000858,000568,000596,600809,603369,002304 --prices
```

`industry` 的 `--peers` 是必留的兜底：东财板块接口限流或板块名匹配失败时直接指定股票列表。

`--max-reads` 控制正文读取上限（默认 6，prompt 约 3–9k tokens；延长 `--days` 不会自动多读）；`ask --max-steps` 控制问答的工具调用轮数（默认 12）。`digest` 使用固定流程，不再需要 `--max-steps`。

示例：[研报清单与统计](examples/reports-600519.txt) · [贵州茅台研报解读（真实 DeepSeek 输出的校订节选）](examples/digest-600519.md)。两个示例是 2026-11-23、30 天窗口的快照，正文段落经人工校订；实际运行结果以当天数据为准。

一次完整演示（`reports` → `digest` → `ask` → `industry`）的真实输出存档在 [examples/demo-2026-12-02](examples/demo-2026-12-02/)，含各命令的 stderr 诊断。

## 架构

```
CLI
├─ reports → data.py + analysis.py → 列表与统计
├─ digest  → digest.py → 固定统计表 + 程序提取的正文数值对照 + 带出处的正文归纳 → Markdown
│                          └─ 有可读正文时，一次模型调用，不开放工具
├─ ask     → agent.py + tools.py ↔ LLM → 自由问答
└─ industry → industry.py → 同行业多股覆盖对比（纯统计，不调用 LLM）

共享模块：data.py（akshare）、analysis.py（纯计算）、pdf.py（正文抽取）、cache.py（文件缓存）、
evidence.py（报告期与引文校验）、metrics.py（同期间指标对照）
```

设计要点：

- `digest` 的评级、EPS 和涨跌幅表由程序直接生成。程序给正文节选编号并识别报告期，模型只引用编号。报告从对应节选填入机构、列表日期、PDF 链接、原文和报告期；分歧要求至少两家机构的引文有相同且明确的报告期，不把单季与累计作为同口径分歧。
- 句中缺年份时，只有同篇其他节选的季度／累计期间都在同一年，才借用该年份，并标注“年份据同篇推定”；推定年份不用于分歧。“较／比 + 期间”的比较基准和“其中……单季”的混排句不判定报告期。
- 正文中同一报告期、同一指标名称的百分比数值由程序提取，不同机构相对差超过 1% 时列入“正文数值对照”并附 PDF 来源。指标名称保留原文前缀（如“归母”“汽车业务”），程序仍不核验口径。这些数值同时传给模型，模型只解释差异、不重算数值。
- 默认在 stderr 按核心逻辑、分歧和风险汇总要点保留数与过滤原因，不打印模型正文或引文；`-q` 关闭这些过程日志。
- 报告期无法识别的引用可以用于主题或风险，但不用于分歧。要点自述“口径不同／差异／不一致”时不会进入分歧栏。引文和报告期校验不等于对结论、指标定义或计算口径的语义核验（例如整体毛利率与汽车业务毛利率）。
- `digest` 在行情或正文不可用时标明缺项；扫描件、文字层乱码（同一字符大量重复）、可读但没有合格句子的研报会被跳过，stderr 记录机构和原因。模型请求失败或返回无效结构时不会覆盖已有报告。
- `ask` 保留工具调用循环，工具错误作为结果交回模型处理，达到轮数上限后要求模型基于已有信息作答。读取的正文按句编号，回答中的 `[P001]` 可在本次运行内校验；无法定位的编号、以及引号内容未在所引节选中找到的情况都会在 stderr 列出。
- `industry` 只做程序统计：按行业板块取成交额前 N 只（`--peers` 兜底），列出每只股票的研报数、覆盖机构、评级分布与 FY1 EPS 均值。不同公司 EPS 不可加总，不做行业均值；成分股结果缓存 24 小时。
- 成本控制：正文截断、限制读取篇数、缓存 PDF 正文。

## 数据源

| 用途 | akshare 接口 |
|------|-------------|
| 个股研报 | `stock_research_report_em` |
| 基本信息 | `stock_individual_info_em` |
| 日线行情 | `stock_zh_a_hist_em`，备用 `stock_zh_a_hist_tx` |
| 研报正文 | 东财 PDF（`pdf.dfcfw.com`） |

东财行情接口请求过多会临时限流，期间行情自动改用腾讯日线。

## 测试

```bash
.venv/bin/pytest            # 离线测试，不需要网络和 API Key
.venv/bin/pytest -m network # 访问真实 akshare 接口
```

## License

MIT
