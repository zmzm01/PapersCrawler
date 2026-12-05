# 当前任务与决策记录

## 2026-12-05：完善抓取错误记录

- 将预热、文章页与 PDF 请求的响应证据接入同一份审计，并提供 WebUI 查询入口。
- 修正 AIP 预热验证原先归入浏览器启动的问题。响应证据按允许字段保存，WebUI 展示时间、失败原因和排障标记，可从 E2 失败条目直接查看对应 DOI。

## 2026-12-05：Phase C/E2 抓取与重试优化

- 首轮针对文章导航超时、APS PDF 访问失败及开放全文候选不足。保留本地 PDF 和人工补传流程。
- 11 月 29 日至 12 月 4 日的 6 次日跑中，C 的 67 次页面解析类失败实际有 61 次导航超时和 6 次连接中断。E2 的 14 次下载失败集中在 APS，涉及 11 个 DOI。RSS 仍按请求异常重试；Crossref 单篇 404 直接结束，其余 HTTP 失败现有重试不使用 Retry-After，本轮先保留处理方式。
- Chromium 离线回放验证了在延迟脚本尚未加载时返回正文，以及收到明确验证响应后停发。APS、Optica 和 Nature 共 6 篇公开 DOI 在隔离数据库中均命中 OpenAlex，只有 1 个符合版本规则的 PDF 候选，本批次没有验证到可自动下载的仓储 PDF。
- 用同样长度的 6 次日跑比较 C 摘要、E2 有效 PDF、每个去重 DOI 的顶层请求次数及失败分布。正式发布前后的比较按相同出版社和队列条件统计。

## 2026-12-05：WebUI 补传 Phase E2 PDF

- 在 WebUI 提供 E2 失败清单、论文来源链接和本地 PDF 补传，沿用 E2 初筛门禁及解析目录。
- 自动重试只重置状态，可能保留之前的错误。清单保留这类失败条目，并排除已知的 Accepted Paper 和非研究跳过记录。
- 用临时数据库和 Chromium 验证移动端文件选择、上传、状态持久化及刷新后的清单。
- 全量离线测试 633 项通过；浏览器回退路由测试受本机 Camoufox 同后端配置影响，在测试进程内设为不同回退后端后单独通过。

## 2026-12-03 — 本机生产停用 CloakBrowser 回退

- 11 月 29 日至 12 月 2 日，Phase C 与 E2 共 39 次 CloakBrowser 回退因缺少密钥失败。本机配置将两个后端均设为 Camoufox，保留 Phase C 与 E2 各自的代理重试规则。

## 2026-11-29 — APS 正式论文页的 Accepted Paper 误判

- 通过 `12003` 复现 `10.1103/w5l7-jc9r` 的误判。主文档 4.55 秒返回 200，7.50 秒触发 DOMContentLoaded。文章和 PDF URL 均为正式路径，审计显示 `accepted_signals=[html_marker]` 且 `pdf_request_sent=false`。触发项为全站筛选弹窗 `aria-label="Accepted Papers Filter Modal"`。
- 单独通过同一代理请求已提取的 PDF 直链，返回 403 和 HTML。论文版本判断与下载访问权限应分别归因。
- APS 解析与 E2 共用论文状态标签判断，保留明确的 Accepted URL 信号。全套离线测试 630 项通过。经 `12003` 复测同篇时进入正式 PDF 直链下载，未命中 Accepted 条件，最终浏览器路径返回 401 和 HTML，下载器将其识别为验证页。

## 2026-11-29 — Phase E2 下载前诊断

- 为 PDF 候选记录导航超时的主文档状态、耗时、页面就绪状态和子请求摘要，以及 Accepted Paper 的触发字段和 PDF 请求标志。终态诊断复用下载审计 JSON。
- 离线全套 629 项通过，下载审计与访问相关用例 74 项通过。在线直连 `10.1103/w5l7-jc9r` 时，主文档 3.66 秒返回 200，30 秒后 Fonts 样式表、Scholar 脚本和 Crossmark 图片仍未完成。下载请求已发起且未命中 Accepted Paper 条件，本次未获取有效 PDF。

## 2026-11-29 — 分阶段来源访问与运行历史

- 将生产 APS 节点池迁出流水线，以逐步预算和目标内容就绪替换通用固定等待。运行历史归属于实际调用，独立于详细日志轮转。
- C 与 E2 已按独立预算执行，Optica 沿用专属代理，E2 共享代理仅请求有 OpenAlex OA 证据的 PDF。429 暂停跨运行保存在 SQLite。
- 运行历史可通过 CLI 和 Dashboard 查询。离线回归覆盖路由、配额、验证码、重叠写入及明细日志移除后的历史查询。

## 2026-11-28：A/B/C 周报速读与自适应解读

- 从下期为符合收录条件的 C 类生成全文总结，缺失时展示原文摘要。速读和详解按论文内容组织，相关性理由移到篇末。
- Phase F 已采用 schema v4。A/B 优先，新入报 C 也可生成总结。Markdown、HTML 和公开站使用同一阅读顺序，兼容 v3 与已有公开归档。
- 用现有全文在临时数据库试跑实验、方法、理论和综述各一篇，对照全文核验核心结论与关键数据。离线测试 623 项、Astro 类型检查、静态构建和六种屏幕宽度的浏览器检查通过。历史报告沿用已有总结。

## 2026-11-28：澄清访问与下载日志

- 现有发布说明已保存为 `45ed599`。11 月 27 日日志中的单篇页面超时、PDF 下载预约上限及下载前预热超时需要分别标识。
- 日志将标出超时操作及秒数、连续失败中止原因，以及 PDF 当日总次数、出版社次数与同日重复预约。保留访问和下载策略。
- 已按操作添加时间单位，PDF 暂缓原因由预约事务直接返回。访问、下载、流水线及通知相关离线测试 97 项通过。

## 2026-11-01：发布说明功能实施

- 确认人工编辑公告文件、统一说明页与归档缺期卡片；首条为 10/25 MinerU 授权过期事件，状态恢复处理中。
- 已实现统一 `/notices/`、固定日期锚点、缺期卡片、同日期真实报告去重与关联链接；公告独立于导出数据，并显式加入版本管理白名单。
- 验证：Astro check 零错误/警告，静态构建 23 页；公告校验与归档合并场景通过；Chromium 在 320/390/768/1280px 下验证归档链接、日期锚点、导航状态和无横向溢出，截图在 `/tmp/paperscrawler-notices-*.png`。
- 保留人工维护状态；本次完成本地构建与预览，未上传站点。

> 本文只保留近期进展、当前决策和未决事项。完整历史流水账已归档至 [`docs/archive/tasks-legacy.md`](archive/tasks-legacy.md)。

## 2026-10-11：更新两套浏览器并整理项目提交

- 已升级并固定 Camoufox 0.5.8、Cloakbrowser 0.6.1，保留兼容的 Playwright 1.62.0；`uv pip check` 通过。
- Camoufox 使用 Python 发布包配对的浏览器构建，清除旧的 stable 通道覆盖；保留默认 Camoufox、备用 Cloakbrowser 的生产配置。
- Camoufox 浏览器已更新至配对的 Firefox 156.0.1-beta.36，指纹模型经上游 SHA 校验安装；旧构建保留。Cloakbrowser 当前无登录模式使用 Chromium 146.0.7680.177.5，更新命令未发现新版本；官方 API 最近十条没有二进制发布，扩大列表请求遇限流，因此不据此宣称全渠道最新版。
- 真实 Cloakbrowser 检查发现 Chromium 内联 PDF 导航正文为内置查看器占位 HTML；现仅在确认原生查看器后，通过同一浏览器页面 fetch 取得文件，使用剩余预算和 PDF 文件头校验。原始失败及后续恢复均由真实浏览器验证。
- 验证：完整离线测试 618 项通过；Camoufox PDF 4/4、Cloakbrowser PDF 3/3 通过，95,604 字节完整一致；Astro check/build 通过（20 个页面），六种屏幕宽度的真实移动端检查通过；diff 检查通过。
- 按相关性重评、移动端、IOP 下载和浏览器升级拆分项目改动提交；本地配置、数据库、PDF、构建产物及 `docs/reviews/` 按既有忽略规则保留本机。

## 2026-10-11：修复 IOP PDF 候选与浏览器下载

- 两篇 DOI `10.1088/1361-6587/aeacba`、`10.1088/1361-6587/aeb0c9` 的历史失败快照均为 Radware 验证码页；HTTP 200 被误记为回退成功，IOP 解析器随后返回空 PDF 地址。
- CrossRef 已保存两篇的 `/pdf` 地址，但 E2 的 URL 识别遗漏末尾 `/pdf`，过滤掉有效候选。已修复识别规则，IOP 优先尝试明确 PDF 候选，其他出版社保持页面优先发现版本链接。
- 已拒绝 HTTP 200 验证码回退，IOP 解析显式报 Bot block；下载审计区分验证码与地址缺失，保留响应状态、类型、最终 URL 和脱敏异常。
- 旧浏览器下载兜底只等待附件事件，并调用不存在的 `Download.content()`。现在支持内联响应、`Download.path()` 附件及 Firefox PDF.js 已加载文档数据，均校验 `%PDF-`。
- 大 PDF 的 `Response.body()` 可能因缓存淘汰报 evicted；Firefox 查看器保存动作不触发 Playwright 事件，读取文档须处理窗口和 TypedArray 的 Xray 包装。不能仅凭单元 mock 或保存按钮已点击宣称下载成功。
- 新增 `tools/diagnose_iop.py`，默认只读候选/历史快照，显式联网时优先 Camoufox；支持路由对照与 `--pdf-only`，保存成功 PDF 和指纹。隔离 profile，不改论文状态、不运行 MinerU、不发送通知。
- Camoufox 线上取得 `aeacba` 4,062,847 字节 PDF；`aeb0c9` 通过查看器取得 22,514,025 字节、30 页 PDF，首页标题与 DOI 校验一致。后者为有完整 PDF 的 IOP Accepted Manuscript，不能认定论文未提供全文。
- 验证：相关离线测试 164 项通过；真实 Camoufox 本机 PDF 测试 4/4 通过，95,604 字节文件完整一致，覆盖内联、查看器、附件与 HTTP 200 验证码；diff 检查通过。
- `aeacba` 已在 10/10 生产下载/解析成功；本次保留生产数据库，`aeb0c9` 仍为 failed，未补跑 MinerU。未显式配置代理和备用代理的访问均出现过验证码，成功一次不保证后续稳定。详细证据见 [IOP 调查](reviews/2026-10-11-iop-pdf.md)。

## 2026-09-27：将新增扩展收在 C，并限制外围范围

- 按用户要求重跑 9/21–9/27 的相关性：新增 `--judged-window`，按初筛或终审日期覆盖 A/B/C/D 和待全文项，排除人工审核。只读预览 1496 篇，使用独立 `20260927-week.sqlite` 保存新旧结果与断点。
- 周内重跑已完成：1496/1496 写回，无遗留失败或冲突。最终 A 2、B 0、C 53、D 1416，另 25 篇初筛 C 待全文。按旧终审优先、否则初筛统计：原 A 1 保持 A；原 B 19 中 17 转 C、2 转 D；原 C 142 中 53 保持 C、88 转 D、1 转 A；原 D 1334 中 8 转 C、1326 保持 D（转 C 含待全文项）。
- 初次运行被沙箱网络权限阻止，原判断未写回；获联网权限后沿同一 journal 全部续跑成功。新增窗口模式测试通过，相关定向测试 48 项通过。历史报告未刷新、未发布；原全文和总结保留。

- 后续优化：拆分 B/C 子域条件与条件性邻近语境，清理电子尾场和聚变靶的“可 C/直接排除”冲突；将靶综述、束流应用的 A 条件对齐核心锚点，AI 按实际物理任务定义。同步提示词生成器，避免邻近案例统一标为 B。
- 优化验证：相关性、配置、术语目录、提示词解释与重评工具共 57 项测试通过；运行配置和示例四份 YAML、术语子域映射及 diff 检查通过。C 接受实质物理结果与技术综述，不要求新方法；聚变上限针对主对象，不针对背景提及。未运行新口径在线模型验收或历史重评。

- 用户反馈聚变整体纳入导致数量过多；A 保持原锚点，B 改为明确服务既有核心任务，不能凭未来适配价值升级。
- 新增邻近范围统一最高 C，须说明与离子/质子机制、实验室等离子体/激光相互作用、束流/毛细管/应用或相关 AI 的具体联系。
- 聚变最高 C，通用堆工程、材料、燃料循环、常规运行等无具体共享机制或诊断任务则 D；外围激光、探测器和脉冲功率同样不整领域纳入。
- 同步运行配置、示例、内嵌后备提示词和跨边界复核；总分类规则优先于宽泛子域示例。历史数据库与报告尚未按新口径重评。
- 验证：相关性与重评工具定向测试 36 项通过，git diff --check 通过。只读统计 9/21 起终审结果 A 1、B 18、C 79、D 1334，属旧口径基线，不代表新规则的收录量；本次未运行在线模型验收。

## 2026-09-22：完成相关性放宽、近期重评与移动端修复

- A 保持核心标准；B 接纳具体方法参考价值；C 扩展实验技术与聚变，不扩展空间天体主题。
- 固定 2026-08-23 至 2026-09-21 入库窗口，完成 848 篇重评（44 C、704 候选 D、100 抽查 D）。规划阶段曾误用 ISO 字符串比较紧凑日期，导致统计范围偏大；工具已兼容两种日期格式，并冻结跨日续跑窗口。
- C 中 7 篇升 B、36 篇保持 C、1 篇降 D；原 D 中 1 篇升 B、9 篇升 C、715 篇保持 D，79 篇仍待全文。抽查唯一正例为暗物质材料误判，独立复核纠正为 D，并保存两次结果，未确认候选漏选。
- 8 篇新增 B 已完成总结；额外全文处理 8 success、28 failed、51 deferred。实际下载配额 15 次（8 成功、7 失败），其余失败来自前置页面/链接获取。保留失败与待处理队列，未提高配额或修改来源路由。
- 更新四期本地报告（8/30、9/6、9/13、9/20），保留原 DOI 集合；补齐 22 篇历史已入报论文遗漏的 report_date，其中 3 篇晋升 B，避免重复入报。备份在 journal 同级 report_backups/。
- 手机折叠目录从 192px 缩到约 45px；修复筛选隐藏规则、跳转、安全区域及长行内公式撑宽页面。已生成真实 Git 基线与修改后截图。
- 离线全量 590 项通过，后续相关性/报告定向 105 项通过；独立模型验收 9/9 通过（合成小样本，不代表总体精确率）。生产站点尚未发布，不发送邮件或通知。
- 移动端验证：Astro check/build 通过，保留全部 15 期公开归档；10/11 再次构建并验证六种屏幕宽度，目录、定位、筛选和横向布局均通过。
- 实施工具：`reevaluate_recent_relevance.py` 保存逐篇新旧判断及断点；`finalize_relevance_reassessment.py` 限定 cohort 后处理并按原报告归属刷新。记录与截图见 [实施结果](reviews/2026-09-22-relevance-mobile.md)。

## 2026-09-20：实施 APS Phase C 节点池

- 已确认：MESL 本地文件、独立子进程、APS 试点、成功节点优先复用；Optica 两阶段保留代理例外。
- 已完成：本地节点导入、独立 Mihomo 生命周期/锁/控制接口、来源×节点冷却、持久化 profile 隔离、两节点/80 秒预算、HTTP 200+DOI+非空摘要就绪判断、基础设施异常保留待处理状态。
- 新增 `tools/phase_c_pool.py check|status|diagnose`，诊断不连接论文数据库、不发通知；浏览器审计新增可空 `node_id`、`switch_reason`。Optica 显式代理现同时用于浏览器与 requests PDF 路径，其他 PDF 不继承环境代理。
- 验证：完整离线测试 575 项通过；新增覆盖节点解析/稳定 ID、冷却/复用、预算、429、错误页归因、锁/端口/子进程清理、摘要就绪、PDF 隔离和审计兼容。MESL 170 节点全部通过本机 Mihomo 配置校验。
- 在线：首个候选节点连续成功获取 w3dc-58pw、337l-9z1x、kyp3-yvn8（26.0/3.2/3.8 秒）；最终就绪逻辑另验证 w3dc-58pw 返回 HTTP 200、正确 DOI、1214 字符摘要。仅测试 1 个节点，不能推断全部节点质量。
- 本机 `phase_c_pool.enabled=true`，仅 APS；模板仍默认关闭。未重置论文冷却、未跑 E2、未改日常 Mihomo。结果见 `data/phase_c_pool/diagnostics/run-0z30e31c/results.json` 与 `run-zbl3da6d/results.json`；诊断状态与生产状态分离。

## 2026-09-20：出口归因修正与历史问题记录

- 用户说明真正直连应为北京校园网，当前终端可能设置了代理环境变量。CA 仅为当次诊断进程访问 Cloudflare trace 的观测，不能称为服务器默认/真实直连；尚未排除环境代理、系统代理或透明路由，也未核实定时任务实际出口。
- 将出口/IP 信誉列为 APS 挑战失败的优先排查问题，具体信誉评分和触发规则尚未证实。现有对照证明两种浏览器在显式 7890 路径均可成功，不构成北京直连与代理的严格对照。
- 历史先例：2026-08-01 Optica 直连被 Radware 拦而 7890 代理放行；同日 AIP/APS 有 Cloudflare 挑战记录，其中 AIP 实测与快速连续请求有关，reload 可恢复；2026-09-16 APS 仍有挑战失败。相似症状不代表根因相同。详见 [调查记录](reviews/2026-09-20-run-failures.md)。
- 待办：核对交互终端与定时任务的代理环境和有效路由，验证北京真实直连后再比较同一 DOI；同时保留回退预算/等待逻辑待办。本次仅记录，不调整生产路由或重跑。

## 2026-09-20：APS 出口/浏览器四组对照

- 诊断进程未显式传入浏览器代理的路径（trace CA，非已确认直连）Camoufox/Cloakbrowser 均持续挑战；现有 7890 代理路径（trace SG）两者分别 12.0/10.8 秒成功得到正确 DOI 与 HTTP 200。
- 证据优先指向路由/出口，不能从客户端证明 Cloudflare 具体 IP 信誉或指纹评分；日常校园网直连浏览器也被拦是辅助线索。
- 确认生产回退剩余约 34 秒却固定等 45 秒的局限；成功代理不应继续仅因等待耗尽而判失败。诊断不修改论文状态或生产 profile；详细结果见 [调查报告](reviews/2026-09-20-run-failures.md)。

## 2026-09-20：Phase C 线上补跑验证

- 09:30:55–09:41:54，使用 Xvfb 单独运行 C，强制 Publisher Bot 重试；未重置 MinerU/相关性，关闭此次 ntfy 通知。重置 7 项 Publisher 失败，退出码 1，状态 partial。
- APS 21 篇待处理中尝试 3 篇（w3dc-58pw、337l-9z1x、kyp3-yvn8），均遇当前 Cloudflare `Just a moment...` 挑战并耗尽 180 秒预算，触发连续失败保护，剩余 18 篇未尝试；失败项恢复 72 小时冷却。
- 第一篇执行 Camoufox + 备用代理，仍耗尽预算；没有实际执行 Cloakbrowser。后两篇的挑战重载与普通第二轮耗尽预算，表明跳过第三轮冷却的修复尚不足以为回退保证时间。
- IOP 两篇（10.1088/1361-6587/ae9985、10.1088/1361-6587/ae9ac7）成功。最终数据库本次 C：2 success、3 failed。
- 后续待办：在总预算内显式为回退保留时间，限制主路径挑战重载/重复尝试；不应将离线回退测试通过解读为 APS 线上恢复。

## 2026-09-20：修复 APS 重试预算与跨篇 HTML 残留

- 修复目标：第三轮冷却放不进剩余预算时跳过该轮，让已配置回退使用剩余预算；真实耗尽仍停止。
- 每次页面获取清空旧 HTML，导航未离开上一篇时不将旧页面用作错误证据，导航重试不跳回旧 URL。
- 验证：确定性时钟复现两轮共 126 秒导航失败，代理/后端回退可在剩余预算恢复；真实预算耗尽仍停止，旧 HTML 排除、当前挑战/浏览器错误页快照保留。完整离线测试 549 项通过，未重跑线上抓取或重置历史冷却。

## 2026-09-20：调查失败与通知重复统计

- 9 月 19 日运行 partial：B 有 4 项 CrossRef 无记录，C 有 5 篇 APS 超时后耗尽访问预算；E2 两篇最终成功。42 条 WARNING 包含重试、快照保存与汇总。
- 实施：保留既有未提交修复，ntfy 分开最终失败项、阶段异常和诊断日志；重试与快照保存降为 INFO，相关离线回归 95 项通过。
- 详细证据见 [9 月 19 日运行调查](reviews/2026-09-20-run-failures.md)。日志无完全相同的 WARNING/ERROR 行；部分页面快照标题重复且为正常论文页，不能把超时一概断言为反爬拦截。

## 2026-09-19：解析续查、访问预算与运行诊断

- MinerU 上传成功后原子保存任务 ID、PDF 指纹和文件名；轮询/网络/结果下载失败后续查原任务。只对明确终止或不存在的任务重新提交，权限异常不重传；旧日志任务不自动导入。
- Phase C 页面重试、回退和重试冷却共享默认 180 秒预算，预热默认 30 秒，导航上限默认 30 秒；增加对应 source_access 配置和模板。保留来源间隔、Bot 冷却和连续失败中止策略。
- OpenAlex 日志汇总合并元数据完整、仍缺字段、无记录和失败情况；保持 CrossRef 独立状态。运行统计只统计本次 failed 记录，补充 OpenAlex，真实计数与有限示例分开，结尾打印 partial 原因及 DOI/来源。
- 更新 README、设计和详细使用手册。完整离线回归 542 项通过，后续格式及续查记录校验调整的 18 项定向测试通过；未调用真实出版社、MinerU 或生产流水线。

## 2026-09-19：E2 日志与无效等待优化

- 修复未发布 PDF 重复回退、本地 PDF 依赖浏览器、末篇下载后空等，汇总补充跳过与配额暂缓计数。
- 保留现有 Nature 候选与快照修复，不调整来源访问限速参数。MinerU 远程任务续查与 Phase C 重试预算留待独立改动。
- 验证：完整离线回归 524 项通过；覆盖本地 PDF 无浏览器/无等待/无配额、浏览器启动失败隔离、主/备用浏览器未发布终止、相邻联网任务间隔与末篇无空等。`git diff --check` 通过，未运行生产流水线。

## 2026-09-18：WebUI 细节自然化

- 只调整 WebUI 的导航、页面层级、筛选工具栏、表格窄屏表现和异步状态反馈，没有改变路由、数据库字段或流水线行为。
- 中文默认界面统一使用页面标题、说明文字和状态层级；桌面侧栏在窄屏折叠为顶部导航，论文表格转为带字段标签的卡片。
- 仪表盘的流水线与 7 日趋势分别处理加载中、暂无数据和请求失败；语言切换同步更新文档语言属性，移动导航支持 Escape 关闭。
- .venv/bin/python -m pytest -q：518 项通过；环境未安装 node，未执行 Node 语法检查。

## 2026-09-18：Cloudflare Pages 阅读体验优化

- 优化公开 Astro 报告站点：报告详情页增加轻量阅读进度条；搜索/分类过滤后同步更新分类计数、隐藏无结果的分类入口和移动目录数量，并显示无匹配提示。
- 归档卡片将 A/B/C 数量同时显示为类别和中文语义标签；全站增加跳过导航链接，移动端和键盘阅读路径更自然。
- 未改变公开报告 schema、导出流程或报告内容；使用 NVM Node 24.19.0 执行 Astro check 和 build，均通过，构建 17 个静态页面。

## 2026-09-18：精简报告开头的 C 类清单

- Markdown/HTML 报告开头的“邻近观察（C，轻量收录）”只列论文标题和原文链接，避免把逐篇详情中已有的判断理由重复展示。
- C 类论文的逐篇元信息、判断理由和原文摘要继续保留，报告正文的可追溯性不变。
- 报告相关回归测试 68 项通过。

## 2026-09-17：Publisher PDF 候选与 E2 快照修复

- 定位 Nature Communications Article in Press 下载失败：CrossRef/OpenAlex 候选是文章页和 DOI 页，E2 曾把第一候选误当 PDF，跳过页面解析；Nature 实际下载链接为 `_reference.pdf`。
- 修复为缺少 `pdf_url` 时优先执行 Publisher 页面解析，仅将明确的 PDF 候选交给下载器；审计 Nature、Science、APS、AIP、IOP、Cambridge 和 Optica，页面解析分别使用专属链接选择器或 `citation_pdf_url`，未发现其他同类解析器缺陷。
- E2 的延迟页面访问、PDF 返回非 PDF 和下载异常均 best-effort 保存 HTML 快照到 `data/raw/page/error/`，不遮蔽原始错误；新增候选分类、Nature `_reference.pdf`、各类 Publisher 链接和 E2 快照回归测试。

## 2026-09-17：项目 Review 缺陷修复

- 修复 Publisher 页面空作者列表、空 PDF URL 和空页面日期覆盖 CrossRef/RSS 已有字段的数据
  完整性问题，并增加部分页面响应回归测试。
- 浏览器审计新增 `fallback_kind`、`proxy_route` 和 `retry_index` 的渐进迁移；报表现在区分
  启动后端回退、任务后端回退与备用代理，避免把 Camoufox + 备用代理成功误读为
  Cloakbrowser Challenge 成功。
- 配置热重载先恢复不可变启动默认值，再应用当前 YAML；删除配置项不再残留上一次热加载值。
- MinerU 远程结果 ZIP 增加下载/解压体积、成员数量、路径和符号链接校验；公开报告外链仅接受
  HTTP(S)，WebUI 示例改为本机绑定。
- 补齐流水线和工具中的 RSS、CrossRef、MinerU 与数据库客户端正常路径关闭，并统一文档使用
  项目 `.venv` 执行 Python 和测试。完整离线测试 501 项通过。

## 2026-09-16：浏览器运行环境固定与 Phase C 验证

- 发现 9 月 15 日切换到项目 `.venv` 后，APS 首次 Phase C 运行出现 `screen.availHeight`
  启动异常；当前 `.venv` 中 Camoufox 0.5.6、Cloakbrowser 0.5.10、Playwright 1.62.0
  在 Xvfb 下可正常启动，未复现为稳定的 Python 依赖不兼容。
- 将三个直接浏览器依赖固定到已验证版本；Phase C 实际启动 Camoufox 成功，APS 两篇页面
  通过 fallback 成功写回。剩余 APS challenge 属于 Cloudflare/Bot Manager 拦截，不再归因于
  Python 环境；完整补跑应遵守来源冷却，避免逐篇长时间等待。
- 文档补充了 Xvfb 启动方式、版本检查和按来源备份重建持久化 profile 的恢复流程；本次未重跑
  LLM、MinerU 或报告阶段。

## 2026-09-15：报告站长文阅读、公式与项目环境优化

- 保留现有 C 类卡片展示，新增报告内全文元数据搜索与 A/B/C 组合过滤、匹配计数、移动端悬浮目录/返回顶部、复制 DOI/链接、篇序、下一篇操作和展开偏好记忆。
- 归档与详情使用日期化周报标题，归档卡片直接展示 A/B/C 数量和首篇核心推荐；重复折叠控件加入论文上下文，改善屏幕阅读器辨识。
- 公式改为 Astro 构建期 KaTeX 静态 HTML，移除线上 MathJax CDN；APS 摘要改为保留后代文本，历史公式空洞在报告重建时优先从 MinerU Abstract 恢复。
- 在仓库下创建 Python 3.12 `.venv` 并安装 `requirements.txt`；`.venv/` 加入忽略规则，daily/weekly 包装脚本默认使用项目环境，仍允许 `PAPERSCRAWLER_PYTHON` 覆盖。
- Review 后修正筛选场景下“下一篇”误跳隐藏论文的问题，并让末篇按钮随当前结果动态隐藏；安装文档补充 `uv` 前置说明及标准库 `venv` 备用流程。
- Python 完整回归测试 496 项通过；Astro 类型检查和生产构建通过。

## 2026-09-15：修复方法页标题区错误吸顶

- 根因是全局 `header` 选择器同时命中站点导航和 methodology 页的语义化标题区，导致“报告如何生成”随页面滚动悬置。
- 站点顶栏增加专用 `.site-header`，吸顶、背景和打印隐藏规则只作用于该类；页面内容 `<header>` 恢复普通文档流。

## 2026-09-14：方法页与报告标点复查

- 发现方法页把 Phase F 系统 Prompt 笼统称为完整 Prompt，未交代每篇论文实际还会以“标题 + 全文”作为用户输入；同时日期与指纹展示对异常导出值不够稳健。
- 发现结构化局限文本通常自带句号，而 Markdown/HTML 历史模板及静态站点又直接追加“影响”，造成 `。；影响` 或 `。：影响`。
- 三条展示路径现统一规范字段边界，不修改 LLM 保存的原始结构化内容；方法页准确拆分系统指令与输入封装，并对窄屏和缺失元数据安全降级。
- 历史重建时发现工具仍默认导出到已退出当前链路的同级 `MySite`；默认值已改为仓库内 `report-site/src/data/reports`，并同步维护 `report-site/public/downloads`。
- 14 期历史报告与下载文件已重建，重复连接标点扫描结果为 0；Python 493 项测试和 Astro 17 文件检查通过。

## 2026-09-14：公开报告方法页与高收益阅读优化

- 新增公开“报告方法”页，构建时读取当前实际生效的 Phase F 总结 Prompt，并展示处理流程、字段含义、生成时间和 Prompt 指纹；仅概述相关性筛选，不公开研究范围词表和完整相关性 Prompt。
- 方法页明确当前 Prompt 不等同于所有历史报告的原始快照；本地逐期 explained HTML 保持兼容，Cloudflare Pages 不导出这些旧解释页。
- 保留现有视觉主题，优化分类扫读、目录定位、正文行宽、展开控制、移动端、键盘焦点、减少动效和公式按需加载。
- 方法数据缺失时可安全降级构建；完整部署验证当前 Prompt 可用并生成 17 个静态页面。Python 490 项测试及 Astro 检查、生产构建全部通过。

## 2026-09-14：全量历史报告重建与 Markdown 下载

- 历史报告不再信任旧 Markdown/sidecar 内容，只保留已有报告日期作为窗口边界；默认跨 `legacy/auto` 按当前数据库状态重新筛选和生成。
- 2026-06-08 累计首期仅收录 A/B，避免加入 175 篇累计 C；其余窗口全部加入 C 类邻近观察。
- Cloudflare Pages 报告详情页增加公开 Markdown 下载，导出时同步清理陈旧下载文件；特别报告和解释页继续隔离。
- 全量重建得到 14 期、合计 172 篇次；首期 15 篇 A/B，其余各期 3–20 篇 A/B/C。Python 488 项测试、Astro 检查和生产构建通过。

## 2026-09-12：优化人工审核 WebUI 操作效率

- 审核队列增加整行鼠标/键盘进入、显式“审核”按钮和一键清空筛选，降低长标题和密集表格下的点击成本。
- 窄屏队列改用带字段标签的卡片布局，中等宽度隐藏低优先级“依据”列；筛选区和分页同步适配小屏。
- 详情页保存时锁定按钮，避免重复提交；增加 `Ctrl/Cmd+S` 仅保存和 `Ctrl/Cmd+Enter` 保存并随机下一篇快捷键。

## 2026-09-12：修复人工审核导航与筛选状态回归

- 修复审核队列直接拼接 DOI 导致含 `?` / `#` 的条目链接被浏览器截断的问题，详情 URL 统一安全编码。
- 队列 → 详情 → 返回、模式切换、分页、随机审核及“保存并随机下一篇”现在保留状态、分类、置信度、不一致、搜索、排序和每页数量等筛选上下文。
- 新增特殊 DOI 与筛选保留回归测试；WebUI 定向测试 25 项、完整离线测试 480 项通过。

## 2026-09-11：LLM Provider 配置集与 OpenRouter 备用切换

- 将全局 URL/Key 与分散角色配置改为 `llm.providers` 命名配置集，由 `active_provider` 一次切换五个 LLM 角色，不做运行时自动故障转移。
- 保留 Command Code 现有模型映射；Phase F summary 的实际模型是 `zai-org/GLM-5.2`，不是 V4 Pro。OpenRouter 目录无该 ID，因此使用同系列 `z-ai/glm-5`。
- 新增 `tools/check_llm_config.py` 通过模型目录做非计费检查；旧全局 LLM 环境变量仅在未定义 Provider 时兼容并警告弃用。
- 追加 DeepSeek 官方 API 配置集，五个角色统一使用官方当前模型 ID `deepseek-flash`，密钥由 `DEEPSEEK_API_KEY` 提供。

## 2026-09-14：报告隐藏无内容字段

- Markdown/HTML 结构化章节统一过滤空字符串及完整值为 `未提供`、`暂无`、`无` 的占位字段；章节没有有效子项时不再显示标题，也不再补写“正文未提供……”等展示层占位句。
- 公开 JSON sidecar 递归删除精确占位字段和空容器，Cloudflare Pages 同时在读取层过滤旧报告中的占位值，因此新旧报告都不会再堆叠“未提供”。含“部分参数未提供”等实质句子保留。
- 缺失日期不再强制显示“未知”；数据库中的规范化 Summary 仍保留固定 schema，不改变 Phase F 质量门禁和历史数据。
- 为 Markdown/KaTeX 渲染脚本补齐 JSDoc 类型、异常类型收窄和 `marked` 同步返回约束，清除 Astro check 原有的 10 个 TypeScript 错误。

## 2026-09-12：C 类作为轻量邻近观察进入报告

- 周报继续把 A/B 作为正式推荐并要求 Phase F 完整总结；有效 C 不进入总结队列，而是从 `pipeline.report_adjacent_observation_since` 起以终审理由、原文摘要和链接组成轻量条目，避免额外 LLM 总结成本。
- 报告头部新增 C 类数量与独立“邻近观察”清单，并明确说明该策略用于缓解严格 A/B 口径导致的条目过少，同时为 prompt 设计边界和表达局限可能造成的遗漏提供人工观察缓冲；C 不等同于正式推荐。
- 自动报告、用户选定报告、预览、Markdown/HTML 和公开 JSON 统一支持 A → B → C；启用日期默认 `2026-09-07`，避免历史 C 首次上线时集中回灌。

## 2026-09-11：修正相关性抽查的统计与快照完整性

- 旧 D 抽样从各 publisher/year 等额轮询改为按总体大小比例分配，避免小来源过采样后被误当成全库漏检率。
- cohort 新增总体规模、筛选参数、seed 和样本哈希；同名批次只有完全一致时才允许幂等注册，禁止换 seed 或总体变化后静默追加。
- 新 cohort 保存抽样时的标题、摘要、期刊、来源和年份快照；旧 cohort 缺少快照时 WebUI 明确提示当前展示的是可变元数据。
- E2 downloader 持续记录是否为 fallback，使 Cloakbrowser 接管 publisher 后的后续下载事件仍正确计入 fallback 统计。

## 2026-09-10：加速人工审核并接入旧 D 随机抽查

- 修复 WebUI 每次请求重复运行数据库初始化、迁移和元数据清洗的问题：同一进程/数据库只初始化一次，审核详情改为 DOI 定点查询，并为审核队列增加索引。
- 人工审核页增加“全文终审 / 摘要随机抽查”双模式、随机待审跳转和“保存并随机下一篇”；此前固定 seed 的 200 篇旧 D 已注册为 `legacy-d-20260906` cohort。
- 摘要抽查的样本和人工标签存入独立表，不写 `relevance_reviews`，因此 A/B 抽查发现只用于评估漏检率，不会直接改变总结或报告资格。

## 2026-09-10：修复 E2 Cloakbrowser 回退的 Playwright 循环冲突

- 今日生产日志中 3 篇 E2 下载在 Camoufox 失败后启动 Cloakbrowser 时触发 `Playwright Sync API inside the asyncio loop`；根因是两套同步 Playwright manager 在同一线程内嵌套。
- E2 的延迟页面解析和 PDF 下载统一改为独占式后端切换：先关闭当前 downloader，再启动 fallback；成功后复用 fallback 完成同一出版社的剩余任务。
- fallback 启动失败时尝试恢复 Camoufox，避免已关闭的 downloader 使同组后续论文连带失败；新增切换顺序和恢复路径回归测试。

## 2026-09-10：统一有效分类并传播邮件发送失败

- WebUI `/papers` 的 A/B 筛选、分页计数和徽标改用最新人工审核覆盖后的有效分类；人工审核记录同时保留原始 LLM 分类用于追溯。
- Phase H 的 SMTP 实际发送失败不再只写日志后返回成功，而是向 runner 传播异常，使阶段状态为 failed、CLI 返回非零；未配置邮件或收件人仍正常跳过。
- README 的每日 cron 示例与设计和使用手册统一为 02:00；保留 Phase G 同日重跑覆盖当日日报的既有语义。

## 2026-09-09：Camoufox 主后端与 Cloakbrowser 自动回退

- Phase C 与 E2 通过统一适配层默认使用 Camoufox；启动、单篇页面抓取和 PDF 下载失败时可回退 Cloakbrowser 一次，E2 回退不重复占用下载配额。
- 新增 `browser_backend_events` 审计及 `tools/browser_backend_report.py`，用于按后端、阶段和出版社评价成功率、回退率及耗时。
- 删除无人调用且已被静态 KaTeX/Prince 链路替代的实验性 `md_to_pdf_katex.py`；Prince 保持为唯一报告 PDF 导出后端。
- 回退异常必须保持逐篇隔离：E2 的 fallback 启动失败不终止整个阶段；Phase C 恢复主后端失败时保留可用 fallback。浏览器审计属于旁路能力，写入失败只告警，不得改变抓取结果。

## 2026-09-06：提高相关性召回并增加旧 D 分层审计

- 复跑全部旧全文结果后，38 篇人工集达到四分类 accuracy 0.842、A/B precision 1.000、recall 0.850；零假阳性但漏掉 3/20 篇人工 A/B，说明规则偏保守。扩大批次中旧 A/B 大量降为 C/D，暂不据此重跑约一万篇旧摘要 D。
- Prompt 将 `NEW CONTRIBUTION / RESULT` 门禁改为 `SCHOLARLY CONTRIBUTION / EVIDENCE`：以核心方向为实质主体并提供技术综合、比较、路线图或参考价值的综述可以进入 A，无需原创实验。
- B 类采用三证据门禁：具体方法/器件必须是主贡献、已在论文源场景用结果验证、且无需改变测量/反演/器件核心原理即可直接映射到配置的 adjacent example。允许邻近等离子体/HED/聚变/空间/加速器场景中的具体诊断方法进入 B，但继续排除通用算法和无证据的潜在迁移。
- 同步放宽跨边界复核 Prompt，避免 Pro 再次错误否决技术综述或通过三证据门禁的 B。新增只读 `tools/sample_relevance_audit.py`，默认从旧 D 中按 publisher/year 固定 seed 分层抽取 200 篇，生成可直接配合 `evaluate_relevance.py` 使用的人工标注 JSONL。
- 使用生产链重新跑 38 篇人工 benchmark 后，四分类 accuracy 从 0.842 提升到 0.895，A/B precision、recall、F1 均为 1.000；20 篇人工 A/B 全部保留，18 篇人工 C/D 无误升，仅触发 1 次 Pro 且无失败。该结果通过当前审核集，但在旧 D 独立样本完成前仍不外推到全库。

## 2026-09-05：FormulaFixer 改为先包裹公式再修复

- FormulaFixer 新增保守的本地公式预包裹：保留已有数学模式，对含 LaTeX 命令或显式上下标的裸数学片段先添加 `\(...\)`，然后才执行 KaTeX 校验与 LLM 修复。
- LLM 回复在验收前再次执行预包裹；请求失败或超过修复轮数时保留本地预包裹文本，避免报告中再次出现已识别的裸公式。
- 新增覆盖复杂裸公式、已有包裹保持不变、失败回退仍有包裹的回归测试；同步更新 README、详细使用手册、架构设计和 Prompt 示例。

## 2026-09-02：压缩 ntfy 通知布局并格式化错误日志

- ntfy 消息标题由 ntfy 标题区域展示，正文移除重复的大标题；正文首行根据运行结果使用 `✅`（成功）或 `⚠️`（有问题），运行模式保留在运行概览。
- 删除阶段、相关性、总结、问题和连续失败提醒的多级 Markdown 标题及分隔线，改用加粗分区标签与列表，减少移动端通知的垂直空间占用。
- 问题分类下的脱敏错误示例统一使用 Markdown fenced code block（三个反引号）展示，补充离线回归测试；同步更新 README、使用手册和架构设计。

## 2026-09-01：公开仓库历史隐私清理

- 确认公共仓库保留完整开发历史；发布前重写作者/提交者邮箱为 `zmzm01@users.noreply.github.com`。
- 清理代码、systemd 模板和文档中的机器专属绝对路径；`.env`、SQLite、报告输出和运行时数据继续由 Git 忽略。
- 公开技术配置与研究关键词保留；个人邮箱、凭据和本机痕迹不进入公共仓库历史。

## 2026-09-01：人工审核校准相关性范围与模型级联评估

- 拆分现存 37 篇审核记录后，E 摘要初筛为 accuracy 0.649、A/B F1 0.800，E3 全文终审降至 0.432/0.667。E3 改变 14 篇时新增 10 个错误、只修正 2 个；8 个 `C → A/B` 中 7 个经人工确认仍为 C，是最有价值的复核触发器。
- 最终 21 个误判中 16 个自报 high、5 个 medium、0 个 low；仅复核 low confidence 无法捕获任何现存错误。删除 Phase E 的 D-only appeal，改为在 E3 按 `relevance_escalation.transitions` 独立复核全部 A/B ↔ C/D 变化，其中 `C → A/B` 在人工队列最高优先；使用 V4 Pro 做小流量复核，不采用用量成本过高的 GPT-5.6 Sol。
- 数据库新增 `relevance_screen_model`、`llm_relevance_model`、`llm_relevance_review_model` 和 `llm_relevance_pre_review_category`；WebUI 详情展示完整模型来源，人工队列优先显示触发过 `C → A/B` 复核的记录。历史结果无法可靠回填模型 ID，保留 NULL。
- 修正与人工标准相反的范围规则：纯电子 LWFA/DLA、电子/gamma/X-ray 应用、通用 PIC/HPC、聚变 FLASH/MHD 和仅靠潜在迁移的技术不再进入 A/B；放电毛细管工程与明确列出的基础激光等离子体过程判 A，等离子体透镜和相邻诊断方法判 B。exclusion 优先于 adjacent example，广义邻近的聚变/ICF 论文通常判 C 而非 D。
- 实测新规则下摘要 Flash 已达 A/B precision 0.952、recall 1.000；此前 D-only V4 Pro 复核不改善二分类指标并将四分类准确率从 0.784 降至 0.757，因此不再保留该触发方式。
- 全文 3 万字符证据的两次对照中，新规则 + V4 Flash 的四分类准确率为 0.757–0.838、A/B F1 为 0.950–0.976，显著优于历史 0.432/0.667；V4 Pro 的 A/B F1 仅 0.878。Sonnet 5 虽在模型目录中可见，但当前套餐调用返回 `MODEL_NOT_IN_PLAN`。因此 E3 保留 V4 Flash，不按模型名盲目升级。
- Prompt 强制先提取 primary object/new contribution/result，再分类主贡献而非装置、软件、背景或泛化用途；增加终止拒绝 appeal prompt 和离线回归测试。

## 2026-09-01：历史重建不发布空周报

- `rebuild_historical_reports.py` 在日期窗口没有符合资格的 A/B 论文时跳过写入；若该空报告已存在，则删除 Markdown、public sidecar 和解释页，防止 Cloudflare Pages 出现零条目报告。
- 已删除 `2026-08-09` 的空历史报告；后续站点导出会自动移除其对应 JSON 和索引项。

## 2026-09-01：报告站点 favicon、字号与内部字段清理

- 新增 `report-site/public/favicon.svg` 并在全局布局引用，浏览器标签页显示 PapersCrawler 图标。
- 报告正文、摘要、相关性判断和原文摘要统一使用 16px 阅读字号；期刊、作者和 DOI 等元信息仍使用较小字号以维持信息层级。
- 前端“关键方法与设置”不再映射或渲染 schema 内部的 `study_type`；历史 JSON 可保留该字段，公开页面不会显示。

## 2026-09-01：公开 Cloudflare Pages 与组内特别报告分离

- 周任务不再构建或部署 Hugo/GitHub Pages；`run_weekly.sh` 在 Phase G/H 后调用 `tools/deploy_report_site.py`，将 Astro 站点发布到 Cloudflare Pages。
- 公开站点固定导出 `data/reports/auto/` 和 `data/reports/legacy/`；删除部署脚本的 `--include-user-reports`，使 `data/reports/user/` 中的组内特别报告无法被该脚本误公开。
- 历史周报重建工具新增 `--archive-dir`，可在补建当前 schema sidecar 后，将 Markdown、sidecar 和解释页一并移入公开历史归档。Hugo 转换器和本地忽略的 `site/` 保留为停止维护的历史兼容材料，不再出现在运行或使用入口。

## 2026-09-01：按 `created_date` 批量重建历史周报

- 新增 `tools/rebuild_historical_reports.py --before <新机制首份日期>`，扫描自动报告目录中此前的周报，以相邻周报日期划分包含式 `created_date` 窗口（首份包含更早记录）重写 Markdown 并补建当前 schema 的 `.public.json`。
- 默认在全部报告完成后一次性同步公开站点；`--dry-run` 输出计划窗口，`--no-export` 可延迟同步。重建不调用 LLM、不发送邮件，也不改动数据库 `report_date`，不会污染正常 Phase G 队列。
- `preview_report._fetch_papers()` 增加内部使用的包含式日期窗口上下界，复用与预览相同的报告资格和人工审核覆盖规则；补充窗口和历史文件筛选离线测试。

## 2026-09-01：来源站点访问策略与 Optica E2 路由统一

- 配置根键由 `publisher` 更名为 `source_access`，明确其描述的是访问论文来源站点的策略，而非仅 Phase C；保留旧键读取兼容并在使用时输出迁移警告。
- `source_access.routes.<source>` 定义来源专属主路由。Phase C 与 E2 延迟解析文章页、下载 PDF 时共用，Optica 因中国地区出口信誉较低而配置的代理不再被 E2 忽略。
- `source_access.fallback_proxy_url` 保持为仅供 Phase C 常规重试耗尽后的末级代理，不与来源专属主路由混淆。

## 2026-08-31：Cloudflare Pages Token 统一使用 `.env`

- 按项目既有密钥管理方式，部署所需的 `CLOUDFLARE_ACCOUNT_ID`、`CLOUDFLARE_API_TOKEN` 和
  `CLOUDFLARE_PAGES_PROJECT` 统一由根目录 gitignored 的 `.env` 管理，不再维护单独 YAML 配置文件。
- 部署脚本显式从项目根 `.env` 加载这三个值，日常命令无需手动 export；CI 可直接注入同名变量。

## 2026-08-31：统一错误记录与跨日通知修复

- 新增 `common.format_error_for_record()`，各论文阶段将错误以 `异常类名: 消息` 的稳定格式写入
  既有 error 列（最长 500 字符）；避免 LLM API、响应解析、上下文超限和未知异常在 Dashboard
  中只剩模糊文本。Phase C 的无 page URL 也改为写入 `MissingPageURL`，不再只有 failed 状态。
- 未知的 CrossRef、OpenAlex、E/F 和 FormulaFixer 异常记录 traceback；损坏的 settings、prompt、
  publisher、keywords 配置会记录文件路径和 traceback，而不再静默退化。
- ntfy 阶段识别修复了 `E`，并遍历开始日至结束日之间的全部日志文件，保证跨午夜运行的告警可见。
- WebUI middleware 对未处理请求异常记录 method/path 与 traceback，只向客户端返回通用 500，避免
  内部细节泄漏。

## 2026-08-30：OpenAlex 元数据 fallback 与全文候选解析

- B 阶段形成 CrossRef → OpenAlex → Publisher 的字段级链路：CrossRef 非空字段优先，OpenAlex
  仅补缺失字段并重建 `abstract_inverted_index`；记录独立状态与字段来源。
- CrossRef `link` 和 OpenAlex 外部 OA locations 写入 `paper_fulltext_locations`，默认不下载
  `content.openalex.org`。E2 依来源优先级依次尝试候选地址，保留旧 `papers.pdf_url` 兼容。
- 验收补强：CrossRef 缺作者时也保存其余非空字段并调用 OpenAlex；任何关键字段缺失都会触发
  字段级补全，空字段不会擦除 RSS 现有值；OpenAlex 网络请求按配置并发、DB 合并串行。
  下载/解析重试成功会清除旧错误。Accepted Paper 即使在重定向后才识别，也标记为 skipped
  并释放当日配额。
- E2 PDF 浏览器强制不配置 Publisher 代理；requests Session 设置 `trust_env=False`。文章页
  导航失败不阻断 PDF 尝试，Accepted Paper URL 不进入下载配额。

## 2026-08-30：人工审核覆盖总结与报告筛选

- 报告、报告预览和 Dashboard 的 reportable 统计统一使用有效相关性分类：无人工审核时采用 E3
  分类，有最新人工审核时以人工 A/B/C/D/uncertain 为准；人工 C/D/uncertain 不再因已有 Summary
  成功而进入报告，人工 A/B 可使原本 C/D 的论文进入后续总结和报告。
- Phase F 待总结队列同步使用有效分类，避免无效论文继续消耗总结配额；报告快照展示人工分类，
  非空人工备注优先作为判断理由。
- WebUI 相关性审核队列新增 Summary 时间（新到旧）排序，未生成 Summary 的记录排在最后；补充
  数据库、预览、报告快照和审核队列回归测试。

## 当前状态（2026-08-26）

- 核心流水线为 A-RSS/A-CR → B → C → E → E2 → E3 → F → G → H。
- 推荐运行入口为 `tools/run_pipeline.py`；旧入口仅兼容保留。
- WebUI 当前提供 Dashboard、Papers、Report 和 Relevance Review。
- WebUI 推荐由 systemd 用户级服务常驻管理；日常/每周流水线继续由 cron 调度。
- E3 正文终审是报告硬门槛：必须 `fulltext`、有效 A/B 且 F 总结成功；有人工审核时以最新人工分类为准。
- 自动运行结束最多发送一条 ntfy 汇总，详细错误写本地日志。

## 2026-08-29：通用 CrossRef 摘要短路与 Publisher Bot 阻断隔离

- Phase C 不再把“Publisher 页面成功”作为标题/摘要相关性初筛的前置条件。新增
  `publisher.skip_if_crossref_abstract`（默认 `true`）：只要 B 阶段已有有效 CrossRef 摘要，
  所有 Publisher 默认跳过浏览器抓取；E2 在确实需要 PDF 且缺少 `pdf_url` 时再延迟访问页面。
  Scraper 类保留类属性覆写能力，特殊站点可声明必须访问页面。
- 为避免 Radware Bot Manager、验证码等页面每天被完整重试，`papers` 新增
  `publisher_page_retry_count`、`publisher_page_retry_after`、`publisher_page_failure_kind`。
  Phase C 检测到 Bot 阻断时记录 `bot_block`、递增次数并写入冷却时间；daily 自动重置只处理
  冷却结束且未达 `publisher.bot_max_retries` 的记录，达到上限后隔离。迁移前错误文本含
  `bot block` 的历史记录同样按隔离处理。
- `tools/run_pipeline.py` 新增 `--retry-bot-blocks`，用于人工绕过冷却/隔离并让 Bot 阻断论文
  绕过摘要短路强制重试；普通
  `--reset-publisher` 保留对非 Bot 失败的自动重试。
- 新增数据库、Phase C 和 CLI 回归测试，验证通用摘要短路、Bot 状态迁移/冷却/隔离及强制重试。

## 2026-08-29：隔离测试日志

- 新增 `PAPERSCRAWLER_LOG_DIR` 日志目录覆盖项，所有 CLI、兼容入口和 WebUI 均遵循该设置。
- pytest 在收集测试模块前将该变量指向临时目录；通过子进程启动 CLI 的测试不再把模拟错误、dry-run
  和测试夹具写入 `data/logs/`。

## 2026-08-29：Command Code LLM endpoint 与模型 ID 配置

- LLM endpoint 和 API Key 改为优先从 `.env` 的 `LLM_BASE_URL`、`LLM_API_KEY` 读取；`LLM_BASE_URL` 可以是 `/v1` 基础地址，也可以是完整的 `/chat/completions` endpoint。
- 新增 `LLM_MODEL_LIST` 作为可选模型目录 endpoint；流水线不在启动时强制请求模型目录，避免目录服务故障阻塞抓取和总结。
- 根据 Command Code `/models` 返回的精确 ID 更新当前角色：Phase E 使用 `Qwen/Qwen3.7-Flash`，Phase E3 使用 `claude-sonnet-5`，Phase F 使用 `MiniMaxAI/MiniMax-M3`，FormulaFixer 使用 `Qwen/Qwen3.7-Flash`。
- 按调用量和任务难度重新分层：高频的 E/FormulaFixer 关闭思考并使用低成本 Flash 模型；E3 正文终审使用更强的 Sonnet 5 并保留思考；F 总结继续使用支持长上下文、中文结构化输出且成本可控的 MiniMax M3。
- 保留 `DEEPSEEK_API_KEY` 作为未设置 `LLM_API_KEY` 时的兼容回退；旧的 YAML `llm.base_url` 只作为环境变量缺失时的回退。

## 2026-08-29：静态 KaTeX 公式校验与 Prince PDF 导出

- 新增 Node 渲染器 `report-site/scripts/render-markdown-katex.mjs`：先保护 Markdown 中的
  `\(...\)` / `\[...\]` 公式，再用 `marked` 生成 HTML，以 KaTeX 严格模式替换为静态 HTML/MathML，
  并复制本地 CSS/字体；转换时不依赖 Chrome 或 CDN。
- 新增 `tools/convert_md_to_pdf.py` 与 `md_to_pdf_prince.py`：静态 HTML 交给 Prince 生成 PDF；
  免费版的右上角水印作为可接受限制。缺少 Node、npm 依赖或 Prince 时安全失败，不伪造输出。
- FormulaFixer 复用该渲染器的 `--validate` 结构化错误：把无法渲染的公式和 KaTeX 诊断发送给 LLM，
  并要求修复后再次通过验证；验证器不可用时降级为既有修复行为。允许保留 KaTeX 支持的复杂环境。
- `formula_fix.max_repair_rounds` 将“校验 → LLM → 验收”作为一个不可拆分的 round 配置，默认 1；
  若验收仍失败，下一轮将新的报错和上轮输出交给 LLM，达到上限仍失败则回退原文本。

## 2026-08-28：修复错误快照生命周期与本地 PDF 导入提交

- 错误快照优先使用已缓存的 HTML；当 Phase C 在关闭 fallback 浏览器后执行诊断保存时，不再访问已关闭的 Playwright page，避免 `Event loop is closed` 二次警告遮蔽原始导航错误。
- `import_local_pdf.py` 的 UPDATE 现在显式提交事务。此前命令可以正确复制 PDF 并打印 `影响行数=1`，但连接关闭前未提交会使数据库状态回滚为原值；新增端到端临时数据库回归测试覆盖复制和状态持久化。

## 2026-08-28：ntfy 通知切换为 Web App 阅读版

- **背景**：此前为 Android 通知栏设计的紧凑故障摘要可节省空间，但几乎没有可读性；当前主要通过 ntfy Web App 查看通知。
- **布局**：恢复 E 初筛、E3 正文终审和 F 总结的完整状态/分类统计；通知按“运行概览 → 阶段执行 → 相关性判断 → 总结 → 问题与错误 → 连续失败提醒”分区。
- **Markdown**：使用 ntfy Web App 支持的标题、粗体、斜体、列表、引用块、行内代码和分隔线；继续不使用表格、HTML、`<details>` 和 Dashboard 链接。
- **边界**：保留单条最终通知、错误脱敏、3500 UTF-8 bytes 上限和通知失败不影响流水线；Android/不支持 Markdown 的客户端不作为主要排版目标。

## 2026-08-26：WebUI systemd 部署模板

- 新增 `deploy/systemd/paperscrawler-web.service`，用于用户级 systemd 管理 WebUI。
- 默认绑定 `127.0.0.1:8080`、单 worker、`INFO` 日志，并在异常退出后自动重启；日志同时保留在
  `data/logs/` 和 journald。
- 明确 WebUI 与流水线职责分离：WebUI 不需要 `xvfb-run`，无头服务器的 Xvfb 仅用于 Phase C。
- 同步更新 `README.md`、`docs/usage.md` 和 `docs/design.md`；流水线 cron 行为不变。

## 2026-08-26：修复 Publisher 早期导航失败时的错误快照回归

- `BasePublisherScraper` 在构造时初始化 `html`，并在错误快照保存时使用安全兜底，避免 `page.goto()` 尚未成功就触发 `'OpticaScraper' object has no attribute 'html'`，从而遮蔽真正的导航异常。
- 新增离线回归测试，覆盖导航在页面内容捕获前失败、原始 `PageParseError` 保留以及错误 HTML 快照成功写入。
- 该问题源自 2026-08-01 的错误快照实现调整；Optica 当晚的 `ERR_ABORTED at chrome-error://chromewebdata/` 仍是独立的实际抓取失败，修复只保证诊断链路不再二次失败。

## 2026-08-24：建立独立 Astro 报告站点（与 Hugo 并行）

- 新增 `report-site/`，独立展示 PapersCrawler 报告，不依赖 `../MySite`，使用报告卡片、论文目录、A/B 等级、折叠解读和响应式布局。
- 站点只消费 `public.json`；生成数据和静态构建产物保持 gitignored，不进入公开仓库历史。
- 新增 `tools/deploy_report_site.py`，支持 nvm Node.js、Astro 构建、Cloudflare Pages Direct Upload 和 `--dry-run`。
- 当前 Hugo `site/`、`convert_reports_to_hugo.py` 和 `run_weekly.sh` 保持不变，待 Astro 站点验收后再切换或废除。
- 构建验证：Astro type check 通过；使用 `papers-20260823` 生成首页、报告详情页和 16 篇论文内容。

## 2026-08-24：收敛总结报告中的内部元数据与空方法输出

- 报告渲染不再显示 `study_type: mixed` 和局限 `basis: explicit/inferred` 等机器枚举；局限的
  `impact` 改为接在同一条目中，不再生成嵌套无序列表。
- 总结 schema 规范化会丢弃 `limitation: 未提供` 这类无意义记录，避免出现“局限 1: 未提供”。
- Phase F 质量门禁新增方法区检查：`method` 以及方法/设置/分析字段不能整体为空；失败响应等待
  重试，不会以 success 进入报告。同步强化 summary prompt，允许没有充分依据时输出空的
  `limitations` 数组。

## 2026-08-24：离线测试覆盖率基线与边界补测

- 检查发现原有测试虽全部通过，但没有覆盖率门禁；使用项目指定的
  项目虚拟环境测得 361 个测试、约 51% 综合覆盖率。
- 新增离线 mock 测试，覆盖 LLM 重试/熔断、Phase C/E/E2/E3/F/G/H 的关键成功与异常路径、
  MinerU 轮询和 ZIP 解压、RSS/CrossRef、配置加载、报告快照与 WebUI 文件安全边界。
- 当前全套离线测试为 406 个用例，覆盖率约 82%（分支覆盖约 74%）；`.coveragerc` 将
  80% 作为可执行门槛，后续仍需优先补齐数据库迁移、Publisher 浏览器适配和剩余 Phase F/工具
  CLI 分支，不能把当前结果表述为 100% 全覆盖。
- 覆盖率命令固定为：
  `pytest tests/ --cov=src --cov-branch --cov-report=term-missing`。

## 2026-08-23：总结质量门禁与历史公式修复

- 审计 120 条 Phase F success 结果时发现，JSON 合法不等于内容完整；少数结果只有一句话，另有模型把 `\\beta`、`\\frac`、`\\times` 解码成控制字符，部分文本仍使用 `$...$` 或复杂环境。
- `summary_schema` 新增确定性伪转义/美元公式修复和 `summary_quality_issues()`；Phase F 现在会拒绝缺少具体结果或实质内容不足的响应。
- `fix_summary_formulas.py` 改为递归处理 schema v3 的全部文本字段，使用独立 FormulaFixer 配置和并发 worker；`reset_pipeline.py reset-summary` 新增 `--dois`，可只重跑异常论文。

## 2026-08-23：FormulaFixer 独立配置与并发

- 原实现把 FormulaFixer 放在 Phase F 主线程中逐篇、逐文本节点调用，并复用相关性角色的 LLM 配置，导致总结请求虽有并发，公式修复仍串行等待。
- 新增 `formula_fix.llm` 和 `formula_fix.concurrent_max`；FormulaFixer 任务使用独立线程池和独立模型配置，每个任务拥有自己的 HTTP Session，并使用单独的熔断器。
- FormulaFixer 仍通过 `needs_fix()` 跳过正常文本；单个修复失败回退原文本，不影响论文总结写入。默认本地配置使用 `mimo-v2.5`、关闭思考、最多 10 个修复 worker。

## 2026-08-23：兼容 OpenCode Zen Responses API

- 从日志确认 Muse Spark 1.2 Contributor 的 Phase F 请求错误发送到
  `/zen/go/v1/chat/completions`，OpenCode 返回 HTTP 403；该模型实际使用
  `/zen/go/v1/responses`。
- 新增 `openai_responses` 协议：将 system prompt 转换为 `instructions`、其余消息转换为
  `input`，将 JSON 输出格式转换为 `text.format`，并兼容 Responses API 的 `output_text`
  和 `output[].content[].text` 响应。
- 当前本地 `configs/settings.yaml` 的 summary 角色已切换为
  `muse-spark-1.2-contributor` + `openai_responses`；相关性角色仍保持 Chat Completions。
- 增加请求体、端点和响应提取回归测试；Responses 与 Chat/Messages 协议继续由角色级配置选择。

## 2026-08-23：兼容 MiniMax M3 的非严格 JSON 返回

- MiniMax M3 切换后确认 OpenCode Go 的 Chat Completions 请求可返回 HTTP 200，但部分回答仍带
  Markdown JSON 围栏、裸 LaTeX 反斜杠或字符串内未转义英文引号，导致旧解析器把成功响应误判为失败。
- `common.fix_json_invalid_escapes()` 现在先提取 JSON 对象、去除围栏，再修复有限范围的非法反斜杠和正文引号；新增回归测试覆盖 fenced JSON 和 `"peeler"` 类文本。
- 同时修复 4xx 错误响应正文未记录的问题：`requests.Response` 对 4xx 的布尔值为 false，错误详情必须用 `is not None` 判断响应对象。

## 2026-08-23：pipeline review 修复

- 修复 `--all`/默认全流程未真正覆盖 `SKIP_PHASE_*` 的问题；强制运行会临时覆盖阶段内部 flag，并在结束后恢复配置。
- CLI 现在会将阶段错误转换为退出码 1，避免 cron 在 pipeline 失败时误报成功。
- 修复本地 PDF 导入、人工审核 `uncertain`、Phase C 全局限额和 Phase F 无效 pending 队列。
- WebUI 的已总结筛选改为 SQL 过滤并同步分页总数；Dashboard 增加初筛和报告状态；数据库迁移只忽略明确的重复列错误。
- cron 包装脚本改为可版本控制，并支持 `PAPERSCRAWLER_PYTHON` 覆盖 Python 路径。
- 新增对应回归测试；指定环境下完整 pytest 通过 352 项，compileall、dry-run、关键 lint 和 shell 语法检查均通过。

## 2026-08-23：统一元数据清洗与 Phase F 总结 schema v3

- 定位 IOP DOI `10.1088/1361-6587/ae81e4` 的摘要问题：页面把换行序列以字面量
  `&#xD;` 写入数据库，旧的空白压缩逻辑无法识别，最终报告出现 `&#xD;`。
- 新增 `common.clean_extracted_text()`，统一处理实体解码、双重编码、控制字符、
  Unicode 规范化和断行连字符；RSS、CrossRef、Publisher、数据库写入、E/E3 输入和
  ReportSnapshot 均接入，保留 `×`、`◦` 等科学符号。
- Phase F 提示词和解析改为 schema v3。动机、方法、结论使用固定 key，主要结果是带
  唯一 `key` 的数组并拆分 finding/evidence/physical_interpretation；新增独立的
  limitations 数组，区分作者明确局限与保守推断；报告不再依赖 LLM Markdown 标题，旧
  字符串格式读取时自动兼容转换。
- 公开 JSON 的报告封装升级为 `schemaVersion: 2`，并独立标记
  `summarySchemaVersion: 3`；`content.papers[].summary` 作为唯一规范结构，便于静态报告以外的程序分析，
  `sections` 仅作为兼容投影保留。
- 新增实体清洗、IOP 回归和 schema 兼容测试。当前环境未安装完整 requirements，依赖
  `bs4`/`parsel`/`jinja2` 的测试需在项目虚拟环境中执行；纯 Python 清洗/schema 测试已通过。
- 数据库初始化增加幂等 `normalize_metadata_text()` 迁移；本地库本次已修复 2353 行历史标题/摘要。

## 2026-08-22：关键词目录与相关性 benchmark

- 将师兄师姐提供的 plasma lens、放电毛细管/等离子体通道、诊断、FLASH、闪烁体、束流光学、active plasma focusing、EMP、post-acceleration、PIC 等兴趣点加入 `configs/keywords.yaml` 的 `keyword_catalog`，并映射到现有子域。
- 保留 `scope_definition` 作为 LLM 的领域化分类依据；关键词目录只负责术语/别名管理、覆盖审计和 Prompt 召回提示，避免“命中一个词就判相关”。
- 新增 `tools/keyword_audit.py`，可检查重复术语、空映射、未知子域，并对标题/摘要 JSONL 统计实际命中。
- 新增 `benchmarks/relevance_gold.jsonl` 和 `tools/evaluate_relevance.py`，输出四分类混淆矩阵及 A/B 对 C/D 的 precision、recall、F1；也支持直接读取最新 WebUI 人工审核记录。
- 当前本地数据库尚无可用于评估的人工审核样本时，工具报告样本数为 0；这表示“尚未评估”，不代表筛选效果良好。

## 最近变更

### 2026-08-22：日志改为按日分文件

- 新增 `src/logging_config.py`，统一 CLI、兼容入口和 WebUI 的日志初始化。
- 日志写入 `data/logs/PaperCrawler-YYYY-MM-DD.log`，单日文件 10MB 后最多产生一个大小轮转备份，旧日志保留 14 天。
- 修复 WebUI 使用普通 `FileHandler`、不会轮转的问题；旧的 `data/PaperCrawler.log` 不再继续增长。

### 2026-08-22：新增日志统计与筛选工具

- 新增 `tools/log_report.py`，默认汇总当天 WARNING/ERROR，输出级别总数、来源统计、高频消息和最近明细。
- 支持 `--days`、`--date`、`--level`、`--contains`、`--summary-only` 和 `--json`，将原本的手工 `cat | grep` 流程变为可复用命令。
- 日志解析会合并大小轮转文件和多行异常详情；JSON 输出便于后续接入监控或脚本。

### 2026-08-22：ntfy 增加紧凑故障摘要

- 通知正文改为移动端紧凑布局，保留运行状态、耗时和阶段状态，并按阶段/问题类型合并 WARNING/ERROR。
- 将日志中的问题区分为抓取、PDF/MinerU、LLM、通知和其他问题；数据库阶段错误也会纳入摘要并脱敏。
- 使用 `fulltext_download_events` 按 DOI 记录最近 14 天的 E2 下载失败日期；同一 DOI 连续 2 天提示关注，连续 3 天标记需人工干预，不合并不同 DOI，也仍只发送一次最终通知。

### 2026-08-22：删除旧调度脚本并补齐工具文档

- 全仓确认 `tools/schedule_daily.py` 和 `tools/schedule_weekly.py` 没有被活动代码、cron 包装脚本或测试调用。
- 删除两个旧兼容入口；日常和每周调度统一使用 `tools/run_pipeline.py --daily/--weekly`。
- `docs/usage.md` 增加完整工具总览、常用命令、JSON 导出、多来源导出和工具弃用说明。
- 旧调度脚本相关内容保留在 `docs/archive/`，作为历史记录，不再作为当前用法。

### 2026-08-21：统一 JSON 快照与 Markdown 报告

- `tools/preview_report.py` 新增 `--before-date YYYY-MM-DD`，按论文 `created_date` 严格筛选早于截止日的文章。
- 自动报告和预览报告统一先生成结构化 `.public.json` 快照，再从同一份报告数据渲染 Markdown。
- 预览报告新增 `--export-public`，可将自动报告与当前预览目录的 sidecar 合并同步到公开站点。
- 导出器支持多个 sidecar 来源目录，并按报告 ID 清理自身拥有的历史文件，避免预览导出删除自动报告。
- 日期筛选可与 `all`、`week`、`today` 范围组合，且继续保持预览报告不修改数据库的行为。
- 例如生成本周以前的报告时，以本周一作为截止日：`--scope all --before-date 2026-08-17`。

### 2026-08-20：LLM 多协议传输层

- 增加 `openai_chat` 和 `anthropic_messages` 两种协议，端点、请求头、请求体和响应提取统一由 `common` 适配。
- 每个 LLM 角色可单独设置 `protocol`；旧配置省略该字段时保持 Chat Completions 行为。
- 真实测试确认 OpenCode Go 的 Minimax M3 在 Chat 请求中使用 `thinking.type=enabled` 会返回 400；生产总结配置切换到 Messages 协议并使用 `thinking: disabled`，避免思考块污染严格 JSON。
- 公式修复也改用公共适配层，避免协议切换后仍固定读取 `choices`。

### 2026-08-20：Phase C 末级代理 fallback

- 常规页面抓取重试全部失败后，可通过 `publisher.fallback_proxy_url` 配置代理 URL，使用新浏览器上下文对当前论文再尝试一次。
- fallback 成功按正常 `success` 状态写库并清零连续失败计数；失败继续保存错误快照并遵守 Publisher 连续失败熔断。
- 默认运行配置使用 `http://127.0.0.1:7890`，示例配置留空表示关闭。

### 2026-08-20：文档体系精简

- 将详细历史文档移动到 `docs/archive/`，核心文档只保留当前有效信息。
- `usage.md` 聚焦入口、配置、工作流、工具和故障排查。
- `design.md` 聚焦当前架构、Schema、安全边界和关键决策。
- `tasks.md` 聚焦近期上下文，避免历史实施细节干扰当前开发。

### 2026-08-20：相关性人工审核 WebUI

- 新增 `/relevance-review` 队列和详情页。
- 新增 `relevance_reviews` 追加式 SQLite 审计表。
- 审核结论不覆盖 LLM 原始结果；全文读取限制在 `data/` 目录内。

### 2026-08-19：ntfy 通知精简

- 通知只保留运行状态、总耗时和阶段结果。（后续已由 2026-08-22 的紧凑故障摘要补充问题类型和连续失败提醒。）
- 详细错误查看 `data/logs/PaperCrawler-YYYY-MM-DD.log`、`python tools/log_report.py` 和 HTML 错误快照。

### 2026-08-18：Cron 入口统一

- `run_daily.sh` 使用 `tools/run_pipeline.py --daily`。
- `run_weekly.sh` 使用 `tools/run_pipeline.py --weekly`，随后执行 Hugo 部署。

## 当前关键决策

| 主题 | 当前决策 |
|---|---|
| 相关性 | E 高召回，E3 全文终审；只有最终 A/B 进入报告 |
| 全文下载 | 使用持久化自然日配额，失败也计数 |
| 报告 | 统一 JSON 快照为规范化产物，Markdown 为展示投影；自动报告和预览报告分离，预览不改数据库 |
| WebUI | 监控、阅览和人工审核；不运行流水线、不编辑配置 |
| 配置 | YAML + `.env`；运行时通过 `CFG` 读取 |
| 重试 | daily 自动重置 failed，accepted/non-research 等合法跳过不强制重试 |

## 当前待关注事项

- Publisher 反爬策略可能随站点变化，需要观察 `data/raw/page/error/`。
- MinerU/PDF 配额和代理失败会延迟 E3，不应通过摘要绕过全文门槛。
- WebUI 只适合内网；公网访问需要代理层认证、TLS 和访问控制。
- 真实 API 测试会消耗配额，应优先使用离线 pytest。

## 文档导航

- [`README.md`](../README.md)：项目首页。
- [`docs/usage.md`](usage.md)：当前使用手册。
- [`docs/design.md`](design.md)：当前架构设计。
- [`docs/archive/`](archive/)：完整历史文档和流水账。
