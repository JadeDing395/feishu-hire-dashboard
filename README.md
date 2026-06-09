# Feishu Hire Dashboard

把飞书招聘(Feishu Hire / Lark Hire)的数据拉下来,跑成一个本地 / 内网可看的多维招聘看板。覆盖:

- **总览** — KPI、漏斗、月度趋势、渠道结构、部门 / 职级分布
- **HR 成果** — 每位 HR 的产出、漏斗效率、社招/校招拆分
- **内推分析** — 内推漏斗、内推贡献占比、内推达人榜单
- **年度对比** — 跨年度趋势(支持新系统 + 旧系统 Excel 数据合并)

> 这是个人项目沉淀,代码 / 模板 / 流程开源,具体业务数据不进库。如果你也在搭类似看板,可以直接 fork 改吧。

---

## 看板长这样

(本地 `python dashboard_build/build.py` 跑完后会输出 `<HOME>/Desktop/招聘看板.html`,直接双击打开)

样例数据 + 假人名(用 `examples/sample_data/`)就能跑出一个 demo,所有真实数据靠你自己用 `scripts/refresh_hire_dashboard_data.py` 拉到本地。

---

## Quick Start

```bash
# 1. 克隆
git clone https://github.com/JadeDing395/feishu-hire-dashboard.git
cd feishu-hire-dashboard

# 2. 用 sample data 跑 demo(立刻能看到看板长啥样)
python3 dashboard_build/build.py

# 3. 想接你自己的飞书招聘
cp .env.example .env       # 编辑 .env 填 App ID / Secret
# 装飞书 CLI: https://github.com/larksuite/lark-cli (或者用任何能调 lark openapi 的 CLI)
# 然后:
python3 scripts/refresh_hire_dashboard_data.py
python3 dashboard_build/build.py
```

---

## 架构

```
┌──────────────────────────────────────────┐
│  飞书招聘 OpenAPI (hire/v1)             │
│  - applications / jobs / talents        │
│  - referrals / job get_detail           │
└─────────────┬────────────────────────────┘
              │ lark-cli (or any HTTP client)
              ▼
┌──────────────────────────────────────────┐
│  scripts/refresh_hire_dashboard_data.py  │
│  - 并发拉 application / job / talent     │
│  - 剔测试岗 / 计算 channel_category /    │
│    dept_l1/l2 / job_level canonical      │
└─────────────┬────────────────────────────┘
              │ 输出 JSONL/JSON
              ▼
┌──────────────────────────────────────────┐
│  dashboard_build/build.py                │
│  - 注入 records + 历史 Excel 聚合        │
│  - %DATA% replace 进 template.html       │
└─────────────┬────────────────────────────┘
              │
              ▼
┌──────────────────────────────────────────┐
│  招聘看板.html (单文件,3MB ECharts/JS)   │
│  - 双击直接看                            │
│  - 或扔到任何静态托管                    │
└──────────────────────────────────────────┘
```

---

## 数据接入 — 飞书招聘 OpenAPI 必备权限

应用类型:**企业自建应用**(bot 或 user-level 都行)。

| 能力 | scope |
|---|---|
| 招聘 - 投递 | `hire:application:readonly` |
| 招聘 - 职位 | `hire:job:readonly` `hire:job.composite_info:readonly` `hire:job_requirement:readonly` |
| 招聘 - 候选人 | `hire:talent:readonly` |
| 招聘 - 内推 | `hire:referral:readonly` |
| 通讯录(可选) | `contact:user.base:readonly` 用于 user_id → 姓名 |

> 部门树 `contact:contact:readonly` 在自建应用上多次返回 `40004 no dept authority`,实测拿不到完整树。本仓库提供了一个基于关键词的 L1 / L2 fallback 映射(在 `dashboard_build/build.py` 里),你可以按公司组织调一下。

---

## 历史数据接入(可选 — 老系统 Excel)

如果你的公司在用飞书招聘之前是别的 ATS(比如 Moka / Beisen / Workday 等),想把跨系统数据合并到一个看板,把导出的 Excel 放到 `data/historical_data/` 下。仓库里 `examples/sample_data/historical_data/` 提供了 schema 范例,关键字段:

- `historical_hr_offer_summary.json` — HR 维度的 Offer 聚合
- `historical_offer_detail.json` — Offer 候选人级明细
- `historical_referral_detail.json` — 内推记录
- `all_referrers_full.jsonl` — 全推荐人池

`build.py` 会自动拼,生成 synthetic records 注入主数据流(标记 `is_historical: true / source_label: "old-system"`)。

---

## 自动化(可选 — macOS launchd)

`scripts/launchd/` 下提供了 plist + shell 脚本,设置每个工作日 9:07 自动:
1. 拉飞书招聘最新数据
2. 重新 build HTML
3. 弹 macOS 通知

```bash
cp scripts/launchd/com.jade.hire-dashboard-refresh.plist ~/Library/LaunchAgents/
launchctl load -w ~/Library/LaunchAgents/com.jade.hire-dashboard-refresh.plist
```

> 如果项目放在 `~/Desktop` 下,需要给 `/bin/bash` 加 Full Disk Access(系统设置 → 隐私与安全性 → 完全磁盘访问权限)。

---

## 部署到内网 / 公网(可选)

单文件 HTML 想分享给同事:

- **静态托管** — Cloudflare Pages / Vercel / GitHub Pages 都行(注意:这些是公网,数据敏感请加鉴权)
- **加密码** — 套一个 basic-auth worker(repo 里 `examples/worker-password-auth.js` 有模板)
- **飞书 OAuth 鉴权** — 仅授权人员可访问(repo 里 `examples/worker-feishu-oauth.js` 有模板,含管理页面可自助加白名单)

---

## 为什么造这个轮子

飞书招聘后台自带的报表通常存在几类共性问题:

- 维度交叉受限(多维筛选 / 透视的组合往往拼不出来)
- 跨系统数据(老 ATS Excel 导出 + 新系统 OpenAPI)无法合并对比
- 缺少 HR 个人维度的产出 / 漏斗效率视图
- 历史归档数据和实时数据没办法并排看

所以自己拉接口写一份,核心三个文件:
- `scripts/refresh_hire_dashboard_data.py` — 数据 ETL
- `dashboard_build/build.py` — 数据 + 模板拼装
- `dashboard_build/template.html` — UI(ECharts + 原生 JS,无前端框架,改起来直接)

---

## License

MIT — 随便用,保留署名就行。

## Contributing

issues / PR 欢迎。如果你也搭了类似的,可以贴个 fork 链接进 issue,互相借鉴。
