# PapersCrawler

> **学术论文自动追踪与推送系统**

通过 7 个独立的出版社适配器追踪 25 个核心期刊的新文章，用 LLM 判相关、用 MinerU 解析 PDF 全文本，
再按需加载全文，由 LLM 并发生成结构化总结，最终通过静态报告站点推送给研究组。研究领域聚焦
**激光/等离子体/束流物理及束流辐照应用**（加速器方向），可由 `configs/keywords.yaml` 自定义。

报告分为核心推荐 A、方法参考 B 和邻近观察 C；新增邻近方向统一放在 C，
仅收录与组内物理或实验任务有具体联系的研究，聚变不作全领域扩展。
领域配置分别描述核心支持与邻近观察的条件，避免外围参考自动升级。
支持按判断日期重跑指定周的相关性，并保留逐篇变更记录。
公开报告支持手机折叠目录、搜索和分类筛选。

```text
RSS / Crossref → 元数据补全与文章类型筛选 → 标题和摘要初筛
  A/B/C 或低置信度 D → PDF 与全文解析 → 正文终审 → 总结与周报
  抓取或解析失败 → WebUI 复核、补录或重试
```

## 免责声明

本项目是 **Vibe Coding**（AI 辅助编程）的产物，作者并非专业软件开发者。代码设计、
正确性、安全性及可靠性**不作任何保证**，使用前请自行审查评估。

本项目**不提供绕过期刊付费墙的功能**。论文全文（PDF）的获取依赖于使用者所在机构的
网络订阅。爬虫行为请遵守目标网站的 `robots.txt` 和法律法规。

页面抓取默认使用 [Camoufox](https://camoufox.com/)。机构访问权限、页面验证或限流可能影响自动下载。遇到问题时可使用浏览器核对原文，在 WebUI 中补录或上传已取得的 PDF。

## 特性

- **持续追踪**。RSS 与 Crossref 双源发现，OpenAlex 补充元数据。覆盖 APS、AIP、Nature、Science、Optica、Cambridge 和 IOP。
- **人工处理中心**。按 DOI 或出版社复核抓取失败，区分非研究栏目、已录用待发表和访问故障。优先复查已有正式版线索的 APS 论文。记录判定依据，可选留存 HTML，更新规则后离线重放。
- **全文与相关性**。下载前分流待核实出版状态的 APS 论文，优先处理可用来源，临近冷却结束的下载留到本轮收尾，按日控制下载配额，复用通过首尾检查的本地 PDF，支持批量补传 PDF 和单篇重试。初筛和全文终审分开，支持人工审核、重复提交保护和历史重评。
- **周报与发布**。生成带公式的结构化解读、Markdown 和静态报告站点，支持移动端速读和历史报告重建。WebUI 可提示源码更新，展示分阶段进度和七日入库趋势，在手机上筛选论文、补传 PDF，按来源浏览和下载报告。渲染组件不可用时可阅读原文。
- **数据保护**。日跑自动备份数据库和人工补传的 PDF，支持[校验和独立目录恢复](docs/usage.md#数据备份与恢复)。
- **来源质量**。从 WebUI 侧栏按出版社比较 Phase C 和 E2 的访问结果，按 DOI 查询单篇恢复历史。WebUI 补传 PDF 时自动核对 DOI。详见[来源质量](docs/usage.md#来源质量)。
- **运行诊断**。SQLite 记录各阶段状态。WebUI 可按来源查看失败、延期与恢复情况，定时任务可选 ntfy 汇总。

## 快速开始

需要 Python 3.12。推荐先按 [uv 官方文档](https://docs.astral.sh/uv/getting-started/installation/) 安装 `uv`：

```bash
# 1) 创建项目独立环境并安装
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python -m camoufox fetch

# 2) 配置密钥
cp .env.example .env
# 编辑 .env 填入 CROSSREF_MAILTO / MINERU_TOKEN / OPENROUTER_API_KEY
# llm.active_provider 可在 OpenRouter / Command Code / DeepSeek 间切换

# 3) 自定义研究领域（可选，默认聚焦激光/等离子体/束流）
vim configs/keywords.yaml

# 4) 全流程跑一次
.venv/bin/python tools/run_pipeline.py --all                  # 桌面环境
xvfb-run -a .venv/bin/python tools/run_pipeline.py --all      # 无头服务器（Phase C 需要 Xvfb）
```

未安装 `uv` 时，也可以用 `python3.12 -m venv .venv` 创建环境，再执行
`.venv/bin/python -m pip install -r requirements.txt`。

`--all` 会强制执行 A-RSS/A-CR/B/C/E/E2/E3/F/G，即使配置中某阶段被 skip；流水线发生阶段错误时 CLI 返回非零退出码，便于 cron 监控。

如只需查看已有记录，可以直接启动 WebUI。完整流水线会访问外部服务，并可能触发已配置的ntfy 通知。

启动 [WebUI](docs/usage.md#webui) 查看流水线、论文和报告：

```bash
LOG_LEVEL=INFO PYTHONPATH=src .venv/bin/python -m uvicorn src.web.app:app --host 127.0.0.1 --port 8080
```

上面的命令在 [localhost:8080](http://localhost:8080) 启动服务。已部署的实例请使用实际配置的地址。

## 文档

| 需要做什么 | 从哪里开始 |
|---|---|
| 安装、配置、运行与故障排查 | [使用手册](docs/usage.md) |
| 处理失败论文 | [Phase C 人工处理](docs/usage.md#phase-c-人工处理中心) · [PDF 补传](docs/usage.md#pdf-下载失败或需要手动导入) |
| 判断期刊栏目或定位来源异常 | [期刊与来源案例](docs/publisher-cases.md) |
| 理解流水线、[数据库模块](docs/design.md#sqlite-客户端的模块分工)与数据模型 | [架构设计](docs/design.md) |
| 手动发送已有报告 | [可选邮件扩展](extensions/email/README.md) |
| 查看近期改动与验证记录 | [任务记录](docs/tasks.md) · [历史归档](docs/archive/) |

## 技术栈

- **语言/框架**：Python 3 + FastAPI（WebUI）
- **数据库**：SQLite（WAL 模式）
- **抓取**：Camoufox（默认）+ Cloakbrowser（自动回退）
- **PDF 解析**：MinerU API
- **LLM**：可切换 Provider 配置集（OpenAI Chat / Responses / Anthropic Messages）
- **配置**：YAML + `.env`，支持运行参数热重载（[配置说明](docs/usage.md#配置)）
- **报告站点**：Astro + Node.js/npm；通过项目内 Wrangler 和 `.env` 配置上传到 Cloudflare Pages

## 部署

WebUI 可用 [systemd 用户服务](deploy/systemd/paperscrawler-web.service) 常驻，日常抓取和每周发布由独立任务调度。参见 [WebUI 运维](docs/usage.md#systemd-管理-webui)、[CLI 与调度](docs/usage.md#cli-与调度)和[公开报告站点](docs/usage.md#公开-astro-报告站点)。

## 测试

提交前可在临时目录使用仓库示例配置完成[离线质量检查](docs/usage.md#代码检查)。GitHub Actions 使用同一入口，并额外运行 Chromium 回归。

```bash
.venv/bin/python tools/check_quality.py              # Ruff、核心测试和覆盖率
.venv/bin/python tools/check_quality.py --browser    # 另需安装 Chromium
bash tests/real/run_all.sh                            # T3 真实 API 集成测试（需 .env）
```

覆盖率默认统计 `src/`，不触发真实浏览器、LLM 或 PDF 服务；`.coveragerc` 当前以
80%（含分支）作为可执行门槛。真实 API 测试会消耗配额，通常只在离线测试通过后运行。

## License

[MIT License](./LICENSE) © 2026 czm.
