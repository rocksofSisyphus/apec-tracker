# APEC 会议进程与议题自动追踪

在线版发布到 GitHub Pages 后，首页就是适合 iPhone 阅读的 `latest.html`。

这个目录包含一套本地自动化，用于追踪 APEC 官方会议日历、新闻/成果页面，以及从页面中发现的会议文件链接。每次运行会生成：

- `reports/latest.md`：最新中文简报
- `reports/latest.html`：适合 iPhone 阅读的网页简报
- `reports/YYYY-MM-DD_HHMMSS.md`：历史简报
- `reports/YYYY-MM-DD_HHMMSS.html`：历史网页简报
- `data/latest.json`：结构化快照
- `data/state.json`：上次运行状态，用于判断新增和变更

## 手动运行

```bash
python3 scripts/apec_tracker.py
```

只看最近变更：

```bash
python3 scripts/apec_tracker.py --brief
```

## 安装为定时任务

默认每天本机时间 08:30 运行一次：

```bash
./automation/install_launchd.sh
```

安装脚本会把运行副本放到：

```text
~/Library/Application Support/apec-tracker
```

这是为了避免 macOS 阻止后台任务读取 `Documents` 目录。定时任务生成的最新 iPhone 友好报告在：

```text
~/Library/Application Support/apec-tracker/reports/latest.html
```

查看任务：

```bash
launchctl list | grep apec-tracker
```

卸载任务：

```bash
launchctl unload ~/Library/LaunchAgents/com.jiangwei.apec-tracker.plist
rm ~/Library/LaunchAgents/com.jiangwei.apec-tracker.plist
```

## GitHub Pages

仓库包含 `.github/workflows/pages.yml`。推送到 GitHub 后，工作流会生成静态站点并发布：

- 首页：iPhone 友好的 HTML 简报
- `/latest.md`：Markdown 简报
- `/latest.json`：结构化快照

工作流也会每天 UTC 00:30 自动更新一次。

## 通知 webhook（可选）

如果需要把变更推送到企业微信、Slack、飞书等支持 incoming webhook 的工具，可以在运行前设置：

```bash
export APEC_WEBHOOK_URL="https://..."
python3 scripts/apec_tracker.py
```

定时任务要使用 webhook 时，请把环境变量写入 `automation/com.jiangwei.apec-tracker.plist` 的 `EnvironmentVariables` 段。

## 调整追踪范围

手动运行时编辑当前目录的 `config/apec_tracker.json`。定时任务安装后，如需调整定时任务配置，请编辑：

```text
~/Library/Application Support/apec-tracker/config/apec_tracker.json
```

- `article_pages`：抓取官方 newsroom 列表页数
- `article_detail_limit`：抓取正文详情的文章数量
- `seed_urls`：长期关注的官方页面或公开 PDF
- `topics`：议题标签与关键词

默认数据源优先使用 APEC 官方来源：

- 会议日历：`https://www.apec.org/engage-with-us/events-calendar`
- 新闻/成果：`https://www.apec.org/what-we-achieved/newsroom`
- 会议文件库：`https://mddb.apec.org/Pages/default.aspx`
