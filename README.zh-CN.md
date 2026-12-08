<div align="center">

# LifeDB · 大记理论

**你的人生，一个 SQLite 文件 —— 并且你的 AI agent 读得懂。**

> “一切你无法喂给AI的数据，都是白做的。” —— 孙哥

English · [中文](README.zh-CN.md) · [产品愿景](docs/PRODUCT.md)

<img src="docs/assets/lifedb-movie.gif" width="720" alt="人生电影 — 八年 GPS 轨迹在地图上逐城点亮">

*一条命令，从 295,135 个 GPS 点、1,668 张照片、125 次训练里生成的 32 秒人生电影。[看完整版 →](docs/assets/lifedb-movie.mp4)*

</div>

---

## 问题

你每天产生的个人数据比任何时代都多——位置、照片、训练、睡眠、心率、笔记。
但它们全部**散落着**：锁在互不相通的 App 里，躺在别人的服务器上，
够不着那个唯一能把它们变成意义的东西。

**你的 AI agent 一个都看不见。所以它们全是白做的。**

Google 刚刚对几十亿用户删掉了 Timeline 网页版。你的位置历史，
不该活在明天就能关掉的服务器上。

## 两个承诺

### 🤖 Bring Your Own Agent（自带 Agent）

LifeDB 不是一个 App。它是一个**本机 MCP 服务**——一个你的 AI agent 真正能用的数据库。

```json
{ "mcpServers": { "lifedb": { "command": "lifedb-mcp" } } }
```

接入就是这一行。Claude（或任何支持 MCP 的 agent）立刻获得七个读你人生的工具：
*那天发生了什么、那周我在哪、给我生成 2024 的地图、我通勤有多远。*
七个走索引的查询——不暴露任意 SQL，不做全表扫描。

下面的 demo 不是产品路线图，是**示例**——证明 agent 能在这个契约上盖出什么。
应用层是你的：接上 MCP，写你的应用，结束。

### 🔒 Bring Your Own Data（自带数据）

- **数据不出本机。** 无云端、无账号、无遥测、零上传。
  一个你完全拥有的 SQLite 文件——可备份、可删除、可带走。
- **导入 adapter 是插件**——一个 manifest + 一个脚本。内核只定义契约，
  连接器由社区共建。（想让你的数据源被支持？看下面的招募清单，欢迎 PR。）
- **开放格式。** 它就是 SQLite。今天用 `sqlite3` 查它，十年后还是。
  从设计上就没有锁定。

## 大家用它造什么

<table>
<tr>
<td width="50%">
<b>📍 单日回放</b><br>
一天实时回放：相机跟随 GPS 穿城移动，照片在拍摄地弹出。配套跨模态
<a href="docs/assets/day-card.jpg">英雄日卡 →</a>，照片按 EXIF 时刻钉回轨迹。
<img src="docs/assets/day-replay.gif" alt="单日回放 — 相机跟随 GPS 穿城"><br>
<a href="docs/assets/day-replay.mp4">看完整版 →</a>
</td>
<td width="50%">
<b>🧭 多日行程回放</b><br>
多天行程拼成一条连续旅程：传入第二个日期，轨迹自动拼接——跨城停留、
照片气泡、一条时间轴。
<img src="docs/assets/trip-replay.gif" alt="多日行程回放 — 一条连续旅程"><br>
<a href="docs/assets/trip-replay.mp4">看完整版 →</a>
</td>
</tr>
<tr>
<td width="50%">
<b>📊 年度 Wrapped</b><br>
Spotify 年度总结式的分享卡，9:16 竖版，完全自托管。GPS 见证的夜晚、
举起的公斤、拍过的城市。
<img src="docs/assets/wrapped-2026.jpg" alt="2026 年度 Wrapped — 五张分享卡">
</td>
<td width="50%">
<b>🗓️ 本周回顾</b><br>
每周一早，一张卡落进你的聊天窗口：通勤用时、步数节奏、训练容量、
静息心率趋势。由 cron 定时任务生成，走的是外部 agent 一模一样的 MCP 工具。
<img src="docs/assets/weekly-review.jpg" alt="本周回顾 — 通勤、节奏、训练、身体">
</td>
</tr>
</table>

以上全部是 **demo**，不是围栏花园。所有数据都流经下面这十一个 MCP 工具。

## 快速开始

```bash
pip install lifedb            # 或: pipx install lifedb
```

```bash
life-db init                            # 建库 timeline.db
life-db ingest events.jsonl             # 统一 JSONL 契约，幂等可重放
life-db query 2026-10                   # 某月全模态时间线
life-db around 2026-10-13T09:00 --window 2h   # 那一刻前后发生了什么
life-db stats                           # 覆盖度与计数
```

接入你的 agent（Claude Desktop / Claude Code / 任意 MCP 客户端）：

```json
{
  "mcpServers": {
    "lifedb": {
      "command": "lifedb-mcp",
      "env": { "LIFEDB_DB": "/path/to/timeline.db" }
    }
  }
}
```

### MCP 工具面（v0.1）

| 工具 | 给 agent 的能力 |
|---|---|
| `lifedb_stats` | schema 版本、各模态计数、时间覆盖 |
| `lifedb_query_month` | 整月时间线 |
| `lifedb_around` | 任意时刻前后的跨模态事件 |
| `lifedb_geo_track` | 任意时间窗的原始 GPS 轨迹（地图渲染用）|
| `lifedb_export_atlas` | 一站式打包：轨迹 + 事件 + 照片 |
| `lifedb_ingest_jsonl` | 唯一写入口——幂等，默认 dry-run |
| `lifedb_adapters` | 发现已安装的数据源插件 |
| `lifedb_workouts` | 力量训练课次 + 逐组明细（数据层解析）|
| `lifedb_metrics_daily` | 日聚合健康指标：步数 / 心率 / 能量 …|
| `lifedb_training_context` | 面向"排下一次训练"的计算快照 |
| `lifedb_exercise_progression` | 批量动作历史 + 估算1RM + 趋势 |

工具只增不改不删——这是契约。

### 分层架构契约

```
L4 应用（健身计划、旅行 Vlog、…）        ← 业务决策在这一层
L3 Agent（Hermes / Qwen / Codex / …）     ← 意图、推理、验证
L2+ Intelligence Layer                   ← Algorithm Engine（确定性统计/趋势，
L2 处理：清洗 · 时间对齐 · 实体关联         在线）+ Insight Worker（离线 LLM
L1 原始：Health · 训练 · GPS · 照片         挖掘 → Insight Store，状态
                                          hypothesis/verified/invalidated）
```

- **MCP 只是访问协议**：暴露 LifeDB 的计算能力，不含业务规则、不绑定任何
  LLM 供应商。确定性计算放 LifeDB，探索性认知放 Intelligence Layer，
  目标决策交给调用方 Agent——换 Agent Harness，数据资产照常复用。
- **原始数据不可变**：时间标准化、实体匹配、事件关联是独立的*派生层*，
  保留原始记录 ID 与置信度——算法升级靠重算派生层，不污染原始数据。
- **业务流程示例（健身）**：前端调 `lifedb_training_context`（计算快照）→
  生成候选动作 → 批量回查 `lifedb_exercise_progression` → 用反馈修正动作
  组合 → 按自身规则定容量（绝不只凭原始记录）→ 规则校验训练量/进阶/时长
  → 展示给用户。
- **路线图**：`get_travel_timeline`、`get_personal_state`、Insight Store +
  `get_personal_insights`、每周洞察任务、业务评估指标（检索准确率、计划
  接受率、容量建议偏差）。

## 数据源

adapter 是**插件**：一个 JSON manifest + 一个脚本，自动发现。现已支持：

| 数据源 | 数据 | 模式 |
|---|---|---|
| 手机 GPS 轨迹 | 11 年秒级定位点 | periodic |
| 训记 (xunji) | 力量训练：组数、容量、动作 | periodic |
| Apple 健康导出 | 睡眠、锻炼轨迹、心电、健康指标 | manual |
| Apple 健康快捷指令 | 每日步数、心率、活动能量、睡眠 | periodic |
| Google Timeline | 停留段与位移段 | manual |
| 照片库 | EXIF GPS → 照片层 | manual |
| iCloud 同步 | 自动下载流水线 | periodic |

**招募中——欢迎 PR：** Hevy / Strong / Strava CSV · GPX / FIT ·
Google Takeout（新版 Records.json）· Obsidian 库 · Keep / 小米运动 /
华为运动健康 · Garmin 导出。接口契约见 [docs/PRODUCT.md](docs/PRODUCT.md) §3.3——
一个 manifest 和一个脚本就够了。

### 每日 Apple 健康同步（iOS 快捷指令）

原生 `export.xml` 是手动全量导出。**每日**增量健康数据走 iOS 快捷指令：

1. 用 **iPhone 的 Safari**（电脑打不开）打开并添加快捷指令：
   `https://www.icloud.com/shortcuts/94862224a4b64ca0bf037b89c8f81cb7`
   （Health Daily Export——步数、心率、活动能量、睡眠、距离）
2. 手动跑一次，把它请求的健康权限全部允许。
3. 设置 → 快捷指令 → 高级 → 打开**「允许共享大量数据」**——不开会在写文件步骤失败。
4. 快捷指令 → 自动化 → 新建**「特定时间」**（如每天 22:00）→ 运行该快捷指令 →
   关闭**「运行前询问」**。

快捷指令写入 `iCloud Drive/Shortcuts/Health/health_YYYY-MM-DD.txt`（JSON）。
拉取并入库（需 `pip install pyicloud`）：

```bash
py -3 adapters/apple_health_shortcut.py           # 加 --dry-run 预览
```

适配器复用 `icloudpd` 的登录会话（`~/.pyicloud` cookie，支持中国区）；
cookie 约 2 个月过期，用 `sync/icloud_auth.py --code <2FA>` 续期。
入库按（指标, 日期）幂等，同日重跑**覆盖**——快捷指令修好后重导即生效。

> **步数来源筛选——戴手表的用户必做。** 健康 App 会把所有来源的步数加总，
> 手机 + 手表会双份重复（实测 9425 vs 真实 5524）。共享快捷指令无法知道你的
> 主设备：编辑*查找健康样本 → Steps*，添加筛选条件**「来源 是 [你的设备]」**：
>
> ![步数来源筛选](docs/apple-health-shortcut-source-filter.jpg)
>
> 距离 / 活动能量是独立查询，不受此筛选影响——需要单源口径就给它们加同样的
> 来源筛选。

已知瑕疵：快捷指令的 JSON 会在数字值后多写一个 `"`、数组结尾用全角 `］`、
末元素后带尾逗号。适配器入库时容错修复（日志显示 `JSON 有损已容错修复`），
坏文件不会卡管线。

## 架构

```
你的 agent      Claude / Cursor / 任何说 MCP 的东西
    ⬇  stdio（仅本机）
MCP 服务        lifedb-mcp —— 契约层（7 个工具，无任意 SQL）
    ⬇
内核            SQLite timeline.db + 统一 JSONL 导入层 + CLI
    ⬇
你的数据        手机 GPS · 训练 · 健康 · 照片 · 时间线
```

## 文档

- [产品愿景与路线图](docs/PRODUCT.md) —— 架构、招募中的 adapter、阶段计划
- [内核设计](docs/DESIGN.md) · [导入手册](docs/INGESTION.md)
- [PRD（功能规格）](docs/PRD-lifedb-visual-app.md)

## 许可

MIT —— 见 [LICENSE](LICENSE)。
