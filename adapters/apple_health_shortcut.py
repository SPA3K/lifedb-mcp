#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""apple_health_shortcut adapter — 快捷指令每日健康 JSON (iCloud Drive) → life-db

数据链路 (2026-12-08 打通):
  iPhone 快捷指令 Health Daily Export (每天自动化)
    → iCloud Drive/Shortcuts/Health/health_YYYY-MM-DD.txt (内容为 JSON)
    → 本脚本经 pyicloud 复用 icloudpd 的 ~/.pyicloud 会话下载
    → event (modality=health_metric, source=apple_health)

写入字段 (每天每指标一条, 日聚合):
  steps → 步数(sum, 步)      distance_km → 步行跑步距离(sum, km)
  active_energy_kcal → 活跃能量(sum, 千卡)
  heart_rate[{t,v}] → 心率(avg/min/max/n, 次/分)
  sleep → 暂空, 待快捷指令输出后接入

用法: py -3 adapters/apple_health_shortcut.py [--dry-run]
认证: 优先复用 icloudpd 的 ~/.pyicloud cookie (中国区 china_mainland=True);
      cookie 过期 → py -3 sync/icloud_auth.py --code <2FA码> 续期后重跑。
幂等: payload_hash=ahs-hm-<sha1(metric|date)>; 同日重跑先删旧再插
      (用户修正快捷指令重新导出 → 直接覆盖当日)。
"""
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import datetime

DB_PATH = os.path.expanduser("~/.hermes/life-db/timeline.db")
SCHEMA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "schema.sql")
COOKIE_DIR = os.path.expanduser("~/.pyicloud")
ICLOUD_USER = os.environ.get("LIFEDB_ICLOUD_USER", "liuspark@icloud.com")
TARGET_DIR = "Shortcuts/Health"


def log(msg):
    print(msg, flush=True)


# ────────────────────────── iCloud 拉取 ──────────────────────────

def repair_json(text):
    """修复快捷指令模板 bug: 数字值后多出的孤立引号 (\"v\":83 \"} → \"v\":83 })
    状态机扫描: 正常成对引号不动; 只有「字符串外 + 前面是数字 + 后面是 },]」的引号才删。
    比正则安全 — 不会误伤 "2026-12-08", 这类以数字结尾的正常字符串。"""
    # 全角标点归一化 (快捷指令模板误用: 数组结尾写成 ］)
    for a, b in (("［", "["), ("］", "]"), ("｛", "{"), ("｝", "}"),
                 ("，", ","), ("：", ":"), ("“", '"'), ("”", '"')):
        text = text.replace(a, b)
    out = []
    in_str = False
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == '"':
            if in_str:
                out.append(ch)
                in_str = False
                i += 1
                continue
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            k = len(out) - 1
            while k >= 0 and out[k] in " \t\r\n":
                k -= 1
            prev = out[k] if k >= 0 else ""
            if j < n and text[j] in ",}]" and prev.isdigit():
                i += 1            # 丢弃孤立引号
                continue
            out.append(ch)
            in_str = True
            i += 1
            continue
        if ch in "]}" and not in_str:
            # 去尾逗号: 快捷指令在数组末元素后多写了一个逗号 (...,} ,］ → ...,}])
            while out and out[-1] in " \t\r\n":
                out.pop()
            if out and out[-1] == ",":
                out.pop()
            out.append(ch)
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)

def fetch_latest_files():
    """→ [(filename, dict_json)]，按文件名日期倒序；认证失败抛 SystemExit(2)"""
    os.environ["ICLOUD_CHINA"] = "1"
    try:
        from pyicloud import PyiCloudService
    except ImportError:
        log("缺少 pyicloud: py -3 -m pip install pyicloud")
        sys.exit(2)
    try:
        api = PyiCloudService(ICLOUD_USER, password=None,
                              cookie_directory=COOKIE_DIR, china_mainland=True)
    except Exception as e:
        log(f"iCloud 认证失败 ({type(e).__name__}: {str(e)[:200]})")
        log("→ 会话过期: py -3 ~/workspace/life-db/sync/icloud_auth.py --code <2FA>")
        sys.exit(2)

    node = api.drive.root
    for part in TARGET_DIR.strip("/").split("/"):
        kids = node.get_children()
        node = next((k for k in kids if k.name == part), None)
        if node is None:
            log(f"iCloud 路径不存在: {TARGET_DIR} (断在 {part!r})")
            sys.exit(3)

    out = []
    for c in node.get_children():
        if c.name.lower().startswith("health_") and c.name.lower().endswith(".txt"):
            data = c.open().content
            text = data.decode("utf-8", errors="replace")
            try:
                js = json.loads(text)
            except ValueError as e:
                # 容错: 快捷指令模板在数字值后多写了引号; 用户排查修复前保持管线可用
                fixed = repair_json(text)
                try:
                    js = json.loads(fixed)
                    log(f"  ⚠️ {c.name}: JSON 有损已容错修复 ({e})")
                except ValueError as e2:
                    log(f"  跳过 {c.name}: JSON 解析失败 ({e2})")
                    continue
            out.append((c.name, js))
    out.sort(key=lambda x: x[0], reverse=True)
    return out


# ────────────────────────── 入库 ──────────────────────────

def _insert(con, date, metric, cn_title, agg, unit, val, stats, n):
    key = "ahs-hm-" + hashlib.sha1(f"{metric}|{date}".encode()).hexdigest()[:16]
    # 同日同指标: 先删旧 (快捷指令修正后重导 → 覆盖)
    con.execute("delete from event where payload_hash=?", (key,))
    meta = json.dumps(dict(metric=metric, unit=unit, agg=agg,
                           value=round(val, 2), stats=stats,
                           via="shortcut"), ensure_ascii=False)
    summary = f"{val:.6g} {unit}" + (f" ({n}采样)" if n and n > 1 else "")
    con.execute(
        "insert or ignore into event "
        "(ts_start,ts_end,modality,source,title,summary,payload_ref,"
        " payload_hash,lat,lon,tags,meta) values (?,?,?,?,?,?,?,?,?,?,?,?)",
        (date + "T00:00:00", date + "T23:59:59", "health_metric", "apple_health",
         cn_title, summary, None, key, None, None, "[]", meta))
    return key


def ingest(con, files):
    n = 0
    for fname, js in files:
        date = js.get("date")
        if not date or len(str(date)) != 10:
            log(f"  跳过 {fname}: 无 date 字段")
            continue
        date = str(date)[:10]

        steps = js.get("steps")
        if isinstance(steps, (int, float)) and math.isfinite(steps):
            s = float(steps)
            _insert(con, date, "StepCount", "步数", "sum", "步", s,
                    dict(sum=s, avg=s, min=s, max=s, n=1), 1)
            n += 1

        dist = js.get("distance_km")
        if isinstance(dist, (int, float)) and math.isfinite(dist):
            _insert(con, date, "DistanceWalkingRunning", "步行跑步距离", "sum", "km",
                    float(dist), dict(sum=round(float(dist), 3), n=1), 1)
            n += 1

        kcal = js.get("active_energy_kcal")
        if isinstance(kcal, (int, float)) and math.isfinite(kcal):
            _insert(con, date, "ActiveEnergyBurned", "活跃能量", "sum", "千卡",
                    float(kcal), dict(sum=round(float(kcal), 1), n=1), 1)
            n += 1

        hr = js.get("heart_rate") or []
        vals = []
        for item in hr:
            try:
                v = float(item.get("v"))
            except (ValueError, TypeError, AttributeError):
                continue
            if math.isfinite(v):
                vals.append(v)
        if vals:
            avg = sum(vals) / len(vals)
            _insert(con, date, "HeartRate", "心率", "avg", "次/分", avg,
                    dict(sum=round(sum(vals), 1), avg=round(avg, 1),
                         min=min(vals), max=max(vals), n=len(vals)), len(vals))
            n += 1

        if js.get("sleep"):
            log(f"  提示 {fname}: sleep 字段非空但尚未接入 (格式待确认)")
    return n


def main():
    dry = "--dry-run" in sys.argv[1:]
    files = fetch_latest_files()
    if not files:
        log(f"iCloud {TARGET_DIR}/ 下没有 health_*.txt")
        sys.exit(3)
    log(f"拉取到 {len(files)} 个文件: " + ", ".join(f for f, _ in files[:5]))

    con = sqlite3.connect(DB_PATH)
    with open(SCHEMA) as fh:
        con.executescript(fh.read())
    n = ingest(con, files)
    if dry:
        con.rollback()
        log(f"[dry-run] 将写入/覆盖 {n} 条 health_metric (已回滚)")
    else:
        con.commit()
        log(f"✓ 写入/覆盖 {n} 条 health_metric → {DB_PATH}")
    con.close()


if __name__ == "__main__":
    main()
