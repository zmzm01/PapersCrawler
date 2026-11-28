# 项目需求与架构设计

> 本文只描述当前有效的需求、架构和设计决策。历史实施过程见 [`docs/archive/design-legacy.md`](archive/design-legacy.md)。

## 目标与边界

2026-09-27 相关性口径：A 核心标准不变；B 要求明确服务既有核心任务的证据，
仅有未来适配价值不构成 B。新增放宽范围统一最高为 C，且主贡献须与离子/质子加速机制、
实验室等离子体及激光相互作用、束流/毛细管/应用或这些任务中的 AI 有具体联系。
上述大方向不是整领域纳入清单。聚变最高 C，仅纳入有共享机制或诊断任务的研究；
一般约束综述、常规装置运行、堆工程、包层、燃料循环、结构材料与经济学无具体联系则 D。
外围激光、脉冲功率、探测器、光学控制适用同一门槛。空间天体主题不扩展。
各阶段共用范围与提示词；报告仍要求全文终审，A/B 另需总结，C 保持轻量展示。
子域以 `a_requirements`、`b_requirements`、`c_requirements` 分开表达等级条件；
`adjacent_examples` 仅为参考，不自动赋予 B。语境中的 `conditional_contexts`
表示须进一步判断的邻近对象，与真正无关的 `irrelevant_contexts` 分离。
重评工具支持按初筛/终审发生日期选取全部类别的 `--judged-window` 模式，
保留人工审核保护、原 cohort 冻结及逐篇新旧判断记录，用于规则调整后的周内完整重跑。

PapersCrawler 自动追踪配置的学术期刊，经过元数据补全、Publisher 页面抓取、两阶段相关性判断、PDF/MinerU 解析和 LLM 总结后，生成日报并通过邮件或静态站点发布。

- 研究范围由 `configs/keywords.yaml` 定义。
- 全文获取依赖使用者已有的机构访问权限，不提供绕过付费墙的功能。
- 单篇论文失败不得阻塞同阶段其他论文。
- 所有阶段状态持久化到 SQLite，支持断点续跑和精确重置。
- WebUI 是监控、报告阅览和人工相关性审核工作台，不负责启动流水线或编辑配置。

## 项目结构

```text
configs/                 YAML 配置和 Prompt
data/                    SQLite、日志、缓存、报告和 MinerU 输出
docs/                    当前文档
docs/archive/            历史文档和完整流水账
deploy/systemd/          WebUI 的 systemd 用户级服务模板
src/
  config.py              配置加载与 CFG
  keyword_catalog.py     术语目录匹配与校验
  common.py              共享模型和异常
  db/database.py        SQLite CRUD、迁移和审核表
  sources/               RSS、CrossRef、Publisher 抓取
  pipeline/              Phase A/B/C/E/E2/E3/F/G/H
  processors/            LLM、MinerU、报告、邮件和通知
  web/                   FastAPI WebUI
tools/
  run_pipeline.py       推荐 CLI/cron 入口
  reset_pipeline.py     状态重置
  preview_report.py     不污染数据库的报告预览
  rebuild_historical_reports.py 按 created_date 窗口批量重建旧周报
  log_report.py         日志统计、筛选和查看
  keyword_audit.py      关键词目录校验与语料覆盖审计
  sample_relevance_audit.py 旧初筛结果的确定性分层抽样
  evaluate_relevance.py 相关性 benchmark 评分
  send_report.py        指定报告邮件发送
  import_local_pdf.py   手动导入 PDF
  export_public_reports.py 公开 JSON 导出
report-site/
  src/                  PapersCrawler 独立 Astro 报告站点源码
  scripts/sync-reports.mjs 构建前同步并校验报告 JSON
  package.json          Astro/Wrangler 构建依赖
```

## 流水线

| 阶段 | 作用 | 主要输出 |
|---|---|---|
| A-RSS / A-CR | RSS 和 CrossRef 双源发现 | DOI、标题、链接、发现来源 |
| B | CrossRef → OpenAlex 元数据补全 | 作者、日期、期刊、摘要、全文候选 |
| C | Publisher 页面抓取 | 页面摘要、正文链接、PDF 链接 |
| E | 标题/摘要高召回初筛 | `relevance_screen_*` |
| E2 | 受持久化配额保护的 PDF 下载和 MinerU 解析 | `mineru_*`、`full.md` |
| E3 | 正文相关性终审 | `llm_relevance_*` |
| F | LLM 结构化总结 | `llm_summary_*` |
| G | 自动报告和解释页 | `data/reports/auto/` |
| H | SMTP 邮件推送 | 邮件及附件 |

只有 E3 正文终审成功且依据为 `fulltext` 的论文才具备入报基础资格：A/B 还必须完成 Phase F
总结；启用日期后的 C 可作为不带详细总结的轻量邻近观察进入报告。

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
| `data/email.yaml` | Phase H 收件人配置 |
| `data/mineru_output/.../full.md` | MinerU 全文，供 E3/F/人工审核读取 |

人工审核不覆盖 `papers` 中的 LLM 原始结果；同一 DOI 的最新审核记录按最大 `id` 作为当前审核结果。
报告与总结阶段使用“有效相关性分类”：没有人工审核时取 E3 的
`llm_relevance_category`，有最新人工审核时取 `relevance_reviews.decision`。因此人工 A/B
可使原本 C/D 的论文进入 Phase F/G；人工 C 会阻止原本 A/B 进入总结、但可按邻近观察规则进入
报告，人工 D/uncertain 会阻止其进入总结和报告；
报告快照和 WebUI 论文列表的分类筛选、计数与展示均使用有效分类；原始 LLM 分类继续保留用于追溯。
报告快照同时使用有效分类和人工备注（备注非空时）作为展示依据。

## 配置模型

配置来源分工如下：

| 文件 | 内容 |
|---|---|
| `.env` | LLM endpoint/API Key、模型目录 URL、MinerU Token、CrossRef 邮箱、SMTP 和 ntfy topic/token |
| `configs/settings.yaml` | 阶段开关、模型、配额、延迟、重试、邮件、通知 |
| `configs/publishers.yaml` | 期刊、RSS、ISSN、Publisher 和启用状态 |
| `configs/keywords.yaml` | `context_gates`、`irrelevant_fields`、`keyword_catalog`、`scope_definition` |
| `configs/prompts/*.yaml` | relevance、summary、formula fix Prompt |
| `data/email.yaml` | 收件人及 `enabled` 状态 |
| `data/journal_overrides.json` | 可选期刊覆写，仅 `--all` 的 Phase A 读取 |

阶段开关位于 `configs/settings.yaml` 的 `skip_phases`。`--daily` / `--weekly` 遵守开关，`--all` 使用 `force=True` 忽略开关；强制运行期间只临时覆盖运行时 flag，阶段结束后恢复原配置。
`pipeline.max_papers_per_phase` 是每个阶段的全局上限，不按 Publisher 重置。Phase F 的正常队列只查询全文终审成功且最终为 A/B 的论文，避免把 C/D 的历史 pending 标记反复扫描。
运行时消费者统一通过 `from config import CFG` 读取可热加载配置。热重载先从不可变的启动
默认值重建 `CFG`，再应用当前 YAML，保证被删除的配置项恢复默认而不是残留旧值。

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

### 1. 两阶段相关性判断

E 只用标题和摘要做高召回筛选；A/B/C 和低置信 D 进入 E2/E3，E3 使用全文作最终判断，避免摘要降级入报。每次 E/E3 写入同时保存精确模型 ID。历史人工集中，E3 改变 14 篇时新增 10 个错误、修正 2 个错误，且 8 个 `C → A/B` 中有 7 个是假升级。因此 `relevance_escalation.transitions` 默认覆盖所有 A/B ↔ C/D 变化，并把 `C → A/B` 作为人工队列最高优先级。第二模型基于全文独立判定并覆盖主判结果，同时保存主判类别和复核模型；复核失败则保留失败状态等待重试，不接受未经复核的跨边界结果。该路由按类别变化触发，不按模型自报 confidence 触发。

研究范围保留人工校准的 A 核心边界：激光驱动离子/质子、明确列出的基础激光等离子体过程和放电毛细管工程。电子 LWFA/DLA 与电子/gamma/X-ray 应用不能借“laser-driven particles”扩张进 A。数值算法、波前控制等须明确服务既有核心任务才进入 B；新增外围方法仅按有具体联系的 C 判断。单纯使用 PIC/FLASH/MHD 等软件不构成相关证据。分类总规则优先于子域中的宽泛参考示例，聚变最高 C，不能借方法参考升 B，也不整体纳入。空间天体主题不扩展。

近期重评使用独立 SQLite journal，不迁移主库 schema。metadata 保存日期窗口、主库路径、规则版本及 prompt 指纹；items 保存 DOI、选择原因、原分类/报告归属、证据指纹、新结果和应用状态。结果就绪后以事务写回，检测并发证据变化和人工审核；任何已有人工审核的论文都不进入自动重评。默认预览不写库，跨日续跑复用窗口；失败可重试，已应用记录不重复调用模型。抽查正例独立复核后，再决定是否扩展候选。

后处理只消费该 cohort，复用现有全文和成功总结。报告刷新按原 sidecar DOI 集合重建，保留报告 ID、日期、scope 和已有非空 report_date；历史重建曾遗漏 report_date 的已入报论文按原 sidecar 日期补齐归属，防止晋升 B 后重复入报。新 B 总结未完成时延后刷新，原件备份。新增合格论文留在正常报告队列，不按历史日期重新分配报告。

人工审核是 E3 之后的可选覆盖层。审核记录采用追加式审计，按同一 DOI 的最大 `id` 取最新决定；
Phase F 的待总结查询仍只接受有效 A/B。Phase G 自动/用户选定报告查询以及预览报告复用有效分类：
A/B 必须有成功的完整总结；C 从配置的启用日期起作为轻量“邻近观察”入报，只展示终审理由、摘要和
来源链接，不调用 Phase F。该层用于缓解严格 A/B 口径造成的周报条目过少，也为 prompt 设计边界与
表达局限可能造成的遗漏保留人工观察窗口；C 不计作正式推荐。启用日期阻止历史 C 首次上线时集中回灌。

### 2. CrossRef 摘要优先与延迟页面访问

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
路由隔离：E2 不使用 Phase C 节点池，HTTP Session 设置 `trust_env=False`；默认使用机构网络，Optica 的浏览器及 HTTP 下载显式使用其来源代理；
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

E2 将本地有效 PDF 与联网下载按来源分组处理，本地解析不依赖浏览器、不消耗下载配额或下载等待。确认 not_yet_published 后终止该篇本轮候选与浏览器回退，保持 skipped 状态及审计；阶段汇总区分 success、failed、skipped 与 deferred（配额暂缓）。下载间隔仅在下一篇需要联网下载时等待，不在组末尾空等。

E2 使用 `fulltext_download_events` 通过事务占位，按 Asia/Shanghai 自然日限制总尝试数和单 Publisher 尝试数。同一 DOI 当天最多进行一次实际下载，失败也计入配额；重定向后才确认的 Accepted Paper 记为 `skipped/not_yet_published`，不计入配额。

### 5. 错误隔离与重试

MinerU 上传后在输出目录原子保存 `.mineru-task.json`（`batch_id`、`sha256`、`filename`），
轮询或结果下载暂时失败后续查原任务；只有任务明确不存在/终止失败或输入改变时重新提交，
完成后移除记录。无数据库迁移；旧日志中的任务 ID 不自动导入，记录损坏时停止该篇。

页面访问默认单篇共享 180 秒预算，辅助预热 30 秒、单次导航上限 30 秒；配置属于
`source_access`。Phase C 的重试、回退与冷却共享截止时间；浏览器启动和清理不作强制中断。
第三轮冷却无法装入剩余预算时跳过该轮，保留后续回退机会；不重新分配单篇总预算。回退预热只有在剩余时间大于预热预算加 45 秒时执行。页面获取按尝试清除 HTML，失败时仅采集已离开原页面或 URL 与本次目标一致的页面；导航未推进时重试原目标，不重试上一篇 URL。
页面访问和预热超时在日志及运行摘要中标注操作及时间上限（秒）。超时后仍保留已识别 Bot 的冷却、隔离状态和来源连续失败中止策略。PDF 预约在现有事务内区分总次数上限、出版社次数上限和同 DOI 当日重复预约。

运行指标新增 `failure_counts`（阶段到失败来源记录数）和 `error_samples[].source`。
只统计本次写入且仍为 failed 的来源/阶段记录，数量不受示例截断影响；B 包含 CrossRef 与
OpenAlex 的独立失败。OpenAlex 补全结果单独报告，不覆盖 CrossRef 原始状态，故已补全论文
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
  `tools/run_pipeline.py --retry-bot-blocks` 可显式绕过冷却和隔离，并仅让已标记为 Bot 阻断的论文
  绕过摘要短路，执行一次人工强制重试；其他已有摘要的论文仍保持短路。
- 来源站点访问支持 Cloudflare challenge reload、失败熔断、持久化浏览器上下文和 HTML 错误快照。`source_access.routes.<source>` 定义该来源的主访问路由，Phase C 与 E2 的延迟页面解析及 PDF 下载共用；常规 Phase C 抓取重试耗尽后，可用 `source_access.fallback_proxy_url` 启动独立代理上下文再尝试一次。`BasePublisherScraper` 在构造时初始化空 HTML，错误快照优先使用缓存内容，并在页面/事件循环已关闭时跳过 live content 读取，确保导航在生成页面内容前失败时不会被二次快照异常遮蔽；E2 的页面解析或 PDF 下载失败也会按 DOI 和操作类型保存诊断 HTML。`import_local_pdf.py` 将 PDF 落盘和 MinerU 状态重置作为一次明确提交的数据库操作。
- 浏览器后端通过统一适配层注入。Phase C 与 E2 默认使用 Camoufox；启动失败、单篇页面抓取失败或 PDF 下载链失败时，按配置使用 Cloakbrowser 回退一次。两个同步 Playwright manager 不得在同一线程嵌套：E2 切换后端前先关闭当前 downloader，成功后由 fallback 接管同一 publisher 的剩余任务；fallback 启动失败时尝试恢复主后端，保持后续论文可运行。E2 回退属于原下载尝试，不重复占用配额；Phase C 无法恢复主后端时继续保留可用 fallback。downloader 会持续携带后端角色，因此 fallback 接管后的所有后续事件仍正确标记 `is_fallback`。`browser_backend_events` 还记录 `fallback_kind`（`launch_backend`、`task_backend`、`proxy` 或组合值）、`proxy_route` 与 `retry_index`，不能再把备用代理成功误读为 Cloakbrowser 成功；旧 `is_fallback` 字段继续兼容。该审计是非阻塞旁路，写入异常只记录日志。
- LLM 请求支持指数退避和 circuit breaker。
- LLM 支持按角色切换 OpenAI Chat Completions 与 Anthropic Messages 协议；HTTP 4xx 错误会保留有限长度的服务端响应正文，便于定位网关参数不兼容。

### 6. 报告分离

报告先由数据库行构造统一的 ReportSnapshot，原子写入版本化 JSON，再从同一份内存结构渲染 Markdown；这样 Markdown 不再是结构化数据的唯一载体。自动报告写入 `data/reports/auto/` 并标记已报告；预览报告由 `tools/preview_report.py` 写入用户指定路径且不改数据库，同时生成同名 JSON sidecar。自动、用户选定和预览报告均按有效相关性分类筛选，人工决定覆盖 E3 分类；A/B 为完整总结，启用日期后的 C 为轻量邻近观察。报告头部按 A、B、C 分别统计并解释引入 C 的原因。预览可按 `created_date` 使用 `--before-date YYYY-MM-DD` 设置严格日期上限，截止日当天不包含在内；内部的日期窗口查询也支持包含式上下界，供历史重建使用。`tools/rebuild_historical_reports.py` 默认合并扫描 `data/reports/legacy/` 与 `data/reports/auto/` 的报告日期，以相邻报告日期之间的 `created_date`（首份报告从最早记录开始）按当前数据库状态重建 Markdown 和当前 schema 的 sidecar，不修改 `report_date`。历史重建中累计首期仅保留 A/B，后续窗口收录全部 A/B/C；这是显式历史迁移策略，不改变日常自动报告的 C 启用日期。只有显式指定 `--export-public` 才会同步单份预览报告。`data/reports/user/` 保留历史用户报告及其 JSON 快照，当前 WebUI 只查看和下载。

公开 Astro 站点保持静态输出，但在浏览器端提供本期标题/作者/期刊/DOI/子领域搜索、A/B/C 过滤、展开偏好、复制与下一篇操作；“下一篇”按当前搜索与分类结果的可见 DOM 顺序导航。移动端使用悬浮目录和返回顶部入口。归档标题由发布日期生成，避免多期同名。公式由 Astro 构建期 KaTeX 转为自包含 HTML，不依赖访问时加载第三方 MathJax。APS 摘要保留段落后代文本；对于历史记录中出现明显公式空洞且已有 MinerU 全文的论文，ReportSnapshot 从全文 Abstract 章节恢复摘要并统一公式分隔符。

手机目录默认为约 44px 的折叠入口，点击论文后先收起再定位，焦点与吸顶偏移一致。
筛选隐藏规则统一使用 `[hidden]`；公式、表格和代码在自身容器滚动，底部入口保留安全区域。
本机真实 Chromium 检查覆盖六种屏幕宽度的目录、定位、筛选和横向溢出。

规范化 Summary 在数据库内部维持固定 schema 和 `未提供` 占位语义，便于质量门禁与重跑；展示层采用
稀疏输出：Markdown、HTML 和公开 JSON 递归忽略完整值为 `未提供`、`暂无`、`无` 或空字符串的字段，
对应章节没有任何有效子项时连章节标题也不显示。含有这些词但仍提供实质信息的完整句子不会被删除。

### 7. Phase F 总结 schema

Phase F 将 LLM 返回值规范化为 `summary_schema` v3 后再写入
`llm_summary_result`。顶层固定为 `one_sentence`、`motivation_and_goal`、
`key_setup_and_method`、`main_results_and_physics`、`limitations` 和
`take_home_message`；动机、方法和要点使用固定 key，主要结果和局限使用带唯一 `key`
的数组元素。结果分别保存 `finding`、`evidence` 与 `physical_interpretation`，局限保存
`limitation`、`impact` 与 `basis`；其中 `study_type` 和 `basis` 是机器元数据，只保留在
结构化 JSON，不显示在面向读者的报告中。报告将每个局限渲染为单层条目，并把 `impact`
接在同一条目中，不再生成局限下的二级无序列表，也不依赖 LLM 生成 Markdown 标题。旧版
字符串/Markdown 总结在读取时自动转换，缺少实质局限的占位记录会被丢弃。公开 JSON 同时提供
`summarySchemaVersion: 3` 和结构化 `summary`，方便后续分析。报告封装版本独立为
`schemaVersion: 2`；`content.papers[].summary` 是唯一规范的机器可读总结，旧版
`sections` 仅作为兼容投影保留。

Phase F 在写入前执行两级保护：`repair_llm_text_artifacts()` 恢复 JSON 解码时被误解释为
退格、换页、制表符或回车的常见 LaTeX 命令，并把 `$...$` / `$$...$$` 转为报告统一的
公式分隔符；`summary_quality_issues()` 检查一句话、方法/设置是否有实质内容、至少一个具体
结果和最低内容量。只通过 JSON 解析但方法部分为空或实质为空的响应会标记为 failed，等待
下一次重试，不会进入报告。历史 success
记录可用 `tools/fix_summary_formulas.py` 递归修复，复杂 LaTeX 环境仍交给 FormulaFixer
的独立模型处理。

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

### 7. 配置与入口隔离

生产入口统一为 `tools/run_pipeline.py`：

- `--daily`：A-RSS/A-CR/B/C/E/E2/E3/F。
- `--weekly`：G/H。
- `--all`：全部阶段，忽略阶段开关。
- `--phases A,B,...`：按需运行指定阶段。
- 旧的 `src/main.py` 仅保留兼容用途；`tools/schedule_daily.py` 和 `tools/schedule_weekly.py` 已删除，生产调度统一使用 `tools/run_pipeline.py`。

## WebUI 架构

WebUI 使用 FastAPI + Jinja2，当前页面如下：

| 页面 | 路由 | 权限/作用 |
|---|---|---|
| Dashboard | `/dashboard` | 只读状态、阶段统计、7 日趋势 |
| Papers | `/papers` | 只读论文列表、类别筛选、已总结筛选和分页 |
| Report | `/report` | 只读报告查看和下载 |
| Relevance Review | `/relevance-review` | 全文终审、随机待审跳转和摘要抽查 cohort |
| Review Detail | `/relevance-review/{doi}` | 查看摘要/全文/LLM 结果并提交审核 |

WebUI 的表现层以中文为默认阅读语言，同时保留现有中英文切换。导航、页面标题、筛选控件和
状态提示应使用同一套层级与间距；窄屏时侧栏折叠为可展开导航，论文表格和审核队列转为带字段
标签的卡片。异步仪表盘必须区分加载、空数据和请求失败，避免把“尚未返回”误读为“没有数据”。
这些调整只属于模板、CSS 和浏览器端交互，不改变 API、数据库 schema 或流水线状态语义。

审核队列的详情、分页、随机审核与返回导航必须安全编码 DOI，并携带当前审核模式及筛选上下文，避免进入详情后静默重置用户已经设置的筛选条件。
队列行同时提供整行键盘/鼠标入口和显式审核按钮；窄屏将表格转为带字段标签的卡片。详情保存期间禁用重复提交，并提供仅保存与保存后继续审核的键盘快捷键。

唯一写入端点是 `POST /api/relevance-reviews`，只接受固定决策值和长度受限的备注/审核人字段。全文终审结果进入 `relevance_reviews` 并可覆盖有效分类；摘要抽查结果进入隔离的 `relevance_audit_reviews`，只用于估计门禁漏检率。抽查 cohort 保存模型实际看到的标题、摘要及旧判断快照；同名注册必须具有完全相同的样本哈希和抽样参数。旧版 cohort 缺少输入快照时退回当前元数据并显示警告，不能据此直接估计历史漏检率。`uncertain` 以 schema 规定的小写形式保存。审核队列将触发过 `C → A/B` 独立复核的记录置于最高优先级；详情页展示初筛、全文主判、复核模型及复核前类别。队列也支持 Summary 时间（新到旧）排序，空 Summary 时间排在最后。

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

WebUI 是独立的 FastAPI 常驻进程，不负责启动流水线或浏览器抓取。开发/临时调试可以直接运行
uvicorn；生产或个人服务器部署使用 `deploy/systemd/paperscrawler-web.service` 的用户级
systemd 服务。服务默认绑定 `127.0.0.1:8080`、单 worker、`LOG_LEVEL=INFO`，异常退出后自动重启；
局域网或公网访问由反向代理提供 TLS、认证和访问控制。无头服务器的 `xvfb-run` 只属于包含
Phase C 的流水线运行，不属于 WebUI 服务。

## 报告和发布

Phase G 输出：

- `report_YYYYMMDD.public.json`：版本化、公开安全的结构化报告快照。
- `report_YYYYMMDD.md`：自动 Markdown 报告。
- `report_YYYYMMDD_explained.html`：Prompt 和判定依据解释页，可由 `pipeline.generate_explained_html` 控制。

Phase H 从 `data/email.yaml` 读取收件人，失败时回退 `.env` 的 `SMTP_TO_ADDRS`。ntfy 只在运行结束时发送一条面向 Web App 的 Markdown 汇总，按区块展示运行概览、所有阶段耗时、E/E3 相关性状态与 A/B/C/D 分类、F 总结状态、问题示例和连续失败提醒。连续失败提醒读取 `fulltext_download_events`，按同一个 DOI 的本地日期计算，仅对 E2 PDF/MinerU 失败提供连续 2/3 天提醒；不同 DOI 不合并，通知失败不影响流水线。

通知正文使用 ntfy Web App 当前支持的 Markdown 子集：消息 `title` 由 ntfy 标题区域展示，正文不重复标题，仅使用首行状态 emoji、加粗分区标签、列表、引用块、行内代码和代码块；脱敏错误示例必须放在 fenced code block（三个反引号）中，不使用裸文本、标题、多级标题、表格、水平分隔线、HTML 或 `<details>` 等扩展。成功正文首行以 `✅` 开头，有问题以 `⚠️` 开头。请求仍设置 `Markdown: yes` 与 `Content-Type: text/markdown`，消息上限保守保持 3500 UTF-8 bytes，以适应 ntfy 默认 4096 bytes 限制。移动端不是当前排版目标，客户端不支持 Markdown 时会看到原始标记文本。

`tools/export_public_reports.py` 将一个或多个目录中的 sidecar 导出为 `papers/index.json` 和按 ID 的 JSON 文件；不会重新调用 LLM 或修改数据库。预览报告使用 `--export-public` 时会合并自动报告目录和预览报告所在目录，避免同步预览时删除已有自动报告。

### 独立 Astro 报告站点

报告 Markdown/HTML 的开头决策清单中，C 类“邻近观察”只列标题和原文链接，不重复展开判断理由；逐篇论文块仍保留相关性等级、判断理由和原文摘要。

本轮公开阅读体验补充：报告详情页提供轻量阅读进度条；搜索与 A/B/C 过滤会同步更新分类计数、
隐藏无结果的分类入口和移动目录数量，并在没有匹配结果时给出清除筛选提示。归档卡片将 A/B/C
数量同时显示为类别和中文语义标签。静态站点还提供跳过导航链接，保持键盘浏览路径清晰。

`report-site/` 是 PapersCrawler 自己拥有的静态报告站点，不依赖 `../MySite`。它只消费
公开报告 JSON，构建时生成报告归档、论文目录、A/B/C 等级、标签、链接和结构化解读。
生成数据位于 gitignored 的 `report-site/src/data/reports/`，公开 Markdown 下载文件位于 gitignored 的 `report-site/public/downloads/`，均不会进入 Git 历史。公开站点只读取
`data/reports/auto/` 和 `data/reports/legacy/`：前者是当前自动周报，后者是迁移后保留的历史周报。
`data/reports/user/` 是组内特别报告的隔离目录，部署脚本没有将其导出的选项。历史重建默认直接同步到仓库内站点的 JSON 与 Markdown 下载目录，不再写入旧的同级 `MySite`；若某个日期窗口没有合格论文，不会生成空 Markdown 或 sidecar，若重建已有的空报告，会一并清理其解释页，避免公开站点出现零条目页面。
全局布局提供站点 favicon，并使用统一的正文阅读字号；报告详情页提供与当前公开内容对应的 Markdown 下载链接。论文卡片的期刊、作者和 DOI 等元信息仍以较小字号呈现。`study_type` 是内部 schema 字段，前端不得在“关键方法与设置”中渲染。

公开站点的方法说明页在每次构建前从当前有效 `summary.yaml` 渲染总结 Prompt，并只导出 Prompt、生成时间和内容指纹。页面对相关性筛选仅作流程级说明，不导出研究范围词表、完整相关性 Prompt、模型配置、论文实例或本地路径。该页面表示当前工作流，不追溯声称历史报告使用了相同 Prompt；旧的逐期 explained HTML 继续作为本地兼容产物，不进入公开站点。

报告详情页按 A/B/C 提供数量概览和分类锚点，桌面目录标记当前论文，移动端使用可展开目录；A 默认展开，B/C 默认折叠并支持统一展开或收起。详细解读限制阅读行宽，窄屏必须自然回流，键盘焦点、触控目标和减少动效偏好属于静态站点的基础可访问性要求。MathJax 仅在报告正文实际含公式时加载。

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

## 测试和迁移

- T1/T2：`pytest tests/ -v`，完全离线。
- 覆盖率：`pytest tests/ --cov=src --cov-branch --cov-report=term-missing`；`.coveragerc`
  统计应用源码的行/分支覆盖，门槛为 80%。外部浏览器、LLM、MinerU、邮件和 HTTP 依赖必须
  通过 fake/mock 验证成功、重试、跳过和失败路径，不能要求 T1/T2 触网。
- T3：`bash tests/real/run_all.sh`，需要真实 API/SMTP 配置。
- SQLite 新字段由 `init_db_papers()` 自动迁移。
- 修改研究范围后使用 `reset-relevance`，不要手工直接改状态字段。

## 相关文档

- [`README.md`](../README.md)：项目首页和 Quick Start。
- [`docs/usage.md`](usage.md)：完整使用手册。
- [`docs/tasks.md`](tasks.md)：近期任务与当前上下文。
- [`docs/archive/`](archive/)：历史设计、使用手册和完整任务流水账。

## Phase C 节点池

`source_access.phase_c_pool` 是独立于来源专属代理的可选 Phase C 路由，首版只支持 APS。每次来源处理读取 MESL 本地快照（SS URI/Base64 或 Mihomo YAML），以去除显示名称后的完整连接参数 SHA-256 前 20 位作为稳定节点标识。连接参数变化创建新标识；不以节点名称或中转域名宣称独立出口。

`ProxyPool` 持有私有 Mihomo 子进程、认证控制 API、单一 select 组和运行锁。不开启 TUN，入口只监听 loopback，剔除子进程代理环境变量，不修改系统服务。运行目录 `data/phase_c_pool` 权限 0700，配置与原子写入的 `state.json` 权限 0600。配置检查和启动输出不回显节点凭据。来源文件缺失、配置拒绝、端口占用、锁冲突、控制器失效或全部节点冷却均作为基础设施故障处理；当前来源停止、其他来源继续，阶段最后报告异常，待处理论文保持原状态。

健康状态分为全局节点网络冷却和出版社×节点挑战冷却，默认分别 15 分钟和 24 小时；记录最近成功、耗时、连续失败及 preferred 节点。选取顺序为可用的最近成功节点，然后稳定 ID 排序；解析错误不惩罚节点，HTTP 429 停止来源并持久化 Retry-After（缺失/无效默认 1 小时）。不进行全池出版社探测或按请求轮换。

`PoolBrowser` 复用成功浏览器；切换节点前关闭旧浏览器和专用 Mihomo 的旧连接。profile 按来源/节点/后端隔离并保留，不沿用普通 scraper 关闭时删除 profile 的行为。每篇最多 2 个节点，各最多 80 秒，并受全局单篇预算约束；启动后端回退也计入预算，池路径替代旧的普通重试/固定代理回退组合。每 2 秒观察当前页面，以 HTTP 200、目标 DOI 与非空摘要判就绪，不执行固定 45 秒等待。导航停留在旧页时不读取旧 HTML。成功写回、Accepted Paper 和非研究论文处置沿用 Phase C 规则，最终论文失败只记一次；节点挑战冷却不等于论文 Bot 冷却。

`browser_backend_events` 兼容迁移增加可空 `node_id TEXT`、`switch_reason TEXT`，`proxy_route=phase_c_pool`，节点回退为 `fallback_kind=pool_node`。诊断 CLI 使用独立运行目录，记录脱敏 JSON，不连接论文数据库、不发通知。E2 不读取池配置：Optica 继续使用显式来源代理，其他来源保持机构访问。

### 发布说明（2026-11-01）

公开站点以独立、版本管理的公告数据维护缺期说明。统一 `/notices/` 页面按期次排序；归档合并公告与报告，同日期以真实报告为主并提供说明入口。状态由人工维护，公告不计入报告数量，不修改报告归属。实现前确认采用文件编辑与统一说明页，不自动推断缺期。

公告数据契约：reportDate、status（delayed/recovering/resolved）、updatedAt、summary、cause、impact、progress，以及可选 relatedReportId。构建验证真实日期、唯一期次、非空文字和站内关联 ID。静态归档以期次日期合并记录；已有对应 papers-YYYYMMDD 报告时隐藏占位卡并附说明链接。说明页优先链接显式关联报告，否则链接同日期报告。纯文本由 Astro 转义，日期按原日期字符串展示，无时区换日。导航与页脚提供统一入口；正常空期不自动生成公告。
