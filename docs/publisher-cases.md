# 期刊栏目与来源故障案例

按症状查找案例。操作步骤见[人工处理中心](usage.md#phase-c-人工处理中心)和[PDF 补传](usage.md#pdf-下载失败或需要手动导入)，状态定义见[架构设计](design.md#文章判定与样本)。下文依据本项目截至 2026-12-13 的本地样本、运行记录和解析器，站点后续可能改版。

| 看到的现象 | 先查什么 | 常见案例 |
|---|---|---|
| 有 DOI，却没有摘要 | 文章页眉、期刊目录和声明指向的原文 | [Science](#science-与-science-advances)、[AIP](#aip) |
| 页面有正文，程序报验证或 DOI 错配 | 页面自己的完整标识、标题、正文与期刊版链接 | [Science](#science-与-science-advances)、[Nature](#nature) |
| 有摘要，无 PDF | 发表状态、候选链接、响应内容 | [APS](#aps)、[IOP](#iop) |
| 整批超时或失败 | 失败阶段、代理连接、响应 DOI 和来源冷却 | [Optica](#optica)、[OpenAlex](#openalex-与-crossref) |
| 摘要字段有值，显示的是文件地址 | 整段内容是否仅为资源 URL | [Cambridge](#cambridge) |

## 如何把人工判定用于下一次筛选

1. **区分文章类型、发表状态和访问故障。** 栏目明确才排除。已录用待发表的论文应复查。访问验证、限流、缺摘要和下载失败都不能单独证明文章类型。
2. **保存可核实的依据。** 在判定中记录页眉原文及位置，例如“标题上方 Books et al.，副标签 Podcast”。解析失败时可单独留样。保存完整加载的页面，先检查账户信息和登录凭据。原始 HTML、数据库和 PDF 均留在本机。
3. **寻找稳定的共同特征。** 优先采用来源明确的栏目字段或固定栏目全名。对照标题相似的研究论文，检查链接是否属于推荐卡片、参考文献或导航栏。单条人工意见不会自动扩展到同类 DOI。
4. **同时回放正反例。** 至少对照研究文章、应排除栏目和真实验证页。比较目标 DOI、判定原因、摘要及 PDF 链接。规则变更后在[离线测试](../tests/test_article_evidence.py)中加入最小化的合成片段，避免提交出版社原文。
5. **检查实际效果。** 分开记录误排、漏排、无法判断及验证页误报。通过“判定记录”查原始依据。误排时从“已排除”恢复，优先尊重人工保留。回放通过不代表下一次联网一定成功。

## Science 与 Science Advances

| 期刊页面证据 | 处理与边界 |
|---|---|
| Careers / Working Life | 读取文章顶部的栏目链接。网络版标题和 DOI 可能都与期刊版不同。仅用注明刊载期次的 ePDF 链接核对期刊版，忽略普通推荐链接。 |
| Policy Forum、Introduction to Special Issue | 使用主文章页眉。两者的 `dc.Type` 都可能是 `introduction`，仅凭这个值无法区分栏目。 |
| Books et al. / Podcast | 以 Books et al. 为书评依据。Podcast 可能只是副标签。 |
| Research Highlights | `In Science Journals` 与 `In Other Journals` 按完整标题识别。不要将标题中出现 journals 的研究论文一概排除。 |
| Letter、ScienceInsider、News | 结合 Science 的明确栏目判断。其他期刊的 Letter 可能是研究短文。Europe PMC 的 Journal Article 也不足以证明是研究论文。 |

**为什么亮点文章会进入 E2？** `10.1126/science.aeo8539` 的摘要仅介绍编辑推荐。初筛已指出缺少研究贡献证据，给出低置信度 D，触发全文复核。因此须在 RSS、元数据和 Phase C 尽早处理栏目。若只有通用类型、没有可用文章页，仍可能需要人工核对。

**为什么正常页面也报 Challenge？** 11 份人工保存页面都含 `challenge-platform`。正文可见时还要检查一级标题、文章页眉和唯一的完整 DOI。明确的验证页标题、挑战状态和访问限制仍应单独处理。

- `10.1126/science.aeo0223` 的期刊标题是 *Leading with humility*，网络版 DOI 为 `10.1126/science.zulwrns`。两个标识对应同一故事的不同版本。
- `10.1126/sciadv.aef6880` 的 `dc.Identifier` 仅含后缀。用规范链接和 `publication_doi` 核对完整 DOI，回放提取 1,220 字符摘要和 PDF 地址。该结果未解释当时 DOI 跳转返回 NOT FOUND 的原因，也未验证 PDF 下载。

2026-12-13 回放中，6 篇 Working Life、2 篇书评、1 篇 Policy Forum、1 篇专刊导言均正确排除，1 篇研究论文保留。97 份 Just a moment 和 6 份 Radware 快照仍判为验证页。这是规则开发样本，不能据此估算线上准确率。

## APS

- 作者答复可依据 `Reply to` 等明确标题格式判断。标题以 *Evidence for* 开头不足以排除。
- `10.1103/prb8-xj66` 的普通 DOI 地址未体现录用状态。旧页面在 `apsPageData.pageType` 中给出 `accepted_paper`，可用 `content.id` 核对 DOI。正式页面也会带全站 Accepted Papers 筛选弹窗，不能按全文关键词判定。
- Phase C 录用待发表记录保留七天，到期后在下一次 Phase C 释放复查，仍受来源冷却约束。七天是检查间隔，无法保证届时出版。

## AIP

撤稿声明和 Guest Editorial 可依据标题及 Crossref 的 `update-to` 方向判断。只排除通知本身，避免因原文关联了更正而误排。研究文章若在 E2 失败，区分预热、文章页与实际 PDF 请求，浏览器已启动也可能由 HTTP 客户端发起下载。用响应记录核对传输方式，不能仅凭手动下载成功推断失败原因。

## Nature

三份历史快照可从 `citation_doi`、`dc.identifier` 或旧版 `dc.Identifier` 取得 DOI。清理 DOI 前缀后仍须和目标核对。新闻类 `d41586` 的发现过滤由 `pipeline.skip_nature_news` 控制，缺字段的研究页应检查标签变化。

## Optica

曾观察到代理 CONNECT 成功后 TLS 握手失败，后来同一路由的公开 RSS 探测返回 200。分别记录代理连接、TLS、文章页和 PDF 响应，单次 RSS 成功无法证明全文可用。现有证据不足以把故障归因于固定地区限制。来源冷却期间可在 E2 手动补传。

## IOP

`10.1088/1361-6587/aeacba` 和 `10.1088/1361-6587/aeb0c9` 曾返回 HTTP 200 的 Radware 验证页。应核对响应内容和 PDF 签名，并保留以 `/pdf` 结尾的明确候选。后一篇为有完整 PDF 的 Accepted Manuscript，不能套用 APS 待发表规则。参见 [IOP PDF 诊断](usage.md#iop-pdf-诊断)。

## Cambridge

`citation_abstract` 有时只包含首页缩略图或 PDF 地址。仅在整段匹配资源链接时判为无效摘要，保留正文中提到文件名的正常段落。这一条来自[解析器](../src/sources/publisher.py)已有规则，本次没有新增人工样本。

## OpenAlex 与 Crossref

OpenAlex 曾在单篇查询中返回其他 DOI。按完整 DOI 核对，错配时不合并，在预算内重试并保留跨日补查资格。Crossref 某一期刊查询失败时保留回溯起点。排查批量失败时先按来源和操作聚合，区分错配、限流、代理连接与字段缺失，避免将重试次数当成失败篇数。

## 维护位置

- [栏目和标题规则](../src/pipeline/article_types.py)及[规则测试](../tests/test_article_types.py)
- [页面证据与 DOI](../src/article_evidence.py)、[出版社解析器](../src/sources/publisher.py)及[页面回放测试](../tests/test_article_evidence.py)
- [历史决策和验证日期](tasks.md)及[运行历史](usage.md#长期运行历史)
