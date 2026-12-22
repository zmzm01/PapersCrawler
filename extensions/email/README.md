# 手动发送报告

这是可选的本地命令。它使用 Python、PyYAML 和 python-dotenv，项目虚拟环境已包含所需依赖。以下命令从仓库根目录运行。

## 先预览

```bash
.venv/bin/python extensions/email/send_report.py --report data/reports/auto/report_YYYYMMDD.md --dry-run
```

换成实际文件路径。`--dry-run` 会渲染模板、显示收件人数和附件路径，不连接 SMTP。只给文件名时依次查找 `data/reports/auto/`、`data/reports/user/` 和当前目录。同名报告建议写完整路径。

## 配置和发送

已有根目录 `.env` 和 `data/email.yaml` 可继续使用。新配置可复制本目录的 [.env.example](.env.example) 为 `.env`。优先级从高到低为进程环境变量、本目录 `.env`、仓库根目录 `.env`。

- 配置 `SMTP_HOST`、`SMTP_PORT`、`SMTP_USERNAME`、`SMTP_PASSWORD`、`SMTP_FROM_ADDR`。端口 587 通常使用 `SMTP_USE_TLS=true`（STARTTLS），465 通常使用 `false`（直接 SSL）。
- `--recipients` 接受逗号分隔的地址，优先级最高。否则读取 `data/email.yaml` 中启用的地址。文件缺失或 YAML 解析失败时沿用旧版回退规则，读取 `SMTP_TO_ADDRS`。空文件、空列表或全部禁用不会启用回退。多个收件人的地址会同时出现在 To 栏。
- 模板优先级为 `--template`、`EMAIL_TEMPLATE`、`data/email_template_override.txt`、旧版 `configs/settings.yaml` 的 `email.template`、`default`。内置 `default`、`funny` 和 `detailed`。详细版会附带期刊、研究范围和最近七天来源统计。研究范围按 YAML 展示，数据库只读打开，缺失时省略统计。
- 主流水线不再读取 `skip_phases.H`。独立命令不受该开关控制。若有旧定时任务使用 `--phases G,H`，请改为 `--weekly` 或 `--phases G`。

收件人文件示例

```yaml
recipients:
  - email: user@example.org
    enabled: true
```

**下面的命令会实际发送邮件。** 确认附件与收件人后再运行。无更新通知需要明确指定 `--no-updates`。

```bash
.venv/bin/python extensions/email/send_report.py --report report_YYYYMMDD.md --recipients user@example.org
.venv/bin/python extensions/email/send_report.py --no-updates
```

缺少文件、收件人或 SMTP 参数时发送命令以 2 退出，SMTP 连接或发送失败以 1 退出。模板缺失或占位符不匹配时回退到标题。发送失败时检查日志、授权码、端口和 TLS 模式。

## 独立测试

```bash
.venv/bin/python -m pytest -q extensions/email/tests
```

测试模拟 SMTP。仅在需要给首个启用收件人发送真实测试邮件时，单独运行 `.venv/bin/python -m extensions.email.tests.real_email`。
