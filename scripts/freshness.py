#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
freshness.py — 更新机制的总闸: 数据是否停更 + 文字是否需要重核。

为什么需要: 接口返回200不等于有新数据(2026-10 FiscalData拍卖接口停更两个月无人发现), 所以只看"最后一个数据点的日期",
不看抓取时间; 文字层没有自动来源, 所以用"核实之后又发生了什么"决定该不该重核, 不用固定天数。

数据: DATASETS 每项 = 最后数据点取法 + 允许滞后天数 + 所属对象。超期即"停更"。
文字: 对象 verified 之后账本里又发生了属于它的事件(发行/回购场次与页面哈希除外), 或超过复核周期(REVIEW_DAYS) → 进入待核清单。
      objects_*.yaml 里 text: static 的对象只有定义与机制文字, 数字由 {{指标}} 自动填, 不进待核清单。

用法: python scripts/freshness.py           打印两国状态与待核清单
      python scripts/freshness.py --write   写 data/<国>/freshness.json (run.py构建前调用)
      python scripts/freshness.py --check   有当天新出现的停更则退出码1 (workflow最后一步, 触发GitHub失败邮件)
      python scripts/freshness.py --review  只输出待核清单JSON (核实任务的输入)
"""
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
TODAY = date.today()
REVIEW_DAYS = {"L1": 14, "L2": 14, "L3": 45, "L4": 45, "L5": 45}


AUTO_EVENTS = ("mspd-", "mts-", "tic-")   # 数据自动入库的定期发布, 文字里的数字由数据填, 不触发待核


def _end(s):
    """日期/月份/季度字符串 → 该期最后一天。"""
    s = str(s)
    m = re.fullmatch(r"(\d{4})Q([1-4])", s)
    if m: s = f"{m[1]}-{int(m[2])*3:02d}"
    if re.fullmatch(r"\d{4}-\d\d", s):
        y, mm = int(s[:4]), int(s[5:7])
        return date(y + mm // 12, mm % 12 + 1, 1) - timedelta(days=1)
    return date.fromisoformat(s[:10])


def last(key, field, floor=None):
    """series/records 列表中 field 的最大值。"""
    def f(d):
        v = [r[field] for r in d.get(key) or [] if r.get(field)]
        return max(v) if v else None
    return f


def _allot(d):
    ms = [f"{y}-{int(m):02d}" for c in (d.get("classes") or {}).values() for y, mm in c.items() for m, v in mm.items() if v is not None]
    return max(ms) if ms else None


def _tax(d):
    m = re.match(r"FY(\d{4}) (\d+)月末", d.get("as_of") or "")
    return f"{int(m[1]) + (int(m[2]) < 4)}-{int(m[2]):02d}" if m else None


# (数据集, 中文名, 最后数据点, 允许滞后天数, 所属对象)
US = [
    ("debt", "联邦债务日报", last("series", "date"), 7, ["debt_structure", "debt_stock"]),
    ("debt_limit", "限额内债务", last("series", "date"), 7, ["debt_limit"]),
    ("tga", "TGA余额", last("series", "date"), 7, ["cash_buyback"]),
    ("dts_flows", "DTS收支", last("series", "date"), 7, ["mts_progress"]),
    ("auctions", "拍卖结果", last("records", "auction_date"), 8, ["qra_cycle"]),
    ("auctions_history", "拍卖历史", last("records", "auction_date"), 14, ["qra_cycle"]),
    ("upcoming", "即将拍卖", last("records", "auction_date"), 2, ["qra_cycle", "issuance_forward"]),
    ("issuance_fwd", "月度发行前瞻(算出日)", lambda d: d.get("today"), 4, ["issuance_forward"]),
    ("issuance_fwd", "财政部拍卖日历末日(须在80天以后)", lambda d: d["calendar"]["end"] if d.get("calendar") else None, -80, ["issuance_forward"]),
    ("buybacks", "回购结果", last("records", "op_date"), 21, ["cash_buyback"]),
    ("buyback_calendar", "回购日历末日", lambda d: d.get("end"), 1, ["cash_buyback"]),
    ("qra_history", "QRFE(须含当季)", last("rows", "q"), 0, ["qra_cycle"]),
    ("gross_issuance", "月度总发行", last("tsy", "month"), 14, ["gross_issuance"]),
    ("coupon_sizes", "附息券规模", lambda d: max(d["months"]) if d.get("months") else None, 20, ["qra_cycle"]),
    ("corp_issuance", "企业债发行", last("series", "month"), 62, ["gross_issuance"]),
    ("allotments", "投资者类别配售", _allot, 45, ["auction_demand"]),
    ("mts", "MTS月度收支", last("series", "month"), 48, ["mts_progress", "annual_progress"]),
    ("mts_receipts", "MTS收入分科目", lambda d: d.get("as_of"), 48, ["annual_progress"]),
    ("mts_outlays", "MTS支出分科目", lambda d: d.get("as_of"), 48, ["annual_progress"]),
    ("mspd_structure", "MSPD存量结构", lambda d: d.get("as_of"), 45, ["structure_maturity"]),
    ("wam", "WAM", last("series", "month"), 45, ["structure_maturity"]),
    ("supply", "国库券份额", last("series", "month"), 45, ["supply_structure"]),
    ("soma", "SOMA持仓", last("series", "month"), 14, ["supply_structure", "holders"]),
    ("tic_series", "TIC国别", lambda d: max(d["months"]) if d.get("months") else None, 82, ["holders"]),
    ("z1_holders", "Z.1部门持有", lambda d: d.get("as_of"), 175, ["holders"]),
    ("avg_rates", "加权利率", last("series", "month"), 45, ["interest_cost"]),
    ("interest", "利息支出", last("series", "month"), 48, ["interest_cost"]),
    ("bill1y", "52周国库券利率", last("series", "month"), 35, ["interest_cost"]),
    ("market", "标普500与10年期", lambda d: min(d["spx"][-1][0], d["us10y"][-1][0]) if d.get("spx") and d.get("us10y") else None, 14, ["debt_limit"]),
]
JP = [
    ("jgb_yields", "国债利率", lambda d: max(d["dates"]) if d.get("dates") else None, 10, ["yields_jp"]),
    ("auctions_jp", "招标日历与结果", last("records", "date"), 0, ["auctions_jp"]),
    ("tbill_jp", "国库短期证券日历末日(须在20天以后)", last("records", "date"), -20, ["issuance_forward_jp"]),
    ("treasury_flows", "对民间收支实绩与发行见込", lambda d: None if d.get("sample") else last("series", "month")(d), 45, ["issuance_forward_jp"]),
    ("tbill_jp", "国库短期证券结果", lambda d: max([r["date"] for r in d.get("records", []) if r.get("done")] or [None]), 25, ["issuance_forward_jp"]),
    ("tax_progress", "税收累计", _tax, 68, ["tax_progress"]),
    ("holders_jp", "持有者份额", lambda d: max(d["quarters"]) if d.get("quarters") else None, 185, ["holders_jp"]),
    ("macro_jp", "日银总资产", last("boj_assets", "month"), 50, ["boj_view"]),
]
SPEC = {"us": US, "jp": JP}


def _j(p):
    try: return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError): return {}


def data_status(c):
    out = []
    old = {r["name"]: r for r in _j(ROOT / f"data/{c}/freshness.json").get("data", [])}
    for ds, name, fn, lag, objs in SPEC[c]:
        d = _j(ROOT / f"data/{c}/{ds}.json")
        try: v = fn(d)
        except Exception: v = None
        age = (TODAY - _end(v)).days if v else None
        late = v is None or age > lag
        r = {"ds": ds, "name": name, "last": v, "age": age, "max": lag, "late": late, "objs": objs}
        if late: r["since"] = old.get(name, {}).get("since") or TODAY.isoformat()
        out.append(r)
    return out


def objects(c):
    cfg = yaml.safe_load((ROOT / f"config/objects_{c}.yaml").read_text(encoding="utf-8"))
    return [(l["id"], o) for l in cfg["layers"] for o in l["objects"]]


def text_status(c):
    p = ROOT / f"data/{c}/events.jsonl"
    evs = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []
    pages = tuple(f"watch-{w['id']}-" for _, o in objects(c) for w in o.get("watch_pages", []))
    out = []
    for lid, o in objects(c):
        v = str(o.get("verified") or "2000-01-01")
        r = {"id": o["id"], "name": o["name"], "layer": lid, "verified": v, "age": (TODAY - date.fromisoformat(v)).days, "events": [], "due": False}
        if o.get("text") == "static":
            r["static"] = True; out.append(r); continue
        for e in evs:
            if e.get("owner") != o["id"] or e["status"] == "cancelled" or e["cat"] in ("发行", "回购", "税期"): continue
            if e["id"].startswith(AUTO_EVENTS): continue
            if pages and e["id"].startswith(pages): continue
            if v < e["date"] <= TODAY.isoformat():
                r["events"].append(f"{e['date'][5:]} {e['label']}")
        lim = o.get("review_days") or REVIEW_DAYS.get(lid, 45)
        r["limit"] = lim
        r["due"] = bool(r["events"]) or r["age"] > lim
        out.append(r)
    return out


def status(c):
    return {"as_of": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), "data": data_status(c), "text": text_status(c)}


def write():
    for c in SPEC:
        s = status(c)
        (ROOT / f"data/{c}/freshness.json").write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")
        late = [r for r in s["data"] if r["late"]]; due = [t for t in s["text"] if t["due"]]
        print(f"  freshness[{c}]: 数据 {len(s['data']) - len(late)}/{len(s['data'])} 正常 · 文字待核 {len(due)}")
        for r in late: print(f"    !! 停更: {r['name']} 最后 {r['last']} (已{r['age']}天, 上限{r['max']})")


def main():
    if "--write" in sys.argv: return write()
    if "--review" in sys.argv:
        q = {c: {"late_data": [r for r in data_status(c) if r["late"]], "review": [t for t in text_status(c) if t["due"]]} for c in SPEC}
        return print(json.dumps(q, ensure_ascii=False, indent=1))
    bad = []
    for c in SPEC:
        rows = _j(ROOT / f"data/{c}/freshness.json").get("data", []) if "--check" in sys.argv else data_status(c)
        for r in rows:
            if r["late"]:
                new = r.get("since") == TODAY.isoformat()
                print(f"[{c}] {'新停更' if new else '停更'} {r['name']}: 最后数据点 {r['last']}, 已{r['age']}天, 上限{r['max']}天")
                if new: bad.append(r["name"])
        if "--check" not in sys.argv:
            for t in text_status(c):
                print(f"[{c}] {'待核' if t['due'] else '  ok'} {t['name']} · 核实于{t['verified']} · {'; '.join(t['events'][:4])}")
    if "--check" in sys.argv and bad:
        print("::error::数据停更: " + "、".join(bad)); sys.exit(1)


if __name__ == "__main__":
    main()
