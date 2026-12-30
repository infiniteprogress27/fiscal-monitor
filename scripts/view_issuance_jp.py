#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""日本站「月度发行总量与前瞻」。数据 auctions_jp(附息国债) + tbill_jp(国库短期证券), 单位万亿日元, 按发行日归月。"""
from collections import defaultdict
from datetime import date, timedelta


# 会影响推算发行日的固定休日(公布后以财务省页面为准)
_OFF = {"12-31", "01-01", "01-02", "01-03", "02-11", "02-23", "04-29", "05-03", "05-04", "05-05", "08-11", "11-03", "11-23"}


def _next_biz(d):
    d += timedelta(days=1)
    while d.weekday() >= 5 or d.isoformat()[5:] in _OFF: d += timedelta(days=1)
    return d


def _cp_issue(d, tenor):
    """未公告的附息国债: 2年期为次月首个营业日, 其余为招标次一营业日(与已公布场次一致)。"""
    if tenor == "2年": return _next_biz((d.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(days=1))
    return _next_biz(d)


def _tb_issue(d, tenor):
    """未公告场次的发行日: 6个月期约10日、1年期约20日(遇休市顺延), 其余为下一个周一(与已公布场次一致)。"""
    n = {"6个月": 10, "1年": 20}.get(tenor)
    if n is None: return d + timedelta(days=7 - d.weekday())
    return max(_next_biz(d), _next_biz(date(d.year, d.month, n) - timedelta(days=1)))


def compute(ctx, today):
    T = today.isoformat()
    cp, tb = (ctx.get("auctions_jp") or {}).get("records") or [], (ctx.get("tbill_jp") or {}).get("records") or []
    if not cp or not tb: return None
    last = {}
    for kind, rs in (("c", cp), ("b", tb)):
        for r in sorted(rs, key=lambda r: r["date"]):
            if r.get("size_t"): last[(kind, r["tenor"])] = r["size_t"]
    M = defaultdict(lambda: {"b": 0.0, "c": 0.0, "bm": 0.0, "known": 0.0, "open": 0})
    rows = []
    for kind, rs in (("b", tb), ("c", cp)):
        for r in rs:
            d = date.fromisoformat(r["date"])
            iss = r.get("issue") or (_tb_issue(d, r["tenor"]) if kind == "b" else _cp_issue(d, r["tenor"])).isoformat()
            sz = r.get("size_t") or last.get((kind, r["tenor"]))
            if sz is None or (r["date"] < T and not r.get("size_t")): continue      # 已过未解析的场次不估
            known = bool(r.get("size_t"))
            m = M[iss[:7]]; m[kind] += sz
            if known: m["known"] += sz
            elif r["date"] >= T: m["open"] += 1
            if kind == "b" and r.get("maturity"): M[r["maturity"][:7]]["bm"] += sz
            if r["date"] >= T: rows.append((r["date"], iss, r["tenor"], "国库短期证券" if kind == "b" else "附息国债", sz, known))
    hi = max(r["date"] for r in tb)[:7]                  # 日历公布到的最后一个招标月
    lo = max(min(r["date"] for r in cp)[:7], min(r["date"] for r in tb)[:7])
    lo2 = (date.fromisoformat(lo + "-01") + timedelta(days=32)).isoformat()[:7]     # 首月不完整
    ms = [m for m in sorted(M) if lo2 <= m <= hi][-20:]
    full = min(r["date"] for r in tb)[:7]; full = f"{int(full[:4]) + 1}{full[4:]}"       # 1年期需前溯12个月, 此前到期量不完整
    for m, v in M.items(): v["net"] = v["b"] - v["bm"] if m >= full else None
    return {"months": [(m, M[m]) for m in ms], "ahead": sorted(rows), "hi": hi}


def render(bs, ctx):
    d = compute(ctx, bs.TODAY)
    if not d: return '<div class="anchor-note">数据待首跑生成</div>'
    f1, s1 = (lambda v: f"{v:,.1f}"), (lambda v: f"{v:+,.1f}")
    cur = bs.TODAY.isoformat()[:7]
    fut = [(m, v) for m, v in d["months"] if v["open"] or m > cur]
    li = ["总发行：" + "；".join(f"{int(m[5:])}月 <b>{f1(v['b'] + v['c'])}</b>（国库短期证券 {f1(v['b'])}，附息国债 {f1(v['c'])}）" for m, v in fut) + "。",
          "国库短期证券净增（发行减到期）：" + "；".join(f"{int(m[5:])}月 {s1(v['b'] - v['bm'])}" for m, v in fut) + "。"]
    h = '<div class="iss-key">' + "".join(f"<div>{x}</div>" for x in li) + "</div>"
    fl = ctx.get("treasury_flows") or {}
    act = {r["month"]: r for r in fl.get("series", [])}; ol = fl.get("outlook") or {}
    for o in ol.get("months", []):
        if o.get("detail"):
            lo, hi_ = sum(a * n for _, a, _b, n in o["detail"]), sum(b * n for _, _a, b, n in o["detail"])
            li.append(f"财务省发行见込（{ol.get('as_of', '')} 公布）：{int(o['month'][5:])}月国库短期证券 {f1(lo)}–{f1(hi_)}（" + "，".join(f"{t} {a:g}–{b:g}×{n}场" for t, a, b, n in o["detail"]) + "）。")
        elif o.get("tbill_total_t"): li.append(f"财务省发行见込（{ol.get('as_of', '')} 公布）：{int(o['month'][5:])}月国库短期证券约 {f1(o['tbill_total_t'])}。")
    h = '<div class="iss-key">' + "".join(f"<div>{x}</div>" for x in li) + "</div>"
    lab = [m[2:] for m, _ in d["months"]]; fc = [bool(v["open"]) or m > cur for m, v in d["months"]]
    h += "<h4>月度总发行 (¥T) · 深色为实际，浅色为预期</h4>" + bs.chart("ch_iss_jp", "stack", lab, [
        {"label": "国库短期证券", "data": [round(v["b"], 3) for _, v in d["months"]], "color": "blue"},
        {"label": "附息国债", "data": [round(v["c"], 3) for _, v in d["months"]], "color": "amber"}], "¥T", opts={"h": 300, "fc": fc, "unit": "T", "dec": 1})
    line = lambda m, v, e: (m, "按现有单场规模推算" if e else "实际", f"<b>{f1(v['b'] + v['c'])}</b>", f"<b>{f1(v['b'])}</b>", f1(v["c"]), f1(v["bm"]) if v["net"] is not None else "—", s1(v["net"]) if v["net"] is not None else "—", f1(v["known"]), f1(act[m]["tbill_gross"]) if m in act else "—", f1(act[m]["tbill_redeem"]) if m in act else "—", f1(act[m]["jgb_gross"]) if m in act else "—")
    h += "<h4>月表 (¥T)</h4>" + bs.table(["发行月", "依据", "#总发行", "#国库短期证券发行", "#附息国债发行", "#国库短期证券到期", "#国库短期证券净增", "#其中规模已公布", "#短期证券发行(收支实绩)", "#短期证券偿还(收支实绩)", "#1年超国债发行(收支实绩)"],
                                       [line(m, v, e) for (m, v), e in list(zip(d["months"], fc))[::-1][:10]])
    a = [(x[0], x[1], x[2], x[3], f"<b>{x[4]:,.2f}</b>" if x[5] else f'<span class="muted2">{x[4]:,.2f}</span>', "已公布" if x[5] else "最近一场规模") for x in d["ahead"]]
    h += f'<details class="dossier"><summary>未来 {len(a)} 场招标</summary>{bs.table(["招标日", "发行日", "期限", "类型", "#规模", "规模来源"], a)}</details>'
    h += ('<div class="anchor-note">口径：市场招标的价格竞争与第Ⅰ非价格竞争之和，含流动性供给招标；不含第Ⅱ非价格竞争、日银承接和零售国债。'
          f'<br>日期取自财务省入札カレンダー，提前约3个月公布，目前到 {d["hi"]}；规模约提前一周公布，未公布的按同期限最近一场列示，未公布场次的发行日为推算。'
          '<br>收支实绩取自财务省「財政資金対民間収支」，每月初公布上月数，用来核对逐场加总；其中1年超国债为全部发行收入，含个人向国债与第Ⅱ非价格竞争，因此高于附息国债招标合计；同一文件给出当月合计与次月单场区间的发行见込。'
          '<br>国库短期证券到期量由各场结果页的償還期限逐场加总。附息国债到期量没有逐场公开的机读来源，未列。</div>')
    return h


def status(bs, ctx):
    d = compute(ctx, bs.TODAY); cur = bs.TODAY.isoformat()[:7]
    if not d: return "数据待首跑"
    m, v = next((x for x in d["months"] if x[0] > cur), d["months"][-1])
    return f"{int(m[5:])}月预期总发行 <b>¥{v['b'] + v['c']:,.1f}T</b> · 国库短期证券 ¥{v['b']:,.1f}T（净增 {v['b'] - v['bm']:+,.1f}T） · 附息国债 ¥{v['c']:,.1f}T"
