#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
issuance_fwd.py — 月度总发行前瞻: 国库券(T-bills) + 附息券(coupon)  → data/us/issuance_fwd.json  (daily)

口径: 私人部门(剔除SOMA等额滚续的add-on), 按交割日归月, 十亿美元。与财政部向TBAC展示的"Sources of Privately-Held Financing"同口径。
确定性分三层, 逐场标注:
  done      已拍卖/已公告规模 (TreasuryDirect)
  calendar  财政部暂定拍卖日历有日期与到期日, 规模按规则取:
            coupon = TBAC推荐融资表同月规模, 缺则取同期限同类型(新发/续发)最近一场
            bills  = 同期限最近一场规模 (持平情形)
  target    财政部按QRFE推出的季度国库券净增 (Treasury Presentation to TBAC, "Implied Change in Bills")
            → 把该季尚未公告的国库券场次同比例缩放, 使季度净增等于官方数 (融资目标情形)
没有QRFE的季度只给持平情形。
到期: 已发行逐券存量(拍卖记录加总, bills / MSPD表3, coupon) - SOMA逐券持仓(NY Fed), 加上情形内新发短券的滚动到期。
"""
import json
import re
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

import auctions_src as A

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "us"
QRA = "https://home.treasury.gov/policy-issues/financing-the-government/quarterly-refunding/most-recent-quarterly-refunding-documents"
MON = {m: i for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1)}
BILLS = ["4-Week", "6-Week", "8-Week", "13-Week", "17-Week", "26-Week", "52-Week"]
TBAC_COLS = ["2-Year", "3-Year", "5-Year", "7-Year", "10-Year", "20-Year", "30-Year", "5-Year TIPS", "10-Year TIPS", "30-Year TIPS", "2-Year FRN"]


def num(v):
    try: return float(v)
    except (TypeError, ValueError): return None


def _http(url, binary=False):
    import requests
    r = requests.get(url, timeout=60)
    r.raise_for_status()
    return r.content if binary else r.text


def _pdf_text(url):
    import io
    from pypdf import PdfReader
    return "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(_http(url, True))).pages)


def _links(html):
    ab = lambda h: h if h.startswith("http") else "https://home.treasury.gov" + h
    f = lambda pat: next((ab(m) for m in re.findall(r'href="?([^"\s>]+)"?', html) if re.search(pat, m, re.I)), None)
    return {"calendar": f(r"Tentative-?Auction-?Schedule.*\.xml"), "tbac": f(r"TBACRecommendedFinancingTable.*\.pdf"),
            "pres": f(r"TreasuryPresentationToTBAC.*\.pdf")}


def parse_calendar(x):
    g = lambda b, k: (re.search(f"<{k}>(.*?)</{k}>", b, re.S) or [None, ""])[1].strip()
    rows = []
    for b in re.findall(r"<AuctionCalendarDate>(.*?)</AuctionCalendarDate>", x, re.S):
        term = g(b, "SecurityTermWeekYear")
        if not term or not g(b, "SettlementDate"): continue
        ty = g(b, "SecurityType").title()
        k = "TIPS" if g(b, "TIPS") == "Y" else "FRN" if g(b, "FloatingRate") == "Y" else ty
        rows.append({"auction": g(b, "AuctionDate"), "settle": g(b, "SettlementDate"), "maturity": g(b, "MaturityDate"),
                     "announce": g(b, "AnnouncementDate"), "term": term, "kind": k, "reopen": g(b, "ReOpeningIndicator") == "Y"})
    meta = {"name": g(x, "AuctionCalendarName"), "start": g(x, "StartDate"), "end": g(x, "EndDate")}
    return meta, rows


def parse_tbac(t):
    """TBAC推荐融资表: {'2027-02': {'2-Year': 69, ...}}。TIPS三列按月轮换, 文本抽取丢空格, 用拍卖日历当月的TIPS期限定位, 不靠列位置。"""
    out = {}
    for m, yy, rest in re.findall(r"^([A-Z][a-z]{2})-(\d\d)((?:\s+\d+)+)\s*$", t, re.M):
        v = [int(x) for x in rest.split()]
        if len(v) != 9: continue        # 7个名义 + 1个TIPS + 1个FRN
        d = dict(zip(TBAC_COLS[:7], v[:7])); d["TIPS"], d["FRN"] = v[7], v[8]
        out[f"20{yy}-{MON[m]:02d}"] = d
    return out


def parse_pres(t):
    """Implied Bill Funding 两张表: {'2026Q4': {borrowing, net_coupon, buybacks, net_bills}}。"""
    out = {}
    pat = re.compile(r"Marketable Borrowing\s*\d?\s+([\d,]+)\s+Net Coupon Issuance\s+([\d,()-]+)\s+Assumed Buybacks\s*\d?\s+([\d,]+)\s+"
                     r"Implied Change in Bills\s+([\d,()-]+)(.*?)(January|April|July|October)\s*-\s*\w+\s+(20\d\d)", re.S)
    n = lambda s: (-1 if "(" in s or s.startswith("-") else 1) * int(re.sub(r"[^\d]", "", s))
    for b, c, bb, bills, _, mo, y in pat.findall(t):
        r = {"borrowing": n(b), "net_coupon": n(c), "buybacks": n(bb), "net_bills": n(bills)}
        assert abs(r["borrowing"] - r["net_coupon"] + r["buybacks"] - r["net_bills"]) <= 3, f"勾稽不平 {r}"
        out[f"{y}Q{(MON[mo[:3]] + 2) // 3}"] = r
    return out


def q_of(d): return f"{d[:4]}Q{(int(d[5:7]) + 2) // 3}"


def nominal_term(r):
    """续发券的期限归到原始期限: 9-Year 10-Month → 10-Year。"""
    return (r.get("original_security_term") or r.get("security_term") or "").strip()


def fetch(today=None):
    import fetch_us as F
    today = today or date.today()
    T = today.isoformat()
    links = _links(_http(QRA))
    assert links["calendar"], "最新文件页未找到拍卖日历XML"
    meta, cal = parse_calendar(_http(links["calendar"]))
    assert len(cal) > 100, f"拍卖日历只解析到{len(cal)}场"
    prev = json.loads((OUT / "issuance_fwd.json").read_text()) if (OUT / "issuance_fwd.json").exists() else {}
    tbac, pres = {}, {}
    try: tbac = parse_tbac(_pdf_text(links["tbac"]))
    except Exception as e: print(f"  !! TBAC融资表解析失败: {e}")
    if (prev.get("links") or {}).get("pres") == links["pres"] and prev.get("official"):
        pres = prev["official"]                      # 同一份PDF不重复下载
    else:
        try: pres = parse_pres(_pdf_text(links["pres"]))
        except Exception as e: print(f"  !! Treasury Presentation解析失败: {e}")
        if len(pres) < 2: print(f"  !! Implied Bill Funding 只解析到 {list(pres)}")
    # 已发生: 13个月以上的历史(含52周券的全部存量)
    recs = F.auctions_all((today - timedelta(days=760)).isoformat())
    announced = [r for r in A.td_search((today - timedelta(days=15)).isoformat(), (today + timedelta(days=45)).isoformat())
                 if r.get("offering_amt") and not r.get("total_accepted")]
    asof = json.loads(_http("https://markets.newyorkfed.org/api/soma/asofdates/latest.json"))["soma"]["asOfDates"][0]
    soma = defaultdict(float)
    for h in json.loads(_http(f"https://markets.newyorkfed.org/api/soma/tsy/get/asof/{asof}.json"))["soma"]["holdings"]:
        soma[h["cusip"]] += (num(h["parValue"]) or 0) / 1e9
    ms_date = max(r["record_date"] for r in F.api_get("/v1/debt/mspd/mspd_table_3_market", {
        "filter": f"record_date:gte:{F.ago(75)}", "fields": "record_date", "sort": "-record_date", "page[size]": 1}, max_pages=1))
    ms = F.api_get("/v1/debt/mspd/mspd_table_3_market", {"filter": f"record_date:eq:{ms_date}", "page[size]": 10000,
         "fields": "security_class1_desc,security_class2_desc,maturity_date,outstanding_amt"}, max_pages=2)
    data = compute(T, cal, meta, tbac, pres, recs, announced, soma, ms, ms_date)
    data.update({"sample": False, "links": links, "soma_as_of": asof, "official": pres, "tbac": tbac})
    F._write("issuance_fwd", data)
    print(f"  issuance_fwd: 日历{meta['name']} 至{meta['end']} · 官方季度目标{ {k: v['net_bills'] for k, v in pres.items()} } · "
          f"缩放{ {k: round(v['scale'], 3) for k, v in data['quarters'].items() if v.get('scale')} }")


def compute(T, cal, meta, tbac, pres, recs, announced, soma, ms, ms_date):
    is_bill = lambda k: k in ("Bill", "CMB")
    # ---- 1 已发生与已公告
    done = []
    for r in recs:
        tot, sm = num(r.get("total_accepted")), num(r.get("soma_accepted")) or 0
        if not (tot and r.get("issue_date")): continue
        done.append({"auction": r["auction_date"], "settle": r["issue_date"], "maturity": r.get("maturity_date"), "cusip": r.get("cusip"),
                     "term": nominal_term(r) if not is_bill(A.kind(r)) else r.get("security_term"), "kind": A.kind(r),
                     "reopen": r.get("reopening") == "Yes", "bn": (tot - sm) / 1e9, "total": tot / 1e9,
                     "offer": (num(r.get("offering_amt")) or 0) / 1e9, "tier": "done"})
    have = {(r["cusip"], r["settle"]) for r in done}
    for r in announced:
        if (r["cusip"], r["issue_date"]) in have: continue
        o = num(r["offering_amt"]) / 1e9
        done.append({"auction": r["auction_date"], "settle": r["issue_date"], "maturity": r.get("maturity_date"), "cusip": r["cusip"],
                     "term": nominal_term(r) if not is_bill(A.kind(r)) else r.get("security_term"), "kind": A.kind(r),
                     "reopen": r.get("reopening") == "Yes", "bn": o, "total": o, "offer": o, "tier": "announced"})
    done.sort(key=lambda r: (r["settle"], r["auction"]))
    # ---- 2 日历上尚未公告的场次
    seen = {(r["term"], r["settle"], "Bill" if is_bill(r["kind"]) else r["kind"]) for r in done}
    last_bill = {r["term"]: r["offer"] for r in done if r["kind"] == "Bill"}
    last_cpn = {(r["kind"], r["term"], r["reopen"]): r["offer"] for r in done if not is_bill(r["kind"])}
    fut, miss = [], []
    for c in cal:
        if c["auction"] < T: continue
        k = "Bill" if is_bill(c["kind"]) else c["kind"]
        if (c["term"], c["settle"], k) in seen: continue
        if k == "Bill":
            size, src = last_bill.get(c["term"]), "最近一场"
        else:
            row = tbac.get(c["auction"][:7]) or {}
            size = row.get(k) if k in ("TIPS", "FRN") else row.get(c["term"])
            src = "TBAC推荐表"
            if size is None:
                size, src = last_cpn.get((k, c["term"], c["reopen"])) or last_cpn.get((k, c["term"], not c["reopen"])), "同类最近一场"
        if size is None: miss.append(f"{c['auction']} {c['term']} {k}"); continue
        fut.append({**c, "kind": k, "offer": size, "bn": size, "src": src, "tier": "calendar"})
    # ---- 3 到期(私人部门)
    # 历史: 财政部公告里的"私人持有到期额", 同一到期日同一类型只计一次; 无公告的到期日用逐券存量补
    mat_hist, by_c = {}, defaultdict(lambda: [0.0, None])
    for r in recs:
        md, v = r.get("mat_date"), num(r.get("est_pub_held_mat_by_type_amt"))
        if md and v:
            mat_hist[("bill" if A.kind(r) in ("Bill", "CMB") else "cpn", md)] = v / 1e9
    for r in done:
        if is_bill(r["kind"]) and r["cusip"]:
            by_c[r["cusip"]][0] += r["total"]; by_c[r["cusip"]][1] = r["maturity"]
    bill_mat, cpn_mat = defaultdict(float), defaultdict(float)
    for c, (v, md) in by_c.items():
        if not md: continue
        if ("bill", md) in mat_hist: bill_mat[md] = mat_hist[("bill", md)]
        else: bill_mat[md] += max(v - soma.get(c, 0), 0)
    ms_mat = defaultdict(float)
    for r in ms:
        if (r.get("security_class1_desc") or "").startswith(("Bills", "Total", "Federal Fin")): continue
        v, md = num(r.get("outstanding_amt")), r.get("maturity_date")
        if v is None or md in (None, "null", ""): continue
        ms_mat[md] += max(v / 1e3 - soma.get(r.get("security_class2_desc"), 0), 0)
    roll = lambda d: next(x for x in (date.fromisoformat(d) + timedelta(days=i) for i in range(5)) if x.weekday() < 5).isoformat()
    for md, v in ms_mat.items():
        if md > ms_date: cpn_mat[roll(md)] += v
    for (k, md), v in mat_hist.items():
        if k == "cpn": cpn_mat[md] = v
    # ---- 4 两种情形
    first = min((f["settle"] for f in fut), default=T)
    horizon = meta["end"]
    def run(scale):
        gb, gm = defaultdict(float), defaultdict(float)
        for d, v in bill_mat.items(): gm[d] += v
        for r in done:
            if is_bill(r["kind"]): gb[r["settle"]] += r["bn"]
        for f in fut:
            if f["kind"] == "Bill":
                v = f["offer"] * scale.get(q_of(f["settle"]), 1.0)
                gb[f["settle"]] += v; gm[f["maturity"]] += v
        return gb, gm
    qnet = lambda gb, gm, q: sum(v for d, v in gb.items() if q_of(d) == q) - sum(v for d, v in gm.items() if q_of(d) == q)
    flat = run({})
    quarters, scale = {}, {}
    qs = sorted({q_of(f["settle"]) for f in fut} | {q_of(T)} | set(pres))
    for q in qs:
        quarters[q] = {"flat_net_bills": round(qnet(*flat, q), 0), **{f"off_{k}": v for k, v in pres.get(q, {}).items()}}
        open_n = sum(1 for f in fut if f["kind"] == "Bill" and q_of(f["settle"]) == q)
        quarters[q]["open_bill_auctions"] = open_n
        if q in pres and open_n and q_of(horizon) > q:     # 日历须覆盖整季才可倒推
            tgt, lo, hi = pres[q]["net_bills"], 0.5, 2.0
            for _ in range(50):
                mid = (lo + hi) / 2; s = {**scale, q: mid}
                lo, hi = (mid, hi) if qnet(*run(s), q) < tgt else (lo, mid)
            if 0.5 < mid < 1.99:
                scale[q] = quarters[q]["scale"] = mid
    # 目标情形: 下一季(无QRFE)沿用上一季末规模
    ks = sorted(scale)
    if ks:
        for q in qs:
            if q > ks[-1] and q not in scale: scale[q] = scale[ks[-1]]
    target = run(scale)
    # ---- 5 月表
    months = sorted({d[:7] for d in flat[0] if d[:7] >= f"{int(T[:4]) - 1}-01"} | {f["settle"][:7] for f in fut})
    months = [m for m in months if m <= horizon[:7]]
    gc = defaultdict(float)
    for r in done + fut:
        if not is_bill(r["kind"]): gc[r["settle"][:7]] += r["bn"]
    msum = lambda dct, m: round(sum(v for d, v in dct.items() if d[:7] == m), 1)
    rows = []
    last_day = lambda m: (date(int(m[:4]) + m[5:7].__eq__("12"), int(m[5:7]) % 12 + 1, 1) - timedelta(days=1)).isoformat()
    for m in months:
        if not m or (m == horizon[:7] and horizon < last_day(m)): continue     # 日历未覆盖全月的不列
        known = sum(r["bn"] for r in done if is_bill(r["kind"]) and r["settle"][:7] == m)
        fwd = any(f["settle"][:7] == m for f in fut)
        r = {"month": m, "status": "预期" if fwd else "实际", "coupon": round(gc[m], 1), "coupon_mat": msum(cpn_mat, m),
             "bills": msum(flat[0], m), "bills_mat": msum(flat[1], m), "bills_known": round(known, 1)}
        if fwd and q_of(m + "-01") in pres and scale:
            r["bills_t"], r["bills_mat_t"] = msum(target[0], m), msum(target[1], m)
        # 拍卖月口径(与Policy Statement规模表一致)
        r["coupon_auc"] = round(sum(x["bn"] for x in done + fut if not is_bill(x["kind"]) and x["auction"][:7] == m), 1)
        r["bills_auc"] = round(sum(x["bn"] for x in done + fut if is_bill(x["kind"]) and x["auction"][:7] == m), 1)
        rows.append(r)
    # ---- 6 国库券逐周: 过去8周 + 未来全部
    lo = (date.fromisoformat(T) - timedelta(days=56)).isoformat()
    wk = defaultdict(lambda: {"terms": {}, "tier": "calendar"})
    for x in done + fut:
        if not is_bill(x["kind"]) or x["settle"] < lo or x["settle"] > horizon: continue
        mon = date.fromisoformat(x["settle"]); mon = (mon - timedelta(days=mon.weekday())).isoformat()
        t = x["term"] if x["kind"] == "Bill" else "CMB"
        w = wk[mon]; w["terms"][t] = round(w["terms"].get(t, 0) + x["offer"], 1)
        if x["tier"] != "calendar": w["terms"].setdefault("_known", []).append(t)
    weeks = []
    for mon, w in sorted(wk.items()):
        known = w["terms"].pop("_known", [])
        end = (date.fromisoformat(mon) + timedelta(days=6)).isoformat()
        mt = sum(v for d, v in flat[1].items() if mon <= d <= end)
        g = sum(w["terms"].values())
        weeks.append({"week": mon, "terms": w["terms"], "known": known, "gross": round(g, 1), "mat": round(mt, 1), "net": round(g - mt, 1)})
    # ---- 7 存量核对
    chk = sum(r["total"] for r in done if is_bill(r["kind"]) and r["settle"] <= ms_date < (r["maturity"] or ""))
    quarters = {q: v for q, v in quarters.items() if q_of(horizon) > q}     # 日历未覆盖全季的不给季度合计
    return {"today": T, "calendar": meta, "calendar_rows": [{k: c[k] for k in ("auction", "settle", "maturity", "term", "kind", "reopen")} for c in cal], "months": rows, "quarters": quarters, "weeks": weeks, "first_open": first,
            "bill_sizes": {t: last_bill.get(t) for t in BILLS}, "missing_size": miss,
            "check": {"mspd_date": ms_date, "bills_from_auctions": round(chk, 1)},
            "coupons_ahead": [{k: f[k] for k in ("auction", "settle", "term", "kind", "reopen", "offer", "src")}
                              for f in fut if f["kind"] != "Bill"],
            "basis": "私人部门(剔除SOMA滚续) · 按交割日归月 · bn"}


if __name__ == "__main__":
    fetch()
