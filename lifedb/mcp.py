#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lifedb MCP 服务 — 内核能力的唯一对外契约 (v0.1)

架构见 docs/PRODUCT.md §4:
  - stdio 传输, 仅本机; 不暴露任意 SQL
  - 读工具全部走索引 range seek (禁 LIKE 前缀, 见 kernel 约定)
  - 唯一写入口 lifedb_ingest_jsonl, 默认 dry_run=True, 幂等 (payload_hash)
  - DB 路径: LIFEDB_DB 环境变量, 默认 ~/.hermes/life-db/timeline.db

运行: py -3 mcp_server.py          (或被 MCP 客户端以 stdio 拉起)
契约变更规则: 工具只增不改不删; 改动 = 大版本
"""
import hashlib
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone

try:                                    # mcp 1.x
    from mcp.server.fastmcp import FastMCP
except ModuleNotFoundError:             # mcp 2.x: FastMCP → MCPServer
    from mcp.server.mcpserver import MCPServer as FastMCP

CST = timezone(timedelta(hours=8))
DB = os.environ.get("LIFEDB_DB") or os.path.join(
    os.path.expanduser("~"), ".hermes", "life-db", "timeline.db")

mcp = FastMCP("lifedb",
              instructions="LifeDB — local-first personal timeline DB. "
                          "Use lifedb_stats first to see coverage, then "
                          "lifedb_query_month / lifedb_around for events, "
                          "lifedb_geo_track / lifedb_export_atlas for maps.")


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    return con


def _event_row(r: sqlite3.Row) -> dict:
    d = {k: r[k] for k in r.keys() if k != "payload_hash"}
    for k in ("tags", "meta"):
        if d.get(k):
            try:
                d[k] = json.loads(d[k])
            except json.JSONDecodeError:
                pass
    return d


@mcp.tool()
def lifedb_stats() -> str:
    """库自检: schema 版本、各模态/来源计数、时间覆盖。应用接入后先调这个。"""
    con = connect()
    try:
        try:
            v = con.execute("SELECT version FROM schema_version "
                            "WHERE name='lifedb'").fetchone()[0]
        except sqlite3.OperationalError:
            return json.dumps({"error": "not initialized (跑 life-db init)"},
                              ensure_ascii=False)
        total = con.execute("SELECT COUNT(*) FROM event").fetchone()[0]
        mods = {r[0]: r[1] for r in con.execute(
            "SELECT modality, COUNT(*) FROM event GROUP BY modality ORDER BY 2 DESC")}
        srcs = {r[0]: r[1] for r in con.execute(
            "SELECT source, COUNT(*) FROM event GROUP BY source ORDER BY 2 DESC")}
        span = con.execute("SELECT MIN(ts_start), MAX(ts_start) "
                           "FROM event").fetchone()
        geo = con.execute("SELECT COUNT(*) FROM geo_point").fetchone()[0]
        return json.dumps(dict(schema_version=v, events=total, geo_points=geo,
                               modalities=mods, sources=srcs,
                               span=[span[0], span[1]]), ensure_ascii=False)
    finally:
        con.close()


@mcp.tool()
def lifedb_query_month(month: str, limit: int = 200, offset: int = 0) -> str:
    """某月时间线。month 形如 '2026-10'。返回统一 schema 事件行 (ts_start 升序)。"""
    y, m = (int(x) for x in month.split("-"))
    lo = f"{y:04d}-{m:02d}"
    hi = f"{y + (m == 12):04d}-{1 if m == 12 else m + 1:02d}"
    con = connect()
    try:
        rows = con.execute(
            "SELECT * FROM event WHERE ts_start >= ? AND ts_start < ? "
            "ORDER BY ts_start LIMIT ? OFFSET ?", (lo, hi, limit, offset)).fetchall()
        return json.dumps([_event_row(r) for r in rows], ensure_ascii=False,
                          default=str)
    finally:
        con.close()


@mcp.tool()
def lifedb_around(ts: str, window: str = "2h", limit: int = 200) -> str:
    """跨模态事件窗: ts 前后 window (如 '30m'/'2h'/'1d') 内发生的所有事件。
    三分支 UNION, 全索引 seek。用于'那一刻发生了什么'。"""
    center = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    unit, n = window[-1], int(window[:-1])
    delta = {"h": timedelta(hours=n), "m": timedelta(minutes=n),
             "d": timedelta(days=n)}.get(unit)
    if not delta:
        return json.dumps({"error": f"bad window {window} (30m/2h/1d)"})
    lo, hi = (center - delta).isoformat(), (center + delta).isoformat()
    con = connect()
    try:
        rows = con.execute(
            """SELECT * FROM event WHERE id IN (
                 SELECT id FROM event WHERE ts_start >= ? AND ts_start <= ?
                 UNION SELECT id FROM event WHERE ts_end >= ? AND ts_end <= ?
                 UNION SELECT id FROM event WHERE ts_end > ? AND ts_start < ?
               ) ORDER BY ts_start LIMIT ?""",
            (lo, hi, lo, hi, hi, lo, limit)).fetchall()
        return json.dumps([_event_row(r) for r in rows], ensure_ascii=False,
                          default=str)
    finally:
        con.close()


def _epoch(x):
    return int(x) if str(x).isdigit() else int(
        datetime.fromisoformat(str(x).replace("Z", "+00:00")).timestamp())


def _track_rows(t0, t1, limit):
    """GPS 点查询 + 均匀抽稀 (超限时保首尾)。返回 (rows, total)"""
    con = connect()
    try:
        total = con.execute("SELECT COUNT(*) FROM geo_point WHERE ts>=? AND ts<?",
                            (t0, t1)).fetchone()[0]
        if total <= limit:
            rows = con.execute("SELECT ts,lat,lon,alt,speed FROM geo_point "
                               "WHERE ts>=? AND ts<? ORDER BY ts", (t0, t1)).fetchall()
        else:
            step = -(-total // limit)
            rows = con.execute(
                "SELECT ts,lat,lon,alt,speed FROM geo_point "
                "WHERE ts>=? AND ts<? AND ((rowid - (SELECT MIN(rowid) FROM geo_point "
                "WHERE ts>=? AND ts<?)) % ?) = 0 ORDER BY ts",
                (t0, t1, t0, t1, step)).fetchall()
        return rows, total
    finally:
        con.close()


@mcp.tool()
def lifedb_geo_track(start: str, end: str, limit: int = 5000) -> str:
    """原始 GPS 点序列 [ts(epoch秒), lat, lon, alt, speed]。
    start/end 为 ISO 时间或 epoch 秒。轨迹渲染 (deck.gl TripsLayer / Manim) 喂这个。
    limit 截断时按均匀抽稀前置 (取首尾), 避免只截头部。"""
    t0, t1 = _epoch(start), _epoch(end)
    rows, total = _track_rows(t0, t1, limit)
    return json.dumps(dict(total=total, returned=len(rows),
                           step=(-(-total // limit) if total > limit else 1),
                           points=[list(r) for r in rows]), ensure_ascii=False)


@mcp.tool()
def lifedb_export_atlas(start: str, end: str,
                        modalities: str = "", max_points: int = 20000) -> str:
    """一站式打包某时间窗的 atlas 数据: {track(抽稀GPS), events(逗号分隔的模态
    名可选过滤), photos(带坐标照片)}。地图类应用 (Life Atlas/vlog) 的数据源。"""
    lo, hi = datetime.fromtimestamp(_epoch(start), CST).isoformat(), \
        datetime.fromtimestamp(_epoch(end), CST).isoformat()
    mods = [m.strip() for m in modalities.split(",") if m.strip()]
    con = connect()
    try:
        q, args = "SELECT * FROM event WHERE ts_start >= ? AND ts_start < ?", \
            [lo, hi]
        if mods:
            q += " AND modality IN (%s)" % ",".join("?" * len(mods))
            args += mods
        events = [_event_row(r) for r in con.execute(
            q + " ORDER BY ts_start LIMIT ?", (*args, max_points)).fetchall()]
        photos = [dict(ts=r[0], lat=r[1], lon=r[2]) for r in con.execute(
            "SELECT ts_start, lat, lon FROM event WHERE modality='photo' "
            "AND lat IS NOT NULL AND ts_start >= ? AND ts_start < ? "
            "ORDER BY ts_start", (lo, hi)).fetchall()]
    finally:
        con.close()
    rows, total = _track_rows(_epoch(start), _epoch(end), max_points)
    trk = dict(total=total, returned=len(rows),
               step=(-(-total // max_points) if total > max_points else 1),
               points=[list(r) for r in rows])
    return json.dumps(dict(track=trk, events=events, photos=photos),
                      ensure_ascii=False, default=str)


@mcp.tool()
def lifedb_ingest_jsonl(path: str, dry_run: bool = True) -> str:
    """导入统一 JSONL 事件文件 (每行一个 JSON, ts_start/modality/source 必填)。
    幂等: payload_hash=sha256(source|payload_ref|ts_start)[:16] 去重, 重复跑零副作用。
    默认 dry_run=True 只报预览; 明确传 dry_run=false 才写入。"""
    con = connect()
    ins = skip = err = 0
    preview = []
    try:
        with open(path, encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except json.JSONDecodeError:
                    err += 1
                    continue
                if not all(e.get(k) for k in ("ts_start", "modality", "source")):
                    err += 1
                    continue
                ph = e.get("payload_hash") or hashlib.sha256(
                    f"{e['source']}|{e.get('payload_ref','')}|{e['ts_start']}"
                    .encode()).hexdigest()[:16]
                if dry_run:
                    exists = con.execute(
                        "SELECT 1 FROM event WHERE payload_hash=?", (ph,)
                    ).fetchone()
                    skip += bool(exists)
                    ins += not exists
                    if len(preview) < 3:
                        preview.append(f"{e['ts_start']} [{e['modality']}]")
                    continue
                cur = con.execute(
                    """INSERT OR IGNORE INTO event
                       (ts_start,ts_end,modality,source,title,summary,payload_ref,
                        payload_hash,lat,lon,tags,meta)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (e["ts_start"], e.get("ts_end"), e["modality"], e["source"],
                     e.get("title"), e.get("summary"), e.get("payload_ref"), ph,
                     e.get("lat"), e.get("lon"),
                     json.dumps(e.get("tags", []), ensure_ascii=False),
                     json.dumps(e.get("meta", {}), ensure_ascii=False)))
                ins += cur.rowcount
                skip += not cur.rowcount
        if not dry_run:
            con.commit()
        return json.dumps(dict(dry_run=dry_run, inserted=ins, deduped=skip,
                               invalid=err, preview=preview), ensure_ascii=False)
    finally:
        con.close()


def _adapters_dir():
    """包内 adapters 优先; 源码仓库布局回退到仓库根 (lifedb/../adapters)"""
    here = os.path.dirname(os.path.abspath(__file__))
    for d in (os.path.join(here, "adapters"),
              os.path.join(os.path.dirname(here), "adapters")):
        if os.path.isdir(d):
            return d
    return os.path.join(os.path.dirname(here), "adapters")


@mcp.tool()
def lifedb_adapters() -> str:
    """列出全部数据源 adapter (adapters/*.manifest.json): 名称/模态/模式/幂等机制。
    manifest 即插件契约, 见 docs/PRODUCT.md §3。"""
    ad_dir = _adapters_dir()
    out = []
    if os.path.isdir(ad_dir):
        for fn in sorted(f for f in os.listdir(ad_dir)
                         if f.endswith(".manifest.json")):
            try:
                with open(os.path.join(ad_dir, fn), encoding="utf-8") as fh:
                    m = json.load(fh)
                out.append({k: m.get(k) for k in
                            ("name", "implements", "modality", "mode",
                             "dry_run", "status", "cmd", "notes")})
            except (json.JSONDecodeError, OSError):
                continue
    return json.dumps(out, ensure_ascii=False)


@mcp.tool()
def lifedb_workouts(start: str, end: str, limit: int = 100) -> str:
    """时间窗内力量训练明细 (source=xunji)。返回逐组 [weight, reps] 数据 —
    payload 缓存文件的解析在本层完成 (存储/读取/解析属数据层, 业务规则在前端)。
    start/end 为 ISO 日期或时间 ('2026-12-01' / '2026-12-08T00:00:00')。
    返回: [{date, t0, t1, dur_min, title, n_sets, volume_kg,
           moves: [{name, sets: [[weight, reps], ...]}]}] (ts_start 升序)。
    payload 文件缺失时退回 event.meta 的 n_sets/volume_kg (逐组为空)。"""
    lo = str(start)[:10] if len(str(start)) <= 10 else str(start)
    hi = str(end)[:10] if len(str(end)) <= 10 else str(end)
    if len(str(end)) <= 10:
        hi = (datetime.fromisoformat(hi) + timedelta(days=1)).isoformat()
    cache = os.path.join(_adapters_dir(), "_xunji_cache")
    con = connect()
    try:
        rows = con.execute(
            "SELECT ts_start, ts_end, title, summary, payload_ref, meta FROM event "
            "WHERE source='xunji' AND modality='workout' AND ts_start >= ? "
            "AND ts_start < ? ORDER BY ts_start LIMIT ?",
            (lo, hi, limit)).fetchall()
    finally:
        con.close()
    out = []
    for r in rows:
        meta = json.loads(r["meta"] or "{}")
        moves, nsets, vol = [], 0, 0.0
        fp = os.path.join(cache, (r["payload_ref"] or "") + ".json")
        if os.path.exists(fp):
            try:
                data = json.load(open(fp, encoding="utf-8"))
                for t in (data.get("res") or {}).get("trains") or []:
                    if t.get("localid") != meta.get("localid"):
                        continue
                    for m in t.get("movements") or []:
                        sw = []
                        for s in m.get("sets") or []:
                            if not s.get("done"):
                                continue
                            w = 0.0 if s.get("selfWeight") else \
                                float(s.get("weight") or 0)
                            rp = int(float(s.get("reps") or 0))
                            sw.append([w, rp])
                            vol += w * rp
                            nsets += 1
                        if sw:
                            moves.append(dict(name=m.get("name", "?"), sets=sw))
            except (json.JSONDecodeError, OSError, ValueError):
                pass
        if not moves:
            nsets = meta.get("n_sets") or 0
            vol = float(meta.get("volume_kg") or 0)
            moves = [dict(name=nm, sets=[]) for nm in meta.get("movements") or []]
        t0, t1 = r["ts_start"], r["ts_end"]
        try:
            dur = int((datetime.fromisoformat(t1) -
                       datetime.fromisoformat(t0)).total_seconds() // 60) \
                if t1 else 0
        except ValueError:
            dur = 0
        out.append(dict(date=str(t0)[:10], t0=t0, t1=t1, dur_min=dur,
                        title=r["title"] or "、".join(m["name"] for m in moves),
                        n_sets=nsets, volume_kg=round(vol, 1), moves=moves))
    return json.dumps(out, ensure_ascii=False)


@mcp.tool()
def lifedb_metrics_daily(start: str, end: str,
                         metrics: str = "") -> str:
    """时间窗内日聚合健康指标 (modality=health_metric, 如步数/心率/能量)。
    start/end 同 lifedb_workouts; metrics 逗号分隔可选过滤
    (StepCount,HeartRate,ActiveEnergyBurned,DistanceWalkingRunning),
    空 = 全部。返回: [{date, metric, title, value, unit, agg, n}]。"""
    lo = str(start)[:10]
    hi = str(end)[:10]
    hi = (datetime.fromisoformat(hi) + timedelta(days=1)).isoformat()
    wanted = [m.strip() for m in metrics.split(",") if m.strip()]
    con = connect()
    try:
        q = ("SELECT ts_start, title, meta FROM event "
             "WHERE modality='health_metric' AND ts_start >= ? AND ts_start < ?")
        args = [lo, hi]
        rows = con.execute(q + " ORDER BY ts_start", args).fetchall()
    finally:
        con.close()
    out = []
    for r in rows:
        meta = json.loads(r["meta"] or "{}")
        m = meta.get("metric", "")
        if wanted and m not in wanted:
            continue
        out.append(dict(date=str(r["ts_start"])[:10], metric=m,
                        title=r["title"], value=meta.get("value"),
                        unit=meta.get("unit"), agg=meta.get("agg"),
                        n=(meta.get("stats") or {}).get("n")))
    return json.dumps(out, ensure_ascii=False)



# ────────────── L2 业务上下文（计算层; 只产特征, 不做决策） ──────────────

# 动作名 → 肌群 (参考数据, 有序首匹配; 首次出现即停)
MUSCLE_RULES = [
    (("侧平举",), "shoulders_side"),
    (("反向飞鸟", "面拉", "肩推", "推肩", "直立划船"), "shoulders"),
    (("双杠臂屈伸", "卧推", "推胸", "夹胸", "飞鸟"), "chest"),
    (("下拉", "引体", "划船", "硬拉"), "back"),
    (("深蹲", "腿弯举", "腿举", "箭步", "髋推", "哈克"), "legs"),
    (("卷腹", "Pallof", "pallof", "抬腿", "平板支撑"), "core"),
    (("弯举",), "biceps"),
    (("臂屈伸", "下压"), "triceps"),
]
GROUP_CN = {"chest": "胸", "shoulders_side": "肩中束", "shoulders": "肩",
            "back": "背", "legs": "腿", "core": "核心",
            "biceps": "二头", "triceps": "三头"}


def _muscle_of(name: str) -> str:
    for keys, g in MUSCLE_RULES:
        if any(k in name for k in keys):
            return g
    return "other"


def _est_1rm(w: float, r: int) -> float:
    """Epley 估算 1RM (数据层通用换算, 非业务建议)"""
    return round(w * (1 + r / 30.0), 1) if w and r else 0.0


def _trend(vals):
    """最近几个估算 1RM 的方向: improving/declining/stable (比较首尾中位)"""
    v = [x for x in vals if x]
    if len(v) < 2:
        return "insufficient_data"
    a, b = v[0], v[-1]
    if b > a * 1.03:
        return "improving"
    if b < a * 0.97:
        return "declining"
    return "stable"


@mcp.tool()
def lifedb_training_context(date: str, lookback_days: int = 14) -> str:
    """训练上下文快照 (业务上下文组装, 面向"下一次训练计划"的输入)。
    date=目标训练日 (ISO 日期); lookback_days=回看窗口。
    返回计算后的结构化特征, 不含任何训练建议 (决策留给前端/Agent):
    - training_status: 窗口内课次、周频估计、本周已完成课次
    - muscle_load: 近7/14天各肌群有效组数
    - exercise_performance: 窗口内出现过的动作 → 最近3次表现/估算1RM/趋势
    - body_state: 近7天步数均值、静息心率、HRV、睡眠(会话数/均时长) —
      来自 apple_health 日聚合/睡眠事件, 缺数据给 null 并给 watermark
    - watermarks: 各数据源最新事件时间 (防把不完整数据当完整事实)
    - rir_note: 训练记录不含 RIR/RPE 字段, 如需请前端向用户收集后自行并入
    """
    end = datetime.fromisoformat(str(date)[:10])
    w14 = (end - timedelta(days=lookback_days)).isoformat()
    w7 = (end - timedelta(days=7)).isoformat()
    day0 = end.isoformat()
    con = connect()
    try:
        # 课次 (raw 事件; 逐组解析复用 lifedb_workouts 的实现)
        wrows = con.execute(
            "SELECT ts_start, ts_end, title, payload_ref, meta FROM event "
            "WHERE source='xunji' AND modality='workout' AND ts_start >= ? "
            "AND ts_start < ? ORDER BY ts_start", (w14, day0)).fetchall()
        cache = os.path.join(_adapters_dir(), "_xunji_cache")
        sessions = []
        for r in wrows:
            meta = json.loads(r["meta"] or "{}")
            moves, nsets = [], 0
            fp = os.path.join(cache, (r["payload_ref"] or "") + ".json")
            if os.path.exists(fp):
                try:
                    data = json.load(open(fp, encoding="utf-8"))
                    for t in (data.get("res") or {}).get("trains") or []:
                        if t.get("localid") != meta.get("localid"):
                            continue
                        for m in t.get("movements") or []:
                            sw = []
                            for s in m.get("sets") or []:
                                if not s.get("done"):
                                    continue
                                w = 0.0 if s.get("selfWeight") else \
                                    float(s.get("weight") or 0)
                                rp = int(float(s.get("reps") or 0))
                                sw.append((w, rp))
                                nsets += 1
                            if sw:
                                moves.append((m.get("name", "?"), sw))
                except (json.JSONDecodeError, OSError, ValueError):
                    pass
            if not moves:
                moves = [(nm, []) for nm in meta.get("movements") or []]
                nsets = meta.get("n_sets") or 0
            sessions.append(dict(date=str(r["ts_start"])[:10],
                                 t0=r["ts_start"], n_sets=nsets, moves=moves))

        # 肌群负荷 (7/14天有效组数)
        load = {}
        for s in sessions:
            days_back = (end - datetime.fromisoformat(s["date"])).days
            for nm, sw in s["moves"]:
                g = _muscle_of(nm)
                d = load.setdefault(g, {"sets_7d": 0, "sets_14d": 0})
                n = len(sw) if sw else 0
                d["sets_14d"] += n
                if days_back < 7:
                    d["sets_7d"] += n
        muscle_load = {GROUP_CN.get(g, g): v for g, v in sorted(load.items())}

        # 动作表现 (窗口内动作, 各取最近3次, 含估算1RM与趋势)
        perf = {}
        for s in sessions:
            for nm, sw in s["moves"]:
                perf.setdefault(nm, []).append((s["date"], sw))
        ex_perf = {}
        for nm, hist in perf.items():
            recent = hist[-3:]
            ers = [max((_est_1rm(w, r) for w, r in sw if w > 0), default=0.0)
                   for _, sw in recent if sw]
            last_sw = recent[-1][1] if recent else []
            lw = max([w for w, _ in last_sw if w > 0] or [0])
            lr = max([r for w, r in last_sw if w > 0] or [0], default=0)
            ex_perf[nm] = dict(
                history=[dict(date=d, sets=[[w, r] for w, r in sw])
                         for d, sw in recent if sw],
                estimated_1rm_max=max(ers) if ers else None,
                trend=_trend(ers),
                last_performance=("%gkg×%d" % (lw, lr)) if lw else None)

        # 身体状态 (近7天 apple_health)
        mrows = con.execute(
            "SELECT ts_start, title, meta FROM event WHERE modality='health_metric' "
            "AND ts_start >= ? AND ts_start < ? ORDER BY ts_start",
            (w7, day0)).fetchall()
        agg = {}
        for r in mrows:
            meta = json.loads(r["meta"] or "{}")
            key = meta.get("metric")
            if key in ("StepCount", "RestingHeartRate", "HeartRateVariabilitySDNN"):
                agg.setdefault(key, []).append(float(meta.get("value") or 0))
        sleep_rows = con.execute(
            "SELECT meta FROM event WHERE modality='sleep' AND ts_start >= ? "
            "AND ts_start < ?", (w7, day0)).fetchall()
        sleep_mins = [json.loads(r["meta"] or "{}").get("total_min")
                      for r in sleep_rows]
        sleep_mins = [m for m in sleep_mins if m]

        def _avg(k):
            v = agg.get(k)
            return round(sum(v) / len(v), 1) if v else None

        body_state = dict(
            steps_avg_7d=_avg("StepCount"),
            resting_hr_avg_7d=_avg("RestingHeartRate"),
            hrv_avg_7d=_avg("HeartRateVariabilitySDNN"),
            sleep_sessions_7d=len(sleep_mins),
            sleep_total_min_avg_7d=(round(sum(sleep_mins) / len(sleep_mins))
                                    if sleep_mins else None),
            data_complete=bool(agg.get("StepCount")))

        # 水位线 (各源最新事件)
        marks = {}
        for src in ("xunji", "apple_health"):
            row = con.execute(
                "SELECT MAX(ts_start) FROM event WHERE source=?",
                (src,)).fetchone()
            marks[src] = row[0]

        # 本周已完成课次 (周一为界)
        wd = end.weekday()
        mon = (end - timedelta(days=wd)).isoformat()
        week_sessions = sum(1 for s in sessions if s["date"] >= mon)
    finally:
        con.close()

    freq28 = None
    return json.dumps(dict(
        as_of=end.isoformat(),
        lookback_days=lookback_days,
        training_status=dict(
            sessions_in_window=len(sessions),
            sessions_this_week=week_sessions,
            weekly_frequency_estimate=(round(len(sessions) / (lookback_days / 7), 1)
                                       if sessions else 0),
            recent=[dict(date=s["date"], title="、".join(n for n, _ in s["moves"]),
                         n_sets=s["n_sets"]) for s in sessions[-6:]]),
        muscle_load=muscle_load,
        exercise_performance=ex_perf,
        body_state=body_state,
        watermarks=marks,
        rir_note="训练记录无 RIR/RPE 字段; 需要时由前端收集后并入"),
        ensure_ascii=False)


@mcp.tool()
def lifedb_exercise_progression(names: str, days: int = 90) -> str:
    """批量动作进阶分析: names 逗号分隔的动作名(子串匹配, 如 '卧推,下拉,划船')。
    一次返回所有候选动作的历史与趋势 (供"生成候选动作→回查→修正"的反馈环使用)。
    返回: {name: {matched, sessions: [{date, sets}], estimated_1rm_max,
          trend, last_performance}}} — 只有数据与换算, 无训练建议。"""
    wanted = [n.strip() for n in names.split(",") if n.strip()]
    end = datetime.now(CST)
    lo = (end - timedelta(days=days)).isoformat()
    hi = (end + timedelta(days=1)).isoformat()
    con = connect()
    try:
        rows = con.execute(
            "SELECT ts_start, payload_ref, meta FROM event WHERE source='xunji' "
            "AND modality='workout' AND ts_start >= ? AND ts_start < ? "
            "ORDER BY ts_start", (lo, hi)).fetchall()
    finally:
        con.close()
    cache = os.path.join(_adapters_dir(), "_xunji_cache")
    # 解析全部课次的逐组数据 (与训练上下文同一解析路径)
    all_sessions = []
    for r in rows:
        meta = json.loads(r["meta"] or "{}")
        fp = os.path.join(cache, (r["payload_ref"] or "") + ".json")
        moves = []
        if os.path.exists(fp):
            try:
                data = json.load(open(fp, encoding="utf-8"))
                for t in (data.get("res") or {}).get("trains") or []:
                    if t.get("localid") != meta.get("localid"):
                        continue
                    for m in t.get("movements") or []:
                        sw = [(0.0 if s.get("selfWeight") else
                               float(s.get("weight") or 0),
                               int(float(s.get("reps") or 0)))
                              for s in (m.get("sets") or []) if s.get("done")]
                        if sw:
                            moves.append((m.get("name", "?"), sw))
            except (json.JSONDecodeError, OSError, ValueError):
                pass
        all_sessions.append((str(r["ts_start"])[:10], moves))

    out = {}
    for q in wanted:
        hist = []
        for date, moves in all_sessions:
            for nm, sw in moves:
                if q in nm or nm in q:
                    hist.append((date, sw))
        if not hist:
            out[q] = dict(matched=False)
            continue
        ers = [max((_est_1rm(w, r) for w, r in sw if w > 0), default=0.0)
               for _, sw in hist if sw]
        last = hist[-1][1]
        lw = max([w for w, _ in last if w > 0] or [0])
        lr = max([r for w, r in last if w > 0] or [0], default=0)
        out[q] = dict(
            matched=True,
            history=[dict(date=d, sets=[[w, r] for w, r in sw])
                     for d, sw in hist if sw][-5:],
            estimated_1rm_max=max(ers) if ers else None,
            trend=_trend(ers[-5:]),
            last_performance=("%gkg×%d" % (lw, lr)) if lw else None,
            sessions_in_window=len(hist))
    return json.dumps(out, ensure_ascii=False)

def main():
    mcp.run()  # stdio transport


if __name__ == "__main__":
    main()
