# 使用手册

> 本文面向实际使用者。架构细节见 [`docs/design.md`](design.md)，历史记录见 [`docs/archive/`](archive/)。

## 常用入口

| 当前问题 | 操作 |
|---|---|
| 想知道这一轮哪里失败 | [长期运行历史](#长期运行历史) → WebUI「抓取错误」(`/source-errors`) 按阶段、DOI 定位 |
| 论文缺摘要，或栏目明显不对 | [Phase C 人工处理中心](#phase-c-人工处理中心) → [期刊判断案例](publisher-cases.md) |
| 已经留了 HTML，想试新规则 | 人工补录 → 重新解析最近留存的 HTML → 核对预览 → 保存补录 |
| PDF 失败或延期，有手动下载的文件 | [E2 补传与复用](#pdf-下载失败或需要手动导入) |
| 需要重新评估研究相关性 | [近期重评与报告刷新](#近期相关性重评与报告刷新) |

## 目录

- [安装与首次运行](#安装与首次运行)
- [CLI 与调度](#cli-与调度)
- [WebUI](#webui)
- [典型工作流](#典型工作流)
- [关键词管理与效果评估](#关键词管理与效果评估)
- [配置](#配置)
- [工具索引](#工具索引)
- [输出与数据](#输出与数据)
- [测试与故障排查](#测试与故障排查)

## 安装与首次运行

需要 Python 3.12。推荐先按 [uv 官方安装说明](https://docs.astral.sh/uv/getting-started/installation/) 安装 `uv`，再执行：

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
cp .env.example .env

# 编辑 .env，至少填写：
# CROSSREF_MAILTO / MINERU_TOKEN / 当前 active_provider 对应的 API Key
vim configs/keywords.yaml

# 桌面环境
.venv/bin/python tools/run_pipeline.py --all

# 无头服务器（Phase C 需要显示器）
xvfb-run -a .venv/bin/python tools/run_pipeline.py --all
```

如果不使用 `uv`，可通过 Python 标准库创建同一路径的虚拟环境：

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m camoufox fetch
```

报告默认写入 `data/reports/auto/`。如果只想查看执行计划，增加 `--dry-run`；dry-run 不重置数据库、不运行阶段、不发送 ntfy。

## CLI 与调度

### 推荐入口

`.venv/bin/python tools/run_pipeline.py` 是统一入口：

| 参数 | 阶段 | 说明 |
|---|---|---|
| `--daily` | A-RSS/A-CR/B/C/E/E2/E3/F | 日常发现、抓取、全文判断和总结 |
| `--weekly` | G | 报告生成 |
| `--all` | A-RSS/A-CR/B/C/E/E2/E3/F/G | 忽略 `skip_phases` 全流程执行 |
| `--phases A,B,C` | 指定阶段 | 只运行列出的阶段 |

不传模式时等效于 `--all`。`--all` 会临时覆盖阶段 skip flag，执行所有阶段；发生阶段错误或初始化错误时返回退出码 1，成功返回 0。旧的 `src/main.py` 仅保留兼容用途；生产调度统一使用此入口。

### 常用参数

| 参数 | 作用 |
|---|---|
| `--dry-run` | 只显示计划 |
| `--reset-publisher` / `--no-reset-publisher` | 是否自动重置 Publisher failed |
| `--retry-bot-blocks` | 绕过 Bot Manager/验证码失败的冷却和隔离，强制重试 |
| `--reset-mineru` / `--no-reset-mineru` | 是否自动重置 MinerU failed/skipped |
| `--reset-relevance` / `--no-reset-relevance` | 是否自动重置 E/E3 failed |
| `--log-level LEVEL` | DEBUG/INFO/WARNING/ERROR |

### 阶段开关

在 `configs/settings.yaml` 中设置：

```yaml
skip_phases:
  A_RSS: false
  A_CR: false
  B: false
  C: false
  E: false
  E2: false
  E3: false
  F: false
  G: false
```

`--daily` 和 `--weekly` 遵守这些开关；`--all` 忽略它们。每阶段处理上限由 `pipeline.max_papers_per_phase` 控制，按整个阶段计算而不是按 Publisher 重置，0 表示不限制。

### Crossref 发现回溯

Phase A-CR 只在本轮已查询的全部期刊处理成功后更新 `data/state/last_run.json`。期刊返回零篇也算查询成功。部分失败时保留原有回溯起点，首次运行失败时记录本轮查询的起始日期。下次运行仍遵守 `crossref_lookback_days_max` 的上限。

### OpenAlex 元数据补全

Phase B 遇到单篇 OpenAlex 元数据格式错误时，会在该 DOI 下记录失败并继续处理其他论文。

Phase B 对 CrossRef 请求失败，或标题、作者、日期、摘要任一关键字段缺失的 DOI 使用 OpenAlex singleton 查询。
查询不下载 OpenAlex 托管 PDF；只合并缺失字段，并将外部 OA 地址作为全文候选。默认最多 4
并发、8 requests/s。OpenAlex 的 429 会暂停已排队请求，并由 Phase B 与 E2 共享冷却；临时 5xx 按配置退避。可在 `configs/settings.yaml` 调整 `openalex.enabled`、
`max_concurrency`、`requests_per_second`、`timeout_seconds`、`max_attempts` 和
`backoff_max_seconds`；可选的 `OPENALEX_API_KEY` 放在 `.env`。CrossRef/OpenAlex 任何一个
已有有效摘要时，Phase C 通常跳过 Publisher 页面。E2 可独立补查缺少直接开放 PDF 的 DOI。开放候选使用独立公开传输，出版社来源继续使用原有的专属路由。
CrossRef 的空字段不会覆盖 RSS 已有值；OpenAlex 同样只填补仍为空的字段。

### Cron

```cron
0 2 * * * cd /path/to/PapersCrawler && ./run_daily.sh >> /var/log/paperscrawler-daily.log 2>&1
0 20 * * 7 cd /path/to/PapersCrawler && ./run_weekly.sh >> /var/log/paperscrawler-weekly.log 2>&1
```

服务器建议使用 `Asia/Shanghai` 时区。包装脚本已经设置项目目录、PYTHONPATH 和 cron 所需的 PATH，默认调用仓库内 `.venv/bin/python`；可用 `PAPERSCRAWLER_PYTHON=/path/to/python` 覆盖。

### 数据备份与恢复

`tools/run_pipeline.py --daily` 和调用它的 `run_daily.sh` 在自动重置前备份现有的 `data/papers.db` 和标记为人工补传的 `mineru_output/<论文目录>/paper.pdf`。初次运行尚未建库时跳过。周跑、全量、指定阶段和 `--dry-run` 不会自动备份。

- 默认目录为 `data/backups/`。可在 `.env` 或进程环境设置 `PAPERSCRAWLER_BACKUP_DIR`，推荐使用独立磁盘上的私有绝对路径。目标文件系统需支持同一目录内的硬链接。归档未加密，可能包含审核备注、订阅者信息、HTML 样本和受访问限制的论文，请勿公开。默认同盘备份无法应对整盘故障。
- 自动文件为 `daily-YYYY-MM-DD.zip`。日期取服务器本地时间。同一天再次日跑会校验并复用当天首份备份。每次成功发布新日备份后，保留最近 7 个备份日以及更早的 4 个有备份的 ISO 周各自最后一份。手动备份 `manual-*.zip` 不自动清理。
- 数据库包含人工判定、历史审核、留存样本和流水线记录。仅打包 `mineru_pdf_manual=1` 的 PDF。自动下载的 PDF、MinerU 的 Markdown 和图片、报告文件、配置、密钥、浏览器会话和日志需另行保存。跨机恢复时，仅有数据库和人工 PDF 无法还原完整全文阅读环境。

从项目根目录运行以下命令。手动创建会输出归档的绝对路径。`--backup-dir` 仅覆盖这一次创建的存放位置。

```bash
archive="$(.venv/bin/python tools/backup_data.py create)"
.venv/bin/python tools/backup_data.py verify "$archive"
.venv/bin/python tools/backup_data.py restore "$archive" ./data/restored-check
# 也可以为单次手动备份指定其他位置
.venv/bin/python tools/backup_data.py create --backup-dir /path/to/private/backups
```

`verify` 在系统临时目录完整解包校验，`restore` 在目标父目录执行相同校验。目标父目录应存在，目标目录本身必须不存在。只恢复可信归档。成功后目录中有 `papers.db` 和归档内的人工 PDF，不会切换线上服务。演练时核对记录数、近期审核和 PDF 文件，再决定是否切换。

正式恢复前暂停 cron、WebUI 和其他数据库写入者，另存现有数据目录。将旧数据库及同名 `-wal`、`-shm` 文件作为一组隔离，避免旧 WAL 与恢复的数据库混用。将已校验的数据库放回 `data/papers.db`，按 DOI 目录核对并合并恢复出的 PDF，保留原有的其他 MinerU 产物。重新启动服务后确认仪表盘和审核记录，再恢复定时任务。

备份时需同时容纳 SQLite 快照、ZIP 和校验用的解包副本。若缺少人工 PDF、校验失败或存储空间不足，检查日志中的 `Daily backup failed`。未通过校验的归档不会发布或触发轮换。日跑会继续执行，CLI 最终返回非零值。运行历史展示流水线自身结果，排查备份请查看 CLI 日志。若当天归档损坏，先将它移到单独目录留查，修复后可用 `create` 立即生成新的手动备份。

### 长期运行历史

新运行的阶段诊断会记录发现失败的期刊、Crossref 与 OpenAlex 各自的错误分类、PDF 下载与 MinerU 解析的失败操作、延期原因、可选报告导出异常。运行历史保留分类与计数，原始报错请按时间查当天日志。诊断和最终失败可能指向同一问题，不要相加。旧运行保留原汇总，可用 `tools/run_history.py --json` 查看已有字段。

每天的明细日志用于定位问题。运行完成后，内部 Dashboard 的「运行历史」与本地 CLI 可按日期、模式查询长期汇总。Dashboard 默认显示最近 30 天，展开记录可查看各阶段耗时、分类和回退。CLI 示例如下。

```bash
.venv/bin/python tools/run_history.py --mode daily --start 2026-11-01 --end 2026-11-30
.venv/bin/python tools/run_history.py --limit 20 --offset 20 --json
```

历史从本功能开启后开始记录，保存在 `data/papers.db`，默认不轮转。覆盖 `daily`、`weekly`、`all` 与 `custom`，包括捕获的启动和阶段失败。Dry-run 不写历史。RSS 与 Crossref 分别记录实际新插入的 DOI，E 和 E3 分别记录 A/B/C/D。E2 保存下载与 MinerU 解析结果，F 保存总结结果。C/E2 按来源、路由和后端统计尝试及发起的顶层请求。请求计数覆盖应用发起的导航、下载及补查，不包括浏览器子资源和底层自动跟随的重定向。E2 下载指标分别显示联网成功、本地复用、人工补传、跳过和延期；旧浏览器记录可能没有请求数。错误明细仍从短期日志查阅。

比较抓取效果时，选择相同来源的两组各 6 次日跑。Phase C 按来源和 DOI 去重统计实际 `page_fetch`，同一 DOI 有成功结果即计为成功。E2 用 `fulltext_download_events` 统计产生下载预约的去重 DOI，按有效 PDF 落盘计算下载成功，单独查阅本地复用、人工补传和延期指标。浏览器审计里的顶层请求数可以除以同组实际尝试的 DOI 数。旧记录的请求数为空时，仅可比较已记录的尝试数。

### 日志和 ntfy

日志按自然日写入 `data/logs/PaperCrawler-YYYY-MM-DD.log`，单日文件达到 10MB
后最多保留一个 `.1` 备份，默认保留最近 14 天。旧的 `data/PaperCrawler.log`
是历史聚合日志，不再作为新入口的写入目标。设置 `LOG_LEVEL=INFO` 可减少输出。
如需临时改变日志目录（例如测试或诊断），设置 `PAPERSCRAWLER_LOG_DIR`；未设置时仍使用
`data/logs/`。测试套件会自动将该变量指向临时目录，不会把测试输出写入正式日志。

```bash
PAPERSCRAWLER_LOG_DIR=/tmp/paperscrawler-logs .venv/bin/python tools/run_pipeline.py --daily --dry-run
```

不需要手工 `cat`/`grep` 时，直接运行日志统计工具：

```bash
.venv/bin/python tools/log_report.py                         # 今天的 WARNING/ERROR
.venv/bin/python tools/log_report.py --days 7                 # 最近 7 天汇总
.venv/bin/python tools/log_report.py --level ERROR --limit 50 # 只看错误明细
.venv/bin/python tools/log_report.py --contains "MinerU"      # 按关键词筛选
.venv/bin/python tools/log_report.py --summary-only           # 只看总数、来源和高频消息
.venv/bin/python tools/log_report.py --json > /tmp/log.json   # 给脚本继续处理
```

错误会同时写入阶段日志和论文对应的数据库 error 字段。记录采用
`异常类名: 诊断消息` 的格式，例如 `LLMAPICallError: LLM API 失败 (HTTP 429)`、
`JSONDecodeError: ...` 或 `MissingPageURL: No publisher page URL`；Dashboard 与 ntfy
据此展示可区分的类别。未知异常会保留 traceback；请勿把 API Key、Token 或完整鉴权请求复制到
配置或自定义异常消息中。

运行结尾输出 `Pipeline status reasons`、每阶段失败数及带 DOI/来源的示例。
`failure_counts` 统计本次运行写入且状态为 `failed` 的来源/阶段记录，不受每来源最多
20 条 `error_samples` 的展示上限影响；`skipped` 的业务原因、成功后的旧错误文本不算失败。
同一 DOI 在 CrossRef 和 OpenAlex 都失败时计两条 B 来源失败，不能将其当作论文去重数。
OpenAlex 失败也纳入 B 阶段统计。阶段函数正常返回只表示该阶段执行完成，单篇失败仍可使运行
为 `partial`；阶段异常原因另列。

Phase B 日志分别汇总 OpenAlex 回退后的 `complete`、`incomplete`、`not found` 和 `failed`。
完整性按合并后的标题、作者、CrossRef/OpenAlex 出版日期、摘要判断，并列出缺失字段。
回退成功不会改写 CrossRef 自身的失败状态，因此运行仍可能是 `partial`，但日志能说明
元数据是否已补齐；关闭 OpenAlex 时会明确记录回退不可用。

默认输出包括级别总数、产生问题最多的模块、重复消息和最近明细；终端会自动使用
颜色突出错误，重定向或 `--json` 时不会混入颜色控制符。

ntfy 敏感项位于 `.env`：

```dotenv
NTFY_BASE_URL=https://ntfy.sh
NTFY_TOPIC=your_private_topic
NTFY_TOKEN=tk_your_access_token
```

非敏感项位于 `configs/settings.yaml`：

```yaml
ntfy:
  enabled: true
  timeout_seconds: 10
  title: "PapersCrawler 运行汇总"
  priority: default
```

每次非 dry-run 运行最多发送一条通知，正文面向 ntfy Web App 使用紧凑的 Markdown 布局，依次展示运行概览、阶段执行、E 初筛/E3 正文终审的状态与 A/B/C/D 分类统计、F 总结状态，以及问题和连续失败提醒。消息标题由 `ntfy.title` 展示，正文不重复标题；正文第一行成功以 `✅` 开头，有问题以 `⚠️` 开头。问题会按
阶段和来源状态统计最终失败项；诊断日志按 `C 抓取相关日志`、`E2 PDF/MinerU相关日志` 等类别独立计数，脱敏后的错误示例统一放在 Markdown fenced code block（三个反引号）中，不使用裸文本展示。连续失败提醒只针对下载审计表中同一个 DOI 的 E2 PDF/MinerU 失败：连续 2 天提示关注，连续 3 天标记“需人工干预”；不同 DOI 不会合并计算。通知正文仅使用加粗分区标签、列表、引用块、行内代码和代码块，不使用标题、多级标题、表格或 `<details>` 等扩展语法。通知不发送原始长错误堆栈；详细信息仍查看 `.venv/bin/python tools/log_report.py` 和 `data/raw/page/error/`。通知失败不会改变流水线结果。

ntfy 分别显示最终失败项、阶段异常与诊断日志。失败项不是论文去重数，同篇在不同来源或阶段可计多项；错误样本受采样上限限制，不作为完整计数。重试、回退成功和快照保存不会增加最终失败数。INFO 保留重试与快照路径，log_report.py 仍统计原始 WARNING/ERROR 条数。

## WebUI

更新部署时同步整个 `src/web/` 目录，包括 `routes/`、模板与静态文件。服务入口仍为 `src.web.app:app`。

启动：

```bash
LOG_LEVEL=INFO PYTHONPATH=src uvicorn src.web.app:app --host 127.0.0.1 --port 8080
```

上述命令适合临时调试。日常运行推荐使用 systemd，使 WebUI 脱离终端、开机启动并在异常退出后自动重启。
WebUI 服务本身无需虚拟显示器。单篇重试会启动独立抓取进程，无头服务器需安装 `xvfb-run`。查看记录、离线回放和补录不会触发联网重试。

### systemd 管理 WebUI

更新代码后，在仪表盘核对服务启动时间和提交号，并通过 `/healthz` 检查是否需要重启。

仪表盘每次刷新状态时同步检查 `src/` 下的 Python 文件。提交号为启动时的 HEAD，实际运行的源码还可能包含未提交的本地修改，无法取得 Git 信息时显示「—」。如果出现源码更新提示，请先确认没有正在进行的补传或审核保存，再重启并验证。以下端口按部署修改。

```bash
systemctl --user restart paperscrawler-web.service
curl --retry 5 --retry-connrefused --fail-with-body http://127.0.0.1:8080/healthz
```

返回 JSON 包含 `commit`、`started_at`、`state`，与 `/pipeline/status` 中的 `runtime` 一致。

| HTTP | state | 含义与处理 |
|---|---|---|
| 200 | current | 当前 Python 源码与启动时一致。核对启动时间确认重启已生效 |
| 503 | stale | 源码发生变化。完成更新后重启服务 |
| 503 | unknown | 无法读取启动时或当前源码。检查服务用户的目录和文件权限，修复后重新验证 |

若返回 404，请确认端口、服务工作目录以及是否仍在运行引入此接口之前的版本。检查范围不包括配置、模板、静态资源、数据库或外部服务。

项目提供了用户级 service 模板：
[`deploy/systemd/paperscrawler-web.service`](../deploy/systemd/paperscrawler-web.service)。
它默认使用 `/path/to/paperscrawler-venv/bin/python`，安装前请按实际环境修改
`ExecStart` 的 Python 解释器路径。模板默认监听 `127.0.0.1:8080`、使用单 worker、`INFO` 日志，
并在进程异常退出后 5 秒重启。

```bash
mkdir -p ~/.config/systemd/user
cp deploy/systemd/paperscrawler-web.service ~/.config/systemd/user/

# 如果 Python 环境路径不同，编辑 ExecStart 后再执行以下命令
systemctl --user daemon-reload
systemctl --user enable --now paperscrawler-web.service
systemctl --user status paperscrawler-web.service
```

查看实时日志：

```bash
journalctl --user -u paperscrawler-web.service -f
```

应用仍会将日志写入 `data/logs/PaperCrawler-YYYY-MM-DD.log`；systemd/journald 额外保存标准输出，
适合查看启动失败和进程重启原因。常用维护命令：

```bash
systemctl --user restart paperscrawler-web.service
systemctl --user stop paperscrawler-web.service
systemctl --user disable paperscrawler-web.service
```

如果希望用户未登录时也自动启动，需要在主机上启用 lingering：

```bash
sudo loginctl enable-linger "$USER"
```

局域网访问建议让 Nginx 等反向代理监听外部地址，再转发到 `127.0.0.1:8080`，并由代理层提供
TLS、认证、限速和访问源限制。临时调试才可将 uvicorn 改为 `--host 0.0.0.0`；当前 WebUI
不适合直接暴露公网。systemd 只管理 WebUI 进程，日常/每周流水线仍由下面的 cron 任务负责。

| 路由 | 功能 |
|---|---|
| `/` | 302 跳转到 Dashboard |
| `/dashboard` | 阶段状态、统计卡片和 7 日趋势 |
| `/papers` | 论文列表、有效 A/B 分类、已总结筛选、排序和分页 |
| `/e2-failures` | Phase E2 失败与延期清单、来源链接和手动 PDF 导入 |
| `/source-quality` | 来源质量与单篇恢复历史 |
| `/source-errors` | 按阶段和 DOI 查看抓取错误与响应证据 |
| `/report` | 查看和下载已有报告，区分自动生成（auto）和手动生成（user）。同名报告可用 `?source=user&show=report_20261221.md` 指定手动版，旧链接省略来源时优先自动版。外部 Markdown 渲染或净化脚本不可用时显示原文 |
| `/relevance-review` | 全文终审与旧摘要筛选随机抽查队列 |
| `/relevance-review/{doi}` | 单篇审核详情 |

WebUI 默认以中文显示。左侧导航可切换 English；桌面端保持侧栏，窄屏会折叠为顶部导航，论文
列表和审核队列会自动变为卡片布局。仪表盘中的流水线和近 7 日趋势会显示加载中、暂无数据或
暂时无法读取等状态；这些提示只反映页面请求，不会改变流水线运行结果。

在仪表盘「运行历史」旁点击「抓取错误」，可按 Phase C、E2 或完整 DOI 筛选失败请求。「E2 失败与延期」页每篇论文的「抓取记录」会直接带入 E2 和该篇 DOI。若响应含有证据，页面会显示 HTTP 状态、最终域名、登录地址标记及 Cloudflare Challenge 与 Ray ID。旧事件和未取得响应的请求可能显示「没有响应证据」。向图书馆或出版社提供日志时，可使用页面显示的北京时间、DOI 和 Ray ID。

审核队列只显示 E3 已完成全文终审的论文：`llm_relevance_status=success` 且 `llm_relevance_basis=fulltext`。默认首先显示触发过 `C → A/B` 独立复核的记录，其后是未审核 B/中置信度、其他初筛/终审分歧和 A/中置信度记录。详情页展示初筛模型、全文主判模型、复核模型和复核前类别；旧记录无法可靠回填时显示 `—`。

审核提交会向 `relevance_reviews` 追加 A/B/C/D/uncertain、备注、审核人和 LLM 快照；快照包含当时的分类、confidence、初筛模型、全文模型和复核模型，后续重跑不会改写历史审核来源。最新人工审核结果作为有效相关性分类，覆盖 E3 的 LLM 分类：人工 A/B 可进入 Phase F 总结，成功后可入报。人工 C 按启用日期作为邻近观察进入总结及报告，缺少总结时可展示原文摘要。人工 D/uncertain 会阻止后续进入报告。未审核时仍使用 E3 分类。原始 LLM 字段保留用于追溯。审核 API 只接受 E3 全文终审成功的论文；`uncertain` 会按数据库 schema 保存为小写。

审核页上方可切换“全文终审”和“摘要随机抽查”，并可随机进入一篇待审论文或在保存后直接跳到下一篇。摘要抽查保存到独立的 `relevance_audit_reviews`，不会覆盖有效相关性分类，也不会使抽查中改判的 A/B 直接进入总结或报告。

在论文列表中输入标题、DOI、期刊或出版社关键词，空格分隔的各词必须全部匹配，可跨字段。例如 `laser nature` 能匹配标题含 laser、期刊含 Nature 的论文。默认只显示 A/B，可切换到全部分类，并叠加总结筛选。

论文列表的 A/B 筛选、分页计数和分类徽标同样使用有效分类；有人工审核时徽标旁显示“人工”，悬停可查看原始 LLM 分类。

审核队列默认按审核优先级排列，也可在“排序”中选择“Summary 时间（新→旧）”；没有 Summary 时间的论文排在最后，便于先复核已经生成总结的记录。

审核队列会在打开详情、返回队列、翻页及随机审核时保留当前模式和筛选条件。
标题链接、整行点击或聚焦行后按 Enter 均可进入审核详情，操作列也保留显式“审核”入口；“清空筛选”只重置当前模式的筛选条件。移动端队列显示为带字段名的卡片。详情页可用 `Ctrl+S`（macOS 为 `Cmd+S`）仅保存，或用 `Ctrl+Enter` / `Cmd+Enter` 保存并随机进入下一篇；保存期间按钮会暂时禁用以避免重复提交。若提示审核已更新，先复制未保存的备注，刷新后核对最新判定。

全文终审和摘要抽查均会比较分类、审核人和备注。内容不变时复用已有记录，仍可跳转下一篇。调用 `POST /api/relevance-reviews` 时可传 `expected_review_id`（首次为 0，之后为最近的审核 ID）。为兼容旧客户端，省略时仍按原方式追加。

仪表盘首屏直接显示已有统计，页面可见时每 10 秒刷新阶段状态。切回页面会立即尝试刷新，已有请求未完成时跳过。阶段图分列成功、失败、跳过和待处理，近七日趋势按近七日最高入库量缩放。已满足入报条件且保留失败记录的论文只计入「可报告」。

论文标题下的 DOI 链接可打开原文页面。审核详情顶部可跳到摘要、全文证据或人工判定，模型名称及复核前类别在「模型与复核信息」中展开。

### 报告与全文预览

报告列表会复用未变化文件的论文篇数。全文审核页最多显示前 20 万个字符，完整内容保存在对应 MinerU 输出目录的 `full.md` 中。

## 典型工作流

### 修改研究范围后重判

```bash
vim configs/keywords.yaml
.venv/bin/python tools/reset_pipeline.py reset-relevance --all
.venv/bin/python tools/run_pipeline.py --phases E,E2,E3,F
```

只重判指定 DOI：

```bash
.venv/bin/python tools/reset_pipeline.py reset-relevance --dois DOI1,DOI2
```

### Publisher 抓取失败后重试

```bash
.venv/bin/python tools/reset_pipeline.py reset-publisher --publisher aps
.venv/bin/python tools/run_pipeline.py --all
```

Phase C 默认对所有 Publisher 生效：只要 CrossRef 已成功返回非空摘要，就跳过页面浏览器访问；
摘要仍可直接供 Phase E 使用，需要 PDF 时再由 Phase E2 延迟访问页面补齐链接。若某个特殊
Publisher 必须依赖页面元数据，可在对应 Scraper 类中关闭该能力。

Nature 返回 HTTP 200 时，Phase C 仍会核对页面 DOI。解析器兼容 `citation_doi`、`dc.identifier` 和 `dc.Identifier`。

E2 延迟访问时不会把 CrossRef/OpenAlex 返回的文章页或 DOI 页当作 PDF。若数据库没有
`pdf_url`，默认交给对应 Publisher Scraper 解析页面下载链接；IOP 在 CrossRef/OpenAlex
已经提供明确 PDF 候选时优先尝试该地址，包括末尾 `/pdf`，避免文章页受阻导致已知地址
被丢弃。Nature Article in Press 页面可能返回带 `_reference.pdf` 后缀的 PDF，这是已接收
但尚未最终定稿的版本。浏览器最终兜底支持直接读取内联 PDF 响应与附件下载文件；Firefox
内置查看器的响应正文不可读时，从 PDF.js 已加载文档读取完整字节。这些路径
都校验 `%PDF-` 文件头；HTTP 200 验证码页不会记作 HTTP 回退成功。

Bot Manager、验证码等反爬页面会被标记为 `bot_block`，记录连续失败次数和下一次重试时间。
daily 的自动重置只处理冷却已结束且尚未达到 `source_access.bot_max_retries` 的记录；达到上限后
进入隔离，不再每天重复启动浏览器。现有历史错误文本中含 `bot block` 的记录也按隔离处理。
需要立即重新验证时使用：

```bash
.venv/bin/python tools/run_pipeline.py --daily --retry-bot-blocks
```

该参数只让明确标记为 Bot 阻断的论文绕过 CrossRef 摘要短路；其他已有摘要的论文仍不会
启动 Publisher 浏览器。

相关配置（默认冷却 72 小时、最多自动重试 3 次）：

```yaml
source_access:
  skip_if_crossref_abstract: true
  bot_retry_cooldown_hours: 72
  bot_max_retries: 3
```

Cloudflare/Radware、早期导航或 E2 PDF 下载失败时先查看 `data/raw/page/error/` 和同一时间段的
`data/logs/PaperCrawler-YYYY-MM-DD.log`，再调整 `source_access.page_delay_*`、
`source_access.routes`。验证页和权限拒绝进入来源冷却。E2 快照文件名包含 URL、`phaseE2`、操作和 DOI
标识；它是诊断辅助，不改变原始失败状态。即使浏览器在页面 HTML 生成前失败，日志也应保留
原始导航异常，而不是被快照保存错误覆盖。若 fallback 浏览器已经关闭，快照保存会只使用此前
缓存的 HTML，不再调用已关闭页面的 `content()`。

Phase C 普通来源首试使用 Camoufox 和直连。启动或其他可回退的传输故障可使用配置的备用路由。来源专属代理用于对应来源的首试及后端回退。验证页、权限拒绝和限流会结束该来源的请求，并保存冷却时间。

### 页面访问等待预算

| 设置（`source_access`） | 默认秒数 | 作用 |
|---|---:|---|
| `phase_c_attempt_budget_seconds` | 60 | 每个路由与后端组合各有一份 |
| `phase_e2_page_attempt_budget_seconds` | 90 | 每次文章页补链接 |
| `phase_e2_download_attempt_budget_seconds` | 120 | 每个下载阶段的候选、预热和三种传输方式 |
| `prewarm_budget_seconds` | 30 | 辅助预热上限，仍受所属阶段预算约束 |
| `navigation_timeout_seconds` | 30 | 单次文章页导航或刷新上限 |

主文档提交后立即检查目标 DOI 和所需字段，缺字段时每约一秒复查。导航超时或连接中断可在同一预算内重试一次。明确 HTTP 429 时暂停该来源，兼容秒数和 HTTP 日期的 Retry-After，出版社响应缺少有效时间时默认一小时。等待时间跨运行保存。各阶段的预算独立，底层不可强制取消的调用与浏览器清理可能超出截止时间。

### 来源质量

点击侧栏「E2 失败与延期」下方的「来源质量」，进入 `/source-quality`。默认查看近 7 个北京时间自然日，可选 30 或 90 天，输入完整 DOI 可查单篇恢复历史，英文字母不区分大小写。E2 列表的「恢复历史」直达该 DOI 近 90 天记录。

升级后首次初始化数据库时会自动建立查询索引，历史记录多时可能需要额外时间。

- 先按出版社和操作比较本期与上期，查看成功、失败与跳过次数。验证拦截率仅统计 `bot_block`。超时、权限拒绝和限流另计。小样本请先看分子和分母。
- 再查浏览器后端、Python 包版本、路线、最后传输方式、配置间隔与耗时。Camoufox 会话可能经 `requests_direct` 下载。传输方式未知时无法据此归因。上期没有同组记录时显示横线。
- 修改 `source_access.page_delay_min/max` 或 `fulltext_download.delay_min_seconds/max_seconds` 时，在相近的来源、文章类型和请求量下观察后续运行。配置间隔只控制论文间等待。来源要求暂停时遵守冷却。统计变化本身无法证明某个参数导致成功或失败。
- E2 恢复统计只覆盖启用后新增的处理事件。旧访问日志仍可查询，缺失的历史补传时间不会推测补齐。访问失败时尽可能在 `data/raw/page/error/` 保存本机 HTML 快照。快照可能含敏感信息，勿公开分享。

**WebUI PDF 身份核对** 使用本机 Poppler 的 `pdftotext` 读取前两页，优先检查首页。匹配后直接排队。明确的首页 DOI 冲突会拒绝上传。扫描件、多个候选、提取超时或未安装该命令时，只需核对文件与目标后确认一次，浏览器会重发原文件。无需提供下载环境或网页。文件签名和 DOI 都不能保证内容正确。CLI 导入及已有文件重试不执行该项核对。

### Phase C 人工处理中心

从侧栏进入「Phase C 人工处理」（`/phase-c`），检索标题或 DOI，按出版社和冷却状态筛选。页面包含当前失败以及自动重置后仍有失败记录的论文。可打开出版社页面、DOI 或抓取记录。

各来源判定依据见[期刊栏目与故障案例](publisher-cases.md)。Science 栏目优先核对文章页眉和期刊版链接，留样时请保留完整页面。Working Life 网络版的标题与 DOI 可能和期刊版不同。系统从注明刊载期次的 ePDF 链接核对期刊版 DOI。专刊导言可选「Introduction to Special Issue」。

已留样的待处理论文，点击「人工补录」→「重新解析最近留存的 HTML」。系统离线检查本篇最新样本的哈希和 DOI，预览摘要、PDF 链接。核对后点击「保存补录」才会写入，预览不改变判定或重复存档。

在论文卡片上点「标为非研究」「保留研究」或「待正式发表」，填写原因后点「确认并记录」。从处理中心进入「判定记录」（`/phase-c/reviews`）。可按标题、DOI、原因、备注、页面栏目和操作筛选。栏目建议仅供确认，不改变队列。人工判定、来源识别与用户建议分开记录。过去未记录的判定原因和原始 HTML 不会自动补齐。

- 点击「标为非研究」「保留研究」「待正式发表」或「恢复处理」，选择原因，可填写页面依据和备注（最多 2000 字）。选择其他类型时需补充说明。确认前不会提交。
- 仅留样时，在「待处理」点击「仅保存 HTML」，选择「DOI 无法解析」「摘要无法解析」等原因，选择文件并确认记录。论文状态不变，可继续补录。
- 可直接在判定弹窗附加 UTF-8 HTML（最多 10 MiB），无需先成功提取摘要。即使提交的是非研究栏目，也能留存完整页面。若 DOI 缺失，请手工核对后勾选确认。明确错篇或识别为验证页时拒收。已排除和待发表的论文还可单独补充 HTML 样本。
- 原始文件可能含账户信息，请先检查文件。原文以 gzip 压缩存入本机 SQLite 数据库，数据库备份也包含这些样本。WebUI 仅展示记录及哈希前缀，不提供原文访问。恢复处理不会删除历史样本。
- Accepted Paper 表示已录用但尚未确认正式发表。仅有摘要或暂缺 PDF 不足以判断。系统匹配 APS 的 accepted_paper 标记、明确的页面标签或 accepted 链接后放入「待正式发表」。暂缓七天，到期后由下次 Phase C 重新检查，仍遵守出版社冷却。可在正式发表后手动恢复。APS 到期后可通过 Phase B 补查 Crossref 正式版线索。
- APS 只有元数据摘要、缺少全文线索时，可在 Phase C「待判定」中核对出版状态。 选择 APS 后查看「待核实出版状态」。若官网明确标注 Accepted Paper，可点「待正式发表」记录依据。正式发表后可补录出版社 PDF 地址。未核实的论文保留在 Phase C，冷却结束后按调度检查。
- 对 Science 使用明确的 Working Life、Careers Working Life、Policy Forum、Research Highlights 等栏目标签。没有明确栏目证据的页面仍可能需要人工判断。单条人工意见不会直接扩展成全刊规则。

「待正式发表」显示复查时间。到期后仍在该页的论文等待下一次 Phase C 调度。释放后进入「到期复查」（`/phase-c?publisher=aps&state=recheck`）。「待判定」显示首次核实出版状态的 APS 论文和缺少明确栏目证据的 Science 条目。两个队列均可与「冷却中」重叠。

Phase B 在常规任务后使用剩余额度，每次最多补查 20 篇已有 Crossref 元数据的到期 APS 论文。未发现正式版线索时，成功查询后七天内不重复补查。发现匹配的正式版链接后暂停补查，Phase C 优先核对这些论文。网络异常不改变原有元数据或页面核验计划。即使停用 Phase B，Phase C 仍独立执行到期复查。

「待处理」列出待核实或抓取失败的论文。查看 DOI 和出版社页面，按需选择「保留研究」或「标为非研究」。后者将记录移入「已排除」并停止后续自动处理。这里会显示排除依据，点击「恢复处理」可按原进度继续。人工保留会阻止同一条目被类型规则再次排除。若恢复的是抓取前就被筛掉的记录，它会回到原流水线队列，不一定出现在失败列表。冷却与待判定可以重叠。

在 configs/settings.yaml 的 pipeline 下配置文章类型筛选。

- prefetch_non_research 控制前置标题、Science RSS、Crossref 通知和外部类型检查。postfetch_non_research 控制抓到页面后的标题检查。non_research_keywords 补充标题前缀。普通 Response to 可能描述物理响应，默认仅在后接冒号或引号时识别为答复。
- science_type_lookup 默认开启。缺摘要且无明确 RSS 研究类型的 Science 条目按公开 DOI 查询 [Europe PMC](https://europepmc.org/RestfulWebService)，每批 25 篇、每轮最多 100 篇。结果缓存七天，查询异常时保留原流程。设为 false 可关闭外部类型查询，已有排除记录仍可手动恢复。不要把 Letter 配成全局排除前缀，PRL 和 APL 也刊登研究短文。

#### 单篇操作与并发更新

- 「单篇重试」调用下方 CLI，按出版社与论文较晚的冷却时间恢复。无 DISPLAY 时自动使用已安装的 xvfb-run。请求执行期间请保持页面打开，并与日跑错开。失败后刷新查看新记录。
- 「人工补录」允许冷却期间操作。在个人浏览器中保存完整文章网页，选择 UTF-8 HTML（最多 10 MiB）。系统离线解析并核验 DOI，预填摘要和该出版社的 HTTPS PDF 地址。预览时不入库。确认保存时默认一并留存预览文件，可取消勾选。若找不到匹配 DOI，可手动核对后填写。
- 点击「保存补录」才会写入。空字段保留旧值。没有摘要时单独保存 PDF 地址不会移出队列。待核实出版状态的论文仅补录摘要会留在队列。已有摘要后，需补录正式 PDF 地址或由 Phase C 核实页面。其他论文有摘要时标记 Phase C 成功，清除本篇旧失败状态，保留历史抓取事件和出版社冷却。新填摘要来源为 manual。后续阶段按原调度处理，已完成的分析不会重新运行。
- 出现记录已更新时，先复制未保存的文字，再刷新核对。处理中心与现有 WebUI 共用访问控制，建议仅在受信任网络使用。

### Phase C 单篇重试

在项目根目录运行。第一条命令只检查状态，第二条命令实际重试。无图形界面时使用 xvfb-run。

```bash
.venv/bin/python tools/retry_phase_c.py 10.1364/oe.621978
xvfb-run -a .venv/bin/python tools/retry_phase_c.py 10.1364/oe.621978 --run
```

仅处理启用出版社的 pending 或 failed 论文。等待出版社和论文冷却均结束后才可执行。工具不批量重置状态，不删除跳过的论文，不运行其他阶段。网络尝试写入抓取记录。与日跑错开执行，避免同时占用浏览器配置目录。

### OpenAlex 和文章页面异常

OpenAlex 日志中出现 different DOI 时，可按 requested、observed、work 和 attempt 核对每次错配。重试次数受 max_attempts 限制。Phase C 的 navigation 表示等待主文档，fields 表示等待文章字段。

当次重试耗尽后，后续日期的 Phase B 每次最多补查 50 条仍错配的记录，并遵守阶段剩余篇数上限。无需重新抓取 Crossref。抓取错误页将浏览器明确报告的代理连接失败单独列出。出现该错误时，Phase C 停止本轮对该出版社的后续访问。普通导航超时仍按超时处理，可根据日志中的路由、尝试次数和耗时检查出口状态。

### PDF 下载失败或需要手动导入

查看「抓取错误」中的操作和传输方式。文章页补链接失败时还未下载 PDF。浏览器后端表示该次任务的运行环境；`requests_direct` 表示 Python HTTP 请求，`browser_context_direct` 表示浏览器上下文请求，`publisher_browser_direct` 表示浏览器导航。后缀 `_proxy` 表示使用显式代理。历史事件可能缺少这些字段。

如需对比校园网的浏览器下载，在 `configs/settings.yaml` 已有的 `fulltext_download` 下添加 `browser_only_publishers: [aip]`。省略或设为 `[]` 时使用原下载顺序。此选项仅改变 E2 已有出版社 PDF 链接的请求方式，使用项目自有浏览器配置目录，不读取个人浏览器数据。独立 OA 下载及文章页发现流程不变。遇到 Challenge 停止请求并按原策略冷却，可以在「E2 失败与延期」补传。

`configs/settings.yaml` 中的 `fulltext_download.daily_cooldown_wait_seconds` 控制日跑开始后的冷却等待窗口，示例为 900 秒，最大 3600 秒，未设置或设为 0 时关闭。重置和前置阶段不会为此等待。Phase C 优先处理可用出版社，轮到时仍在冷却的论文留给后续运行，不占本轮处理名额。禁用 E2、缺少 MinerU 令牌、强制重试 Bot 或干跑时不等待。按阶段运行也不等待。

例如日跑在 18:00 开始，窗口为 900 秒。E2 首轮在 18:12 完成时，18:14 恢复的来源最多还需等两分钟，18:16 才恢复的来源不会触发等待。若处理其他任务期间冷却自然结束，可正常访问。只有 E2 首轮仍因冷却而延期且尚未占用配额的任务才会触发等待。补传的 PDF 和可用的独立开放版本照常处理。

打开仪表盘「运行历史」，展开日跑记录。E2 总耗时下的「冷却等待」只计算收尾时等待出版社恢复的时间。「处理」包含下载、解析、请求间隔等其他耗时。旧记录没有拆分数据，仍显示总耗时。

E2 在出版社冷却时仍可补查 OpenAlex 中独立存储库的正式版或作者终稿，遵守下载配额和来源冷却。遇到 HTTP 429 时，首篇论文也会记录限流延期原因。

E2 依次尝试本地 PDF、已知开放正式版、已有的出版社 PDF 链接，再尝试作者终稿或按需补查 OpenAlex。需要发现新的出版社链接时才访问文章页。OpenAlex 返回 404 或有效响应里没有合格候选时缓存七天，临时网络失败可在后续尝试。预印本、版本未知及开放落地页可在「E2 失败与延期」的「开放获取候选」中人工核对。

下载配额已满或同一 DOI 当天已预约时，E2 会延后网络查询。本地 PDF 仍可复用，实际下载前会在事务内重新核对配额。

1. 打开 WebUI 侧栏的「E2 失败与延期」，按标题或 DOI 搜索。延期论文可直接补传，无需等冷却或配额恢复。旧数据根据当前出版社冷却提示待下载状态。列表显示失败原因、最近记录时间，以及自动重试后仍留有失败原因的论文。
2. 通过 DOI、出版社页面或已记录的 PDF 链接在浏览器中下载。上传成功后会显示文件名并清空选择，刷新或返回页面后需重新选取。选中文件并点击「上传 PDF」，单篇上限为 100 MiB。已有有效本地 PDF 时，可直接点击「重试解析」。
同页多篇可逐行选择 PDF，再点击「上传已选 PDF」。按行依次上传，进度条只表示文件传输。若无法自动核对 DOI，需逐篇确认。单篇失败不影响后续文件，可更换文件后单独重试。切换页面会清空文件选择，请在本页等待完成。
3. 看到「已加入队列」后，由下次 E2 调度处理，也可手动运行下方的流水线命令。已排队条目在刷新后移出清单，若解析再次失败，会重新显示。

若 MinerU 提示 `parsing failed`，先用本地阅读器打开原件并对比文件大小。更新后先重启 WebUI，再刷新「E2 失败与延期」。旧版补传可能只保存了前 4 KiB。缺少 PDF 文件头或末尾 `%%EOF` 的文件可直接补传完整版本。

标为「未满足当前 E2 初筛条件」的论文仍可查看来源和历史错误。经反向代理访问时，如果大文件得到 HTTP 413，可检查代理的请求体限制，例如 Nginx 的 `client_max_body_size`。

查找带 DOI 的 `Phase E2 PDF preflight` 日志。预热超时会报告主文档状态、响应耗时、页面就绪状态和等待阶段，并按域名及资源类型分别汇总最多 10 组未完成和失败的请求。Accepted Paper 跳过记录会注明触发判断的字段、原始候选、选中的 PDF 地址和是否发起过 PDF 请求。已预约的下载将同一诊断写入下载审计的 `details_json.preflight`。诊断 URL 去除凭据、查询参数和片段。

APS 的 `html_marker` 识别论文自身的 Accepted Paper 状态标签和 apsPageData 中的 accepted_paper 标记。正式文章页里的 Accepted Papers 筛选弹窗不参与该判断。若随后收到 403，按下载响应排查站点验证或机构访问权限。

MinerU 上传成功后会在论文输出目录保存 `.mineru-task.json`，仅包含 `batch_id`、
PDF SHA-256 和文件名，不保存 Token 或签名下载链接。轮询超时、网络故障或 ZIP 下载失败后，
下次 E2 运行会先续查原任务；权限/鉴权错误不会触发重新上传。只有远端明确返回任务失败、
任务不存在（`-60012`），或 PDF 内容/文件名改变时才提交新任务。完整结果下载成功后删除续查记录。
此能力适用于修复后成功上传并写入记录的任务，不自动从历史日志导入任务 ID。

续查记录损坏或不可读时会报错并停止该篇，避免静默创建重复任务。先备份该文件，
核对记录中的任务 ID；只有确认放弃旧任务时才移走记录并重跑 E2。
同一论文输出目录应由一个流水线进程使用，避免并发提交相同论文。

E2 汇总的 skipped 包括确认尚未发布 PDF 和确定的非研究页面，deferred 包括配额耗尽和出版社要求限流等待。未发布 PDF 不再打印 MinerU failed 或重复切换浏览器；PDF 下载失败和 MinerU 解析失败分别标识。有效本地 paper.pdf 直接提交解析，无需出版社浏览器或下载间隔等待。

```bash
.venv/bin/python tools/import_local_pdf.py --doi <DOI> --pdf /path/to/paper.pdf
.venv/bin/python tools/run_pipeline.py --phases E2,E3,F
```

导入工具校验 PDF 并按不区分大小写的 DOI 检查论文是否已入库。未入库时退出码为 3。导入时将完整文件原子发布到数据库中 DOI 对应的目录，再提交 `pending` 状态并清空旧错误和日期。正常输出应包含 `数据库状态已更新 ... 影响行数=1`。导入的 PDF 会被 E2 校验并直接复用，即使数据库的 `pdf_url` 为空也能解析。E2 的页面解析和 PDF 下载失败会在 `data/raw/page/error/` 留下可用的 HTML 快照，便于查看登录页、验证码页或出版社错误页。
Optica 的摘要和 PDF 页面通常需要配置专属地区路由；在 `source_access.routes.optica` 设置后，Phase C 与 E2 的延迟页面解析、PDF 下载会共用该路由。出版社 PDF 下载和独立开放来源共享同一 DOI 的预约，后续 MinerU 解析结果单独记录。明确验证页或拒绝访问时停止该来源，仍可使用允许访问的独立开放来源。出版社尚未发布且没有独立开放 PDF 时记为跳过。
MinerU 返回的 ZIP 会在解压前检查路径、符号链接、成员数量以及压缩/解压体积；超限或异常
归档会作为该论文的解析失败记录，不会写出到论文输出目录之外。

Phase C 与 E2 默认使用 Camoufox，并在浏览器启动或单篇页面/PDF任务失败时用
Cloakbrowser 回退一次。首次安装或升级后需执行 `.venv/bin/python -m camoufox fetch` 下载浏览器。
升级前核对包版本及浏览器构建；Camoufox 可用 `set --release` 恢复发布包配对构建，
再执行 `fetch`。两套后端应分别完成真实 PDF 下载检查后再固定新版本。
E2 会先关闭当前 Camoufox 会话，再启动 Cloakbrowser，避免两套同步 Playwright manager
嵌套导致 `Sync API inside the asyncio loop`。回退结束后释放上下文，下一篇从 Camoufox 常规路由开始。
当前已验证的浏览器依赖为 Camoufox 0.5.8、Cloakbrowser 0.6.1、Playwright 1.62.0；
`requirements.txt` 已固定这三个版本。不要用系统 Python 直接启动包含 Phase C 的流程，
无桌面环境使用：

```bash
xvfb-run -a .venv/bin/python tools/run_pipeline.py --phases C \
  --no-reset-mineru --no-reset-relevance
```

浏览器文件更新与依赖安装分别执行：

```bash
.venv/bin/python -m camoufox set --release
.venv/bin/python -m camoufox fetch
.venv/bin/python -m camoufox version
.venv/bin/python -m cloakbrowser install
.venv/bin/python -m cloakbrowser update
.venv/bin/python -m cloakbrowser info --quick
```

10/11 本机 Camoufox 配对构建为 Firefox 156.0.1-beta.36；Cloakbrowser 无登录模式
可用的 Chromium 为 146.0.7680.177.5，更新命令未发现更高版本。较新 Cloakbrowser 构建需
按上游账号模式获取；更新 Python 包不会自动获得账号权限。
可分别运行本机 PDF 检查：

```bash
xvfb-run -a .venv/bin/python tests/real/check_browser_pdf_download.py \
  --backend camoufox --output data/diagnostics/browser-pdf-camoufox.json
xvfb-run -a .venv/bin/python tests/real/check_browser_pdf_download.py \
  --backend cloakbrowser --output data/diagnostics/browser-pdf-cloakbrowser.json
```

Camoufox 检查内联、Firefox 查看器、附件及验证码；Cloakbrowser 检查内联、附件及验证码，
不执行 Firefox 专用查看器项。

若出现 `screen.availHeight`、persistent profile 或浏览器启动异常，先确认没有残留
`camoufox`/`cloakbrowser` 进程，再备份并重建对应来源的 profile；profile 只保存 Cookie
和浏览器缓存，可安全重建：

```bash
profile_backup="/tmp/paperscrawler-session-aps-$(date +%Y%m%d-%H%M%S)"
mv data/session_cached/aps "$profile_backup"
mkdir -p data/session_cached/aps
.venv/bin/python -m camoufox fetch
```

浏览器能够启动不代表出版社一定放行访问；若日志随后出现 `Just a moment...`、`Bot detection`
或 `Cloudflare challenge`，说明 Python 环境已正常，剩余是来源站点的反爬/出口信誉问题，
应按 `bot_retry_cooldown_hours` 重试策略处理。
可在 `configs/settings.yaml` 调整：

```yaml
source_access:
  browser:
    primary: camoufox
    fallback: cloakbrowser
    fallback_on_task_failure: true
```

如果当前部署无法取得 CloakBrowser 密钥，可将 `primary` 和 `fallback` 都设为 `camoufox`。两个值相同时，Phase C 和 E2 跳过浏览器后端切换，仍按各自规则尝试已配置的代理。

运行 `.venv/bin/python tools/browser_backend_report.py` 可按阶段、出版社、后端、操作和
`fallback_kind` 查看尝试数、成功数、回退数与平均耗时。该统计来自 SQLite 的
`browser_backend_events`，不会发起网络访问。审计写入失败只会产生 WARNING，不会把已经成功的页面抓取或下载改判为失败；浏览器 fallback 启动失败也按当前论文隔离。

### 预览报告

```bash
.venv/bin/python tools/preview_report.py --scope all --output /tmp/preview.md
.venv/bin/python tools/preview_report.py --scope week --date 2026-08-20 --output /tmp/week.md
.venv/bin/python tools/preview_report.py --scope today --output /tmp/today.md --no-explainer
# 只生成截止日期以前入库的论文（不含 2026-08-17 当天）
.venv/bin/python tools/preview_report.py --scope all --before-date 2026-08-17 \
  --output data/reports/user/report_before_20260817.md
# 同时同步到公开站点（默认不公开预览报告）
.venv/bin/python tools/preview_report.py --scope all --before-date 2026-08-17 \
  --output data/reports/user/report_before_20260817.md --export-public
```

`--before-date` 使用论文的 `created_date`（入库日期）做严格上限，格式为
`YYYY-MM-DD`，截止日当天及之后的论文都会排除。它可以与 `--scope week` 或
`--scope today` 组合使用。每次预览都会在 Markdown 旁生成同名的
`.public.json` 结构化快照；只有指定 `--export-public` 才会同步到公开站点。
预览不标记数据库，不影响下次 Phase G。

### 可选邮件扩展

每周和全量运行都在 Phase G 结束。旧版 `tools/send_report.py` 已迁至 `extensions/email/send_report.py`。旧配置和收件人文件无需搬迁。发送前可用 `.venv/bin/python extensions/email/send_report.py --report report_YYYYMMDD.md --dry-run` 查看计划。配置、发送、独立测试与故障排查见[邮件扩展手册](../extensions/email/README.md)。

## 关键词管理与效果评估

当前口径保留核心 A；B 要求明确服务既有核心任务的证据。
新增放宽范围统一最高 C，须在判断说明中指出与离子/质子机制、实验室等离子体、
激光相互作用、束流/毛细管/应用或这些任务的 AI 的具体联系。
聚变最高 C，不整体纳入一般堆工程、材料、燃料循环与常规运行；外围实验技术同样须有具体联系。
修改 `configs/prompts/relevance.yaml` 与 `configs/keywords.yaml` 后，新启动的流水线采用新规则；
已运行进程须重启才能刷新缓存。历史判断和已发布报告不会自动重写；如需重评，使用下述工具和新的 journal，
不要复用 20260921 的已完成 journal。旧合成验收集 `relevance_relaxed_20260921.jsonl` 仅代表旧口径。
空间天体主题不作为新增邻近观察。已有结果需通过近期重评工具更新；修改配置本身不会重判历史论文。
维护子域时，用 `b_requirements` 写明确支持核心任务的条件，`c_requirements` 写邻近纳入条件，
`adjacent_examples` 仅列参考案例；旧文件不含新增字段仍可加载。
在 `context_gates` 中，可进 C 的语境放 `conditional_contexts`，不要同时列入 `irrelevant_contexts`。
综述与原创研究使用相同领域门槛；C 不要求提出新方法，但要有实质物理结果、测量或技术综合。

`configs/keywords.yaml` 将研究范围拆成四层：`context_gates` 做多义词语境消歧，
`irrelevant_fields` 做主题级排除，`scope_definition` 描述领域化分类，
`keyword_catalog` 独立维护术语、别名和目标子域。关键词目录只提供召回提示和审计
证据，单个字符串命中不会直接把论文判为相关。

当前目录覆盖 plasma lens、discharged capillary、plasma channel、bunch plasma
wakefield、烧蚀/毛细管/等离子体通道诊断、FLASH 流体动力学、闪烁体/塑料闪烁体、
可变形镜、库仑力、发射度、电光晶体、active plasma focusing、EMP、
post-acceleration 和 PIC simulation 等兴趣点。新增兴趣点时添加一个稳定 `id`，
填写 `terms` 别名，并映射到现有 `scope_definition` 子域。

先检查目录本身：

```bash
.venv/bin/python tools/keyword_audit.py
.venv/bin/python tools/keyword_audit.py --json
```

也可以用抓取出的标题/摘要 JSONL 观察实际覆盖。每行至少包含 `title` 和 `abstract`：

```bash
.venv/bin/python tools/keyword_audit.py --corpus /path/to/title_abstract.jsonl
```

### Relevance benchmark

仓库提供 `benchmarks/relevance_gold.jsonl` 作为可扩展的人工标注样本，包含明确相关
的 A/B、邻近的 C 和困难负例 D。预测文件使用同样的 JSONL 格式，但将
`gold_category` 换成 `predicted_category`，并保留相同的 `id`：

```json
{"id":"plasma-lens-001","predicted_category":"A"}
```

评分同时输出四分类准确率、混淆矩阵以及 A/B（正式推荐）对 C/D 的 precision、recall
和 F1：

```bash
.venv/bin/python tools/evaluate_relevance.py \
  --gold benchmarks/relevance_gold.jsonl \
  --predictions /path/to/predictions.jsonl
```

已有人工审核记录时，可直接评估最新审核结论与最终 LLM 分类：

```bash
.venv/bin/python tools/evaluate_relevance.py --db data/papers.db
```

已有审核集主要来自通过旧摘要门禁的全文候选，不能代表被摘要阶段拒绝的论文。审计 Phase E 召回率时，应从旧 D 中按出版社和年份分层抽样：

```bash
.venv/bin/python tools/sample_relevance_audit.py \
  --category D --model legacy --size 200 \
  --output /tmp/relevance-d-audit.jsonl
```

抽样使用固定 seed，并按各 publisher/year 在候选总体中的占比分配样本数；重复执行会得到相同结果。可用 `--seed` 更换样本，或用 `--stratify publisher|year|none` 改变分层方式。默认只读数据库并排除已有正式人工审核的记录。若要在 WebUI 中审核同一批样本，增加 cohort 名称：

```bash
.venv/bin/python tools/sample_relevance_audit.py \
  --category D --model legacy --size 200 --seed 20260906 \
  --register-cohort legacy-d-20260906 \
  --output data/relevance_d_audit_20260906.jsonl
```

cohort 会保存标题、摘要、初筛结论和模型 ID 的输入快照，并记录总体规模、筛选条件、分层方式、seed 与样本哈希。同名注册只有在样本内容和抽样参数完全一致时才幂等返回；换 seed、修改筛选条件或总体变化导致样本变化时会拒绝写入，应使用新的 cohort 名称。旧版 cohort 没有快照时 WebUI 会明确警告。逐行填写 `gold_category`（A/B/C/D）和可选 `audit_notes` 后，同一 JSONL 已同时包含旧预测和人工标签，可直接评分：

```bash
.venv/bin/python tools/evaluate_relevance.py \
  --gold /tmp/relevance-d-audit.jsonl \
  --predictions /tmp/relevance-d-audit.jsonl
```

由于样本条件固定为旧 D，这个审计估计的是“旧 D 中实际属于 A/B 的比例”（门禁假阴性率），不能用它单独计算全库 precision，也不能直接称为完整 recall。比例分层让未加权的总体比例保持可解释；旧版等额分层 cohort 只能分来源观察，不应汇总为全库漏检率。建议先据此估计漏检规模，再决定是否重跑全部旧 D。

2026-09-01 的首轮 37 篇人工样本基线为：四分类准确率 0.432，A/B 对 C/D 的
precision 0.548、recall 0.850、F1 0.667。拆分阶段后，E 初筛 accuracy/F1 为
0.649/0.800；E3 改变 14 篇时新增 10 个错误、修正 2 个，且 8 个 `C → A/B` 中有
7 个仍应为 C。最终 21 个错误中 16 个 high、5 个 medium、0 个 low，因此仅检查 low
confidence 无法覆盖任何现存错误；修改 prompt、范围或模型后应在同一审核集上重新测量。
按人工意见修正规则后，V4 Flash 在同一批 37 篇、每篇最多 3 万字符全文证据上的两次
对照结果为：四分类准确率 0.757–0.838，A/B F1 0.950–0.976（precision 0.950–0.952，
recall 0.950–1.000），反映了模型运行波动。V4 Pro 的整体 A/B F1 为 0.878；此前把
Flash D 交给 Pro 复核也没有改善 A/B 指标。当前只对稀少且高风险的 `C → A/B` 变化调用
V4 Pro，不换掉主判 Flash，也不使用 GOAT 中用量成本过高的 GPT-5.6 Sol。
该结果来自小样本同集校准，仍需用后续新增审核记录监测泛化表现。

建议每次修改研究范围后重跑固定 benchmark，并定期从 WebUI 人工审核队列补充边界案例。
重点关注 A/B recall（不要漏掉真正想看的论文）、A/B precision（不要浪费全文配额）
和 B↔D、A↔B 错误；当前数据库没有人工审核样本时，工具会显示样本数为 0。

2026-09-06 将核心技术综述和通过三证据门禁的可迁移方法纳入后，生产链在 38 篇最新人工集上达到四分类 accuracy 0.895，A/B precision、recall、F1 均为 1.000。由于该审核集来自旧全文候选，仍须用上述旧 D 分层样本验证摘要门禁召回率，不能直接据此重跑全部旧 D。

## 配置

完整可复制模板：[`configs/settings.yaml.example`](../configs/settings.yaml.example)。

更新代码时同步 `src/config.py` 和 `src/configuration/`。修改 `.env` 后重启进程，以重新读取环境和建立启动默认值。

### `.env`

| 变量 | 用途 |
|---|---|
| `CROSSREF_MAILTO` | CrossRef API 联系邮箱 |
| `MINERU_TOKEN` | MinerU Token |
| `OPENROUTER_API_KEY` | OpenRouter Provider API Key |
| `LLM_API_KEY` | Command Code API Key；也是旧配置的通用 Key |
| `DEEPSEEK_API_KEY` | DeepSeek 官方 API Key |
| `LLM_BASE_URL` / `LLM_MODEL_LIST` | 仅供旧 LLM 配置兼容 |
| `PAPERSCRAWLER_LOG_DIR` | 可选日志目录覆盖；测试默认自动指向临时目录 |
| `NTFY_BASE_URL/TOPIC/TOKEN` | ntfy 连接和凭据 |

### `configs/settings.yaml`

主要配置组：

| 组 | 关键字段 |
|---|---|
| `skip_phases` | A_RSS、A_CR、B、C、E、E2、E3、F、G |
| `llm` | active_provider、providers、复核/全文行为、并发、重试与熔断 |
| `fulltext_download` | daily_max、publisher_daily_max、delay_min/max_seconds |
| `pipeline` | CrossRef 回溯、处理上限、Nature 过滤、非研究过滤、解释页开关 |
| `source_access` | 阶段预算、页面延迟、摘要短路、失败熔断、Bot 冷却、来源路由和共享代理 |
| `formula_fix` | skip、force、concurrent_max、max_repair_rounds |
| `ntfy` | enabled、timeout、title、priority |

CLI 每次启动时读取配置。运行中的 Python 脚本可显式调用 `config.reload_config()` 更新当前进程的 `CFG`。WebUI 不会自动监听文件变化，修改配置后可重启服务。

删除 `settings.yaml` 中的字段会恢复该字段的启动默认值。Provider、浏览器后端等参数校验抛出异常时，之前的配置继续生效。文件缺失或 YAML 语法解析失败时，加载器沿用默认值回退规则，请检查日志。

#### LLM 协议与模型配置

`llm.active_provider` 选择一套 `llm.providers` 配置。修改后会同时切换 relevance、relevance_escalation、fulltext_relevance、summary 和 formula 五个角色；运行时不会因 401、429 或服务错误自动跨 Provider 切换。`api_key_env` 只保存环境变量名，密钥值仍放在 `.env`。

- `openai_chat`：发送到 `/chat/completions`，兼容 OpenAI、DeepSeek 及多数网关。
- `openai_responses`：发送到 `/responses`，使用 Responses API 的 `instructions`、`input`、`text.format` 和 `output` 响应结构；适用于 OpenCode Zen 的 Muse Spark Contributor。
- `anthropic_messages`：发送到 `/messages`，使用 `x-api-key`、`anthropic-version` 和 Anthropic Messages 响应格式。

密钥配置：

```dotenv
LLM_API_KEY=your-command-code-api-key
OPENROUTER_API_KEY=your-openrouter-api-key
DEEPSEEK_API_KEY=your-deepseek-api-key
```

三套内置后端分别使用 `active_provider: command_code | openrouter | deepseek`。DeepSeek 官方配置的 `base_url` 为 `https://api.deepseek.com`，五个角色均使用 `deepseek-flash`。

完整 Provider 模板见 `configs/settings.yaml.example`，核心结构如下：

```yaml
llm:
  active_provider: openrouter
  relevance_escalation:
    enabled: true
    transitions: [A->C, A->D, B->C, B->D, C->A, C->B, D->A, D->B]
  fulltext_relevance:
    evidence_max_chars: 200000
  providers:
    openrouter:
      base_url: https://openrouter.ai/api/v1
      model_list_url: https://openrouter.ai/api/v1/models
      api_key_env: OPENROUTER_API_KEY
      protocol: openai_chat
      roles:
        summary:
          model: z-ai/glm-5
          thinking: disabled
          max_tokens: 256000
        # 还必须配置其余四个角色
```

每套 Provider 必须包含五个角色且每个角色有 `model`。以下命令只请求模型目录，不发送 prompt：

```bash
.venv/bin/python tools/check_llm_config.py
```

返回码 0 表示全部存在，1 表示有缺失模型，2 表示鉴权、网络或目录格式错误。旧的全局 URL/Key 仅在未定义 `providers` 时生效，并输出弃用警告。

程序内部先构造统一的 `model/messages/thinking` 请求，再由协议适配层转换。Responses 协议会把 system prompt 放到 `instructions`，把用户消息放到 `input`，并将 JSON 模式转换为 `text.format.type=json_object`；返回结果从 `output_text` 或 `output` 文本块读取。Messages 协议不发送 OpenAI 专用的 `response_format`，结构化输出依靠 Prompt 中的“只输出合法 JSON”约束。对于需要严格 JSON 的总结，建议使用 `thinking: disabled`，避免思考内容与 JSON 混在同一输出中；Responses 如需控制推理，可配置 `reasoning_effort: low|medium|high`。

Phase F 按 `llm.concurrent_max` 的可用空位读取全文，优先使用 `full.md`，缺失或为空时从数据库回读。公式修复积压时会暂停加载新论文。无需新增配置。

FormulaFixer 使用激活 Provider 的 `roles.formula` 独立模型，不会自动使用 `relevance` 或 `summary`；`formula_fix.concurrent_max` 也不会占用 `llm.concurrent_max`。处理顺序固定为“本地伪转义修复 → 为识别到的裸公式添加 `\(...\)` 包裹 → KaTeX 校验 → LLM 修复 → 再包裹并验收”。`formula_fix.max_repair_rounds`（默认 `1`）控制每个字段最多几轮修复；若上一轮仍报错，下一轮把新的错误信息和上一轮结果再交给 LLM。超过上限或请求失败时保留本地预包裹结果，避免报告再次出现已识别的裸公式。若 `report-site` 的 npm 依赖已经安装，FormulaFixer 会把 KaTeX 解析错误（公式源码与错误原因）附到对应的 LLM 请求；Node 或依赖缺失时自动降级为启发式检测和 LLM 修复。若 FormulaFixer 服务不稳定，可先设 `formula_fix.skip: true` 完成 Phase F 总结。

FormulaFixer 之前的历史结果也可以单独修复，不必重新调用 Phase F：

```bash
PYTHONPATH=src /path/to/paperscrawler-venv/bin/python \
  tools/fix_summary_formulas.py --dry-run

PYTHONPATH=src /path/to/paperscrawler-venv/bin/python \
  tools/fix_summary_formulas.py
```

第一条只检测，不调用 LLM、不写数据库；第二条会按 `formula_fix.concurrent_max` 并发处理，
确认后写回。若只处理单篇，可加 `--doi DOI`；若要无条件重新处理非占位文本，加 `--force`。
工具也会写回本地可确定修复的 JSON 伪转义、`$...$` 分隔符和裸公式包裹，即使 FormulaFixer 请求失败也不会丢失这部分修复。

模型返回值在标准 JSON 解析前会自动提取 ` ```json ... ``` ` 围栏或前后夹杂说明中的 JSON 对象，并兼容常见的裸 LaTeX 反斜杠和字符串内英文引号。若仍解析失败，查看日志中的 `Invalid escape` 或 `LLM non-JSON response`，该篇不会污染其他论文的状态。

如果使用其他 OpenAI-compatible 网关，在 `llm.providers` 中新增命名配置并更改 `active_provider` 即可。若日志出现 HTTP 401/403，先确认 API Key、角色模型和 endpoint 是否匹配；若 HTTP 200 后出现 `Invalid escape`，则查看 JSON 解析兼容层日志。

### 期刊和研究范围

`configs/publishers.yaml` 定义期刊的 `id`、`name`、`publisher`、`rss`、`issn`、`enabled`、`rss_enabled` 和 `cr_enabled`。

`configs/keywords.yaml` 使用四层结构：

- `context_gates`：词义消歧。
- `irrelevant_fields`：主题级黑名单。
- `keyword_catalog`：可审计术语、别名和子域映射。
- `scope_definition`：正类子域、描述和主题列表。

### Prompt

新版论文总结采用与论文内容匹配的速读要点和可选详解。C 类缺少有效总结时，报告在速读位置展示原文摘要。

`configs/prompts/relevance.yaml`、`summary.yaml`、`fix.yaml` 分别对应 E/E3、F 和公式修复。文件缺失时使用内置后备值。相关性有三个模型角色：`llm.relevance` 为初筛，`llm.fulltext_relevance` 负责 E3 全文主判，`llm.relevance_escalation` 在 `enabled: true` 且类别变化命中 `transitions` 时做独立复核。当前实际配置覆盖全部 A/B ↔ C/D 变化，不依据 confidence；`C → A/B` 另列为人工审核最高优先级。每次新判断会记录精确模型 ID；复核还记录主判类别，`reset-relevance` 会一并清空这些来源字段。

`summary.yaml` 的 Phase F 输出为 schema v4。一句话结论使用 `one_sentence`，速读要点为 `highlights`，可选详解为 `detail_sections`。后两者是 `{title, text}` 条目数组，具体标题由模型按文章决定。详解没有额外信息时可输出空数组。缺少有效结论或有效速读条目会触发总结失败。已有本地自定义 prompt 的部署应按 `configs/prompts/summary.yaml.example` 更新到 v4。公开方法页和 Phase F 使用同一份生效提示词。

### `journal_overrides.json`

`data/journal_overrides.json` 是可选期刊覆写。每日/每周调度不读取；`tools/run_pipeline.py --all` 的 Phase A 会读取，缺少字段时回退 `publishers.yaml`。

## 工具索引

| 工具 | 用途 |
|---|---|
| `run_pipeline.py` | 推荐流水线入口 |
| `reset_pipeline.py` | 重置 CrossRef、Publisher、MinerU、相关性、总结或报告状态 |
| `preview_report.py` | 生成不改数据库的 JSON + Markdown 报告预览，可选公开导出 |
| `log_report.py` | 统计、筛选和查看 WARNING/ERROR 日志 |
| `diagnose_iop.py` | 只读汇总 IOP PDF 候选、错误快照及可选实时访问结果 |
| `keyword_audit.py` | 校验关键词目录并统计语料中的术语命中 |
| `sample_relevance_audit.py` | 从旧摘要分类确定性分层抽样，导出 JSONL，并可注册 WebUI 抽查 cohort |
| `evaluate_relevance.py` | 计算 benchmark 或人工审核集的相关性指标 |
| `reevaluate_recent_relevance.py` | 按入库或判断日期重评，保存逐篇新旧结果与续跑 journal |
| `finalize_relevance_reassessment.py` | 仅处理重评 cohort 的全文/总结并按原 DOI 集合刷新本地报告 |
| `import_local_pdf.py` | 导入本地 PDF 到 E2 队列 |
| `fix_summary_formulas.py` | 修复总结中的 LaTeX |
| `convert_md_to_pdf.py` | Markdown → 静态 KaTeX HTML → Prince PDF |
| `run_history.py` | 按日期和运行模式查询长期运行汇总，支持 JSON |
| `browser_backend_report.py` | 汇总 Camoufox/Cloakbrowser 可靠性审计 |
| `dedup_doi_case.py` | 清理历史 DOI 大小写重复 |
| `export_public_reports.py` | 导出静态站点 JSON |
| `rebuild_historical_reports.py` | 跨 `legacy/auto` 按 `created_date` 批量重建历史周报及 sidecar |
| `phase_c_pool.py` | 校验本地节点、查看节点健康状态、有限诊断 APS 页面（不写论文状态） |
| `deploy_report_site.py` | 构建并可选上传公开 Cloudflare Pages 报告站点 |

根目录的 `run_daily.sh` 和 `run_weekly.sh` 是 cron 包装脚本，内部调用
`run_pipeline.py`；它们不是独立的流水线实现。已删除旧的
`schedule_daily.py` 和 `schedule_weekly.py`，不要再使用旧路径。
包装脚本默认调用仓库中的 `.venv/bin/python`，其他 conda/venv 环境可设置
`PAPERSCRAWLER_PYTHON=/path/to/env/bin/python`；daily 脚本检测到 `xvfb-run` 时会自动使用它。

### Phase C 节点池诊断

APS 的生产运行采用普通来源路由。保留独立 Mihomo 诊断，默认读取 `/etc/mihomo/providers/MESL.yaml`，可用 `source_access.phase_c_pool` 配置诊断参数。旧的 `enabled` 不控制流水线。诊断不写论文数据库或发送 ntfy。

```bash
.venv/bin/python tools/phase_c_pool.py check
.venv/bin/python tools/phase_c_pool.py status
xvfb-run -a .venv/bin/python tools/phase_c_pool.py diagnose --max-nodes 3 --doi 10.1103/w3dc-58pw
```

`status` 读取历史节点状态，`diagnose` 支持 1–3 篇 APS 论文，报告写入 `data/phase_c_pool/diagnostics/`。原有状态和浏览器审计继续可读。

### IOP PDF 诊断

`tools/diagnose_iop.py` 默认只读检查 1–3 个 IOP DOI 的数据库候选与历史错误快照，
区分有 PDF 地址但访问受阻、候选被识别规则排除和未发现 PDF 地址。
可选实时 HTTP 或浏览器检查写入独立诊断目录，不修改论文状态、不占生产下载配额，
不调用 MinerU、不发送通知；浏览器使用独立 profile，结果包含页面标题、DOI、PDF
地址、阻断分类及有效 PDF 校验，不能只凭 HTTP 200 判断访问成功。

```bash
# 只读检查状态、CrossRef/OpenAlex 候选与历史快照，不联网
.venv/bin/python tools/diagnose_iop.py \
  --doi 10.1088/1361-6587/aeb0c9 --doi 10.1088/1361-6587/aeacba

# HTTP 对照 DOI、文章页、PDF，保存响应状态、重定向及 HTML 快照
.venv/bin/python tools/diagnose_iop.py --doi 10.1088/1361-6587/aeb0c9 --http

# 优先使用 Camoufox；--browser 不带值也默认选择 Camoufox
xvfb-run -a .venv/bin/python tools/diagnose_iop.py \
  --doi 10.1088/1361-6587/aeb0c9 --browser camoufox
```

`--route configured`（默认）使用当前 IOP 来源代理配置，未配置时不显式传入代理；
`--route no-proxy` 明确不传入代理，`--route fallback-proxy` 临时使用已配置的
`source_access.fallback_proxy_url` 做对照，均不写配置。HTTP 对照使用新 requests Session
且 `trust_env=False`；浏览器页面的既有 curl_cffi 回退仍继承环境代理，JSON 会注明环境
代理是否存在及 curl_cffi 是否安装。不能据此推断 cron 的环境或实际出口。

`--timeout` 控制 HTTP 单次超时（默认 30 秒，范围 1–120），`--wait-ms` 控制浏览器
导航后的页面等待（默认 30000 毫秒，范围 0–60000）；浏览器页面总预算仍遵循配置。
`--browser cloakbrowser` 可显式测试备用后端。浏览器访问后会验证页面提供的 PDF 地址，
若页面被拦则单独验证 IOP 标准 `/pdf` 端点；该诊断端点不会写回数据库。
加 `--pdf-only` 可跳过文章页与预热，直接通过指定浏览器导航验证 `/pdf` 端点，
用于文章页反复验证码、需要单独检查 PDF 导航/查看器的场景；须同时指定 `--browser`。
`--db`、`--snapshot-dir` 可分别覆盖只读数据库和历史快照目录，`--output-root` 可覆盖
默认 `data/diagnostics/iop/` 输出根目录，每次创建独立 `run-*` 子目录及 profile。

`results.json` 记录候选的 `recognized_as_pdf`、历史快照分类、实时页面与 PDF 结果。
浏览器成功获取的 PDF 保存在同一运行目录，记录路径、字节数和 SHA-256 便于复核。
PDF 下载诊断包含状态、内容类型和 `delivery`（`inline_response` / `attachment` /
`firefox_pdf_viewer` / `chromium_pdf_fetch`）。Chromium 原生查看器可能只给出占位 HTML；
确认查看器后从同一浏览器页面 fetch 最终 PDF 地址，记录响应状态/类型并校验实际文件字节。
`bot_block` 表示验证码阻断，`doi_mismatch` 表示页面 DOI 与请求不符；PDF 下载失败
独立记作 `download_failed`，不能把 PDF 查看器缺少文章元数据误记作没有 PDF 地址。
JSON URL 会移除凭据和查询参数，异常保留脱敏详情；失败下载页面另存 HTML。
退出码 0 表示证据收集完成，不表示出版社访问成功。

下载路径本身可用真实 Camoufox 和仅监听本机的 PDF 服务验证，不访问出版社、数据库或
MinerU：`xvfb-run -a .venv/bin/python tests/real/check_browser_pdf_download.py`。
它检查内联正文、Firefox 查看器文档数据、附件及 HTTP 200 验证码，并将结果保存到
`data/diagnostics/browser-pdf.json`（`--output` 可覆盖）。查看器项人为模拟导航正文不可读，
文档读取和附件下载事件均来自真实浏览器；这不代表当前 IOP 请求能够通过验证码。
若 PDF 诊断报告 `response_body_error_message` 含 `evicted`，表示浏览器已淘汰导航正文；
Firefox 查看器读取会继续尝试，并以 `delivery=firefox_pdf_viewer` 记录成功。10/11 已通过
这条路径验证 `aeb0c9` 的 30 页完整 PDF，详见 [调查记录](reviews/2026-10-11-iop-pdf.md)。

### `run_pipeline.py`

推荐的唯一流水线入口：

```bash
.venv/bin/python tools/run_pipeline.py --daily       # A-F
.venv/bin/python tools/run_pipeline.py --weekly      # G
.venv/bin/python tools/run_pipeline.py --all         # A-G，忽略 skip_phases
.venv/bin/python tools/run_pipeline.py --phases E,E2,E3,F
.venv/bin/python tools/run_pipeline.py --daily --dry-run
```

论文列表 `/papers?has_summary=true` 或页面上的“已生成总结”筛选会在数据库查询和分页计数阶段同时生效。

### `preview_report.py`

生成不修改数据库的 JSON + Markdown 报告。默认筛选已完成总结的 A/B 论文，并从
`pipeline.report_adjacent_observation_since` 指定日期起加入 C 类邻近观察；预览也会包含已经
出现在旧报告中的论文：

```bash
.venv/bin/python tools/preview_report.py --scope all --output /tmp/report.md
.venv/bin/python tools/preview_report.py --scope all \
  --before-date 2026-08-17 \
  --output data/reports/user/report_before_20260817.md
.venv/bin/python tools/preview_report.py --scope all \
  --output data/reports/user/report.md --export-public
```

每次都会生成同名 `.public.json`。`--before-date` 使用 `created_date` 做严格上限，
截止日当天不包含；`--export-public` 会把自动报告目录和当前预览目录一起同步到
公开导出目录。可用 `--export-root PATH` 覆盖导出目录。

### 批量重建历史周报

当筛选规则、报告模板或公开 schema 升级后，使用下列命令按当前数据库状态重建全部历史周报：

```bash
# 先确认将重建的报告和 created_date 窗口，不写入任何文件
.venv/bin/python tools/rebuild_historical_reports.py --dry-run

# 重写 legacy/auto 中的 Markdown 与 .public.json，并同步当前 Astro 站点
.venv/bin/python tools/rebuild_historical_reports.py
```

工具默认合并扫描 `data/reports/legacy/` 与 `data/reports/auto/` 中的 `report_YYYYMMDD.md`。每份报告的范围是从上一份报告日期的次日（含）到当前报告日期（含）的 `created_date`；第一份报告包括更早的全部记录。累计首期只收录 A/B，后续窗口收录全部 A/B/C，并使用最新人工审核覆盖 LLM 分类。没有符合资格的论文时不会生成空报告。它不会修改数据库的 `report_date`，不会调用 LLM，也不会发送邮件。默认同步到 `report-site/src/data/reports` 和 `report-site/public/downloads`；`--report-dir PATH` 可重复指定以覆写报告来源，`--before DATE` 可限制重建截止日期，`--export-root` 与 `--download-root` 可覆盖站点目标，使用 `--no-export` 可交由随后 `deploy_report_site.py` 统一导出。

### `export_public_reports.py`

将 JSON sidecar 导出到静态站点数据目录，不重新运行 LLM，也不修改数据库：

```bash
.venv/bin/python tools/export_public_reports.py \
  --out report-site/src/data/reports \
  --markdown-out report-site/public/downloads

# 多个来源目录可以重复 --source
.venv/bin/python tools/export_public_reports.py \
  --out /path/to/MySite/.generated/reports \
  --source data/reports/auto \
  --source data/reports/user
```

输出为 `papers/index.json` 和按报告 ID 命名的 JSON 文件；指定 `--markdown-out` 时还会复制与 sidecar 配对的公开 Markdown，并在 JSON 中写入下载地址。默认来源是
`data/reports/auto/`；默认导出根目录是 `PUBLIC_REPORT_EXPORT_DIR`，未设置时为
项目同级 `MySite/.generated/reports`。

### 公开 Astro 报告站点

手机目录默认折叠为紧凑入口，展开列表独立滚动；点击后收起并定位到吸顶导航下方。
底部导航适配安全区域；长标题会换行，公式、代码和表格在自身区域滚动。
构建后启动本机静态服务，再运行 `.venv/bin/python tests/real/check_report_mobile.py`
可验证 320/375/390/430/768/1280px 的目录、跳转和筛选。默认访问
`http://127.0.0.1:8765/reports/papers-20260920/`，用 `--url` 覆盖；截图默认在
`/tmp/paperscrawler-mobile`，可用 `--output` 修改，`--browser` 可指定已有 Chromium 路径。

逐篇先显示一句话结论和速读要点。详解、原文摘要及篇末的相关性判断可单独展开。C 类总结缺失时，在速读位置直接显示原文摘要。整期分类说明位于报告末尾。

报告详情页顶部会显示阅读进度。使用搜索或 A/B/C 分类过滤后，分类标题计数、分类入口和移动端
目录数量会同步变化；没有匹配论文时会显示可清除筛选的提示。归档页的 A/B/C 数量同时显示类别
和中文语义标签，键盘用户可以通过页面顶部的“跳到主要内容”进入正文。

新站点源码位于 `report-site/`，不依赖 `../MySite`。它使用 Node.js/npm，当前服务器通过
`$HOME/.nvm` 管理 Node；非交互 shell 需要显式加载 nvm：

```bash
cd report-site
. "$HOME/.nvm/nvm.sh"
nvm use default
npm ci
npm run check
npm run build
```

站点标签页图标来自 `report-site/public/favicon.svg`；正文阅读区统一为 16px，期刊、作者和 DOI 等辅助元信息会保留较小字号。只有顶部站点导航吸顶，方法页标题和其他正文标题会正常随页面滚动。报告详情页可下载同内容的 Markdown，并按 A/B/C 提供分类导航、当前位置目录和统一展开/收起控制。搜索框可匹配标题、作者、期刊、DOI 与子领域，并与分类筛选组合使用；页面还提供复制 DOI/原文链接、收起并跳到下一篇、展开偏好记忆和篇序提示。移动端右下角提供目录与返回顶部入口。报告中的内部 `study_type` 不会公开显示。

公式在 Astro 构建期由 KaTeX 渲染，线上阅读不再请求 MathJax CDN。若旧 Publisher 摘要出现 `intensities of .` 一类公式空洞，而对应 MinerU `full.md` 含 Abstract 章节，重建报告时会自动使用全文摘要恢复公式；未来 APS 页面解析也会保留摘要段落中的行内后代文本。修复历史页面需运行历史重建或重新生成对应报告后再部署。

`/methodology/` 展示部署时当前实际生效的 Phase F 总结系统 Prompt、运行时论文输入封装、结构化字段说明、生成时间和 SHA-256 内容指纹。论文输入只展示安全模板（标题与全文的位置），不展示任何论文实例。它只概述筛选与总结流程，不包含研究范围词表、完整相关性 Prompt、模型配置、密钥或组内报告。该页面代表当前版本；历史报告可能由旧版 Prompt 生成，不能据此反推逐期 Prompt。

报告展示层会忽略空值和“未提供”等占位字段，并在拼接“局限；影响”等结构化字段时统一边界标点；原始 LLM 结构化数据不会因此被改写。

构建前需要将公开 JSON 导出到 Astro 的生成数据目录。公开站点只读取当前自动报告
`data/reports/auto/` 和公开历史归档 `data/reports/legacy/`；`data/reports/user/` 的组内特别报告不会导出：

```bash
cd /path/to/PapersCrawler
.venv/bin/python tools/export_public_reports.py --out report-site/src/data/reports
```

一键构建并检查输出，但不上传：

```bash
.venv/bin/python tools/deploy_report_site.py --dry-run
```

首次部署前，在根目录 `.env` 填入以下三项（可参考 [`.env.example`](../.env.example) 的注释）：

```dotenv
CLOUDFLARE_ACCOUNT_ID="..."
CLOUDFLARE_API_TOKEN="..."
CLOUDFLARE_PAGES_PROJECT="paperscrawler-reports"
```

Token 仅授予目标账户的 **Cloudflare Pages 编辑**权限。`.env` 已被 Git 忽略，禁止提交。之后日常生产部署只需：

```bash
/path/to/paperscrawler-venv/bin/python tools/deploy_report_site.py
```

脚本依次导出公开报告和当前总结 Prompt、运行 `npm run build`，再以 `npx wrangler pages deploy` 上传。生成的方法数据同样被 Git 忽略；普通 `npm run build` 在它不存在时生成“Prompt 暂不可用”的安全降级页面。
`report-site/dist/`。Wrangler 是 `report-site/package-lock.json` 锁定的开发依赖；首次缺少
`node_modules` 时脚本才会执行一次 `npm ci`，后续不会额外下载部署工具。

脚本会从固定的项目根目录 `.env` 自动读取并将值传给 Wrangler，不必在 shell 中 `export` 任何变量。
任何字段未填写时，脚本会在构建前明确指出缺失变量。CI 可安全注入同名的
`CLOUDFLARE_ACCOUNT_ID`、`CLOUDFLARE_API_TOKEN`、`CLOUDFLARE_PAGES_PROJECT`，不需要 `.env` 文件。

`--branch NAME` 用于上传 Cloudflare Pages 预览分支，未指定时上传生产部署。该命令不会操作 GitHub Pages 或 `gh-pages`。

### 人工维护发布说明

公开站点的发布说明通过 `report-site/src/data/publication-notices.json` 维护，修改后重新构建发布。状态及后续报告链接均由维护者核实后更新，不从日志自动推断。

公告文件为 JSON 数组，每个期次最多一条。必填字段：

| 字段 | 内容 |
|------|------|
| `reportDate` | 受影响周报日期，`YYYY-MM-DD` |
| `status` | `delayed` 发布延迟、`recovering` 恢复处理中、`resolved` 已恢复 |
| `updatedAt` | 人工核实后的更新日期，`YYYY-MM-DD` |
| `summary` | 归档卡片与说明页的简述 |
| `cause` / `impact` / `progress` | 原因、影响和处理进展，均为普通文本 |
| `relatedReportId` | 可选，已经存在的公开报告 ID，例如 `papers-20261101` |

1. 新增或修改公告，更新状态、进展与 `updatedAt`。公开说明使用经核实的文字，不粘贴凭证或原始日志。
2. 补发或合并到后续报告后，将状态改为 `resolved`，并填写已存在的关联报告 ID。未指定关联 ID 时，页面自动寻找同日期报告。
3. 在 `report-site/` 运行 `npm run check` 和 `npm run build`，本地预览 `/notices/` 和归档卡片；随后使用现有部署命令发布。

公告按期次日期倒序展示，固定链接为 `/notices/#notice-YYYYMMDD`。同日期已有真实报告时，仅保留报告卡片并附说明链接；历史公告仍保留。公告不增加报告数量，空数组显示“暂无发布异常说明”。重复期次、无效日期、非法状态、空必填文字及不存在的关联报告会使构建失败。公告文件独立于生成报告目录，不会被报告导出覆盖。公告状态不会随补跑自动改变，维护者需在核实后更新。

### 公开仓库隐私检查

公共仓库保留开发历史，但不应提交个人邮箱、API 密钥、SMTP/ntfy 凭据、SQLite 数据库、报告
输出或机器专属绝对路径。真实运行配置放在根目录 `.env`，项目配置只提交 `.example` 模板；
systemd 和文档中的路径使用 `/path/to/...` 占位符，代码默认路径通过环境变量或用户主目录解析。
发布前应同时检查当前文件和全部 Git 历史，确认没有被删除文件或旧提交重新暴露敏感内容。

### Prince PDF 导出

报告 PDF 使用本地静态管线，不启动 Chrome、也不在转换时访问 CDN：先以与 WebUI 一致的
`marked` 解析 Markdown，再把 `\(...\)` / `\[...\]` 公式替换为 KaTeX 静态 HTML 和
MathML，最后由 Prince 排版。KaTeX CSS 与字体会复制到临时 HTML 目录，因此 Prince 可离线读取。
公式渲染脚本受 Astro/TypeScript 检查；修改 `report-site/scripts/render-markdown-katex.mjs`
后应运行 `cd report-site && npm run check`。

先在 `report-site/` 安装锁定的 Node 依赖，并按 [Prince 官方下载页](https://www.princexml.com/download/16/)
安装 `prince` 命令；免费版可以使用，但 PDF 右上角带水印。

```bash
cd report-site && npm ci
cd ..
.venv/bin/python tools/convert_md_to_pdf.py data/reports/auto/report_YYYYMMDD.md
# 或指定目标位置
.venv/bin/python tools/convert_md_to_pdf.py /tmp/report.md /tmp/report.pdf
```

KaTeX 不支持的公式会在生成 PDF 前失败并打印严格解析错误；使用
`tools/fix_summary_formulas.py` 可将该错误反馈给 FormulaFixer。该路径支持 KaTeX 已实现的
复杂环境（包括 `cases`、`matrix`、`aligned`），但不是完整 XeLaTeX 兼容层。

### 近期相关性重评与报告刷新

`reevaluate_recent_relevance.py` 默认只读预览，按入库日期选择全部 C、实验技术/聚变候选 D，
并以固定种子抽查剩余 D 最多 100 篇；有人工审核记录的论文全部跳过。日期兼容 `YYYYMMDD`
与 ISO 格式。首次执行默认当天及前 29 天，续跑默认复用 journal 的日期，跨日也不会漂移。

重跑指定周内已判断的全部类别（包含初筛后待全文的文章、跳过人工审核）可运行：

```bash
.venv/bin/python tools/reevaluate_recent_relevance.py --judged-window \
  --since 2026-09-21 --through 2026-09-27 \
  --journal data/relevance_reassessment/20260927-week.sqlite --execute
```

该模式按初筛或终审日期筛选，不按入库日期；省略 `--execute` 只读预览。
续跑保留 `--judged-window` 和相同 journal；新旧判断逐篇保存，历史报告不会自动刷新。

```bash
# 预览，不创建 journal 或修改论文
.venv/bin/python tools/reevaluate_recent_relevance.py \
  --through 2026-09-21 --journal data/relevance_reassessment/20260921.sqlite
# 实际重评；首次验证可加 --limit 5，随后去掉继续处理
.venv/bin/python tools/reevaluate_recent_relevance.py \
  --journal data/relevance_reassessment/20260921.sqlite --execute --workers 8
# 独立复核抽查中的正例，区分漏选和误判
.venv/bin/python tools/reevaluate_recent_relevance.py \
  --journal data/relevance_reassessment/20260921.sqlite --execute --review-audit
```

`--since`/`--through` 指定包含式日期范围，`--db` 可覆盖数据库，`--extra-dois PATH` 读取每行一个 DOI，
用于抽查确认漏选后扩展同窗口候选。`--limit` 限制本次任务数，`--workers` 不超过配置中的模型并发上限。
首次执行冻结候选集，续跑不会重新抽样。journal 的 metadata/items 保存原判断、新判断、选择原因、
规则指纹及执行状态；模型失败保留旧判断。`conflict` 表示执行期间证据或人工审核发生变化，应先检查，
不会自动覆盖。日期、数据库或 prompt 与旧 journal 不一致时拒绝续跑，需使用新的 journal。
`--review-audit` 保留初次抽查结果与独立复核结果；确认漏选时扩展候选并保留复核依据。

```bash
# 查看实际终审、待全文、待总结和入报资格统计
.venv/bin/python tools/finalize_relevance_reassessment.py \
  --journal data/relevance_reassessment/20260921.sqlite
# 只处理已有全文和缺失总结，失败总结会在 cohort 内重试
.venv/bin/python tools/finalize_relevance_reassessment.py \
  --journal data/relevance_reassessment/20260921.sqlite --process-ready
# 按原有每日/出版社限额补全文，随后终审和总结；不发送消息
xvfb-run -a .venv/bin/python tools/finalize_relevance_reassessment.py \
  --journal data/relevance_reassessment/20260921.sqlite --download
# 按原报告 DOI 集合刷新受影响公开报告，原件备份到 journal 同级 report_backups/
.venv/bin/python tools/finalize_relevance_reassessment.py \
  --journal data/relevance_reassessment/20260921.sqlite --refresh-reports
```

后处理只消费已应用的新结果，未取得全文的论文仍不能入报；成功的全文和总结不重置。
报告刷新保留原 ID、日期、scope 与已有非空 `report_date`，不会把新增论文塞进旧期。
如果原 sidecar 已包含论文而 `report_date` 遗漏为空，会补写原报告日期，避免晋升 B 后重复入报。
晋升 A/B 但总结未完成时，该期标为 deferred；处理完成后再次刷新。
默认状态查看不联网，`--process-ready`、`--download` 会消耗实际服务配额；
`--refresh-reports` 写本地报告，不部署网站。之后使用现有导出/构建命令更新站点产物。

```bash
.venv/bin/python tools/export_public_reports.py --out report-site/src/data/reports \
  --markdown-out report-site/public/downloads \
  --source data/reports/auto --source data/reports/legacy
```

新口径的合成验收案例在 `benchmarks/relevance_relaxed_20260921.jsonl`，不覆盖历史人工标签。
`.venv/bin/python tests/real/check_relevance_boundaries.py` 会调用配置模型并将结果保存到
`data/relevance_reassessment/relaxed-boundary-predictions.jsonl`；小样本结果不能代替真实语料精确率。

### `reset_pipeline.py`（全局状态重置）

重置失败状态或使论文重新进入报告队列。子命令：

```text
reset-crossref  reset-publisher  reset-mineru
reset-relevance  reset-summary  reset-report
```

所有子命令都要求交互确认。`reset-report --today` 可恢复当天误标记为已报告的论文；
`reset-relevance` 支持 `--all`、`--categories A,B,C` 或 `--dois DOI1,DOI2`；
`reset-summary` 支持 `--dois DOI1,DOI2` 精确重置异常总结。

单篇总结修复/重跑示例：

```bash
PYTHONPATH=src /path/to/paperscrawler-venv/bin/python \
  tools/reset_pipeline.py reset-summary --dois 10.1063/5.0335213

PYTHONPATH=src /path/to/paperscrawler-venv/bin/python \
  tools/run_pipeline.py --phases F
```

`reset-summary --dois` 只清空指定论文的 F 状态，不影响全文和相关性结果；随后 Phase F
只会消费 pending 的目标论文。修改总结 Prompt 后确实需要全部重生成时才使用
`reset-summary --all`，这会重新消耗所有论文的 LLM 配额。

### 其他工具

| 工具 | 常用命令 |
|---|---|
| `import_local_pdf.py` | `.venv/bin/python tools/import_local_pdf.py --doi <DOI> --pdf <PATH>` |
| `fix_summary_formulas.py` | `.venv/bin/python tools/fix_summary_formulas.py [--doi DOI] [--publisher NAME] [--dry-run] [--force]` |
| `dedup_doi_case.py` | `.venv/bin/python tools/dedup_doi_case.py --dry-run`；确认后去掉 `--dry-run` 执行一次性迁移 |

## 输出与数据

| 路径 | 内容 |
|---|---|
| `data/papers.db` | SQLite 主库 |
| `data/logs/` | 按日期分文件的运行日志，默认保留 14 天 |
| `data/reports/auto/` | 当前自动周报、解释页、public sidecar（公开） |
| `data/reports/legacy/` | 新机制前的历史周报及 sidecar（公开归档） |
| `data/reports/user/` | 组内特别报告及 JSON sidecar（不公开导出） |
| `data/mineru_output/` | PDF、MinerU 输出和 `full.md` |
| `data/raw/` | RSS、页面和错误快照 |
| `data/session_cached/` | Publisher 浏览器上下文 |

报告资格：必须完成 E3 `fulltext` 且采用有效相关性分类（有最新人工审核时以人工决定为准）。A/B 还要求 F summary success；C 从 `pipeline.report_adjacent_observation_since`（默认 `2026-09-07`）起作为邻近观察入报。尚未入报的 C 可以进入 Phase F，优先级低于 A/B。总结缺失时展示原文摘要和原文链接。设为空字符串可关闭正常队列中的 C。自动报告和预览遵循该日期，用户显式选择 DOI 时可直接纳入 C。自动报告还要求尚未设置 `report_date`。

报告速览按 A/B/C 分组，列出已经生成的一句话结论。逐篇相关性判断和整期分类说明均位于末尾。

报告展示遵循“没有内容就不显示”：字段完整值为 `未提供`、`暂无`、`无` 或空字符串时，Markdown、
HTML 和 Cloudflare Pages 都会隐藏该字段；某个总结章节没有任何有效字段时，章节标题也会隐藏。公开
JSON sidecar 会直接省略这些字段和空容器。类似“部分参数未提供，但给出了激光功率”这种仍包含实质
信息的句子会保留。该规则只影响报告展示，不会改写数据库中的规范化 Summary。

摘要清洗：RSS、CrossRef 和 Publisher 摘要进入数据库前会统一解码 HTML/XML 实体、移除
控制字符并压缩空白；数据库初始化会幂等修复已有标题/摘要，报告快照生成时还会清洗一次历史数据。因此 IOP 摘要中的
`&#xD;` 不应出现在新报告中。公开 JSON 的报告封装 `schemaVersion` 为 2，论文分析的
`summarySchemaVersion` 为 4。逐篇结构以 `content.papers[].summary.schema_version` 为准，旧总结仍可读取。旧版总结保留 `sections` 兼容投影。

### 更新出版社抓取模块

更新部署时同步 `src/sources/publisher.py` 和整个 `src/sources/publishers/` 目录。现有出版社标识和配置不变。
已有脚本仍可从 `sources.publisher` 导入抓取类与异常。只改解析规则时，可用 `.venv/bin/pytest -q tests/test_publisher_parse.py` 离线检查。

### 脚本访问数据库

项目脚本继续通过 `from db.database import DatabaseClient` 访问 SQLite。更新代码时请同步整个 `src/db/` 目录，已有数据库无需导出重建。

## 测试与故障排查

### 代码检查

在 Git 工作区根目录使用 Python 3.12 和 `requirements.txt` 中的依赖。质量检查还需 Git 和 Ruff（CI 使用 0.16.0）。下列命令不修改本机配置，也不向外部服务提交任务。

```bash
.venv/bin/python tools/check_quality.py
.venv/bin/python tools/check_quality.py --browser
```

默认执行下方选定的 Ruff 规则和核心测试，同时检查行与分支综合覆盖率是否达到 80%。`--browser` 在通过后继续运行离线 Chromium 回归，使用下节的 Playwright 浏览器设置。任一步失败会返回非零状态。邮件扩展可单独执行 `.venv/bin/python -m pytest -q extensions/email/tests`。

工具用 `git ls-files` 选择工作区当前文件，包含未提交且未忽略的新模块。在临时目录中将仓库的关键词和提示词示例复制到对应 YAML 路径，不复制项目的 `.env`、实际配置或 `data/`。测试子进程继承终端环境。覆盖率统计写入临时目录，结果输出到终端。直接运行 pytest 则使用当前工作区的配置，缺少关键词或提示词时请优先使用上述入口。

GitHub Actions 在 push、pull request 和手动调度时运行包含 Chromium 的检查。安装依赖和浏览器需要网络。工作流不传入生产密钥，不触发真实 API 集成测试。Pandoc、XeLaTeX 或 Node 渲染依赖未安装时，相应可选测试会跳过。

在项目根目录运行以下命令。Ruff 和 uv 为开发工具，Ruff 可通过 `uv tool install ruff` 安装。这里的规则覆盖语法、未使用导入、循环闭包、异常链和类型标注，完整规则可另行运行 `ruff check src tools tests`。

```bash
ruff check src tools tests --select E9,F,B,PLE,UP006,UP007,UP035,UP045,RUF034,RUF059,SIM114
uv pip check --python .venv/bin/python
```

### 测试

WebUI 浏览器检查也可以单独运行。使用 Playwright 默认的 Chromium，或设置 `WEBUI_CHROMIUM` 指向已有的 Chromium 可执行文件。若尚未安装，可先运行 `.venv/bin/playwright install chromium`（需联网）。

```bash
.venv/bin/python -m pytest -q tests/real/check_web_ui.py
```

该检查通过临时数据库和应用内请求验证桌面仪表盘、手机导航、组合搜索、连续审核、混合上传及报告纯文本回退。它拦截外部请求，不会提交 MinerU 任务。页面反馈显示在对应操作旁，手机端审核可直接点击保存按钮。

常规测试、覆盖率与真实服务检查分别运行以下命令。

```bash
.venv/bin/python -m pytest tests/ -v
.venv/bin/python -m pytest tests/ --cov=src --cov-branch --cov-report=term-missing
bash tests/real/run_all.sh
```

覆盖率命令使用仓库根目录的 `.coveragerc`：统计 `src/` 的行和分支覆盖，显示未覆盖行，
并以 80% 作为失败门槛。T1/T2 测试通过 mock 隔离浏览器、LLM、MinerU 和 CrossRef；
T3 会消耗真实 API 配额，谨慎运行。当前覆盖率报告用于发现重试、异常和配置边界，
不把真实服务连通性误当作离线覆盖。

### 流水线不动

检查当天的 `data/logs/PaperCrawler-YYYY-MM-DD.log`、`.env` Key、
`configs/settings.yaml` 中的 `skip_phases`，确认没有把所有阶段设为 true。

LLM 返回 HTTP 400 时，先看日志中的响应正文；如果提示 `invalid thinking.type`，将对应角色的 `thinking` 改为 `disabled` 或 `adaptive`，不要把 OpenAI Chat 的 `enabled` 直接当作 Messages 参数。

### Phase C 浏览器启动失败

先检查运行解释器和浏览器依赖：

```bash
.venv/bin/python -c "import importlib.metadata as m; print(m.version('camoufox'), m.version('cloakbrowser'), m.version('playwright'))"
.venv/bin/python -m camoufox fetch
```

按当前 `requirements.txt` 安装时，期望输出版本为 `0.5.8 0.6.1 1.62.0`。随后使用 `run_daily.sh` 或上面的
`xvfb-run ... --phases C`，不要直接使用未配置显示器的 `.venv/bin/python tools/run_pipeline.py`。
若只有某个来源 profile 失败，按上文备份并重建该来源目录；若 profile 重建后仍能启动但页面
返回 Cloudflare challenge，则不是 Python 环境故障。

### 摘要仍有实体或乱码

先确认数据库中的摘要是否含有 `&#xD;`、`&amp;#xD;` 或不可见控制字符。重新运行
Phase B/C 会用统一清洗链路覆盖有效摘要；仅重新生成报告时，ReportSnapshot 也会在
展示层清洗历史值。若是科学符号（如 `×`、`◦`）仍存在，这是预期行为，不应一律删除。

### 总结报告层级重复

新版总结按模型提供的速读和详解标题渲染。旧版 `llm_summary_result` 仍可按历史字段读取，历史报告继续使用原有结果。

### 总结内容过少或公式乱码

Phase F 会把缺少有效一句话结论或有效速读要点的 v4 响应标记为 failed。尚符合总结队列条件的论文可按 DOI 重置并重试。
历史 success 结果先运行 `fix_summary_formulas.py --dry-run` 查看候选，再去掉
`--dry-run` 执行修复。若内容本身不完整（例如除一句话外全部为 `未提供`），使用
`reset-summary --dois DOI` 后运行 `tools/run_pipeline.py --phases F`，不要只依赖公式修复。

### WebUI 启动失败

```bash
pip install -r requirements.txt
lsof -i :8080
LOG_LEVEL=INFO PYTHONPATH=src uvicorn src.web.app:app --host 127.0.0.1 --port 8081
```

如果由 systemd 管理，先检查服务状态和 journald：

```bash
systemctl --user status paperscrawler-web.service
journalctl --user -u paperscrawler-web.service -n 100 --no-pager
```

常见原因是 `ExecStart` 使用了不存在的 Python 路径、8080 端口已被占用，或 `.env`/配置文件权限不允许
服务用户读取。修改 unit 后需要重新执行 `systemctl --user daemon-reload`，再重启服务。

### 数据库锁

避免在 CLI 大量写入期间提交人工审核；WAL 只能减少冲突，不能消除并发写等待。

### Cloudflare Pages 部署失败

确认根目录 `.env` 中的 `CLOUDFLARE_ACCOUNT_ID`、`CLOUDFLARE_API_TOKEN` 和
`CLOUDFLARE_PAGES_PROJECT` 完整有效，再运行：

```bash
.venv/bin/python tools/deploy_report_site.py --dry-run
```

检查通过后直接运行 `.venv/bin/python tools/deploy_report_site.py`。Hugo 与 GitHub Pages 已停止维护。

## 相关文档

- [期刊栏目与来源故障案例](publisher-cases.md)
- [MinerU 参考](doc-MinerU-Usage.md) · [数据源调研](doc-Data-Sources-Invest.md) · [DeepSeek 错误码](doc-DeepSeek-ErrorCodes.md)

- [`README.md`](../README.md)
- [`docs/design.md`](design.md)
- [`docs/tasks.md`](tasks.md)
- [`docs/archive/`](archive/)
