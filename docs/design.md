# 项目需求与架构设计

> 本文只描述当前有效的需求、架构和设计决策。历史实施过程见 [`docs/archive/design-legacy.md`](archive/design-legacy.md)。

## 目标与边界

相关性口径采用 2026-09-27 修订版。A 核心标准不变；B 要求明确服务既有核心任务的证据，
仅有未来适配价值不构成 B。新增放宽范围统一最高为 C，且主贡献须与离子/质子加速机制、
实验室等离子体及激光相互作用、束流/毛细管/应用或这些任务中的 AI 有具体联系。
上述大方向不是整领域纳入清单。聚变最高 C，仅纳入有共享机制或诊断任务的研究；
一般约束综述、常规装置运行、堆工程、包层、燃料循环、结构材料与经济学无具体联系则 D。
外围激光、脉冲功率、探测器、光学控制适用同一门槛。空间天体主题不扩展。
各阶段共用范围与提示词。报告要求全文终审，A/B 另需总结成功，C 可用原文摘要临时填补。
子域以 `a_requirements`、`b_requirements`、`c_requirements` 分开表达等级条件；
`adjacent_examples` 仅为参考，不自动赋予 B。语境中的 `conditional_contexts`
表示须进一步判断的邻近对象，与真正无关的 `irrelevant_contexts` 分离。
重评工具支持按初筛/终审发生日期选取全部类别的 `--judged-window` 模式，
保留人工审核保护、原 cohort 冻结及逐篇新旧判断记录，用于规则调整后的周内完整重跑。

PapersCrawler 自动追踪配置的学术期刊，经过元数据补全、Publisher 页面抓取、两阶段相关性判断、PDF/MinerU 解析和 LLM 总结后，生成周报并通过静态站点发布。

- 研究范围由 `configs/keywords.yaml` 定义。
- 全文获取依赖使用者已有的机构访问权限，不提供绕过付费墙的功能。
- 单篇论文失败不得阻塞同阶段其他论文。
- 所有阶段状态持久化到 SQLite，支持断点续跑和精确重置。
- WebUI 是监控、报告阅览、人工相关性审核和 E2 PDF 补传工作台，不负责启动流水线或编辑配置。
- E2 补传、复用和 MinerU 提交前检查 PDF 首尾标记。DOI 核对跨进程共享文件描述符，读写切换时须同步缓冲区和文件偏移。暂存副本校验字节数和首尾标记后原子发布。
- WebUI 使用来源和文件名共同定位报告。预览与下载须指向同一个文件，渲染依赖缺失时显示纯文本。报告路由使用 FastAPI 同步处理器在线程池中读盘，公式仅还原到净化后的文本节点。审核页的外链沿用 E2 的 HTTP(S) 校验。
- Dashboard 复用首屏状态。人工审核保存时核对页面加载的最新审核 ID，避免过期页面追加冲突判定。数据库路由由 FastAPI 线程池执行。审核写入使用 BEGIN IMMEDIATE 串行核对同一范围的最新记录，内容相同则复用原 ID，冲突返回 409。
- 论文搜索和计数共用筛选条件，取数前校正页码。批量补传按用户选定的论文与文件逐一调用现有 E2 接口。同一读事务中先计数再取页，同日期按论文 ID 降序。上传进度只反映文件传输，服务端确认后才计为入队。
- WebUI 将页面行为置于 `static/js/`，模板通过转义属性与 JSON 提供初始数据，按需加载报告渲染依赖。审核、E2、Phase C 通过共享的 `setFeedback` 写入表单附近的状态区域，使用纯文本和 `data-feedback` 区分进度、成功和错误。
- 阶段图显示各状态占比，七日趋势图使用同一数量刻度。论文列表优先展示完整标题，审核页按需展开模型信息。七日统计保留原始 total_failed，图表使用 failed_not_reportable 排除已计入可报告的记录。
- APS 摘要不能证明正式发表。初筛通过且缺少可用全文线索时交给 Phase C 核实，明确录用证据沿用七天复查。 仅有 DOI 落地页或 submittedVersion 预印本不视为可用全文。已提交人工 PDF、已人工保留、有 PDF 地址、Crossref 全文链接或 OpenAlex 正式版及作者终稿 PDF 的候选保留原流程。最近一次出版判定为 accepted 的记录到期后即使已有摘要仍须复查。

## 项目结构

```text
configs/                 YAML 配置和 Prompt
data/                    SQLite、日志、缓存、报告和 MinerU 输出
docs/                    当前文档
docs/archive/            历史文档和完整流水账
deploy/systemd/          WebUI 的 systemd 用户级服务模板
src/
  config.py              路径常量、CFG 与配置入口
  configuration/         文件读取、默认值、提示词、模型校验和运行参数
  keyword_catalog.py     术语目录匹配与校验
  common.py              共享模型、异常、LLM 重试和熔断
  llm_protocol.py        LLM 端点、请求和响应映射
  db/                    SQLite 客户端、迁移与分业务的数据访问模块
  sources/               RSS、CrossRef、Publisher 抓取
    publisher.py         出版社抓取类与异常的统一导入入口
    publishers/          共享抓取逻辑与各出版社适配器
  pipeline/              Phase A/B/C/E/E2/E3/F/G
  processors/            LLM、MinerU、报告和通知
  web/                   FastAPI WebUI
    routes/              按功能划分的 FastAPI 路由
    shared.py            数据库连接、模板与路径检查
tools/
  run_pipeline.py       推荐 CLI/cron 入口
  reset_pipeline.py     状态重置
  preview_report.py     不污染数据库的报告预览
  rebuild_historical_reports.py 按 created_date 窗口批量重建旧周报
  log_report.py         日志统计、筛选和查看
  keyword_audit.py      关键词目录校验与语料覆盖审计
  sample_relevance_audit.py 旧初筛结果的确定性分层抽样
  evaluate_relevance.py 相关性 benchmark 评分
  import_local_pdf.py   手动导入 PDF
  export_public_reports.py 公开 JSON 导出
extensions/email/       独立的手动报告投递工具
report-site/
  src/                  PapersCrawler 独立 Astro 报告站点源码
  scripts/sync-reports.mjs 构建前同步并校验报告 JSON
  package.json          Astro/Wrangler 构建依赖
```

### 出版社模块

流水线和工具统一从 `sources.publisher` 导入抓取类和异常。`pipeline.base.SCRAPER_MAP` 负责将配置中的出版社标识映射到抓取类与会话目录。共享代码和具体解析器都在 `src/sources/publishers/` 下。

| 文件 | 职责 |
|---|---|
| `base.py` | 浏览器生命周期、时间预算、预热、通用元数据提取和解析接口 |
| `pages.py` | 文章页访问、页面就绪判定、离线 HTML 读取和错误快照 |
| `pdf.py` | PDF 下载、响应验证和下载诊断 |
| `diagnostics.py` | 页面与预热事件监听、诊断 URL 清理 |
| `errors.py` | 共享异常和响应状态检查 |
| `aps.py`、`nature.py`、`science.py`、`cambridge.py`、`aip.py`、`iop.py`、`optica.py` | 各出版社的解析规则和类级配置 |

适配器从 `.base` 导入 `BasePublisherScraper`，实现 `parse_page()`。页面与 PDF 方法共用同一实例的会话和访问预算。新增适配器时在统一入口导出类，在映射表中注册，并补充 HTML 样例和解析测试。

## 流水线

| 阶段 | 作用 | 主要输出 |
|---|---|---|
| A-RSS / A-CR | RSS 和 CrossRef 双源发现 | DOI、标题、链接、发现来源 |
| B | CrossRef → OpenAlex 元数据补全 | 作者、日期、期刊、摘要、全文候选 |
| C | Publisher 页面抓取 | 页面摘要、正文链接、PDF 链接 |
| E | 标题/摘要高召回初筛 | `relevance_screen_*` |
| E2 | 受持久化配额保护的 PDF 下载和 MinerU 解析，记录下载前诊断 | `mineru_*`、`full.md` |
| E3 | 正文相关性终审 | `llm_relevance_*` |
| F | LLM 结构化总结 | `llm_summary_*` |
| G | 自动报告和解释页 | `data/reports/auto/` |

E2 按候选记录预热超时和 Accepted Paper 信号，并沿用 `fulltext_download_events.details_json` 保存最终尝试的诊断。预热监听器只在当前候选的文章页导航期间存在。候选级日志保留 DOI 与来源，子请求仅按域名和资源类型汇总。

APS 文章页与 E2 都能识别论文状态标签和 `apsPageData.pageType=accepted_paper`。另有独立的 `/accepted/` 地址信号。忽略全站筛选弹窗。详见[待发表复查](#文章判定与样本)。

只有 E3 正文终审成功且依据为 `fulltext` 的论文才具备入报资格。A/B 还须总结成功。启用日期后的 C 可以使用已有总结或原文摘要入报。

相关性分类面向“是否值得进入组内报告”，不把原创实验作为唯一正向证据：实质内容由核心方向主导、提供技术综合/比较/路线图价值的综述可判 A。B 类要求方法或器件是实质贡献，能明确指出对核心任务的参考价值及适配限制；实验、理论、数值研究和技术综述均可提供证据。adjacent example 仅为示例，不要求已展示直接迁移。仅背景提及、使用相同软件或泛泛潜在用途仍不足以判 B。

人工 benchmark 只能测量其样本分布上的质量。历史审核队列主要来自已经通过旧摘要门禁并取得全文的论文，不能用于证明大量摘要 D 没有漏检。`tools/sample_relevance_audit.py` 因此按 publisher/year 总体占比、使用最大余数法对旧 D 做确定性比例分层抽样，避免小来源被等额过采样。输出同时包含旧 `predicted_category` 与待填写 `gold_category` 的 JSONL，也可将同一快照注册为 WebUI cohort；这是校准 Phase E recall 的独立样本，不修改流水线状态或正式人工覆盖层。

### 元数据文本清洗

RSS、CrossRef 和 Publisher 页面都经过 `common.clean_extracted_text()` 再进入数据库或
LLM。清洗顺序是 HTML/XML 实体解码（包括双重编码的 `&amp;#xD;`）、Unicode NFC
规范化、不可见控制字符移除、断行连字符合并和空白压缩。这样 IOP 页面中的字面量
`&#xD;` 不会进入摘要、相关性 Prompt 或报告；数据库初始化还会运行幂等的
`normalize_metadata_text()` 迁移，修复已有标题/摘要。ReportSnapshot 仍会再做一次清洗，
兼容迁移前生成的内存数据或外部导入数据。科学符号（例如 `×`、`◦`）不作为噪声删除。

## 数据模型

### SQLite 客户端的模块分工

`db.database.DatabaseClient` 负责创建和关闭连接、配置 WAL、校验动态列名。八个混入类通过同一个客户端实例访问 `self.conn`，各模块不单独打开连接。跨模块调用沿用原事务边界，例如元数据模块调用全文模块的 `_store_fulltext_locations` 时由元数据模块提交。

| `src/db/` 下的文件 | 职责 |
|---|---|
| `schema.py` | 建表、索引、兼容迁移和历史数据清理 |
| `papers.py` | 发现与过滤、待处理队列、列表、状态更新与重置 |
| `metadata.py` | Crossref、OpenAlex、出版社页面元数据与重试 |
| `relevance.py` | 初筛、全文判断与人工复核 |
| `audit.py` | 历史抽样批次与审核记录 |
| `fulltext.py` | 候选链接、PDF 配额、MinerU 和 E2 恢复 |
| `reports.py` | 总结队列、结果保存、入报与标记 |
| `statistics.py` | 浏览器访问事件、运行计数与阶段统计 |

共享类型定义在 `models.py`，共享 SQL 片段定义在 `sql.py`。二者由 `db.database` 重新导出。业务模块直接从定义处导入，避免循环依赖。新增方法时选择对应的模块，避免多个混入类定义同名方法。

### `papers` 主表

每篇论文一行，保存元数据和各阶段状态。常用字段：

- 标识与元数据：`id`、`doi`、`title`、`abstract`、`journal`、`publisher`、作者、日期和 URL。
- 发现来源：`discovery_source`，可为 RSS、CrossRef 或二者。
- E 初筛：`relevance_screen_status/category/confidence/reason/model`。
- E2：`mineru_parse_status/error/date`、`mineru_output_dir`。
- E3：`llm_relevance_status/category/confidence/reason/basis/model`；发生独立复核时另存 `llm_relevance_review_model` 与 `llm_relevance_pre_review_category`。
- F：`llm_summary_status/error/date/result`。
- G：`report_status`、`report_date`。
- Publisher 重试控制：`publisher_page_retry_count`、`publisher_page_retry_after`、
  `publisher_page_failure_kind`。Bot Manager/验证码失败使用这三个字段做冷却和隔离；
  旧记录仍可由错误文本中的 `bot block` 识别。
- OpenAlex 状态：`openalex_metadata_fetched_*`；字段来源记录在
  `abstract_source` 与 `metadata_provenance_json`。

状态通常为 `pending`、`success`、`failed` 或 `skipped`。新增字段通过 `DatabaseClient.init_db_papers()` 渐进迁移。

### 辅助表和文件

| 名称 | 用途 |
|---|---|
| `fulltext_download_events` | 每日/每出版社 PDF 尝试配额审计，失败也占额 |
| `browser_backend_events` | Phase C/E2 浏览器后端、操作结果、耗时、回退类型、代理路线与重试序号审计 |
| `paper_fulltext_locations` | Crossref/OpenAlex/Publisher 全文候选地址及来源优先级 |
| `relevance_reviews` | 追加式人工审核记录，保存结论、备注、审核人以及当时的 LLM 分类、confidence 和各阶段模型 ID 快照 |
| `relevance_audit_items` | 摘要门禁抽查 cohort 的不可变抽样与旧初筛快照 |
| `relevance_audit_reviews` | 摘要门禁抽查的追加式人工标签；不参与有效相关性分类 |
| `relevance_audit_cohorts` | 抽查总体规模、筛选条件、seed、分层方法与样本哈希；阻止同名批次被替换或追加 |
| `skipped_dois` | 永久跳过的非研究文章 DOI |
| `data/mineru_output/.../full.md` | MinerU 全文，供 E3/F/人工审核读取 |

人工审核不覆盖 `papers` 中的 LLM 原始结果；同一 DOI 的最新审核记录按最大 `id` 作为当前审核结果。
报告与总结阶段使用“有效相关性分类”：没有人工审核时取 E3 的
`llm_relevance_category`，有最新人工审核时取 `relevance_reviews.decision`。因此人工 A/B
可使原本 C/D 的论文进入 Phase F/G。人工 C 按启用日期和报告资格进入总结或报告。人工 D/uncertain 会阻止其进入总结和报告。
报告快照和 WebUI 论文列表的分类筛选、计数与展示均使用有效分类；原始 LLM 分类继续保留用于追溯。
报告快照同时使用有效分类和人工备注（备注非空时）作为展示依据。

## 配置模型

配置来源分工如下：

| 文件 | 内容 |
|---|---|
| `.env` | LLM endpoint/API Key、模型目录 URL、MinerU Token、CrossRef 邮箱和 ntfy topic/token |
| `configs/settings.yaml` | 阶段开关、模型、配额、延迟、重试、通知 |
| `configs/publishers.yaml` | 期刊、RSS、ISSN、Publisher 和启用状态 |
| `configs/keywords.yaml` | `context_gates`、`irrelevant_fields`、`keyword_catalog`、`scope_definition` |
| `configs/prompts/*.yaml` | relevance、summary、formula fix Prompt |
| `data/journal_overrides.json` | 可选期刊覆写，仅 `--all` 的 Phase A 读取 |

阶段开关位于 `configs/settings.yaml` 的 `skip_phases`。`--daily` / `--weekly` 遵守开关，`--all` 使用 `force=True` 忽略开关；强制运行期间只临时覆盖运行时 flag，阶段结束后恢复原配置。
`pipeline.max_papers_per_phase` 是每个阶段的全局上限，不按 Publisher 重置。Phase F 优先查询全文终审成功且有效分类为 A/B 的论文，再按入库日期查询启用窗口内尚未入报的 C。

### 配置加载和更新

`src/config.py` 保留路径、加载函数和共享 `CFG` 入口。内部模块位于 `src/configuration/`，直接接收文件路径或待更新的配置对象，避免反向导入入口。

| 文件 | 职责 |
|---|---|
| `defaults.py` | 在加载 dotenv 后构建启动默认值，为五个模型角色分别创建独立字典 |
| `loaders.py` | 读取 YAML 和关键词 |
| `prompts.py` | 总结提示词后备文本、研究范围和 JSON 示例渲染 |
| `providers.py` | 校验 Provider、协议、模型与凭据，应用重试和复核参数 |
| `settings.py` | 按顺序应用 Provider、流水线、下载、OpenAlex、来源访问、公式设置 |

`reload_config()` 以启动默认值的深拷贝构造临时配置，再读取总结提示词和 YAML。参数校验抛出异常时，原配置保持不变。成功后更新原有 `CFG` 实例并清理临时字段，删除的 YAML 字段恢复默认值。消费者通过 `from config import CFG` 获取对象，使用时读取属性。嵌套角色字典会被替换，调用方不应跨重载缓存字典引用。

### LLM 协议适配

LLM 调用在 `common.call_llm_api_with_retry` 统一执行重试、熔断和响应提取。处理器只构造内部规范化的 `model/messages/thinking` 请求；配置中的每个角色通过 `protocol` 选择线协议：

- `openai_chat` 将请求发送到 `/chat/completions`，保留 OpenAI 风格的 `choices[0].message.content` 解析。
- `openai_responses` 将 system 消息转换为 `instructions`、其余消息转换为 `input`，发送到 `/responses`，并从 `output_text` 或 `output[].content[].text` 提取回答；`response_format` 转换为 Responses API 的 `text.format`。
- `anthropic_messages` 将 system 消息拆为顶层 `system`，发送 `max_tokens` 和 `messages` 到 `/messages`，并从 `content` 文本块提取回答。

协议适配层负责请求头、端点和响应结构转换。`llm.providers` 为每个后端保存 URL、密钥环境变量名和五个角色；`llm.active_provider` 在启动或热加载时原子选择整套配置，不在请求失败时自动跨 Provider 切换。模型目录只由 `tools/check_llm_config.py` 显式检查，不阻塞流水线启动。旧的全局 `LLM_BASE_URL`/`LLM_API_KEY` 仅在没有 Provider 配置时兼容读取并警告弃用。Responses 与 Messages 的思考参数不直接发送 OpenAI Chat 的 `thinking` 字段；Responses 可选用 `reasoning_effort`。

内置配置集包含 Command Code、OpenRouter 和 DeepSeek 官方 API。DeepSeek 使用 OpenAI-compatible `https://api.deepseek.com/chat/completions`，五个角色统一指定官方当前模型 ID `deepseek-flash`，但仍保留各角色的 thinking、timeout 和输出上限。

当前 Command Code 配置按角色选择协议和模型：Phase E 与 E3 使用在人工审核集上实测效果更好的 flash 模型；`relevance_escalation` 只在 E3 主判跨越 A/B 与 C/D 边界时调用第二模型，其中 `C → A/B` 是最高风险变化，而不是依赖未校准的 confidence。Phase F 和 FormulaFixer 各自使用独立角色。模型均采用服务返回的精确 ID，并随相关性结果写入数据库；可通过 Provider 的 `model_list_url` 诊断。模型名称不代表本任务上的效果：当前 37 篇对照中 V4 Pro 的整体 A/B F1 低于 V4 Flash；GOAT 虽包含 GPT-5.6 Sol，但其用量成本不适合批量全文复核；套餐内 Sonnet 5 调用返回 `MODEL_NOT_IN_PLAN`。

LLM 文本进入 JSON 解析前还会做一次边界清洗：提取 Markdown ` ```json ... ``` ` 或前后夹杂说明中的 JSON 对象，修复常见的裸 LaTeX 反斜杠和字符串内英文引号，再交给标准 JSON 解析器。该兼容层只修复明确的格式问题，无法替代模型输出校验；解析失败仍会按单篇错误隔离并保留 pending/failed 状态。

### FormulaFixer 独立角色与并发

FormulaFixer 是 Phase F 总结后的可选文本后处理，不复用相关性角色。模型协议、模型、思考模式和超时位于每个 Provider 的 `roles.formula`；`formula_fix` 只保存开关、修复轮数和独立并发上限。

FormulaFixer 在校验和 LLM 修复之前先执行确定性的预包裹：保留已有 `\(...\)` / `\[...\]`，并为含 LaTeX 命令或显式上下标的裸数学片段保守添加 `\(...\)`。LLM 回复也经过同一预包裹后再验收，因此即使模型遗漏分隔符或请求失败，写回内容也不会退回已识别的裸公式。

若本机可运行 `report-site/scripts/render-markdown-katex.mjs`（Node.js + `marked` + `katex`），FormulaFixer 会对预包裹后的公式执行 KaTeX 校验。`formula_fix.max_repair_rounds` 定义每个字段最多几轮“预包裹 → 校验 → 带错误的 LLM 修复 → 预包裹并再校验”，默认一轮；只有最终通过时才替换预包裹文本，超过轮数则保留本地预包裹结果。Node 或依赖不可用时该验证器静默降级，保留启发式和 LLM 修复行为。KaTeX 支持的 `cases`、`matrix`、`aligned` 等复杂环境允许保留；不把 KaTeX 的子集限制误判为完整 LaTeX 语义校验。

该拆分避免公式修复占用总结并发池，也避免主线程逐篇等待所有修复请求。默认仍通过 `needs_fix()` 跳过无需修复的文本；如果只需要先完成总结，可将 `formula_fix.skip` 设为 `true`。

### 关键词目录与效果评估

`scope_definition` 是给 LLM 的自然语言分类本体，描述研究对象、A/B 边界和排除语境；`keyword_catalog` 是可审计的术语目录，每个条目包含稳定 `id`、术语/别名 `terms`、目标 `subdomains` 和可选说明。目录用于检查兴趣点是否配置、为 Prompt 提供召回提示、扩展正文证据词汇，以及在标题/摘要语料上统计实际命中。

目录命中不是相关性结论。Phase E 仍依据标题/摘要、语境门控和领域定义做高召回 LLM 初筛，Phase E3 再用正文作最终判定。效果评估使用小型人工标注 JSONL benchmark，覆盖 A/B 正例、C 邻近例和 D 困难负例，同时报告四分类混淆矩阵和 A/B 对 C/D 的 precision、recall、F1。WebUI 的人工审核记录也可作为持续增长的真实评估集，且不覆盖原始 LLM 结果。

## 关键设计决策

Crossref 期刊发现的回溯日期只在本轮所有查询和对应入库均成功后推进。首次失败时用 `retry_from` 保存查询起点，成功后以 `last_successful_run` 取代。RSS 和 Crossref 在同一次插入中写入论文与入库日期。E2 优先检查可复用的本地文件和下载配额，再读取候选地址或进行网络补查。实际预约仍在 SQLite 事务中进行。全文候选和论文 DOI 查询使用与 `LOWER(doi)` 匹配的索引。

### 1. 两阶段相关性判断

E 只用标题和摘要做高召回筛选；A/B/C 和低置信 D 进入 E2/E3，E3 使用全文作最终判断，避免摘要降级入报。每次 E/E3 写入同时保存精确模型 ID。历史人工集中，E3 改变 14 篇时新增 10 个错误、修正 2 个错误，且 8 个 `C → A/B` 中有 7 个是假升级。因此 `relevance_escalation.transitions` 默认覆盖所有 A/B ↔ C/D 变化，并把 `C → A/B` 作为人工队列最高优先级。第二模型基于全文独立判定并覆盖主判结果，同时保存主判类别和复核模型；复核失败则保留失败状态等待重试，不接受未经复核的跨边界结果。该路由按类别变化触发，不按模型自报 confidence 触发。

研究范围保留人工校准的 A 核心边界：激光驱动离子/质子、明确列出的基础激光等离子体过程和放电毛细管工程。电子 LWFA/DLA 与电子/gamma/X-ray 应用不能借“laser-driven particles”扩张进 A。数值算法、波前控制等须明确服务既有核心任务才进入 B；新增外围方法仅按有具体联系的 C 判断。单纯使用 PIC/FLASH/MHD 等软件不构成相关证据。分类总规则优先于子域中的宽泛参考示例，聚变最高 C，不能借方法参考升 B，也不整体纳入。空间天体主题不扩展。

近期重评使用独立 SQLite journal，不迁移主库 schema。metadata 保存日期窗口、主库路径、规则版本及 prompt 指纹；items 保存 DOI、选择原因、原分类/报告归属、证据指纹、新结果和应用状态。结果就绪后以事务写回，检测并发证据变化和人工审核；任何已有人工审核的论文都不进入自动重评。默认预览不写库，跨日续跑复用窗口；失败可重试，已应用记录不重复调用模型。抽查正例独立复核后，再决定是否扩展候选。

后处理只消费该 cohort，复用现有全文和成功总结。报告刷新按原 sidecar DOI 集合重建，保留报告 ID、日期、scope 和已有非空 report_date；历史重建曾遗漏 report_date 的已入报论文按原 sidecar 日期补齐归属，防止晋升 B 后重复入报。新 B 总结未完成时延后刷新，原件备份。新增合格论文留在正常报告队列，不按历史日期重新分配报告。

人工审核是 E3 之后的可选覆盖层。审核记录采用追加式审计，按同一 DOI 的最大 `id` 取最新决定；
Phase F/G 和预览报告复用有效分类。A/B 必须总结成功才入报。C 从配置的入库启用日期起，尚未入报时进入总结队列，属于邻近观察。Phase G 收录符合条件的 C，优先展示成功的全文总结，缺失时展示原文摘要。启用日期及入报状态限制历史 C 自动回灌。

### 2. CrossRef 摘要优先与延迟页面访问

OpenAlex 批量请求和逐篇合并分开处理。单篇字段或链接格式异常时回滚对应元数据事务，保留其他 DOI 的状态并继续处理下一篇。数据库操作故障向上抛出，避免将整批标为来源错误。

OpenAlex 响应 DOI 错配时在同一请求预算内退避重试，拒绝合并错配记录。Phase B 为历史错配单独查询前日及更早的失败行，每次按日期升序补查至多 50 篇，优先保留新任务名额。Phase C 分开记录文档提交前超时和提交后字段不全。明确的代理连接错误终止该出版社本轮访问。

Nature 解析器优先读取 `citation_doi`，缺失时使用 `dc.identifier` 或旧拼写 `dc.Identifier`。解析得到的 DOI 继续由 Phase C 和 E2 与目标 DOI 核对。

Publisher 页面不是相关性初筛的硬依赖。若 B 阶段已经成功写入有效 CrossRef 摘要，C 阶段默认
跳过该论文的浏览器访问；E 直接使用摘要完成初筛。只有 E2 需要 PDF 且数据库没有 `pdf_url`
时，才对这类论文执行延迟页面访问，尝试补齐 PDF 链接。全局开关为
`publisher.skip_if_crossref_abstract`，特殊 Scraper 可在类级别声明不适用。

CrossRef 请求失败或任一关键字段（标题、作者、日期、摘要）缺失时，B 阶段对同一 DOI 查询 OpenAlex singleton Work。OpenAlex 只补充数据库
中缺失的字段，不覆盖 CrossRef 非空值；`abstract_inverted_index` 会重建为纯文本摘要。两者
都没有摘要时才进入 Publisher Scraper。CrossRef `link` 和 OpenAlex 外部 OA locations 会进入
`paper_fulltext_locations`，默认排除 `content.openalex.org` 托管下载。缺少数据库 `pdf_url`
时，E2 不把这些候选中的文章页或 DOI 页冒充 PDF；默认先通过 Publisher 页面解析下载链接，
IOP 已有明确 PDF 候选时优先尝试该地址。只有明确的 PDF 候选交给下载器。这样可处理 Nature
Article in Press 使用的 `_reference.pdf` 等非标准文件名。Phase C 摘要代理与 Phase E2 PDF
路由隔离：E2 的 HTTP Session 设置 `trust_env=False`。默认使用机构网络，确认开放的 PDF 可在直连失败后使用共享代理，Optica 使用来源专属代理。
多个已确认候选地址按来源优先级依次尝试。

明确的 PDF 候选包括 IOP 的末尾 `/pdf` 端点；IOPScraper 设置
`prefer_known_pdf_candidates=True`，E2 优先尝试已有候选，缺少候选时通过文章页发现链接。
其他解析器默认保持页面优先，以便发现 Nature 等出版社的版本专用链接。HTTP 200 仍可能是验证码页，HTTP
回退必须检查页面内容；IOP 解析应将验证码识别为访问阻断，避免误报为 PDF 地址不存在。
浏览器 PDF 下载兜底同时支持内联响应与附件事件，通过响应字节或 `Download.path()`
读取文件并校验 `%PDF-`。Firefox 内置 PDF.js 查看器可能无法提供导航响应正文，查看器
保存动作也不保证触发 Playwright 下载事件；识别到内置查看器后，读取
`PDFViewerApplication.pdfDocument.getData()` 的完整原始字节，并校验文件头。
读取 Firefox 查看器时处理窗口与字节数组的 Xray 包装，数据加载受剩余导航预算限制；
本机真实浏览器测试验证完整文件一致性，而非仅依赖 HTTP 状态或下载按钮动作。
Chromium 内置查看器的导航正文可能是占位 HTML；仅在 PDF 响应及固定扩展标记匹配后，
从同一浏览器页面 fetch 最终 PDF URL，保留 Cookie 并受剩余预算限制，所得字节同样校验文件头。
导航因附件下载中断时仍保留下载事件，监听器在操作结束时清理。
独立 `tools/diagnose_iop.py` 汇总只读数据库、错误快照与可选实时响应，诊断 profile
独立于生产缓存，不写论文状态、不调用 MinerU、不发送通知；可仅导航 PDF，跳过文章页
和预热以隔离查看器问题。成功 PDF、指纹与响应证据保存在独立运行目录供复核。

浏览器运行时固定为 Python 3.12 项目环境中的 Camoufox 0.5.8、Cloakbrowser 0.6.1
和 Playwright 1.62.0。这样避免仅使用宽范围依赖时重新解析出未经项目验证的组合；
无桌面环境必须由 `xvfb-run` 提供显示器。持久化 profile 属于可重建缓存，单个 profile
出现启动异常时应先备份并重建该来源目录，不应修改数据库状态或降级整个浏览器栈。
升级需同时检查 Python 包与浏览器文件；Camoufox 优先使用发布包配对构建，避免旧通道
覆盖使升级后的包继续启动未经配对的浏览器。依赖锁定前分别验证两套后端的真实 PDF 下载。
本机 Camoufox 使用配对的 Firefox 156.0.1-beta.36；Cloakbrowser 无登录模式使用
Chromium 146.0.7680.177.5，包升级与浏览器构建更新分别核对。

元数据合并采用非空覆盖：CrossRef 空字段不擦除 RSS 已有信息，OpenAlex 仅填空，Publisher
页面返回的空作者列表、PDF URL 或页面日期也不擦除已有上游字段。OpenAlex
网络查询按配置并发执行，数据库合并仍在主线程串行完成。E2 后续成功时清除先前的 MinerU
错误，避免状态与错误信息矛盾。

### 3. 关键词不是单独的过滤器

术语目录与领域化筛选分离。这样 `plasma`、`diagnostics`、`EMP` 等多义词不会因为一次字符串命中直接进入报告；目录负责可见性和审计，`context_gates`、`irrelevant_fields` 和 `scope_definition` 负责语境、主贡献和分类。

### 4. 全文下载配额

E2 将本地有效 PDF 与联网下载按来源分组处理，本地解析不依赖浏览器、不消耗下载配额或下载等待。出版社尚未发布时停止出版社尝试，仍可使用已验证的独立开放版本。没有合格开放来源则记为 skipped；来源冷却和配额延期记为 deferred。下载间隔仅在下一篇需要联网下载时等待，不在组末尾空等。

E2 使用 `fulltext_download_events` 通过事务占位，按 Asia/Shanghai 自然日限制总尝试数和单 Publisher 尝试数。同一 DOI 当天最多进行一次实际下载，失败也计入配额；重定向后才确认的 Accepted Paper 记为 `skipped/not_yet_published`，不计入配额。

### 5. 错误隔离与重试

Phase C/E2 审计分别记录预热、文章页与 PDF 请求。预热收到验证响应时按 `prewarm` 记账，浏览器启动失败使用 `launch`。新增的 `browser_backend_events.response_json` 保存 HTTP 状态、最终域名、已识别的登录地址、`CF-Mitigated` 和 Ray ID。WebUI 仅展示这些响应字段及审计中的原因分类，查询页接受阶段和精确 DOI。历史事件的响应字段为空时展示缺失状态。

Phase C 在主文档提交后按 DOI 和目标字段判断文章就绪。Phase E2 优先复用本地 PDF，并按开放证据与版本选择直接 PDF。明确验证、权限拒绝和限流会停止访问对应来源。

MinerU 上传后在输出目录原子保存 `.mineru-task.json`（`batch_id`、`sha256`、`filename`），
轮询或结果下载暂时失败后续查原任务；只有任务明确不存在/终止失败或输入改变时重新提交，
完成后移除记录。无数据库迁移；旧日志中的任务 ID 不自动导入，记录损坏时停止该篇。

生产 Phase C 的页面尝试默认预算 60 秒，辅助预热和单次导航各上限 30 秒。瞬时导航故障的单次重试共享同一截止时间。页面获取按尝试清除 HTML，失败快照仅使用当前目标页。
页面访问和预热超时在日志及运行摘要中标注操作及时间上限（秒）。超时后仍保留已识别 Bot 的冷却、隔离状态和来源连续失败中止策略。PDF 预约在现有事务内区分总次数上限、出版社次数上限和同 DOI 当日重复预约。

运行指标新增 `failure_counts`（阶段到失败来源记录数）和 `error_samples[].source`。
只统计本次写入且仍为 failed 的来源/阶段记录，数量不受示例截断影响；B 包含 CrossRef 与
OpenAlex 的独立失败。OpenAlex 的状态、错误和日期通过同一 SQL 更新，使运行历史触发器读到当前错误。OpenAlex 补全结果单独报告，不覆盖 CrossRef 原始状态，故已补全论文
仍可能对应 source-level partial。成功或 skipped 的说明不会再触发 partial。

- Phase 级异常由 runner 收集并继续后续阶段。
- 单篇异常写入对应 error 字段，不影响同阶段其他论文。所有持久化异常使用
  ``异常类名: 诊断消息`` 格式并限制为 500 字符，例如 ``LLMAPICallError: ...``、
  ``JSONDecodeError: ...``；这样日志、Dashboard 和 ntfy 汇总无需猜测原始消息即可区分
  API、响应解析和未知程序错误。预期业务结果（如无 Publisher URL）也写入稳定原因
  ``MissingPageURL``，不会只留下 failed 状态。
- CLI daily 默认重置普通 Publisher、MinerU 和 LLM 相关性的 failed 状态。Publisher 页面被
  Bot Manager/验证码拦截时，C 阶段将 `failure_kind` 记为 `bot_block`，递增重试次数并写入
  `retry_after`；daily 只在冷却结束且未达到 `source_access.bot_max_retries` 时自动重置，达到上限
  后保持隔离，不再无限重复启动浏览器。历史错误文本含 `bot block` 的旧记录也按隔离处理。
  `tools/run_pipeline.py --retry-bot-blocks` 可显式重置论文级冷却和隔离，并允许已标记为 Bot 阻断的论文
  跳过摘要短路。来源级冷却继续生效。验证页沿用配置的 Bot 冷却，登录或权限拒绝的来源冷却为 15 分钟。
- Phase C 与 E2 共用来源专属路由。Phase C 的普通来源依次尝试直连、共享代理和代理上的浏览器后端回退。E2 的出版社下载使用现有直连或来源专属代理；开放候选使用独立 HTTP 传输。在挑战、权限拒绝或限流后暂停对应来源，浏览器后端回退仅用于可回退的故障。
- 浏览器后端由统一适配层启动。每次换路由或后端前关闭当前上下文，以免嵌套同步 Playwright manager。E2 回退只服务本篇，下一篇从常规路由和主后端开始。浏览器审计按 DOI 和尝试阶段记录结果、耗时、`fallback_kind` 与 `proxy_route`，保留旧事件兼容性。审计写入失败只告警。
- LLM 请求支持指数退避和 circuit breaker。
- LLM 支持按角色切换 OpenAI Chat Completions 与 Anthropic Messages 协议；HTTP 4xx 错误会保留有限长度的服务端响应正文，便于定位网关参数不兼容。

### 6. 报告分离

报告先由数据库行构造统一的 ReportSnapshot，原子写入版本化 JSON，再从同一份内存结构渲染 Markdown；这样 Markdown 不再是结构化数据的唯一载体。自动报告写入 `data/reports/auto/` 并标记已报告；预览报告由 `tools/preview_report.py` 写入用户指定路径且不改数据库，同时生成同名 JSON sidecar。自动、用户选定和预览报告均按有效相关性分类筛选，人工决定覆盖 E3 分类；A/B 要求总结成功，启用日期后的 C 可用原文摘要入报。报告开头速览三组论文及结论，分类口径位于末尾。预览可按 `created_date` 使用 `--before-date YYYY-MM-DD` 设置严格日期上限，截止日当天不包含在内；内部的日期窗口查询也支持包含式上下界，供历史重建使用。`tools/rebuild_historical_reports.py` 默认合并扫描 `data/reports/legacy/` 与 `data/reports/auto/` 的报告日期，以相邻报告日期之间的 `created_date`（首份报告从最早记录开始）按当前数据库状态重建 Markdown 和当前 schema 的 sidecar，不修改 `report_date`。历史重建中累计首期仅保留 A/B，后续窗口收录全部 A/B/C；这是显式历史迁移策略，不改变日常自动报告的 C 启用日期。只有显式指定 `--export-public` 才会同步单份预览报告。`data/reports/user/` 保留历史用户报告及其 JSON 快照，当前 WebUI 只查看和下载。

公开 Astro 站点保持静态输出，但在浏览器端提供本期标题/作者/期刊/DOI/子领域搜索、A/B/C 过滤、展开偏好、复制与下一篇操作；“下一篇”按当前搜索与分类结果的可见 DOM 顺序导航。移动端使用悬浮目录和返回顶部入口。归档标题由发布日期生成，避免多期同名。公式由 Astro 构建期 KaTeX 转为自包含 HTML，不依赖访问时加载第三方 MathJax。APS 摘要保留段落后代文本；对于历史记录中出现明显公式空洞且已有 MinerU 全文的论文，ReportSnapshot 从全文 Abstract 章节恢复摘要并统一公式分隔符。

手机目录默认为约 44px 的折叠入口，点击论文后先收起再定位，焦点与吸顶偏移一致。
筛选隐藏规则统一使用 `[hidden]`；公式、表格和代码在自身容器滚动，底部入口保留安全区域。
本机真实 Chromium 检查覆盖六种屏幕宽度的目录、定位、筛选和横向溢出。

规范化 Summary 在数据库内部维持固定 schema 和 `未提供` 占位语义，便于质量门禁与重跑；展示层采用
稀疏输出：Markdown、HTML 和公开 JSON 递归忽略完整值为 `未提供`、`暂无`、`无` 或空字符串的字段，
对应章节没有任何有效子项时连章节标题也不显示。含有这些词但仍提供实质信息的完整句子不会被删除。

### 7. Phase F 总结 schema

Phase F 校验并保存 schema v4 到 `llm_summary_result`。顶层包含整数 `schema_version: 4`、`one_sentence`、`highlights` 和 `detail_sections`。两组有序条目均包含 `{title, text}`。一句话结论和至少一条有效速读要点是成功条件，详解可为空。模型依据论文选择标题、顺序和内容。Phase F 沿用本地文本修复和可选 FormulaFixer，也能复用数据库中的 MinerU 全文。

公开 JSON 封装为 `schemaVersion: 2`，`summarySchemaVersion` 表示当前生成版本。逐篇总结版本以 `content.papers[].summary.schema_version` 为准。旧固定字段和早期 Markdown 总结规范化为 v3，在读取时继续提供旧 `sections` 投影。已有报告和总结沿用保存的内容。全文总结失败的 C 类记录回退到可用原文摘要。

### 静态 KaTeX/Prince PDF 链路

报告 PDF 的规范渲染链路为 `Markdown → marked HTML → 静态 KaTeX HTML/MathML → Prince PDF`。
Node 渲染脚本使用 JSDoc 描述公式 token、校验错误及函数输入输出，并显式约束
`marked.parse()` 为同步返回，使 Astro/TypeScript 检查覆盖 PDF 的静态 HTML 准备流程。
Node 脚本先以唯一占位符保护 `\(...\)` 与 `\[...\]`，防止 Markdown 解析把公式中的下划线或
反斜杠当作文本标记；`marked` 解析其余内容后，KaTeX 以 `throwOnError: true` 阻断真实语法错误，
以 `strict: "warn"` 放行兼容性警告后渲染并替换占位符。静态 HTML 同目录包含复制的 KaTeX CSS/字体，Prince 无需执行 JavaScript 或
联网。公式错误会阻止 PDF 生成，并通过同一渲染脚本供 FormulaFixer 收集为 LLM 修复上下文。

`tools/convert_md_to_pdf.py` 是唯一用户入口。Prince 的免费版水印是可接受的已知展示限制；
不可用且无人调用的 cloakbrowser/Chrome 实验性打印模块已移除。

### 8. 配置与入口隔离

生产入口统一为 `tools/run_pipeline.py`：

- `--daily`：A-RSS/A-CR/B/C/E/E2/E3/F。
- `--weekly`：G。
- `--all`：全部阶段，忽略阶段开关。
- `--phases A,B,...`：按需运行指定阶段。
- 旧的 `src/main.py` 仅保留兼容用途；`tools/schedule_daily.py` 和 `tools/schedule_weekly.py` 已删除，生产调度统一使用 `tools/run_pipeline.py`。

## 来源质量反馈

单篇查询在 `browser_backend_events` 和 `e2_events` 上使用以 `doi COLLATE NOCASE` 开头、事件时间为第二列的复合索引。初始化时替换旧的区分大小写的 `e2_doi` 索引，全量统计沿用时间索引。

`browser_backend_events` 增加可空的 `backend_version` 和 `delay_range`。记录 Python 包版本和论文间隔配置。实际传输来自 `response_json.transport`，不从后端名称推测。一次阶段尝试可能含多个底层请求，保留最后的传输信息。来源质量页查询现有记录，不发起站点探测，不自动更改访问策略。

`/source-quality?days=7&doi=...` 支持 7、30、90 日窗口，从上海时区首日零点到查询时刻，与整体前移同样天数的时段比较。按来源与操作计数，成功和失败构成分母，跳过单列。启动与预热不进入顶部访问总数。

`e2_events(id, occurred_at, doi, publisher, action, detail)` 在延期、补传、复用、解析结束的同一事务中追加事件。处理指标按窗口内有处理事件的 DOI 去重，延期与补传允许重叠。每次恢复耗时从窗口内首个未恢复的失败或延期开始，直到下一次成功，未恢复样本不计入中位数。旧数据不反推事件时间。

WebUI 在写事务前调用 `pdftotext`，最长等待 10 秒。返回 428 时客户端经人工确认后以 `X-Confirm-DOI: yes` 重传。明确冲突返回 422，确认头不能覆盖。取消和失败不会写文件或提交恢复事件。只记录核对结果，不存提取的 PDF 文本。

## 来源访问预算与运行历史

Phase C 按路由与后端组合分配 60 秒，E2 补链接和下载分别分配 90 和 120 秒。主文档提交后按目标 DOI 与所需字段判就绪。生产 APS 走普通来源路由，独立节点池只用于诊断。`publisher_rate_limits` 以来源标识为主键，保存出版社、独立 PDF 来源以及 OpenAlex 的冷却。独立 PDF 来源以 `pdf:<host>` 表示。下载配额按 DOI 预约一次，各路由重试共享预约。

`paper_fulltext_locations.openalex_oa_pdf` 保存同一 DOI 和 URL 的直接开放 PDF 证据，合并到已有候选时同步更新来源、版本及许可。自动下载开放版本时要求该证据及 `publishedVersion` 或 `acceptedVersion`。`fulltext_oa_negative_cache` 缓存有效负结果七天。`fulltext_download_events.details_json` 保存成功采用的版本与来源，PDF 落盘即保存成功结果。`papers.mineru_pdf_manual` 区分手动导入和普通本地复用。`browser_backend_events.request_count` 记录应用发起的顶层请求数。

`pipeline_run_history` 每次运行一行，主键 `run_id`，完成时间建索引。关系字段保存模式、时间与状态，`phases_json` 与 `metrics_json` 保存阶段结果及结构化计数。采集通过运行数据库连接上的临时触发器观察实际写入，记录本次发现、最终论文结果与浏览器审计。阶段级异常只保存类型。CLI 和 WebUI 读取持久化历史，日志轮转不影响查询。

访问决策依据 [HTTP Retry-After](https://datatracker.ietf.org/doc/html/rfc9110#section-10.2.3)、[Cloudflare 验证页标识](https://developers.cloudflare.com/cloudflare-challenges/challenge-types/challenge-pages/detect-response/)、[OpenAlex 开放版本字段](https://help.openalex.org/data/works/open-access/)和 [Crossref REST API 访问建议](https://www.crossref.org/documentation/retrieve-metadata/rest-api/access-and-authentication)。

## 数据备份与恢复

日跑 CLI 在重置前调用 `tools/backup_data.py`。源库以只读模式打开，用 SQLite 在线备份 API 获取含已提交 WAL 事务的一致快照。快照使用独立的回滚日志模式。以快照中的 `mineru_pdf_manual` 标记和共享 DOI 路径规则确定 PDF 清单。数据库与文件系统不共享事务，补传正在进行时，新增标记和文件可能在下一份备份才出现。

ZIP 内的 `manifest.json` 保存格式版本、创建时间、论文数及每个文件的 SHA-256。校验时仅按固定库名和快照导出的 PDF 路径写入私有临时目录，核对成员集合、摘要、数据库完整性、外键和 PDF 首尾标记。校验码用于发现损坏，不能证明来源可信。成功后通过硬链接发布权限为 0600 的归档，恢复通过同一文件系统的目录重命名完成。只有带本工具对应文件名标记的日备份参与轮换，保留 7 日及更早 4 周的快照。

## WebUI 架构

应用导入时由 `src/web/runtime.py` 记录带时区的启动时间、Git HEAD 和 `src/**/*.py` 的路径与内容摘要。Git 只在启动时调用，缺失时提交号为 null。每次请求 `/healthz` 或生成仪表盘状态时重新计算源码摘要，检测未提交的修改、新增、重命名和删除。提交号只供追溯，单独提交或更新文档不会触发重启提示。检查不写数据库，也不会自动重启服务。

`src/web/app.py` 负责应用启动、安全响应头、静态文件和六个 FastAPI 路由组的注册。原有处理函数和 `RelevanceReviewPayload` 仍可从入口模块导入。模板、外部链接和本地文件路径检查集中在 `shared.py`。需要直接访问数据库的处理函数使用 `with open_database()`，每次单独打开连接，退出或异常时关闭。同一进程内同一路径的初始化受锁保护，只在首次成功时标记完成。

| `src/web/routes/` 模块 | 职责 |
|---|---|
| `dashboard.py` | 看板、流水线 API、来源错误和质量统计。论文总数使用 SQLite 的 `COUNT(*)` |
| `papers.py` | 论文筛选、排序和分页 |
| `phase_c.py` | 文章页补录、重试和审核历史，具体处理调用 `web.phase_c` |
| `e2.py` | PDF 失败列表、文件上传与本地复用 |
| `reviews.py` | 相关性审核与抽查。固定的 `/random` 路径先于 DOI 通配路径注册 |
| `reports.py` | 报告列表、篇数缓存、内容与下载 |

WebUI 使用 FastAPI + Jinja2，当前页面如下：

| 页面 | 路由 | 权限/作用 |
|---|---|---|
| Dashboard | `/dashboard` | 服务版本、只读状态、阶段统计、7 日趋势 |
| Papers | `/papers` | 只读论文列表、类别筛选、已总结筛选和分页 |
| Report | `/report` | 只读报告查看和下载 |
| Relevance Review | `/relevance-review` | 全文终审、随机待审跳转和摘要抽查 cohort |
| Review Detail | `/relevance-review/{doi}` | 查看摘要/全文/LLM 结果并提交审核 |
| E2 失败与延期 | `/e2-failures` | 查找全文失败、打开来源链接、补传或复用本地 PDF |
| 来源质量 | `/source-quality` | 侧栏直达访问统计和单篇恢复历史 |
| 抓取错误 | `/source-errors` | 按阶段和 DOI 检索失败请求及响应证据 |

WebUI 的表现层以中文为默认阅读语言，同时保留现有中英文切换。导航、页面标题、筛选控件和
状态提示应使用同一套层级与间距；窄屏时侧栏折叠为可展开导航，论文表格和审核队列转为带字段
标签的卡片。异步仪表盘必须区分加载、空数据和请求失败，避免把“尚未返回”误读为“没有数据”。
这些调整只属于模板、CSS 和浏览器端交互，不改变 API、数据库 schema 或流水线状态语义。

审核队列的详情、分页、随机审核与返回导航必须安全编码 DOI，并携带当前审核模式及筛选上下文，避免进入详情后静默重置用户已经设置的筛选条件。
队列行同时提供整行键盘/鼠标入口和显式审核按钮；窄屏将表格转为带字段标签的卡片。详情保存期间禁用重复提交，并提供仅保存与保存后继续审核的键盘快捷键。

审核写入端点 `POST /api/relevance-reviews` 只接受固定决策值和长度受限的备注/审核人字段。全文终审结果进入 `relevance_reviews` 并可覆盖有效分类；摘要抽查结果进入隔离的 `relevance_audit_reviews`，只用于估计门禁漏检率。抽查 cohort 保存模型实际看到的标题、摘要及旧判断快照；同名注册必须具有完全相同的样本哈希和抽样参数。旧版 cohort 缺少输入快照时退回当前元数据并显示警告，不能据此直接估计历史漏检率。`uncertain` 以 schema 规定的小写形式保存。审核队列将触发过 `C → A/B` 独立复核的记录置于最高优先级；详情页展示初筛、全文主判、复核模型及复核前类别。队列也支持 Summary 时间（新到旧）排序，空 Summary 时间排在最后。

### 文章判定与样本

文章类型、发表进度、来源访问和研究相关性相互独立。页面异常保留重试资格，明确的栏目证据才触发类型排除。研究相关性仍由 E 和 E3 判断。各来源证据和反例见[期刊案例](publisher-cases.md)。

| 操作 | `papers.article_filter` | 后续行为 |
|---|---|---|
| 未判定 | `NULL` | 允许自动判定 |
| 保留研究、恢复处理 | `keep` | 尊重人工保留，仍须满足各阶段条件 |
| 非研究 | 具体原因 | 排除出后续队列，保留论文和既有进度 |
| 待正式发表 | `accepted` | 按 `accepted_until` 到期复查 |
| 仅保存 HTML、建议或回放 | 不变 | 建议和样本追加记录，预览只读 |

Phase C 的 replay 操作依据当前 DOI 关联最新样本，校验 SHA-256 后复用离线预览。样本哈希参与版本检查，预览不修改论文及历史判定。

article_reviews 是追加写入的判定历史，保留 DOI、期刊、标题、出版社、操作、原因、备注、来源、原过滤状态、时间、页面栏目及 DOI 核验结果。article_review_html 按 SHA-256 去重保存 gzip BLOB，与判定记录用 html_sha256 关联。人工操作与队列状态在同一事务中提交。样本用于后续离线回放，不渲染页面脚本，不自动从单条意见推广规则。

APS 解析器只读取嵌入脚本中 apsPageData 的 JSON，核对 content.id 并识别 pageType。article_filter=accepted 时，papers.accepted_until 记录七天后的 Unix 时间，Phase C 启动时释放到期记录。与非研究排除、出版社级冷却分别管理。Phase B 可根据 Crossref 正式版线索调整到期复查优先级，仍由 Phase C 核实。

`papers.aps_vor_checked_at`（REAL）保存最近一次成功补查的 Unix 时间，`aps_vor_url`（TEXT）仅保存同一 DOI 在 link.aps.org 的文章链接或 harvest.aps.org 的全文链接，要求 Crossref 标记为 `vor`。两列允许为空。再次判为 Accepted 或人工更改决定时清空线索。网络返回后重新校验资格，避免覆盖人工处理。线索只用于 Phase C 排序，不能单独解除 E2 限制。历史复查按最近一次有效判定识别，保存样本不会覆盖该判定。

papers.article_filter（TEXT）记录排除依据，NULL 表示未排除，keep 表示人工保留。article_type（TEXT）保存 RSS 或 Europe PMC 类型证据，article_checked（REAL）为类型查询的 Unix 时间。排除不删除 papers，也不改变原流程状态。旧版 skipped_dois 中已删除的历史论文无法通过此入口恢复。

A-RSS 读取 Science 的 dc:type。B 根据标题和 Crossref update-to 的方向识别声明本身。C 在页面请求之前检查未初筛条目，Science 缺摘要时查询 Europe PMC，按完整 DOI 对齐。仅采用明确的非研究类型，未收录、泛称 Journal Article 和查询失败均保留。Letters 在不同期刊中含义不同，出版类型规则仅作用于 science，其他出版社使用标题和页面证据。人工保留高于后续自动类型判断。B/C、E/E2/E3、F 和自动报告的候选查询过滤排除项。

WebUI 的 /phase-c 按当前失败和保留失败信息的 pending 行构建队列。重试复用单篇命令，离线 HTML 只进行字段预览。人工保存不解除出版社冷却。`POST /api/phase-c/{paper_id}/{action}` 支持 `preview`、`replay`、`save`、`retry`、`keep`、`exclude`、`restore`、`accepted` 和 `sample`。请求要求 `X-Paper-Version` 匹配当前记录。保存通过 BEGIN IMMEDIATE 重新读取后更新，保留未填写的字段，仅在有摘要时清除本篇失败信息。重试通过独立进程运行项目 CLI，使用 WebUI 所在库。单 WebUI 进程串行处理写入和重试，不与外部日跑共享锁。

### 单篇重试与 E2 恢复

单篇 Phase C 工具只处理指定失败或待处理 DOI，遵守冷却，跳过时保留论文。运行历史仅保存结构化错误分类与来源计数，排除原始异常。metrics_json 中 source_failures 按阶段和字段来源统计最终错误，phase_issues 记录操作诊断，pdf_deferrals 统计延期原因。三者不叠加计数。旧记录保留原汇总。

浏览器后端和 PDF 请求传输方式分开记录。browser_backend_events.response_json 追加 transport、pdf_request_sent 与 article_preflight，不复制请求 URL。可通过 fulltext_download.browser_only_publishers 选择委托浏览器导航的出版社，默认空列表。验证、权限拒绝与限流仍终止后续尝试。

C 和 E2 共用出版社冷却。Phase C 按当前可用性和恢复时间排序，轮到时仍在冷却的来源保留待处理。阶段上限按已访问的论文计数，组间等待仅发生在有任务的两组之间。

日跑按 runner 启动时间和 `daily_cooldown_wait_seconds` 计算一个固定截止时间。Phase E2 先处理可用来源、本地 PDF 和独立开放版本。只有 E2 开始时已知且能在窗口内恢复的出版社，才可将没有占用配额的冷却任务按 DOI 放入内存队列。收尾按最新恢复时间依次检查，等待前复核资格和配额，醒来后重新读取候选。每个来源最多补跑一轮，不重复查询 OpenAlex，延期只计最终结果。新触发的限流沿用持久化冷却。运行历史 `metrics_json.cooldown_wait_seconds` 单独保存实际等待秒数，阶段总耗时包含这段时间。

E2 在已知 OA 候选不可用且出版社冷却时也补查独立来源，以 URL 去重。

PDF 选择只在当前页面、当前论文有效。上传前校验文件对象与选择事件一致，刷新或成功后清空选择。文件签名不能证明 PDF 对应目标 DOI。

E2 失败与延期页用 papers.mineru_defer_reason 保存最近延期原因，保留 pending 和历史错误。旧库无原因时，按当前出版社冷却推断待补传候选。手动排队或解析结束后清空标记。页面同时查询当前失败及已回到待处理、仍保留失败原因的论文。对旧记录，用已知错误文本识别曾跳过的 Accepted Paper 或非研究条目。当前初筛仍符合 E2 条件的条目可通过 `POST /api/e2-failures/{paper_id}/pdf` 补传或复用本地 PDF，使用和流水线一致的 DOI 目录。端点只接受 `application/pdf`，限制请求体为 100 MiB，并检查文件签名。上传和自动下载均在目标目录先写完临时文件，再发布至 `paper.pdf`。上传提交前在事务中重检失败或延期资格与筛选状态，文件完整落盘后提交 `pending` 状态和错误清理。已有有效 PDF 可用同一端点和 `reuse=true` 重新排队。

安全边界：

- 报告下载使用 `resolve()` 和 `relative_to()` 防路径遍历。
- 人工审核全文只允许从数据库记录的 `data/` 相对路径读取 `full.md`。
- MinerU 远程结果 ZIP 在解压前校验成员路径、符号链接、文件数量、下载体积和解压总量。
- WebUI 按数据库路径只执行一次 schema 初始化和文本迁移；审核详情使用 DOI 定点查询，避免翻页和保存时重复执行数秒级迁移。
- 报告 Markdown 在浏览器端经过 DOMPurify 清理。
- 响应包含 nosniff、clickjacking 和权限策略响应头。
- 生产环境应由 Nginx 提供 TLS、认证、限速和访问源限制；不要直接暴露公网。
- 公开报告外链只接受绝对 `http`/`https` URL，其他协议和无效 URL 不渲染为链接。

### WebUI 运行方式

WebUI 是独立的 FastAPI 常驻进程。定时流水线由外部调度，人工单篇重试可启动独立的 Phase C 抓取进程。开发/临时调试可以直接运行
uvicorn；生产或个人服务器部署使用 `deploy/systemd/paperscrawler-web.service` 的用户级
systemd 服务。服务默认绑定 `127.0.0.1:8080`、单 worker、`LOG_LEVEL=INFO`，异常退出后自动重启；
局域网或公网访问由反向代理提供 TLS、认证和访问控制。无头服务器的 `xvfb-run` 只属于包含
Phase C 的流水线运行，不属于 WebUI 服务。

## 报告和发布

Phase G 输出：

- `report_YYYYMMDD.public.json`：版本化、公开安全的结构化报告快照。
- `report_YYYYMMDD.md`：自动 Markdown 报告。
- `report_YYYYMMDD_explained.html`：Prompt 和判定依据解释页，可由 `pipeline.generate_explained_html` 控制。

邮件投递是[可选扩展](../extensions/email/README.md)。主流水线止于 Phase G，没有邮件阶段、收件人加载或 SMTP 测试。扩展独立读取生成的报告，详细模板可以只读查询现有统计。旧运行记录原样保留。

ntfy 只在运行结束时发送一条面向 Web App 的 Markdown 汇总，按区块展示运行概览、所有阶段耗时、E/E3 相关性状态与 A/B/C/D 分类、F 总结状态、问题示例和连续失败提醒。连续失败提醒读取 `fulltext_download_events`，按同一个 DOI 的本地日期计算，仅对 E2 PDF/MinerU 失败提供连续 2/3 天提醒；不同 DOI 不合并，通知失败不影响流水线。

通知正文使用 ntfy Web App 当前支持的 Markdown 子集：消息 `title` 由 ntfy 标题区域展示，正文不重复标题，仅使用首行状态 emoji、加粗分区标签、列表、引用块、行内代码和代码块；脱敏错误示例必须放在 fenced code block（三个反引号）中，不使用裸文本、标题、多级标题、表格、水平分隔线、HTML 或 `<details>` 等扩展。成功正文首行以 `✅` 开头，有问题以 `⚠️` 开头。请求仍设置 `Markdown: yes` 与 `Content-Type: text/markdown`，消息上限保守保持 3500 UTF-8 bytes，以适应 ntfy 默认 4096 bytes 限制。移动端不是当前排版目标，客户端不支持 Markdown 时会看到原始标记文本。

`tools/export_public_reports.py` 将一个或多个目录中的 sidecar 导出为 `papers/index.json` 和按 ID 的 JSON 文件；不会重新调用 LLM 或修改数据库。预览报告使用 `--export-public` 时会合并自动报告目录和预览报告所在目录，避免同步预览时删除已有自动报告。

### 独立 Astro 报告站点

报告 Markdown/HTML 的开头速览 A/B/C 标题和已生成的一句话结论。逐篇展开原文摘要或查看末尾的相关性理由。

本轮公开阅读体验补充：报告详情页提供轻量阅读进度条；搜索与 A/B/C 过滤会同步更新分类计数、
隐藏无结果的分类入口和移动目录数量，并在没有匹配结果时给出清除筛选提示。归档卡片将 A/B/C
数量同时显示为类别和中文语义标签。静态站点还提供跳过导航链接，保持键盘浏览路径清晰。

`report-site/` 是 PapersCrawler 自己拥有的静态报告站点，不依赖 `../MySite`。它只消费
公开报告 JSON，构建时生成报告归档、论文目录、A/B/C 等级、标签、链接和结构化解读。
生成数据位于 gitignored 的 `report-site/src/data/reports/`，公开 Markdown 下载文件位于 gitignored 的 `report-site/public/downloads/`，均不会进入 Git 历史。公开站点只读取
`data/reports/auto/` 和 `data/reports/legacy/`：前者是当前自动周报，后者是迁移后保留的历史周报。
`data/reports/user/` 是组内特别报告的隔离目录，部署脚本没有将其导出的选项。历史重建默认直接同步到仓库内站点的 JSON 与 Markdown 下载目录，不再写入旧的同级 `MySite`；若某个日期窗口没有合格论文，不会生成空 Markdown 或 sidecar，若重建已有的空报告，会一并清理其解释页，避免公开站点出现零条目页面。
全局布局提供站点 favicon，并使用统一的正文阅读字号；报告详情页提供与当前公开内容对应的 Markdown 下载链接。论文卡片的期刊、作者和 DOI 等元信息仍以较小字号呈现。`study_type` 是内部 schema 字段，前端不得在“关键方法与设置”中渲染。

公开站点的方法说明页从 Phase F 的当前运行配置读取总结 Prompt，并只导出 Prompt、生成时间和内容指纹。页面对相关性筛选仅作流程级说明，不导出研究范围词表、完整相关性 Prompt、模型配置、论文实例或本地路径。该页面表示当前工作流，不追溯声称历史报告使用了相同 Prompt；旧的逐期 explained HTML 继续作为本地兼容产物，不进入公开站点。

报告详情页按 A/B/C 提供数量概览和分类锚点。桌面目录标记当前论文，移动端使用可展开目录。各类论文速读默认可见，详解与辅助内容默认折叠。统一展开或收起控制只作用于详解。详细解读限制阅读行宽，窄屏必须自然回流，键盘焦点、触控目标和减少动效偏好属于静态站点的基础可访问性要求。

站点吸顶行为只属于布局层的 `.site-header`。内容页面可以使用语义化 `<header>`，但不得继承导航栏的 `position: sticky`、背景模糊或层级样式。

### 公开方法页与文本拼接契约

- `/methodology/` 公开 Phase F 当前的总结系统 Prompt，并单独说明运行时将“标题 + 全文”作为用户输入；不得把系统 Prompt 误称为包含论文正文的完整请求。
- 方法页必须容忍缺失或无效的生成时间、空指纹和空 Prompt，长 Prompt 在窄屏下不得撑破页面。
- 结构化字段由渲染器连接时，连接词负责提供边界标点。若“局限”文本已以句号、分号、逗号、冒号或问叹号结尾，应先去掉末尾边界标点，再连接 `；影响：`，避免 `。；`、`。：` 等重复标点。

Astro 使用静态输出，不读取 SQLite、API 密钥或内部 WebUI 数据。`tools/deploy_report_site.py`
负责将当前自动报告和公开历史归档导出到 Astro 数据目录、加载 nvm 中的 Node.js、构建 `report-site/dist/`，
并通过项目锁定的 Wrangler 上传 Cloudflare Pages。账户 ID、API Token 和 Pages 项目名保存在
根目录 gitignored 的 `.env`；脚本从固定项目路径加载后注入 Wrangler 进程，避免日常部署手动设置环境变量。
CI 可直接提供同名 `CLOUDFLARE_*` 环境变量，不需要 `.env` 文件。

### 发布说明（2026-11-01）

公开站点以独立、版本管理的公告数据维护缺期说明。统一 `/notices/` 页面按期次排序；归档合并公告与报告，同日期以真实报告为主并提供说明入口。状态由人工维护，公告不计入报告数量，不修改报告归属。实现前确认采用文件编辑与统一说明页，不自动推断缺期。

公告数据契约：reportDate、status（delayed/recovering/resolved）、updatedAt、summary、cause、impact、progress，以及可选 relatedReportId。构建验证真实日期、唯一期次、非空文字和站内关联 ID。静态归档以期次日期合并记录；已有对应 papers-YYYYMMDD 报告时隐藏占位卡并附说明链接。说明页优先链接显式关联报告，否则链接同日期报告。纯文本由 Astro 转义，日期按原日期字符串展示，无时区换日。导航与页脚提供统一入口；正常空期不自动生成公告。

## 部署与运维

WebUI 使用 systemd 常驻，部署模板位于
`deploy/systemd/paperscrawler-web.service`；论文流水线仍由 cron 调用
`run_daily.sh` 和 `run_weekly.sh`。二者共享 SQLite WAL 数据库，systemd 不改变数据库并发语义，
人工审核仍应避免在流水线大量写入期间提交。

日常 cron：

```cron
0 2 * * * /path/to/PapersCrawler/run_daily.sh
0 20 * * 7 /path/to/PapersCrawler/run_weekly.sh
```

`run_daily.sh` 执行 `tools/run_pipeline.py --daily`；`run_weekly.sh` 执行 `--weekly` 后调用
`tools/deploy_report_site.py` 构建并部署 Cloudflare Pages。无头服务器运行 Phase C 需要
`xvfb-run`。Hugo 和 `gh-pages` 已不在运行链路中。

公共仓库保留完整开发历史，但发布前会在隔离副本中重写提交元数据，将个人邮箱替换为
`zmzm01@users.noreply.github.com`，并清理真实邮箱、本机绝对路径和机器专属痕迹。`.env`、
SQLite 数据库、报告输出和其他运行时文件由 `.gitignore` 排除；公开技术配置和研究关键词
仍属于项目源码的一部分。

日志由 `src/logging_config.py` 统一配置，按自然日写入
`data/logs/PaperCrawler-YYYY-MM-DD.log`；单日文件使用 10MB 大小上限并保留一个
备份，旧日志默认保留 14 天。`LOG_LEVEL` 控制日志级别；`PAPERSCRAWLER_LOG_DIR`
可覆盖日志目录，测试用例通过它写入临时目录，避免污染正式日志。旧的
`data/PaperCrawler.log` 仅作为历史聚合日志保留，不再写入。运维通过
`tools/log_report.py` 按日期、级别和关键词读取这些文件，避免依赖手工 grep；该工具
只读日志，不改变流水线状态。未知单篇和阶段级异常使用带 traceback 的 ERROR 日志；配置文件
读取失败同样记录配置路径和 traceback。ntfy 汇总按运行的完整日期范围读取日志，因此跨午夜
运行不会漏报第二天的事件。

最终失败项以本次 `failure_counts` 为准，按阶段与来源状态计数（同篇 CrossRef/OpenAlex 可各算一项）；`error_samples` 只提供示例。阶段异常与运行期诊断日志分别展示，禁止相加。重试与快照保存成功使用 INFO，最终单篇失败保留 WARNING/ERROR。

## 全文总结与元数据事务

Phase F 队列省略全文，按需回读数据库。总结和公式修复的在途任务总数上限为两个并发上限之和，关闭公式修复时只使用总结并发上限。每篇完成后独立提交，熔断后停止读取后续论文。Crossref 和 OpenAlex 各自将单篇元数据和候选链接放在同一事务中。

## 核心模块边界

| 调用入口 | 分工 |
|---|---|
| `pipeline.phase_e2.phase_e2_mineru` | 负责候选来源、下载配额、任务分组和 MinerU 解析。`pipeline.publisher_pdf` 管理浏览器、页面与 PDF 请求、错误诊断和冷却判断。`sources.fulltext` 提供 WebUI 和下载流程共用的出版社域名表 |
| `processors.paper_report_generator.generate_report` | 负责排序、Jinja 模板和输出格式选择。`report_formatting` 处理转义、链接和标题层级，`report_payload` 根据结构化总结和子领域标签生成模板数据 |
| `common.call_llm_api_with_retry` | 保留网络请求、重试和熔断。`llm_protocol` 只做协议映射，旧端点构造函数和协议常量仍可从 `common` 导入 |

## 测试和迁移

- `.github/workflows/quality.yml` 对推送、拉取请求和手动调度执行 `tools/check_quality.py --browser`。本地与 CI 都使用临时工作目录，只选择代码、测试、模板和测试需要的配置示例。安装依赖之后不需要外部服务凭证。邮件扩展独立测试。详见[代码检查](usage.md#代码检查)。

- T1/T2：`pytest tests/ -v`，完全离线。
- 覆盖率：`pytest tests/ --cov=src --cov-branch --cov-report=term-missing`；`.coveragerc`
  统计应用源码的行/分支覆盖，门槛为 80%。外部浏览器、LLM、MinerU 和 HTTP 依赖必须
  通过 fake/mock 验证成功、重试、跳过和失败路径，不能要求 T1/T2 触网。
- T3：`bash tests/real/run_all.sh`，需要真实 API 配置。
- SQLite 新字段由 `init_db_papers()` 自动迁移。
- 修改研究范围后使用 `reset-relevance`，不要手工直接改状态字段。

## 抓取去重与 WebUI 读取开销

论文列表和分页总数共用 `db.papers._paper_filters`，按最新人工复核结果和总结状态筛选。

Phase A 使用 `skipped_dois(LOWER(doi))` 表达式索引。E2 按页批量查 OpenAlex 开放链接，保留输入 DOI 和候选优先级。报告列表使用 512 项进程内 LRU 缓存，按路径、修改时间、文件大小和状态变更时间复用篇数，审核预览按字符限制读取。

## 相关文档

- [期刊栏目与来源故障案例](publisher-cases.md)
- [`README.md`](../README.md)：项目首页和 Quick Start。
- [`docs/usage.md`](usage.md)：完整使用手册。
- [`docs/tasks.md`](tasks.md)：近期任务与当前上下文。
- [`docs/archive/`](archive/)：历史设计、使用手册和完整任务流水账。
