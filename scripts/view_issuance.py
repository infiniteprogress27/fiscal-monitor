#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""view_issuance.py — L4「月度发行总量与前瞻」视图。数据 data/us/issuance_fwd.json, 全部文字由数据生成, 无手写数字。"""
from datetime import date


def _pick(r):
    """该月展示口径: 有融资目标情形取目标, 否则规模持平。"""
    b, bm = r.get("bills_t", r["bills"]), r.get("bills_mat_t", r["bills_mat"])
    return b, bm


def _mon(m): return f"{m[:4]}年{int(m[5:7])}月"


def render(bs, ctx):
    d = ctx.get("issuance_fwd") or {}
    rows = d.get("months") or []
    if not rows: return '<div class="anchor-note">数据待首跑生成</div>'
    f0 = lambda v: "—" if v is None else f"{v:,.0f}"
    sg = lambda v: "—" if v is None else ("0" if abs(v) < .5 else f"{v:+,.0f}")
    fut = [r for r in rows if r["status"] == "预期"]
    past = [r for r in rows if r["status"] == "实际"]
    by = {r["month"]: r for r in rows}
    ly = lambda m: by.get(f"{int(m[:4]) - 1}{m[4:]}")
    q, off = d.get("quarters") or {}, d.get("official") or {}
    T = d["today"]; cq = f"{T[:4]}Q{(int(T[5:7]) + 2) // 3}"
    h = ""
    # ---- 结论行(自动)
    li = []
    if fut:
        seg = "；".join(f"{_mon(r['month'])} <b>{f0(_pick(r)[0] + r['coupon'])}</b>（国库券 {f0(_pick(r)[0])}，附息券 {f0(r['coupon'])}）" for r in fut[:4])
        li.append(f"总发行：{seg}。")
        seg = "；".join(f"{int(r['month'][5:7])}月 {sg(_pick(r)[0] - _pick(r)[1])}" for r in fut[:4])
        li.append(f"国库券净增（发行减到期）：{seg}。")
    tga = ((ctx.get("tga") or {}).get("series") or [{}])[-1]
    hist = {r["q"]: r for r in (ctx.get("qra_history") or {}).get("rows", [])}
    pq = f"{int(cq[:4]) - 1}Q4" if cq[5] == "1" else f"{cq[:4]}Q{int(cq[5]) - 1}"
    qend = f"{pq[:4]}-{int(pq[5]) * 3:02d}"
    ser = [r for r in (ctx.get("tga") or {}).get("series") or [] if r["date"][:7] <= qend]
    for k in [x for x in sorted(off) if x >= cq and q.get(x)]:
        o, v = off[k], q[k]; sc = v.get("scale")
        if not v["open_bill_auctions"] or sc is None:
            act = v["flat_net_bills"]
            t = f"{k} 国库券净增{'已定' if not v['open_bill_auctions'] else '按现有规模'} <b>{sg(act)}</b>，按财政部季初口径推算应为 {sg(o['net_bills'])}，相差 {sg(act - o['net_bills'])}"
            if k == cq and tga.get("close") and hist.get(cq, {}).get("tga_end"):
                t += f"；TGA 在 {tga['date']} 为 {f0(tga['close'])}，季末假设为 {f0(hist[cq]['tga_end'])}"
            li.append(t + "。"); continue
        t = (f"{k} 官方口径：私人净融资 {f0(o['borrowing'])}，附息券净增 {f0(o['net_coupon'])}，回购 {f0(o['buybacks'])}，"
             f"国库券须净增 <b>{sg(o['net_bills'])}</b>。单场规模不变时只有 {sg(v['flat_net_bills'])}，要达到官方数，尚未公告的场次须平均{'上调' if sc > 1 else '下调'} {abs(sc - 1) * 100:.0f}%")
        # 期初TGA与官方假设之差直接抵减本季融资需要
        base = (tga, hist.get(cq)) if k > cq else ((ser[-1] if ser else {}), hist.get(pq))
        if base[0].get("close") and (base[1] or {}).get("tga_end"):
            ex = base[0]["close"] - base[1]["tga_end"]
            if abs(ex) >= 25:
                t += f"。期初 TGA 若比官方假设{'高' if ex > 0 else '低'} {f0(abs(ex))}（按 {base[0]['date']} 余额），国库券净增需要相应变为约 {sg(o['net_bills'] - ex)}（本站推算）"
        li.append(t + "。")
    h += '<div class="iss-key">' + "".join(f"<div>{x}</div>" for x in li) + "</div>"
    # ---- 图
    lab = [r["month"][2:] for r in rows]
    fc = [r["status"] == "预期" for r in rows]
    h += "<h4>月度总发行 (bn) · 深色为实际，浅色为预期</h4>"
    h += bs.chart("ch_iss_gross", "stack", lab,
                  [{"label": "国库券", "data": [round(_pick(r)[0], 1) for r in rows], "color": "blue"},
                   {"label": "附息券", "data": [round(r["coupon"], 1) for r in rows], "color": "amber"}], "bn",
                  opts={"h": 330, "fc": fc, "total": True})
    h += "<h4>月度净增 (发行减到期, bn) · 柱上数字为合计</h4>"
    h += bs.chart("ch_iss_net", "stack", lab,
                  [{"label": "国库券净增", "data": [round(_pick(r)[0] - _pick(r)[1], 1) for r in rows], "color": "blue"},
                   {"label": "附息券净增", "data": [round(r["coupon"] - r["coupon_mat"], 1) for r in rows], "color": "amber"}], "bn",
                  opts={"h": 300, "fc": fc, "total": True})
    # ---- 月表
    def line(r):
        b, bm = _pick(r)
        c, cm = r["coupon"], r["coupon_mat"]
        st = "实际" if r["status"] == "实际" else ("按官方融资目标推算" if "bills_t" in r else "按现有单场规模推算")
        y = ly(r["month"])
        return (r["month"], st, f"<b>{f0(b + c)}</b>", f"<b>{f0(b)}</b>", f0(c), f0(bm), f0(cm), sg(b - bm), sg(c - cm), sg(b - bm + c - cm),
                f0(r["bills"]) if r["status"] == "预期" else "", f0(r["bills_known"]) if r["status"] == "预期" else "",
                f0(y["bills"]) if y else "—", sg(y["bills"] - y["bills_mat"]) if y else "—")
    hd = ["交割月", "依据", "#总发行", "#国库券发行", "#附息券发行", "#国库券到期", "#附息券到期", "#国库券净增", "#附息券净增", "#净增合计",
          "#国库券发行(规模不变)", "#其中已公告", "#去年同月国库券发行", "#去年同月国库券净增"]
    h += "<h4>前瞻月表 (bn)</h4>" + bs.table(hd, [line(r) for r in fut])
    h += "<h4>已发生 · 近6个月 (bn)</h4>" + bs.table(hd[:10] + hd[12:], [line(r)[:10] + line(r)[12:] for r in past[-6:][::-1]])
    # ---- 逐周国库券
    terms = ["4-Week", "6-Week", "8-Week", "13-Week", "17-Week", "26-Week", "52-Week", "CMB"]
    zh = {t: t.replace("-Week", "周") for t in terms}; zh["CMB"] = "现金管理券"
    wk = d.get("weeks") or []
    def wl(w):
        cells = [("" if t not in w["terms"] else (f"<b>{f0(w['terms'][t])}</b>" if t in w["known"] else f'<span class="muted2">{f0(w["terms"][t])}</span>')) for t in terms]
        n = len([t for t in w["terms"] if t in w["known"]])
        st = "已公告" if n == len(w["terms"]) else ("部分公告" if n else "官方日程")
        return tuple([w["week"], st] + cells + [f0(w["gross"]), f0(w["mat"]), sg(w["net"])])
    cur = [w for w in wk if w["week"] >= (date.fromisoformat(T).fromordinal(date.fromisoformat(T).toordinal() - 27)).isoformat()]
    hd2 = ["交割周(周一)", "状态"] + [f"#{zh[t]}" for t in terms] + ["#发行合计", "#到期", "#净增"]
    h += "<h4>国库券逐周日程与单场规模 (bn) · 黑体为已公告，灰色为按最近一场规模列示</h4>"
    h += bs.table(hd2, [wl(w) for w in cur[:12]])
    if len(cur) > 12:
        h += f'<details class="dossier"><summary>更远各周（至 {d["calendar"]["end"]}）</summary>{bs.table(hd2, [wl(w) for w in cur[12:]])}</details>'
    # ---- 附息券未来场次
    ca = d.get("coupons_ahead") or []
    if ca:
        kz = {"TIPS": "TIPS", "FRN": "浮息券", "Note": "", "Bond": ""}
        cr = [(c["auction"], c["settle"], (c["term"].replace("-Year", "年") + " " + kz.get(c["kind"], "")).strip(), "续发" if c["reopen"] else "新发", f0(c["offer"]), c["src"]) for c in ca]
        hd3 = ["拍卖日", "交割日", "期限", "类型", "#规模", "规模来源"]
        h += f'<details class="dossier"><summary>附息券未来 {len(cr)} 场（日期取自财政部日历）</summary>{bs.table(hd3, cr)}</details>'
    L = d.get("links") or {}
    a = lambda k, n: f'<a href="{bs.esc(L[k])}" target="_blank">{n}</a>' if L.get(k) else n
    h += ('<div class="anchor-note">口径：私人部门认购，不含美联储到期滚续；按交割日归月，月末拍卖常在次月交割，所以附息券各月起伏大于拍卖月口径。当月的「实际」含已公告、尚未交割的场次。'
          f'<br>确定程度分三层：① 已公告规模，约提前一周；② {a("calendar", "财政部暂定拍卖日历")}，拍卖、交割、到期日已排到 {d["calendar"]["end"]}；'
          f'③ {a("pres", "财政部给 TBAC 的季度推算")}，只有当季和下一季的国库券净增总数。'
          '<br>「按官方融资目标推算」是本站计算：把该季尚未公告的国库券场次同比例缩放，使季度净增等于官方数。季度总数有官方依据，季内各月的分布没有。'
          f'附息券规模取 {a("tbac", "TBAC 推荐融资表")}。没有季度目标的月份只按现有单场规模列示；4月是纳税月，国库券通常净偿还，可对照去年同月。'
          f'<br>核对：用拍卖记录逐券加总的国库券存量在 {d["check"]["mspd_date"]} 为 {d["check"]["bills_from_auctions"]:,.0f}，同日 MSPD 为 '
          f'{next((f0(x["bills_bn"]) for x in (ctx.get("supply") or {}).get("series", []) if x["month"] == d["check"]["mspd_date"][:7]), "—")}。</div>')
    return h


def status(ctx):
    d = ctx.get("issuance_fwd") or {}
    fut = [r for r in d.get("months") or [] if r["status"] == "预期"]
    if not fut: return "数据待首跑"
    r = fut[0]; b, bm = _pick(r)
    return (f"{int(r['month'][5:7])}月预期总发行 <b>{b + r['coupon']:,.0f}B</b> · 国库券 {b:,.0f}B（净增 {b - bm:+,.0f}B） · 附息券 {r['coupon']:,.0f}B")
