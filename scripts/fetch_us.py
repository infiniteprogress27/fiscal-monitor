#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fetch_us.py — 定量数据抓取 (FiscalData为主)
输出 data/us/*.json, 全部金额 USD bn。
用法: python scripts/fetch_us.py [--sample]
字段候选防御: 未命中落盘 _debug_*.json 供一次校正。
"""
import json, math, re, sys, time
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "us"
BASE = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service"
TODAY = date.today()


def _write(name, payload):
    OUT.mkdir(parents=True, exist_ok=True)
    payload.setdefault("fetched_at", datetime.utcnow().isoformat() + "Z")
    (OUT / f"{name}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"  data/us/{name}.json")


def _debug(name, records):
    (OUT / f"_debug_{name}.json").write_text(
        json.dumps(records[:20], ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"  !! 字段未命中, 样本 -> _debug_{name}.json")


def _pick(rec, cands, cast=float):
    for c in cands:
        v = rec.get(c)
        if v not in (None, "", "null"):
            try:
                return cast(v)
            except (ValueError, TypeError):
                continue
    return None


def api_get(endpoint, params, max_pages=6):
    import requests
    out, page = [], 1
    while page <= max_pages:
        q = dict(params); q["page[number]"] = page; q.setdefault("page[size]", 1000)
        body = None
        for attempt in range(3):
            try:
                r = requests.get(BASE + endpoint, params=q, timeout=60)
                r.raise_for_status()
                body = r.json()
                break
            except Exception as e:
                if attempt == 2:
                    raise
                wait = 3 * (attempt + 1)
                print(f"    重试{attempt+1} {endpoint} p{page}: {e} (等{wait}s)")
                time.sleep(wait)
        out.extend(body.get("data", []))
        if page >= int(body.get("meta", {}).get("total-pages", 1)):
            break
        page += 1; time.sleep(0.5)
    return out


def auctions_all(start, fields=None, flt="", max_pages=20):
    """拍卖记录(拍卖日>=start), FiscalData历史 + TreasuryDirect补齐。各用途统一走这里, 不直接调auctions_query。
    flt: 附加FiscalData过滤; 有附加过滤时调用方对返回再自行过滤(TreasuryDirect侧不带过滤)。"""
    import auctions_src as A
    q = {"filter": f"auction_date:gte:{start}" + (f",{flt}" if flt else ""), "sort": "auction_date"}
    if fields: q["fields"] = fields
    try:
        fd = api_get("/v1/accounting/od/auctions_query", q, max_pages=max_pages)
    except Exception as e:
        print(f"    FiscalData拍卖接口失败, 只用TreasuryDirect: {e}"); fd = []
    return [r for r in A.merge(fd, start=date.fromisoformat(start)) if (r.get("auction_date") or "") >= start]


def ago(n):
    return (TODAY - timedelta(days=n)).isoformat()


# ---------------------------------------------------------------- 真实抓取

def fetch_debt():
    recs = api_get("/v2/accounting/od/debt_to_penny",
                   {"filter": f"record_date:gte:{ago(560)}", "sort": "record_date"})
    s = []
    for r in recs:
        t = _pick(r, ["tot_pub_debt_out_amt"])
        if t is None: continue
        s.append({"date": r["record_date"], "total": round(t/1e9, 1),
                  "public": round((_pick(r, ["debt_held_public_amt"]) or 0)/1e9, 1),
                  "intragov": round((_pick(r, ["intragov_hold_amt"]) or 0)/1e9, 1)})
    if not s and recs: _debug("debt", recs)
    _write("debt", {"sample": False, "series": s})


REV_MAP = {
    "individual income taxes": "rev_ind",
    "total -- individual income taxes": "rev_ind",
    "corporation income taxes": "rev_corp",
    "total -- corporation income taxes": "rev_corp",
    "total -- social insurance and retirement receipts": "rev_pay",
    "customs duties": "rev_tariff",
    "total -- excise taxes": "rev_other",
    "estate and gift taxes": "rev_other",
    "total -- miscellaneous receipts": "rev_other",
}
OUT_MAP = {
    "social security": "out_ss",
    "medicare": "out_med",
    "health": "out_mcd",
    "income security": "out_incsec",
    "national defense": "out_def",
    "net interest": "out_int",
    # 其余支出职能 → out_ndd (t9收支同表, 不可用兜底)
    "international affairs": "out_ndd", "general science": "out_ndd",
    "energy": "out_ndd", "natural resources": "out_ndd", "agriculture": "out_ndd",
    "commerce and housing": "out_ndd", "transportation": "out_ndd",
    "community and regional": "out_ndd", "education": "out_ndd",
    "veterans benefits": "out_ndd", "administration of justice": "out_ndd",
    "general government": "out_ndd", "allowances": "out_ndd",
    "undistributed offsetting": "out_ndd",
}
REV_LABEL = {"rev_ind": "个人所得税", "rev_pay": "Payroll(社保税)", "rev_corp": "企业所得税",
             "rev_tariff": "关税", "rev_other": "其他收入"}
OUT_LABEL = {"out_ss": "社会保障", "out_med": "Medicare", "out_mcd": "Health(含Medicaid)",
             "out_incsec": "收入保障", "out_def": "国防", "out_ndd": "其余职能合计",
             "out_int": "净利息"}
MONTHS_EN = {"January", "February", "March", "April", "May", "June", "July",
             "August", "September", "October", "November", "December"}

def _cls_match(cls, mapping):
    c = (cls or "").strip().lower().rstrip(":")
    for k, v in mapping.items():
        if c == k or c.startswith(k):
            return v
    return None


def _fytd(r):
    return (_pick(r, ["current_fytd_net_rcpt_amt", "current_fytd_gross_rcpt_amt",
                      "current_fytd_net_outly_amt", "current_fytd_gross_outly_amt",
                      "current_fytd_outly_amt", "current_fytd_rcpt_outly_amt"]),
            _pick(r, ["prior_fytd_net_rcpt_amt", "prior_fytd_gross_rcpt_amt",
                      "prior_fytd_net_outly_amt", "prior_fytd_gross_outly_amt",
                      "prior_fytd_outly_amt", "prior_fytd_rcpt_outly_amt"]))


def ensure_seeds():
    """锚文件缺失自动播种(生产端兜底, 不覆盖已有)。"""
    if not (OUT / "corp_issuance.json").exists():
        corp_k = [("2000-01",45),("2003-01",55),("2007-01",75),("2009-01",95),("2012-01",95),
                  ("2015-01",110),("2017-01",120),("2020-04",250),("2021-01",150),("2022-06",90),
                  ("2024-01",130),("2025-01",145),("2026-07",135)]
        def _mnum2(m): return int(m[:4])*12+int(m[5:7])
        out, prev = [], None
        for m2, v in corp_k:
            if prev:
                a, b = _mnum2(prev[0]), _mnum2(m2)
                for k in range(a, b):
                    y2, mm = divmod(k-1, 12)
                    t = (k-a)/(b-a)
                    out.append((f"{y2}-{mm+1:02d}", prev[1]+(v-prev[1])*t))
            prev = (m2, v)
        out.append(prev)
        _write("corp_issuance", {"sample": True, "series": [
            {"month": m2, "bn": round(v, 0)} for m2, v in out]})
        print("  播种: corp_issuance(SIFMA锚)")
    if not (OUT / "allotments.json").exists():
        import random as _rd
        _rd.seed(7)
        CLS = {"Investment funds": (52, 68), "Dealers and brokers": (11, 18),
               "Foreign and international": (8, 16), "SOMA": (0, 20), "Individuals": (0.1, 0.5)}
        alot = {}
        for cls, (lo, hi) in CLS.items():
            alot[cls] = {}
            for y2 in range(2010, 2027):
                drift = (y2-2010)/16
                alot[cls][str(y2)] = {str(mm): round(lo+(hi-lo)*(drift if cls == "Investment funds"
                                      else (1-drift if cls == "Dealers and brokers" else _rd.random())), 1)
                                      for mm in range(1, 13 if y2 < 2026 else 8)}
        _write("allotments", {"sample": True, "note": "Investor Class月度XLS对话转换", "classes": alot})
        print("  播种: allotments(投资者类别锚)")


def fetch_debt_limit():
    """限额内 = 公众 + 政府间 - 不计入 + 其他计入 (表IIIC无合计行)。"""
    recs = api_get("/v1/accounting/dts/debt_subject_to_limit",
                   {"filter": f"record_date:gte:{ago(400)}", "sort": "record_date"}, max_pages=6)
    byd = {}
    for r in recs:
        v = _pick(r, ["close_today_bal"])
        if v is not None:
            byd.setdefault(r["record_date"], {})[(r.get("debt_catg") or "")] = v/1e3
    s = []
    NEED = ("Debt Held by the Public", "Intragovernmental Holdings", "Debt Not Subject to Limit")
    for d in sorted(byd):
        c = byd[d]
        if all(k in c for k in NEED):
            subj = c[NEED[0]] + c[NEED[1]] - c[NEED[2]] + c.get("Other Debt Subject to Limit", 0)
            s.append({"date": d, "subj_limit": round(subj, 1)})
    if not s:
        if recs: _debug("debt_limit", recs)
        print("  !! debt_limit零命中, 保留上一版")
        return
    _write("debt_limit", {"sample": False, "series": s})


def fetch_tga():
    recs = api_get("/v1/accounting/dts/operating_cash_balance",
                   {"filter": f"record_date:gte:{ago(220)}", "sort": "record_date"})
    dedup = {}
    for r in recs:
        acct = (r.get("account_type") or "")
        if "TGA" not in acct and "Federal Reserve Account" not in acct: continue
        v = _pick(r, ["close_today_bal", "closing_balance_today", "open_today_bal"])
        if v is not None:
            dedup[r["record_date"]] = {"date": r["record_date"], "close": round(v/1e3, 1)}
    s = [dedup[k] for k in sorted(dedup)]
    if not s and recs: _debug("tga", recs)
    _write("tga", {"sample": False, "series": s})


def fetch_mts():
    """MTS表1。每份报告含上一财年与本财年逐月行, 月份行的年份由其父行(FY 20XX)决定, 不是record_date;
    同月取最新一份报告的修订值。写入前与报告自带的Year-to-Date合计核对, 不平则保留上一版。"""
    recs = api_get("/v1/accounting/mts/mts_table_1",
                   {"filter": f"record_date:gte:{ago(2950)}", "sort": "record_date"}, max_pages=8)
    fy_of = {}
    for r in recs:
        m = re.fullmatch(r"FY (\d{4})", (r.get("classification_desc") or "").strip())
        if m: fy_of[(r["record_date"], r["classification_id"])] = int(m[1])
    bym, ytd = {}, {}
    for r in recs:                                             # record_date升序, 后写覆盖先写
        fy = fy_of.get((r["record_date"], r.get("parent_id")))
        if not fy: continue
        name = (r.get("classification_desc") or "").strip()
        rcpt, outl = _pick(r, ["current_month_gross_rcpt_amt"]), _pick(r, ["current_month_gross_outly_amt"])
        dfct = _pick(r, ["current_month_dfct_sur_amt"])
        if name == "Year-to-Date":
            if dfct is not None: ytd[fy] = (r["record_date"], -dfct / 1e9)
            continue
        if name not in MONTHS_EN or rcpt is None or outl is None: continue
        mi = datetime.strptime(name, "%B").month
        bym[f"{fy - (mi >= 10)}-{mi:02d}"] = {"receipts": round(rcpt/1e9, 1), "outlays": round(outl/1e9, 1),
                                             "balance": round((-dfct if dfct is not None else rcpt-outl)/1e9, 1)}
    s = [{"month": m, **v} for m, v in sorted(bym.items())]
    if not s:
        if recs: _debug("mts", recs)
        print("  !! mts零命中, 保留上一版")
        return
    for fy, (rd, tot) in ytd.items():
        got = sum(r["balance"] for r in s if f"{fy-1}-10" <= r["month"] <= f"{fy}-09")
        assert abs(got - tot) < 3, f"MTS FY{fy}逐月合计{got:.0f}与报告合计{tot:.0f}不平"
    _write("mts", {"sample": False, "series": s, "ytd_check": {str(k): round(v[1], 1) for k, v in ytd.items()}})


def _fetch_cat(table, name, mapping, labels, rest_id=None):
    recs = api_get(f"/v1/accounting/mts/mts_table_{table}",
                   {"filter": f"record_date:gte:{ago(70)}", "sort": "-record_date"}, max_pages=3)
    latest = max((r["record_date"] for r in recs), default=None)
    agg = {}
    for r in recs:
        if r["record_date"] != latest: continue
        if (r.get("data_type_cd") or "") not in ("D", "T"): continue
        cls_low = (r.get("classification_desc") or "").lower()
        cid = _cls_match(r.get("classification_desc"), mapping)
        if cid is None and rest_id and r.get("data_type_cd") == "D" and "total" not in cls_low:
            cid = rest_id
        if cid is None: continue
        cur, py = _fytd(r)
        if cur is None: continue
        a = agg.setdefault(cid, [0.0, 0.0])
        a[0] += cur/1e9
        a[1] += (py or 0)/1e9
    rows = [{"id": cid, "cat": labels.get(cid, cid), "fytd": round(v[0], 0),
             "fytd_prior": round(v[1], 0)} for cid, v in agg.items()]
    rows.sort(key=lambda x: -x["fytd"])
    if not rows:
        if recs: _debug(name, recs)
        print(f"  !! {name}零命中, 保留上一版")
        return
    _write(name, {"sample": False, "as_of": latest[:7] if latest else None, "rows": rows})


def fetch_auctions():
    recs = auctions_all(ago(95))[::-1]
    rows = []
    for r in recs:
        off = _pick(r, ["offering_amt", "total_accepted"])
        rows.append({"auction_date": r.get("auction_date"), "type": r.get("security_type"),
                     "term": r.get("security_term"), "cusip": r.get("cusip"),
                     "offering_bn": round(off/1e9, 1) if off else None,
                     "high_yield": _pick(r, ["high_yield", "high_investment_rate", "high_discnt_rate"]),
                     "btc": _pick(r, ["bid_to_cover_ratio"]),
                     "pd_pct": _pick(r, ["primary_dealer_accepted_pct"]),
                     "indirect_pct": _pick(r, ["indirect_bidder_accepted_pct"]),
                     "tail_bp": None})   # 空置接口: 需WI snap(BBG)
    if not rows and recs: _debug("auctions", recs)
    _write("auctions", {"sample": False, "records": rows})


def fetch_upcoming():
    # FiscalData的upcoming_auctions混有2024年旧记录且自2026-10停更, 改取TreasuryDirect(已公告+已排定)
    import auctions_src as A
    recs = sorted(A.td_upcoming(), key=lambda r: r.get("auction_date") or "")
    if not recs: raise RuntimeError("TreasuryDirect upcoming为空")
    rows = [{"announce": r.get("announcemt_date") or r.get("announcement_date"),
             "auction_date": r.get("auction_date"), "issue_date": r.get("issue_date"),
             "type": A.kind(r), "term": r.get("security_term"),
             "offering_bn": round(_pick(r, ["offering_amt"])/1e9, 1) if _pick(r, ["offering_amt"]) else None}
            for r in recs]
    _write("upcoming", {"sample": False, "records": rows})


BUYBACK_ENDPOINTS = ["/v1/accounting/od/treasury_securities_buybacks_operations",
                     "/v1/accounting/od/buybacks_operations",
                     "/v1/accounting/od/tsb_operations",
                     "/v1/accounting/od/buybacks_security_details",
                     "/v1/accounting/od/buybacks"]

def fetch_buybacks():
    """逐场回购结果(近180天) + 2024年以来累计(全量求和, 不再用人工锚)。"""
    recs = []
    for ep in ["/v1/accounting/od/buybacks_operations"] + BUYBACK_ENDPOINTS:
        try:
            recs = api_get(ep, {"filter": "operation_date:gte:2024-04-01", "sort": "-operation_date"})
            if recs: print(f"  buybacks端点: {ep}"); break
        except Exception:
            continue
    seen, rows, cum = set(), [], 0.0
    lo = ago(180)
    for r in recs:
        key = (r.get("operation_date"), r.get("operation_start_time_est"), r.get("maturity_bucket"))
        if key in seen: continue
        seen.add(key)
        mx = _pick(r, ["max_par_amt_redeemed", "max_purchase_amt", "maximum_purchase_amt"])
        acc = _pick(r, ["total_par_amt_accepted", "par_amt_accepted", "total_accepted_amt"])
        off = _pick(r, ["total_par_amt_offered"])
        cum += (acc or 0) / 1e9
        if (r.get("operation_date") or "") < lo: continue
        rows.append({"op_date": r.get("operation_date"), "bucket": _bb_bucket(f"{r.get('security_type') or ''} {r.get('maturity_bucket') or ''}"),
                     "type": "现金管理" if "cash" in (r.get("operation_type") or "").lower() else "流动性支持",
                     "max_bn": round(mx/1e9, 2) if mx else None,
                     "offered_bn": round(off/1e9, 2) if off is not None else None,
                     "accepted_bn": round(acc/1e9, 2) if acc is not None else None,
                     "offer_to_max": round(off/mx, 1) if off is not None and mx else None})
    if not rows and recs: _debug("buybacks", recs)
    _write("buybacks", {"sample": False, "records": rows, "cum_bn": round(cum, 1),
                        "cum_from": min((r["operation_date"] for r in recs), default=None), "n_ops": len(seen)})


Z1_SERIES = [("货币市场基金", ["BOGZ1FL633061105Q"]), ("存款类银行机构", ["BOGZ1FL703061105Q"]), ("家庭与非营利机构(含境内对冲基金)", ["HNOTSAQ027S"]),
             ("保险公司", ["BOGZ1FL523061105Q"]), ("私人与州地方养老金", ["BOGZ1FL573061105Q", "BOGZ1FL223061143Q"])]


def fetch_z1():
    """Z.1各部门国债持有(FRED镜像, 百万→十亿)。养老金不含联邦雇员基金(其持有主要为非流通国债)。"""
    import requests, csv, io
    def ser(sid):
        r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv", params={"id": sid, "cosd": ago(900)}, timeout=60)
        r.raise_for_status()
        return {(x.get("observation_date") or x.get("DATE")): float(x[sid]) / 1000 for x in csv.DictReader(io.StringIO(r.text)) if x.get(sid) not in (None, "", ".")}
    got = [(n, [ser(i) for i in ids]) for n, ids in Z1_SERIES]
    d = min(max(x) for _, xs in got for x in xs)
    q = f"{d[:4]}Q{(int(d[5:7]) + 2) // 3}"
    ly = f"{int(d[:4]) - 1}{d[4:]}"
    rows = [{"holder": n, "bn": round(sum(x[d] for x in xs)), "yoy_bn": round(sum(x[d] - x[ly] for x in xs)) if all(ly in x for x in xs) else None} for n, xs in got]
    _write("z1_holders", {"sample": False, "as_of": q, "rows": rows, "source": "Federal Reserve Z.1 via FRED"})


def fetch_avg_rates():
    recs = api_get("/v2/accounting/od/avg_interest_rates",
                   {"filter": f"record_date:gte:{ago(3700)}", "sort": "record_date"}, max_pages=12)
    tm = [r for r in recs if "total marketable" in (r.get("security_desc") or "").lower()
          or "total marketable" in (r.get("security_type_desc") or "").lower()]
    if tm: recs = tm
    s = [{"month": r["record_date"][:7], "rate": round(_pick(r, ["avg_interest_rate_amt"]), 3)}
         for r in recs if (r.get("security_desc") or "").strip() == "Total Marketable"
         and _pick(r, ["avg_interest_rate_amt"]) is not None]
    _write("avg_rates", {"sample": False, "series": s})


def fetch_interest():
    recs = api_get("/v2/accounting/od/interest_expense",
                   {"filter": f"record_date:gte:{ago(3700)}", "sort": "record_date"}, max_pages=12)
    bym = {}
    for r in recs:
        v = _pick(r, ["month_expense_amt", "intr_exp_amt", "expense_amt"])
        if v is not None:
            bym[r["record_date"][:7]] = bym.get(r["record_date"][:7], 0) + v/1e9
    s = [{"month": m, "expense_bn": round(v, 1)} for m, v in sorted(bym.items())]
    if not s and recs: _debug("interest", recs)
    _write("interest", {"sample": False, "series": s})


def _mspd_cls(cls):
    c = (cls or "").lower()
    if "inflation" in c: return "TIPS"
    if "floating" in c: return "FRN"
    return {"bills": "Bills", "notes": "Notes", "bonds": "Bonds"}.get(c)

def fetch_mspd():
    recs = api_get("/v1/debt/mspd/mspd_table_1",
                   {"filter": f"record_date:gte:{ago(70)}", "sort": "-record_date"})
    latest = max((r["record_date"] for r in recs), default=None)
    mix = []
    for r in recs:
        if r["record_date"] != latest: continue
        if (r.get("security_type_desc") or "") != "Marketable": continue
        c2 = _mspd_cls(r.get("security_class_desc"))
        if c2:
            v = _pick(r, ["total_mil_amt"])
            if v is not None:
                mix.append({"type": c2, "out_bn": round(v/1e3, 0)})
    if not mix and recs: _debug("mspd", recs)
    wall, wam_now = [], None
    if latest:
        wall, wam_now = _mspd3_month(_mspd3({"filter": f"record_date:eq:{latest}"}), latest)
    _write("mspd_structure", {"sample": False, "as_of": latest, "mix": mix,
                              "maturity_wall": wall, "wam_months": wam_now,
                              "note": "到期墙=MSPD表3逐券剩余期限分桶"})
    _wam_history()


# MSPD表3字段校准(2026-11): 每CUSIP多行(首发+续发), outstanding_amt只在首行, 续发行为"null";
# 合计行security_class1_desc="Total Marketable"; FFB行无到期日; 逐券合计+FFB=Total Marketable。
# TIPS的outstanding_amt已含通胀调整。数据始于2001-01。
MSPD3_FIELDS = "record_date,security_class1_desc,maturity_date,outstanding_amt"
WALL_BUCKETS = [(1, "<1y"), (2, "1-2y"), (3, "2-3y"), (5, "3-5y"), (7, "5-7y"), (10, "7-10y"), (999, "10y+")]


def _mspd3(params, max_pages=2):
    q = dict(params, fields=MSPD3_FIELDS)
    q["page[size]"] = 10000
    return api_get("/v1/debt/mspd/mspd_table_3_market", q, max_pages=max_pages)


def _mspd3_month(rows, rec_date):
    """单月逐券 → (到期墙[{bucket,bn}], WAM月)。"""
    rd = date.fromisoformat(rec_date)
    sums, tot, wsum = {b: 0.0 for _, b in WALL_BUCKETS}, 0.0, 0.0
    for r in rows:
        if r.get("record_date") != rec_date: continue
        if r.get("security_class1_desc") in ("Total Marketable", "Federal Financing Bank"): continue
        v, md = r.get("outstanding_amt"), r.get("maturity_date")
        if v in (None, "null", "") or md in (None, "null", ""): continue
        v, yrs = float(v), (date.fromisoformat(md) - rd).days / 365.25
        tot += v; wsum += v * yrs * 12
        sums[next(b for lim, b in WALL_BUCKETS if yrs < lim)] += v
    if not tot:
        if rows: _debug("mspd3", rows)
        return [], None
    return [{"bucket": b, "bn": round(sums[b]/1e3, 0)} for _, b in WALL_BUCKETS], round(wsum/tot, 1)


def _wam_history():
    """WAM月度序列: 2001+由MSPD表3逐券计算, 首跑回填全史, 之后只补新月份。
    2001前保留TBAC节点插值(旧锚), 以real_from分界。"""
    p = OUT / "wam.json"
    old = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    series = {x["month"]: x["wam"] for x in old.get("series", [])}
    last = old.get("last_record") if old.get("real_from") else None
    flt = f"record_date:gt:{last}" if last else "record_date:gte:2001-01-01"
    rows = _mspd3({"filter": flt, "sort": "record_date"}, max_pages=25)
    new = 0
    for d in sorted({r["record_date"] for r in rows}):
        _, w = _mspd3_month(rows, d)
        if w is not None:
            series[d[:7]] = w; new += 1; last = d
    if not new: return
    real = sorted(m for m in series if m >= "2001-01")
    _write("wam", {"sample": False, "real_from": "2001-01", "real_to": real[-1], "last_record": last,
                   "note": "2001+ MSPD表3逐券存量加权剩余期限(不含FFB); 2001前为TBAC节点插值",
                   "series": [{"month": m, "wam": series[m]} for m in sorted(series)]})
    print(f"  wam: +{new}月, 至{real[-1]}")


def fetch_supply():
    """供给结构真实序列: MSPD月度bills/marketable + SOMA bills合并 (weekly)。"""
    recs = api_get("/v1/debt/mspd/mspd_table_1",
                   {"filter": "record_date:gte:2001-01-01", "sort": "record_date"}, max_pages=30)
    bym = {}
    for r in recs:
        ty = r.get("security_type_desc") or ""
        m = r["record_date"][:7]
        v = _pick(r, ["total_mil_amt"])
        if v is None: continue
        slot = bym.setdefault(m, {})
        tyl = ty.lower()
        if "subject to limit" in tyl and "not" not in tyl and "statutory" not in tyl:
            slot["subj_limit"] = v/1e3
        elif ty == "Total Marketable":
            slot["mkt"] = v/1e3
        elif ty == "Marketable" and (r.get("security_class_desc") or "") == "Bills":
            slot["bills"] = v/1e3
    soma = {}
    p = OUT / "soma.json"
    if p.exists():
        soma = {r["month"]: r["soma_bills"] for r in json.loads(p.read_text(encoding="utf-8")).get("series", [])}
    s = []
    for m in sorted(bym):
        b, k = bym[m].get("bills"), bym[m].get("mkt")
        if not b or not k: continue
        s.append({"month": m, "tbills_share": round(100*b/k, 1), "bills_bn": round(b, 0),
                  "soma_bills": soma.get(m)})
    if not s and recs: _debug("supply", recs)
    else: _write("supply", {"sample": False, "series": s})
    lim = {m: bym[m]["subj_limit"] for m in bym if "subj_limit" in bym[m]}
    ph = OUT / "debt_limit_history.json"
    if lim and ph.exists():
        dh = json.loads(ph.read_text(encoding="utf-8"))
        have = {r["month"] for r in dh.get("series", [])}
        added = [{"month": m, "actual": round(v, 1)} for m, v in sorted(lim.items()) if m not in have]
        if added:
            dh["series"] = sorted(dh["series"] + added, key=lambda r: r["month"])
            ph.write_text(json.dumps(dh, ensure_ascii=False), encoding="utf-8")
            print(f"  债限历史自愈: MSPD补{len(added)}个月")



def fetch_dts_flows():
    """DTS 日度存取款, 近45天按日聚合。"""
    recs = api_get("/v1/accounting/dts/deposits_withdrawals_operating_cash",
                   {"filter": f"record_date:gte:{ago(45)}", "sort": "record_date"})
    byd = {}
    for r in recs:
        tt = (r.get("transaction_type") or "").lower()
        catg = (r.get("transaction_catg") or r.get("transaction_catg_desc") or "")
        if "Public Debt" in catg:      # 剔除国债发行/赎回现金流, 得预算性流量
            continue
        v = _pick(r, ["transaction_today_amt", "today_amt"])
        if v is None: continue
        slot = byd.setdefault(r["record_date"], {"deposits": 0.0, "withdrawals": 0.0})
        if "deposit" in tt: slot["deposits"] += v/1e3
        elif "withdraw" in tt: slot["withdrawals"] += v/1e3
    s = [{"date": d, "deposits": round(v["deposits"], 1), "withdrawals": round(v["withdrawals"], 1)}
         for d, v in sorted(byd.items())]
    if not s and recs: _debug("dts_flows", recs)
    _write("dts_flows", {"sample": False, "series": s})


def fetch_debt_limit_history():
    """限额内债务月末序列2005/6+(组件透视), 之前年度总债务近似 (weekly)。"""
    recs = api_get("/v1/accounting/dts/debt_subject_to_limit",
                   {"filter": "record_date:gte:2005-06-01", "sort": "record_date"}, max_pages=60)
    byd = {}
    for r in recs:
        v = _pick(r, ["close_today_bal"])
        if v is not None:
            byd.setdefault(r["record_date"], {})[(r.get("debt_catg") or "")] = v/1e3
    bym = {}
    NEED = ("Debt Held by the Public", "Intragovernmental Holdings", "Debt Not Subject to Limit")
    for d in sorted(byd):
        c = byd[d]
        direct = next((v for k, v in c.items()
                       if "Subject to Limit" in k and "Total" in k and "Not" not in k), None)
        if direct is not None:                     # 老格式(约2022年前)有直取合计行
            bym[d[:7]] = round(direct, 1)
        elif all(k in c for k in NEED):
            bym[d[:7]] = round(c[NEED[0]] + c[NEED[1]] - c[NEED[2]]
                               + c.get("Other Debt Subject to Limit", 0), 1)
    try:
        hist = api_get("/v2/accounting/od/debt_outstanding", {"sort": "record_date"}, max_pages=2)
        for r in hist:
            y = (r.get("record_date") or "")[:4]
            v = _pick(r, ["debt_outstanding_amt"])
            if v and "1992" < y < "2006":
                bym.setdefault(f"{y}-09", round(v/1e9, 1))
    except Exception as e:
        print(f"  年度近似段失败(不阻塞): {e}")
    try:
        dtp = api_get("/v2/accounting/od/debt_to_penny",
                      {"filter": "record_date:gte:2005-06-01",
                       "fields": "record_date,tot_pub_debt_out_amt",
                       "sort": "record_date"}, max_pages=8)
        for r in dtp:
            m = (r.get("record_date") or "")[:7]
            v = _pick(r, ["tot_pub_debt_out_amt"])
            if m and v:
                bym.setdefault(m, round(v/1e9, 1))
    except Exception as e:
        print(f"  DTP近似段失败(不阻塞): {e}")
    s2 = [{"month": m, "actual": v} for m, v in sorted(bym.items())]
    if not s2:
        if recs: _debug("debt_limit_history", recs)
        return
    _write("debt_limit_history", {"sample": False, "series": s2})


def _validate_series(pts, lo, hi, min_len, name):
    """数据校验门: 长度/末值区间/新鲜度。不过即抛错, 由调用方保留旧数据。"""
    if len(pts) < min_len:
        raise ValueError(f"{name} 序列过短: {len(pts)}")
    last_d, last_v = pts[-1]
    if not (lo <= last_v <= hi):
        raise ValueError(f"{name} 末值越界: {last_v}")
    if last_d < (TODAY - timedelta(days=10)).isoformat():
        raise ValueError(f"{name} 数据陈旧: {last_d}")
    return pts


def _spx_yahoo():
    """主源: Yahoo chart接口, ^GSPC日线, 双域名重试。"""
    import requests
    ua = {"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"),
          "Accept": "application/json"}
    r = None
    param_sets = [{"range": "max", "interval": "1d"},
                  {"period1": "694224000", "period2": "9999999999", "interval": "1d"}]
    for params in param_sets:
        for host in ("query1", "query2"):
            try:
                r0 = requests.get(f"https://{host}.finance.yahoo.com/v8/finance/chart/%5EGSPC",
                                  params=params, headers=ua, timeout=90)
                r0.raise_for_status()
                ts0 = (r0.json()["chart"]["result"][0]).get("timestamp") or []
                if len(ts0) > 7000:
                    r = r0
                    break
                print(f"  yahoo {host} {list(params)[0]} 返回过短({len(ts0)}), 换参数")
            except Exception as e:
                print(f"  yahoo {host} 失败: {e}")
        if r is not None:
            break
    if r is None:
        raise ValueError("yahoo双域名双参数均失败")
    res = r.json()["chart"]["result"][0]
    ts = res["timestamp"]
    closes = res["indicators"]["quote"][0]["close"]
    out = []
    for t, c in zip(ts, closes):
        if c is None:
            continue
        d = datetime.utcfromtimestamp(t).date().isoformat()
        if d >= "1993-01-01":
            out.append([d, round(float(c), 1)])
    return out


def _spx_stooq():
    """备源: Stooq CSV (有限流与robots限制, 仅fallback)。"""
    import requests, csv, io
    r = requests.get("https://stooq.com/q/d/l/", params={"s": "^spx", "i": "d"},
                     headers={"User-Agent": "Mozilla/5.0"}, timeout=90)
    r.raise_for_status()
    out = []
    for row in csv.DictReader(io.StringIO(r.text)):
        d = row.get("Date")
        if d and d >= "1993-01-01" and row.get("Close"):
            out.append([d, round(float(row["Close"]), 1)])
    return out


# 拨款12法案: 矩阵名(与objects_us.yaml appropriations.matrix一致) → 法案标题关键词
APPROPS_BILLS = [
    ("MilCon-VA", r"Military Construction"),
    ("Defense", r"Defense Appropriations"),
    ("Labor-HHS-Ed", r"Labor, Health and Human Services"),
    ("Agriculture-FDA", r"Agriculture, Rural Development"),
    ("CJS", r"Commerce, Justice, Science"),
    ("Energy-Water", r"Energy and Water"),
    ("FSGG", r"Financial Services and General Government"),
    ("Homeland", r"Homeland Security Appropriations"),
    ("Interior-Env", r"Interior, Environment"),
    ("Leg Branch", r"Legislative Branch"),
    ("SFOPS", r"State, Foreign Operations|National Security, Department of State"),
    ("THUD", r"Transportation, Housing and Urban Development"),
]

ANNUAL_MAP = {  # classification_desc 关键词 → 科目id (首跑校验候选)
    "individual income": "rev_ind", "social insurance": "rev_pay", "corporation income": "rev_corp",
    "customs": "rev_tariff", "social security": "out_ss", "medicare": "out_med",
    "medicaid": "out_mcd", "income security": "out_incsec",
    "national defense": "out_def", "net interest": "out_int",
}

def fetch_annual():
    """年度分科目: 历年9月MTS current_fytd=全年 (weekly/due:mts)。"""
    out = {}
    latest_rows = {}
    for table, mapping, rest in ((4, REV_MAP, None), (9, OUT_MAP, None)):
        recs = api_get(f"/v1/accounting/mts/mts_table_{table}",
                       {"filter": "record_date:gte:2015-08-01", "sort": "record_date"}, max_pages=25)
        latest = max((r["record_date"] for r in recs), default=None)
        agg = {}
        for r in recs:
            if r["record_date"] == latest and (r.get("data_type_cd") or "") in ("D", "T"):
                cid2 = _cls_match(r.get("classification_desc"), mapping)
                if cid2:
                    cur2, py2 = _fytd(r)
                    if cur2 is not None:
                        a = agg.setdefault(cid2, [0.0, 0.0])
                        a[0] += cur2/1e9
                        a[1] += (py2 or 0)/1e9
        latest_rows[table] = (latest, agg)
        for r in recs:
            d = r.get("record_date") or ""
            if d[5:7] != "09": continue
            if (r.get("data_type_cd") or "") not in ("D", "T"): continue
            cls_low = (r.get("classification_desc") or "").lower()
            cid = _cls_match(r.get("classification_desc"), mapping)
            if cid is None and rest and r.get("data_type_cd") == "D" and "total" not in cls_low:
                cid = rest
            if cid is None: continue
            cur, _py = _fytd(r)
            if cur is None: continue
            fy = int(d[:4])
            out.setdefault(cid, {})[fy] = out.setdefault(cid, {}).get(fy, 0) + cur/1e9
    if not out:
        print("  !! annual无匹配, 落debug")
        try:
            recs = api_get("/v1/accounting/mts/mts_table_4",
                           {"filter": f"record_date:gte:{ago(430)}", "sort": "-record_date"}, max_pages=1)
            _debug("annual_t4", recs)
        except Exception:
            pass
        return
    years = sorted({fy for v in out.values() for fy in v})[-10:]
    _write("annual", {"sample": False, "years": years,
                      "series": {cid: [round(v.get(fy, 0), 1) or None for fy in years]
                                 for cid, v in out.items()},
                      "ngdp": []})
    for table, name, labels in ((4, "mts_receipts", REV_LABEL), (9, "mts_outlays", OUT_LABEL)):
        latest, agg = latest_rows.get(table, (None, {}))
        if agg:
            rows = [{"id": c, "cat": labels.get(c, c), "fytd": round(v[0], 0),
                     "fytd_prior": round(v[1], 0)} for c, v in agg.items()]
            rows.sort(key=lambda x: -x["fytd"])
            _write(name, {"sample": False, "as_of": latest[:7] if latest else None, "rows": rows})


APPROPS_STAGES = [  # (列名, 动作文本正则) — 首跑校验候选, 校准后写结论
    ("House Cmte", r"House Committee on Appropriations|Placed on the Union Calendar"),
    ("House Floor", r"Passed/agreed to in House|On passage Passed"),
    ("Senate Cmte", r"Committee on Appropriations\. (Original measure )?[Rr]eported"),
    ("Senate Floor", r"Passed/agreed to in Senate|Passed Senate"),
    ("Law", r"Became Public Law"),
]


def fetch_approps_status():
    """拨款12法案进度: congress.gov API (CRS状态表封锁机房与自动化请求, 2026-11弃用)。
    发现=众参拨款委员会(hsap00/ssap00)名下本届法案, 标题匹配"Appropriations Act, <FY>";
    阶段=逐案actions文本匹配APPROPS_STAGES, 取每阶段最早日期。需CONGRESS_API_KEY (daily/weekly)。"""
    import os, requests
    key = os.environ.get("CONGRESS_API_KEY")
    if not key:
        print("  approps_status: 无CONGRESS_API_KEY, 跳过(保留上次)")
        return
    api = "https://api.congress.gov/v3"

    def get(path, **params):
        r = requests.get(api + path, params=dict(params, api_key=key, format="json"), timeout=60)
        r.raise_for_status(); return r.json()

    today = date.today()
    cur_fy = today.year + (1 if today.month >= 10 else 0)
    congress = (today.year - 1789) // 2 + 1
    old = json.loads((OUT / "approps_status.json").read_text(encoding="utf-8")) \
        if (OUT / "approps_status.json").exists() else {}
    titles = dict(old.get("titles") or {})   # ref → 标题缓存, 避免重复查询
    cands, raw = set(), []
    for chamber, code in (("house", "hsap00"), ("senate", "ssap00")):
        off, n0 = 0, len(cands)
        while off < 5000:
            d = get(f"/committee/{chamber}/{code}/bills", limit=250, offset=off,
                    fromDateTime=f"{cur_fy-2}-01-01T00:00:00Z")
            bl = (d.get("committee-bills") or {}).get("bills") or []
            raw += bl[:20] if off == 0 else []
            for b in bl:   # 字段名不稳(billType/type, billNumber/number), 以url为准: .../bill/119/hr/9105
                mu = re.search(r"/bill/(\d+)/([a-z]+)/(\d+)", (b.get("url") or "").lower())
                if mu and mu.group(1) == str(congress):
                    cands.add(f"{mu.group(1)}-{mu.group(2)}-{mu.group(3)}")
            if len(bl) < 250: break
            off += 250
        print(f"    {code}: 扫描{off + len(bl)}条, 本届候选+{len(cands) - n0}")
    for ref in sorted(cands - set(titles)):
        c, t, n = ref.split("-")
        try:
            titles[ref] = ((get(f"/bill/{c}/{t}/{n}").get("bill") or {}).get("title") or "")
        except Exception as e:
            print(f"    {ref} 标题失败: {e}")
        time.sleep(0.2)
    rows, actions_dbg = [], {}
    for ref, title in sorted(titles.items()):
        # 简称"...Appropriations Act, 2027"; 未定简称时为正式标题"Making appropriations for ... fiscal year ending September 30, 2027"
        m = re.search(r"Appropriations Act, (20\d\d)", title) or \
            re.search(r"^Making appropriations .*fiscal year ending September 30, (20\d\d)", title)
        if not m or int(m.group(1)) not in (cur_fy, cur_fy + 1): continue
        name = next((nm for nm, pat in APPROPS_BILLS if re.search(pat, title, re.I)), None)
        if name is None:
            name = "其他: " + title[:60]
        c, t, n = ref.split("-")
        try:
            acts = (get(f"/bill/{c}/{t}/{n}/actions", limit=250).get("actions") or [])
        except Exception as e:
            print(f"    {ref} actions失败: {e}"); acts = []
        stages = {}
        for col, pat in APPROPS_STAGES:
            ds = sorted(a.get("actionDate") for a in acts if a.get("actionDate") and re.search(pat, a.get("text") or ""))
            if ds: stages[col] = ds[0]
        if not stages:
            actions_dbg[ref] = [{"date": a.get("actionDate"), "type": a.get("type"), "text": (a.get("text") or "")[:200]} for a in acts[:40]]
        last = next((col for col, _ in reversed(APPROPS_STAGES) if col in stages), None)
        rows.append({"bill": name, "fy": int(m.group(1)), "refs": [ref], "title": title,
                     "stages": stages, "latest_col": last, "latest_val": stages.get(last) if last else None})
        time.sleep(0.2)
    if not rows:
        _debug("approps_status", raw)
        print("  !! approps_status: 未匹配到拨款法案, 委员会法案样本已落debug")
        return
    if actions_dbg:
        _debug("approps_actions", [{"ref": k, "actions": v} for k, v in actions_dbg.items()])
    _write("approps_status", {"sample": False, "source": "congress.gov API",
                              "header": ["Bill"] + [c for c, _ in APPROPS_STAGES],
                              "rows": rows, "titles": titles})
    print(f"  approps_status: {len(rows)}个法案 (FY{cur_fy}/{cur_fy+1})")


LOCAL_SERIES = {  # FRED/NIPA候选id, 首个命中生效
    "fed_rev": ["FGRECPT"], "fed_exp": ["FGEXPND"],
    "sl_rev": ["W077RC1Q027SBEA"], "sl_exp": ["W079RCQ027SBEA", "SLEXPND"],
    "grants": ["FGSL"],
}

def _fred_annual(sid):
    import requests, csv, io
    r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv",
                     params={"id": sid}, timeout=60)
    r.raise_for_status()
    byy = {}
    for row in csv.DictReader(io.StringIO(r.text)):
        d = row.get("DATE") or row.get("observation_date")
        v = row.get(sid)
        if d and v and v != ".":
            byy.setdefault(int(d[:4]), []).append(float(v))
    return {y: round(sum(vs)/len(vs), 0) for y, vs in byy.items()}


QTAX_MAP = {"T01": "t_prop", "T09": "t_sales", "T40": "t_ind", "T41": "t_corp"}

def _fetch_qtax():
    """Census QTAX: 需CENSUS_API_KEY(免费); 大写字段+for=us:*为官方规范。"""
    import requests, os
    key = os.environ.get("CENSUS_API_KEY", "")
    if not key:
        print("  QTAX跳过: 未配置CENSUS_API_KEY(Secrets添加后自动启用)")
        return {}
    r = requests.get("https://api.census.gov/data/timeseries/eits/qtax",
                     params={"get": "CELL_VALUE,DATA_TYPE_CODE,CATEGORY_CODE",
                             "for": "us:*", "time": "from 2014", "key": key},
                     timeout=60, allow_redirects=False)
    if r.is_redirect:  # Census对缺/错/未激活key不报4xx, 而是302到说明页
        raise RuntimeError(f"Census拒绝key -> {r.headers.get('Location')} (新key需先点邮件里的激活链接)")
    r.raise_for_status()
    rows = r.json()
    hdr = [h.lower() for h in rows[0]]
    ci = {k: hdr.index(k) for k in ("cell_value", "data_type_code", "category_code", "time")}
    cats = {row[ci["category_code"]] for row in rows[1:] if row[ci["data_type_code"]] in QTAX_MAP}
    if any(c.endswith("1") for c in cats):
        use = {c for c in cats if c.endswith("1")}
    elif any(c.endswith("2") for c in cats) and any(c.endswith("3") for c in cats):
        use = {c for c in cats if c.endswith("2") or c.endswith("3")}
    else:
        use = set(sorted(cats)[:1])
    byy = {}
    for row in rows[1:]:
        dt = row[ci["data_type_code"]]
        if dt not in QTAX_MAP: continue
        if (row[ci["category_code"]] or "") not in use: continue
        t = row[ci["time"]]
        try:
            y, v = int(t[:4]), float(row[ci["cell_value"]])
        except (ValueError, TypeError):
            continue
        byy.setdefault(QTAX_MAP[dt], {}).setdefault(y, []).append(v)
    out = {}
    for k, ys in byy.items():
        ann = {}
        for y, vs in ys.items():
            if len(vs) < 3: continue
            s = sum(vs)/1e3
            ann[y] = round(s/4 if s > 1800 else s, 0)
        if len(ann) >= 6:
            out[k] = ann
    if not out and len(rows) > 1:
        _debug("qtax", [dict(zip(rows[0], r2)) for r2 in rows[1:40]])
        print("  !! QTAX解析为空, 样本落debug")
    return out


def fetch_local():
    """央地收支: NIPA总量五序列 + QTAX税种分项 + NGDP (weekly)。"""
    series, src = {}, {}
    for key, cands in LOCAL_SERIES.items():
        for sid in cands:
            try:
                d = _fred_annual(sid)
                if len(d) >= 8:
                    series[key], src[key] = d, sid
                    break
            except Exception as e:
                print(f"  local {sid} 失败: {e}")
    if len(series) < 3:
        print("  !! local序列不足, 保留上一版")
        return
    ngdp = {}
    try:
        ngdp = _fred_annual("GDP")
    except Exception:
        pass
    try:
        qt = _fetch_qtax()
        for k, d in qt.items():
            series[k], src[k] = d, "QTAX"
    except Exception as e:
        print(f"  QTAX失败(分项保留上一版): {e}")
        try:
            import requests
            r = requests.get("https://api.census.gov/data/timeseries/eits/qtax",
                             params={"get": "cell_value,data_type_code,category_code", "time": "2024"},
                             timeout=60)
            _debug("qtax", r.json()[:20])
        except Exception:
            pass
    years = sorted(set.union(*[set(v) for v in series.values()]))
    years = [y for y in years if y >= 2015][-11:]
    _write("local_fiscal", {"sample": False, "src": src, "years": years,
                            "series": {k: [v.get(y) for y in years] for k, v in series.items()},
                            "ngdp": [ngdp.get(y) for y in years]})


TIC_COUNTRIES = ["Japan", "China, Mainland", "United Kingdom", "Belgium", "Luxembourg",
                 "Cayman Islands", "Canada", "France", "Ireland", "Switzerland", "Taiwan",
                 "Hong Kong", "Singapore", "India", "Brazil", "Korea, South", "Norway",
                 "Saudi Arabia", "United Arab Emirates", "Mexico"]

def fetch_tic():
    """TIC MFH: 白名单国别×近13个月矩阵; 解析后并入tic_series累积档 (weekly)。"""
    import requests
    r = requests.get("https://ticdata.treasury.gov/resource-center/data-chart-center/tic/Documents/mfh.txt",
                     headers={"User-Agent": "Mozilla/5.0"}, timeout=60)
    r.raise_for_status()
    lines = r.text.splitlines()
    # 表头月份行: 含多个形如 Jun May Apr ... 或日期; MFH列序=最新在左
    import re as _re
    MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
              "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
    header_months = []
    for ln in lines[:30]:
        toks = ln.split()
        cand = []
        yr = None
        for t in toks:
            tl = t.strip(".").lower()
            if tl[:3] in MONTHS and len(tl) <= 4:
                cand.append(MONTHS[tl[:3]])
            elif _re.fullmatch(r"20\d\d", tl):
                yr = int(tl)
        if len(cand) >= 10:
            header_months = cand
            hdr_year = yr
            break
    rows, total = {}, None
    wl_low = {c.lower(): c for c in TIC_COUNTRIES}
    for ln in lines:
        parts = ln.split()
        if not parts: continue
        idx = next((i for i, p in enumerate(parts)
                    if p.replace(",", "").replace(".", "").replace("-", "").isdigit() and i > 0), None)
        if idx is None: continue
        name = " ".join(parts[:idx]).strip().rstrip(".,")
        vals = []
        for p in parts[idx:]:
            try: vals.append(float(p.replace(",", "")))
            except ValueError: break
        if not vals: continue
        if name.lower().startswith("grand total"):
            total = vals
        elif name.lower() in wl_low:
            rows[wl_low[name.lower()]] = vals
    if not rows:
        (OUT / "_debug_tic.txt").write_text(r.text[:8000], encoding="utf-8")
        print("  !! TIC解析为空, 原文落盘")
        return
    # 月份序列: 最新在左; 用表头月份数+当年推月字符串(跨年递减)
    n = max(len(v) for v in rows.values())
    from datetime import date
    ms = []
    y, mo = None, None
    if header_months and hdr_year:
        y, mo = hdr_year, header_months[0]
    else:
        t0 = date.today(); y, mo = t0.year, t0.month - 2 or 12
    for i in range(n):
        ms.append(f"{y}-{mo:02d}")
        mo -= 1
        if mo == 0: mo, y = 12, y - 1
    # 现值表(卡片用)
    latest_rows = sorted([{"name": k, "bn": v[0]} for k, v in rows.items()], key=lambda x: -x["bn"])
    _write("tic_holders", {"sample": False, "foreign_total": total[0] if total else None,
                           "top": latest_rows[:12]})
    # 累积档合并: 先把档案规范化为字典(兼容列表格式), 再并入当前13个月
    p = OUT / "tic_series.json"
    arch = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    am = arch.get("months") or []
    sd, td = {}, {}
    for c, v in (arch.get("series") or {}).items():
        if isinstance(v, dict): sd[c] = dict(v)
        elif isinstance(v, list): sd[c] = {am[j]: v[j] for j in range(min(len(am), len(v))) if v[j] is not None}
    tv = arch.get("total")
    if isinstance(tv, dict): td = dict(tv)
    elif isinstance(tv, list): td = {am[j]: tv[j] for j in range(min(len(am), len(tv))) if tv[j] is not None}
    for i, m2 in enumerate(ms):
        for c, v in rows.items():
            if i < len(v): sd.setdefault(c, {})[m2] = v[i]
        if total and i < len(total): td[m2] = total[i]
    allm = sorted({m3 for d in sd.values() for m3 in d} | set(td))
    _write("tic_series", {"sample": False if sd else arch.get("sample", True), "months": allm,
                          "series": {c: [d.get(m3) for m3 in allm] for c, d in sd.items()},
                          "total": [td.get(m3) for m3 in allm]})


def _parse_tic_table(text):
    import re as _re
    MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
              "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
    wl_low = {c.lower(): c for c in TIC_COUNTRIES}
    out, tot, cur_ms = {}, {}, []
    for ln in text.splitlines():
        toks = ln.split()
        if not toks: continue
        mcand, years = [], []
        for t in toks:
            tl = t.strip(".,").lower()
            if tl[:3] in MONTHS and len(tl) <= 5:
                mcand.append(MONTHS[tl[:3]])
            m2 = _re.fullmatch(r"(20\d\d)", tl)
            if m2: years.append(int(m2.group(1)))
        if len(mcand) >= 6:
            if not years:
                cur_pending = mcand      # 月行与年行分离的表式: 暂存
                continue
            yr = years[0]
            cur_ms, y, prev = [], yr, None
            for mm in mcand:
                if prev is not None and mm > prev:
                    y -= 1
                cur_ms.append(f"{y}-{mm:02d}")
                prev = mm
            continue
        if len(years) >= 6 and 'cur_pending' in dir():
            pass
        # 纯年份行(承接上一月份行)
        if len(years) >= 6 and len(mcand) == 0 and 'cur_pending' in locals() and cur_pending:
            cur_ms = [f"{y2}-{mm:02d}" for y2, mm in zip(years, cur_pending)]
            cur_pending = []
            continue
        if not cur_ms: continue
        idx = next((i for i, p in enumerate(toks)
                    if p.replace(",", "").replace(".", "").replace("-", "").isdigit() and i > 0), None)
        if idx is None: continue
        name = " ".join(toks[:idx]).strip().rstrip(".,")
        vals = []
        for p in toks[idx:]:
            try: vals.append(float(p.replace(",", "")))
            except ValueError: break
        if not vals: continue
        nl = name.lower()
        if nl.startswith("grand total"):
            for m3, v in zip(cur_ms, vals): tot[m3] = v
        elif nl in wl_low:
            d = out.setdefault(wl_low[nl], {})
            for m3, v in zip(cur_ms, vals): d[m3] = v
    return out, tot


def fetch_tic_history():
    """mfhhis历史文件回填 (runner侧; 档案已厚则跳过)。"""
    import requests
    p = OUT / "tic_series.json"
    arch = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    if not arch.get("sample") and len(arch.get("months", [])) > 120:
        return
    merged, mtot, hit = {}, {}, 0
    for i in range(1, 6):
        try:
            r = requests.get(f"https://ticdata.treasury.gov/resource-center/data-chart-center/tic/Documents/mfhhis0{i}.txt",
                             headers={"User-Agent": "Mozilla/5.0"}, timeout=60)
            if r.status_code != 200: continue
            out, tot = _parse_tic_table(r.text)
            for c, d in out.items():
                merged.setdefault(c, {}).update(d)
            mtot.update(tot)
            if out: hit += 1
        except Exception as e:
            print(f"  mfhhis0{i} 失败: {e}")
    if not merged:
        print("  !! TIC历史回填零命中")
        return
    allm = sorted({m3 for d in merged.values() for m3 in d} | set(mtot))
    _write("tic_series", {"sample": False, "months": allm,
                          "series": {c: [d.get(m3) for m3 in allm] for c, d in merged.items()},
                          "total": [mtot.get(m3) for m3 in allm]})
    print(f"  TIC历史回填: {hit}个文件, {len(allm)}个月")


# Investor Class XLS字段校准(2026-11): 页面链接无引号 href=/system/files/276/<日期>-IC-Coupons.xls;
# 表头在第4行, 列=Issue date(Excel序列日)|Security type|Coupon|Cusip|Maturity|Total issue|SOMA|Depository|
# Individuals|Dealers|Pension+Ins|Investment funds|Foreign|Other, 单位$bn; 末行为脚注。
ALLOT_COLS = {"SOMA": 6, "Individuals": 8, "Dealers and brokers": 9,
              "Investment funds": 11, "Foreign and international": 12}


def fetch_allotments():
    """Treasury Investor Class Auction Allotments(coupon, 2009-10+): 按发行月汇总各类别占总发行% (weekly)。"""
    import requests, xlrd
    page = requests.get("https://home.treasury.gov/data/investor-class-auction-allotments", timeout=60)
    page.raise_for_status()
    m = re.search(r'href="?([^\s">]+IC-Coupons\.xlsx?)', page.text)
    if not m:
        (OUT / "_debug_allotments.html").write_text(page.text[:20000], encoding="utf-8")
        print("  !! allotments: 页面未找到Coupons XLS链接, 样本已落盘"); return
    url = m.group(1) if m.group(1).startswith("http") else "https://home.treasury.gov" + m.group(1)
    r = requests.get(url, timeout=90); r.raise_for_status()
    wb = xlrd.open_workbook(file_contents=r.content)
    ws = wb.sheet_by_index(0)
    agg = {}   # (年,月) → [总发行, {类别: 金额}]
    for i in range(ws.nrows):
        row = ws.row_values(i)
        if not isinstance(row[0], float) or not isinstance(row[5], float) or row[5] <= 0: continue
        d = xlrd.xldate_as_datetime(row[0], wb.datemode)
        a = agg.setdefault((d.year, d.month), [0.0, {c: 0.0 for c in ALLOT_COLS}])
        a[0] += row[5]
        for c, j in ALLOT_COLS.items():
            if isinstance(row[j], float): a[1][c] += row[j]
    if not agg:
        _debug("allotments", [ws.row_values(i) for i in range(min(ws.nrows, 20))]); return
    classes = {c: {} for c in ALLOT_COLS}
    for (y, mm), (tot, amt) in sorted(agg.items()):
        for c in ALLOT_COLS:
            classes[c].setdefault(str(y), {})[str(mm)] = round(100 * amt[c] / tot, 1)
    last = max(agg)
    _write("allotments", {"sample": False, "source": url.rsplit("/", 1)[-1],
                          "as_of": f"{last[0]}-{last[1]:02d}",
                          "note": "coupon全品种(名义/TIPS/FRN)按发行月, 各类别配售额/总发行额(含SOMA)",
                          "classes": classes})
    print(f"  allotments: {len(agg)}个月, 至{last[0]}-{last[1]:02d}")


def fetch_corp():
    """SIFMA公司债发行: xls下载需填表(无法自动), 改读统计页正文"YTD <年> ... Issuance (through <月>) $X billion",
    每月记一次YTD, 相邻月相减=当月发行, 覆盖到series (weekly)。历史由load_corp_xlsx(用户提供xls)回填。"""
    import requests, html as _html
    r = requests.get("https://www.sifma.org/research/statistics/us-corporate-bonds-statistics/", timeout=60)
    r.raise_for_status()
    txt = re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", r.text)))
    m = re.search(r"YTD (20\d\d) statistics include: Issuance \(through (\w+)\) \$([\d,\.]+) billion", txt)
    if not m:
        (OUT / "_debug_corp.html").write_text(r.text[:20000], encoding="utf-8")
        print("  !! corp: 统计页未找到YTD发行额, 样本已落盘"); return
    mon = datetime.strptime(m.group(2)[:3], "%b").month
    ym, ytd = f"{m.group(1)}-{mon:02d}", float(m.group(3).replace(",", ""))
    p = OUT / "corp_issuance.json"
    d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"series": []}
    d.pop("fetched_at", None)
    obs = dict(d.get("ytd_obs") or {}); obs[ym] = ytd
    series = {x["month"]: x["bn"] for x in d.get("series", [])}
    real = set(d.get("real_months") or [])
    for k, v in obs.items():
        y, mm = int(k[:4]), int(k[5:])
        prev = None if mm == 1 else obs.get(f"{y}-{mm-1:02d}")
        if mm == 1: series[k] = v; real.add(k)
        elif prev is not None: series[k] = round(v - prev, 1); real.add(k)
    _write("corp_issuance", dict(d, sample=d.get("sample", True) and not real, ytd_obs=obs,
                                 real_months=sorted(real),
                                 note="real_months=SIFMA统计页YTD差分; 其余月份为旧锚(待xls回填)",
                                 series=[{"month": k, "bn": series[k]} for k in sorted(series)]))
    print(f"  corp: YTD {ym} ${ytd}B, 真实月{len(real)}个")


QRA_ARCH = "https://home.treasury.gov/policy-issues/financing-the-government/quarterly-refunding/"
QRA_DOC_PAGES = {"qrfe": "quarterly-refunding-archives/quarterly-refunding-financing-estimates-by-calendar-year",
                 "statement": "quarterly-refunding-archives/official-remarks-on-quarterly-refunding-by-calendar-year",
                 "tbac": "quarterly-refunding-archives/treasury-borrowing-advisory-committee-discussion-charts-by-calendar-year"}
QRA_RECENT = {"qrfe": r"^Financing Estimates", "statement": r"^Policy Statement", "tbac": r"^Archives$"}


def _qra_abs(href):
    import html as _html
    href = _html.unescape(href)
    return href if href.startswith("http") else "https://home.treasury.gov" + href


def _bb_bucket(name):
    """'Nominal Coupons 20Y to 30Y' -> '名义券 20-30y'; 'TIPS 1Y to 10Y' -> 'TIPS 1-10y'。"""
    n = re.sub(r"(\d+)(Y|Mo)\s+to\s+(\d+)Y", lambda m: f"{m.group(1)}{'Mo' if m.group(2) == 'Mo' else ''}-{m.group(3)}y", name)
    return n.replace("Nominal Coupons", "名义券").strip()


def fetch_buyback_calendar():
    """财政部本季暂定回购日历(XML, QRA当天随文件发布) → buyback_calendar.json (daily)。两计划额度/期限篮/场次全由此计算。"""
    import requests
    t = requests.get(QRA_ARCH + "most-recent-quarterly-refunding-documents", timeout=60).text
    m = re.search(r'href="?([^"\s>]*Tentative-Buyback-Schedule[^"\s>]*\.xml)"?', t, re.I)
    if not m:
        raise RuntimeError("最新文件页未找到 Tentative Buyback Schedule XML")
    url = _qra_abs(m.group(1))
    x = requests.get(url, timeout=60).text
    g = lambda b, k: (re.search(f"<{k}>(.*?)</{k}>", b, re.S) or [None, None])[1]
    ops = []
    for b in re.findall(r"<BuybackCalendarDate>(.*?)</BuybackCalendarDate>", x, re.S):
        typ = g(b, "OperationType") or ""
        ops.append({"date": g(b, "OperationDate"), "announce": g(b, "AnnouncementDate"), "settle": g(b, "SettlementDate"),
                    "type": "现金管理" if "cash" in typ.lower() else "流动性支持",
                    "bucket": _bb_bucket(g(b, "PurchaseBucketName") or ""),
                    "max_bn": round(int(g(b, "MaximumPurchaseAmountDollars") or 0) / 1e9, 3)})
    if len(ops) < 5:
        raise RuntimeError(f"回购日历只解析到 {len(ops)} 场")
    ops.sort(key=lambda o: o["date"])
    _write("buyback_calendar", {"sample": False, "name": g(x, "BuybackCalendarName"), "start": g(x, "StartDate"),
                                "end": g(x, "EndDate"), "url": url, "ops": ops})
    print(f"  buyback_calendar: {g(x, 'BuybackCalendarName')} · {len(ops)}场 · "
          + " / ".join(f"{t} {sum(o['max_bn'] for o in ops if o['type'] == t):g}bn" for t in ("流动性支持", "现金管理")))


def fetch_qra_docs():
    """QRA历史文件链接: 三个按年存档页(表格单元headers=年份, 文本"Nth Quarter") + 最新文件页补当季 (daily)。
    季度标签=财政部存档口径(refunding所在日历季: 2月=Q1, 5月=Q2, 8月=Q3, 11月=Q4)。"""
    import requests, html as _html
    docs = {}
    for kind, path in QRA_DOC_PAGES.items():
        t = requests.get(QRA_ARCH + path, timeout=60).text
        n = 0
        for m in re.finditer(r'<t[hd][^>]*headers="?((?:19|20)\d\d)"?[^>]*>(.*?)</t[hd]>', t, re.S):
            a = re.search(r'href="?([^\s">]+)"?', m.group(2))
            q = re.search(r"([1-4])(?:st|nd|rd|th)\s*Quarter", re.sub(r"<[^>]+>|\u200b", "", _html.unescape(m.group(2))))
            if a and q:
                docs.setdefault(f"{m.group(1)}Q{q.group(1)}", {}).setdefault(kind, _qra_abs(a.group(1))); n += 1
        if n < 50:
            raise RuntimeError(f"QRA存档{kind}只解析到{n}条, 页面结构可能变了")
    t = requests.get(QRA_ARCH + "most-recent-quarterly-refunding-documents", timeout=60).text
    for m in re.finditer(r'<a [^>]*href="?([^\s">]+)"?[^>]*>(.*?)</a>', t, re.S):
        txt = re.sub(r"<[^>]+>|\u200b|\s+", " ", _html.unescape(m.group(2))).strip()
        for kind, pat in QRA_RECENT.items():
            if not re.search(pat, txt): continue
            yq = re.search(r"((?:19|20)\d\d) - ([1-4])(?:st|nd|rd|th) Quarter", txt) or \
                 re.search(r"Q([1-4])((?:19|20)\d\d)", m.group(1))
            if not yq: continue
            key = f"{yq.group(1)}Q{yq.group(2)}" if len(yq.group(1)) == 4 else f"{yq.group(2)}Q{yq.group(1)}"
            docs.setdefault(key, {})[kind] = _qra_abs(m.group(1))
    _write("qra_docs", {"sample": False, "quarters": dict(sorted(docs.items(), reverse=True))})
    print(f"  qra_docs: {len(docs)}季, 最新{max(docs)}")


FED_CORP = ["https://www.federalreserve.gov/data/corpsecure/",
            "https://www.federalreserve.gov/econresdata/releases/corpsecure/"]


def _fed_corp_parse(raw):
    """美联储Table 1.46: 表头=若干年度+8个月度列; 取第2行Bonds(百万美元)的月度列 -> {YYYY-MM: bn}。"""
    import html as _html
    t = re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", raw)))
    i, j = t.find("Type of issue or issuer, or use"), t.find("All issues, new and refunding")
    k, e = t.find("Bonds", j), t.find("By type of offering", j)
    assert -1 not in (i, j, k, e), "Table 1.46结构变了"
    cols = re.findall(r"(?:([A-Z][a-z]{2}) )?(\b(?:19|20)\d\d\b)", t[i:j])
    nums = [float(x.replace(",", "")) for x in re.findall(r"\d[\d,]*", t[k:e])][-len(cols):]
    assert len(nums) == len(cols), f"Bonds行列数不符 {len(nums)}/{len(cols)}"
    out = {}
    for (mon, yr), v in zip(cols, nums):
        if mon:
            out[f"{yr}-{datetime.strptime(mon, '%b').month:02d}"] = round(v / 1e3, 1)
    return out


def _corp_merge(d, fed):
    """美联储月度并入corp_issuance: SIFMA真实月(real_months)优先, 其余月份用美联储覆盖旧锚。"""
    d.pop("fetched_at", None)
    fm = dict(d.get("fed_months") or {}); fm.update(fed)
    series = {x["month"]: x["bn"] for x in d.get("series", [])}
    real = set(d.get("real_months") or [])
    for k, v in fm.items():
        if k not in real: series[k] = v
    return dict(d, sample=False, fed_months=dict(sorted(fm.items())),
                note="real_months=SIFMA(xls+统计页YTD差分); fed_months=美联储Table 1.46 Bonds(不含Yankee, 含144A), 非SIFMA月份用它; 其余为旧锚",
                series=[{"month": k, "bn": series[k]} for k in sorted(series)])


def fetch_fed_corp():
    """美联储Table 1.46当期页(最近8个月, 含修订), 并入corp_issuance (weekly)。"""
    import requests
    r = requests.get(FED_CORP[0] + "current.htm", timeout=60)
    r.raise_for_status()
    fed = _fed_corp_parse(r.text)
    p = OUT / "corp_issuance.json"
    _write("corp_issuance", _corp_merge(json.loads(p.read_text(encoding="utf-8")), fed))
    print(f"  fed_corp: {min(fed)}~{max(fed)}")


def backfill_fed_corp(start=2009):
    """一次性手动: 逐月存档页(2009-01起; 2017-08前在econresdata路径), 按发布顺序覆盖以取最新修订。"""
    import requests, calendar, time
    fed = {}
    today = datetime.utcnow()
    for y in range(start, today.year + 1):
        for m in range(1, 13):
            if (y, m) > (today.year, today.month): break
            fn = f"corpsecure{y}{m:02d}{calendar.monthrange(y, m)[1]:02d}.htm"
            for base in FED_CORP:
                for k in range(4):  # 偶发SSL断连, 退避重试
                    try:
                        r = requests.get(base + fn, timeout=60); break
                    except requests.exceptions.RequestException:
                        if k == 3: raise
                        time.sleep(3 * (k + 1))
                if r.status_code == 200:
                    fed.update(_fed_corp_parse(r.text)); break
            time.sleep(0.3)
    p = OUT / "corp_issuance.json"
    _write("corp_issuance", _corp_merge(json.loads(p.read_text(encoding="utf-8")), fed))
    return fed


def load_corp_xlsx(path):
    """用户提供SIFMA xls(网页填表下载)时手动调用, 回填历史月度发行。
    按表头定位"Corporates"列(首个块, 即$bn而非%/同比); 兼容公司债专表与固收汇总表。
    返回 (月度{YYYY-MM: bn}, 年度{YYYY: bn})。"""
    from openpyxl import load_workbook
    from datetime import date as _date
    wb = load_workbook(path, data_only=True, read_only=True)
    bym, byy = {}, {}
    for ws in wb.worksheets:
        if "issuance" not in ws.title.lower(): continue
        col = None
        for row in ws.iter_rows(values_only=True):
            if not row: continue
            if col is None:
                hdr = [str(c).strip().lower() if c is not None else "" for c in row]
                hit = [k for k, h in enumerate(hdr) if h in ("corporates", "corporate", "total corporate", "total")]
                if hit and "corporates" in hdr: col = hdr.index("corporates")
                elif hit: col = hit[0]
                continue
            d0, v = row[0], row[col] if col < len(row) else None
            if not isinstance(v, (int, float)): continue
            if isinstance(d0, (datetime, _date)):
                bym[f"{d0.year}-{d0.month:02d}"] = round(v, 1)
            elif isinstance(d0, int) and 1990 <= d0 <= 2100:
                byy[d0] = round(v, 1)
        assert col is not None, f"{ws.title}: 未找到Corporates表头"
    return bym, byy


def apply_corp_xlsx(path):
    """load_corp_xlsx结果并入corp_issuance锚: xls月份覆盖旧锚并记入real_months; 年度值存annual_obs供核对。"""
    bym, byy = load_corp_xlsx(path)
    p = OUT / "corp_issuance.json"
    d = json.loads(p.read_text(encoding="utf-8"))
    d.pop("fetched_at", None)
    series = {x["month"]: x["bn"] for x in d.get("series", [])}
    series.update(bym)
    real = set(d.get("real_months") or []) | set(bym)
    ann = dict(d.get("annual_obs") or {}); ann.update({str(y): v for y, v in byy.items()})
    _write("corp_issuance", dict(d, sample=False, real_months=sorted(real), annual_obs=ann,
                                 note="real_months=SIFMA xls月度 + 统计页YTD差分; 其余月份为旧锚(待公司债专表xls回填)",
                                 series=[{"month": k, "bn": series[k]} for k in sorted(series)]))
    return bym, byy


def fetch_gross():
    """月度总发行: 全口径与coupon口径分列, 2000+ (weekly)。"""
    bym, byc = {}, {}
    for recs in (auctions_all("2000-01-01", fields="auction_date,issue_date,cusip,total_accepted,offering_amt,security_type"),):
        for r in recs:
            m = (r.get("auction_date") or "")[:7]
            v = _pick(r, ["total_accepted", "offering_amt"])
            if not (m and v): continue
            bym[m] = bym.get(m, 0) + v/1e9
            if (r.get("security_type") or "") in ("Note", "Bond", "TIPS", "FRN"):
                byc[m] = byc.get(m, 0) + v/1e9
    if len(bym) < 100:
        print(f"  !! gross发行月数不足({len(bym)}), 保留上一版")
        return
    ms = sorted(bym)
    _write("gross_issuance", {"sample": False,
        "tsy": [{"month": m, "bn": round(bym[m], 0)} for m in ms],
        "coupon": [{"month": m, "bn": round(byc.get(m, 0), 0)} for m in ms]})


CBO_REPO = "US-CBO/cbo-data"   # CBO官方GitHub数据仓库: cbo.gov封机房, 此处不封

def fetch_cbo():
    """CBO十年基线: 最近两版 ten_year_budget → cbo_matrix.json (weekly)。取代2026-08起的样例数字。
    符号: proj_deficit_total为负=赤字; chg_*为正=增赤。2025-01版关税未单列(含在其他收入)。"""
    import csv, io, os
    import requests
    hd = {"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}"} if os.environ.get("GITHUB_TOKEN") else {}
    ls = requests.get(f"https://api.github.com/repos/{CBO_REPO}/contents/data/budget/ten_year_budget", headers=hd, timeout=60)
    ls.raise_for_status()
    files = sorted((m.group(1), f["download_url"]) for f in ls.json() if (m := re.match(r"annual_fy_(\d{4}-\d\d)\.csv", f["name"])))
    raw = {}
    for v, u in files[-2:]:
        d = {}
        for x in csv.DictReader(io.StringIO(requests.get(u, timeout=60).text)):
            try: d.setdefault(x["variable"], {})[int(x["date"][2:])] = float(x["value"])
            except ValueError: continue
        raw[v] = d
    cur = files[-1][0]
    yrs = sorted(y for y in raw[cur]["proj_deficit_total"] if y >= int(cur[:4]))
    data, chg = {}, []
    for v, d in raw.items():
        g = lambda k: [d.get(k, {}).get(y) for y in yrs]
        r = lambda a: [None if x is None else round(x) for x in a]
        tot, intr, disc, deb = g("proj_outlays_total"), g("proj_outlays_net_interest"), g("proj_disc_total_outlays_timing_adj"), g("proj_debt_held_by_public")
        sh, df = g("proj_deficit_total_timing_adj_gdp_share"), g("proj_deficit_total_timing_adj")
        data[v] = {"rev_ind": r(g("proj_rev_individual_income")), "rev_pay": r(g("proj_rev_payroll")), "rev_corp": r(g("proj_rev_corporate_income")),
                   "rev_tariff": r(g("proj_rev_customs")), "rev_other": r(g("proj_rev_other")),
                   "out_mand": [None if None in (a, b, c) else round(a - b - c) for a, b, c in zip(tot, intr, disc)],
                   "out_disc": r(disc), "out_int": r(intr), "debt_public": r(deb),
                   "ngdp": [None if None in (a, b) or not b else round(100 * a / b) for a, b in zip(df, sh)]}
        for y in yrs[:2]:
            c = {k: d.get(f"chg_{k}_deficit_total", {}).get(y) for k in ("leg", "econ", "tech")}
            if all(x is not None for x in c.values()):
                chg.append({"version": v, "fy": y, "legislative": round(-c["leg"]), "economic": round(-c["econ"]), "technical": round(-c["tech"])})
        chk = sum(x[0] or 0 for k, x in data[v].items() if k.startswith("out_")) - sum(x[0] or 0 for k, x in data[v].items() if k.startswith("rev_"))
        assert abs(chk + d["proj_deficit_total"][yrs[0]]) < 6, f"CBO {v} 分项与总赤字不平: {chk} vs {d['proj_deficit_total'][yrs[0]]}"
    old = json.loads((OUT / "cbo_matrix.json").read_text(encoding="utf-8"))
    _write("cbo_matrix", {"sample": False, "unit": "USD bn", "years": yrs, "source": f"https://github.com/{CBO_REPO}",
        "versions": [{"id": v, "label": f"{v}版" + ("·现行" if v == cur else "")} for v, _ in files[-2:]],
        "items": old["items"], "data": data, "changes": chg})


def fetch_soma():
    """NY Fed SOMA汇总: bills持仓与总量, 月末降采样 (weekly)。"""
    import requests
    r = requests.get("https://markets.newyorkfed.org/api/soma/summary.json", timeout=60)
    r.raise_for_status()
    rows = (r.json().get("soma") or {}).get("summary") or []
    bym = {}
    for x in rows:
        d = x.get("asOfDate") or ""
        bills = _pick(x, ["bills"], float)
        # total含MBS与机构债(约1.9T), 与marketable国债相比须只取国债四类
        tot = sum(_pick(x, [k], float) or 0 for k in ("bills", "notesbonds", "tips", "frn", "tipsInflationCompensation"))
        if d and bills is not None:
            bym[d[:7]] = {"month": d[:7], "soma_bills": round(bills/1e9, 1),
                          "soma_total": round((tot or 0)/1e9, 1)}
    s = [bym[m] for m in sorted(bym)]
    if not s and rows: _debug("soma", rows)
    _write("soma", {"sample": False, "series": s})


def fetch_debt_long():
    """年度总债务1975+ ×NGDP (weekly)。"""
    import requests, csv, io
    recs = api_get("/v2/accounting/od/debt_outstanding", {"sort": "record_date"}, max_pages=2)
    yrs, tot = [], []
    for r in recs:
        y = int((r.get("record_date") or "0")[:4] or 0)
        v = _pick(r, ["debt_outstanding_amt"])
        if y >= 1975 and v:
            yrs.append(y); tot.append(round(v/1e9, 0))
    ngdp = {}
    try:
        r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv", params={"id": "GDP"}, timeout=60)
        byy = {}
        for row in csv.DictReader(io.StringIO(r.text)):
            d, v = row.get("DATE") or row.get("observation_date"), row.get("GDP")
            if d and v and v != ".":
                byy.setdefault(int(d[:4]), []).append(float(v))
        ngdp = {y: round(sum(v)/len(v), 0) for y, v in byy.items()}
    except Exception as e:
        print(f"  NGDP失败: {e}")
    _write("debt_long", {"sample": False, "years": yrs, "total": tot,
                         "ngdp": [ngdp.get(y) for y in yrs]})


def fetch_market():
    """对比指标日频: US10Y=FRED DGS10; SPX=Yahoo主源/Stooq备源。
    校验门不过则保留该序列上一版 (weekly)。"""
    import requests, csv, io
    prev = {}
    p = OUT / "market.json"
    if p.exists():
        prev = json.loads(p.read_text(encoding="utf-8"))
    # US10Y
    try:
        out10 = []
        r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv",
                         params={"id": "DGS10"}, timeout=90)
        r.raise_for_status()
        for row in csv.DictReader(io.StringIO(r.text)):
            d, v = row.get("DATE") or row.get("observation_date"), row.get("DGS10")
            if d and d >= "1993-01-01" and v and v != ".":
                out10.append([d, float(v)])
        _validate_series(out10, 0.2, 20, 7000, "US10Y")
    except Exception as e:
        print(f"  !! US10Y失败, 保留旧序列: {e}")
        out10 = prev.get("us10y", [])
    # SPX 主备切换
    try:
        outsp = _validate_series(_spx_yahoo(), 1000, 20000, 7000, "SPX(yahoo)")
        src = "yahoo"
    except Exception as e:
        print(f"  SPX主源失败({e}), 切Stooq备源")
        try:
            outsp = _validate_series(_spx_stooq(), 1000, 20000, 7000, "SPX(stooq)")
            src = "stooq"
        except Exception as e2:
            print(f"  SPX备源亦失败({e2}), 尝试FRED近10年拼接")
            try:
                fr = []
                r2 = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv",
                                  params={"id": "SP500"}, timeout=60)
                r2.raise_for_status()
                for row in csv.DictReader(io.StringIO(r2.text)):
                    d, v = row.get("DATE") or row.get("observation_date"), row.get("SP500")
                    if d and v and v != ".":
                        fr.append([d, round(float(v), 1)])
                if len(fr) < 2000:
                    raise ValueError(f"FRED SP500过短 {len(fr)}")
                old = [p for p in prev.get("spx", []) if p[0] < fr[0][0]]
                outsp, src = old + fr, f"fred拼接(前段={prev.get('spx_src', 'sample')})"
            except Exception as e3:
                print(f"  !! FRED亦失败, 保留旧序列: {e3}")
                outsp, src = prev.get("spx", []), prev.get("spx_src", "stale")
    # NGDP年度(财年近似=日历年名义GDP均值)
    try:
        gdp = []
        r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv",
                         params={"id": "GDP"}, timeout=60)
        r.raise_for_status()
        byy = {}
        for row in csv.DictReader(io.StringIO(r.text)):
            d, v = row.get("DATE") or row.get("observation_date"), row.get("GDP")
            if d and v and v != ".":
                byy.setdefault(int(d[:4]), []).append(float(v))
        gdp = [{"fy": y, "ngdp": round(sum(vs)/len(vs), 0)} for y, vs in sorted(byy.items()) if y >= 2015]
        p2 = OUT / "annual.json"
        if p2.exists():
            ann = json.loads(p2.read_text(encoding="utf-8"))
            ann["ngdp"] = [next((g["ngdp"] for g in gdp if g["fy"] == fy), None) for fy in ann["years"]]
            p2.write_text(json.dumps(ann, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        print(f"  NGDP补充失败(不阻塞): {e}")
    _write("market", {"sample": False, "spx_src": src, "us10y": out10, "spx": outsp})


def fetch_auctions_history():
    """拍卖历史深回溯至账本纪元, 供事件数据库存档 (weekly)。"""
    from events import HISTORY_EPOCH
    recs = auctions_all(HISTORY_EPOCH.isoformat())
    rows = [{"auction_date": r.get("auction_date"), "type": r.get("security_type"),
             "term": r.get("security_term"),
             "offering_bn": round(_pick(r, ["offering_amt", "total_accepted"])/1e9, 1)
                 if _pick(r, ["offering_amt", "total_accepted"]) else None,
             "high_yield": _pick(r, ["high_yield", "high_investment_rate", "high_discnt_rate"]),
             "btc": _pick(r, ["bid_to_cover_ratio"])} for r in recs]
    _write("auctions_history", {"sample": False, "records": rows})


def fetch_coupon_deep():
    """coupon尺寸2007+与52周bill利率2001+, 独立深抓不入事件库 (weekly)。"""
    TEN = {"2-Year": "2y", "3-Year": "3y", "5-Year": "5y", "4-Year": "5y",
           "7-Year": "7y", "6-Year": "7y", "10-Year": "10y", "9-Year": "10y",
           "20-Year": "20y", "19-Year": "20y", "30-Year": "30y", "29-Year": "30y"}
    NEW_TERMS = {"2-Year", "3-Year", "5-Year", "7-Year", "10-Year", "20-Year", "30-Year"}
    sizes, news, b1y = {}, {}, {}
    for ty in ("Note", "Bond"):
        recs = [r for r in auctions_all("2007-01-01", flt=f"security_type:eq:{ty}") if r.get("security_type") == ty]
        for r in recs:
            skip = False
            for fk in ("inflation_index_security", "tips", "floating_rate", "frn"):
                if str(r.get(fk) or "").strip().lower() in ("yes", "y", "true"):
                    skip = True; break
            if skip:
                continue                     # TIPS/FRN的type也是Note/Bond, 按标志列排除
            m, term = (r.get("auction_date") or "")[:7], r.get("security_term") or ""
            off = _pick(r, ["offering_amt", "total_accepted"])
            base = next((k for k in sorted(TEN, key=len, reverse=True)
                         if term.startswith(k)), None)
            if m and base and off:
                key = TEN[base]
                sizes.setdefault(m, {})[key] = max(sizes.get(m, {}).get(key, 0), off/1e9)
                if term in NEW_TERMS:      # 新发场次单列(图用, 阶梯态)
                    news.setdefault(m, {})[key] = max(news.get(m, {}).get(key, 0), off/1e9)
    recs = [r for r in auctions_all("2001-01-01", flt="security_term:eq:52-Week") if r.get("security_term") == "52-Week"]
    for r in recs:
        m = (r.get("auction_date") or "")[:7]
        hy = _pick(r, ["high_discnt_rate", "high_investment_rate", "high_yield"])
        if m and hy is not None:
            b1y.setdefault(m, []).append(hy)
    months = sorted(sizes)
    if months:
        _write("coupon_sizes", {"sample": False, "months": months,
            "tenors": {t: [round(sizes.get(m, {}).get(t), 0) if sizes.get(m, {}).get(t) else None
                           for m in months] for t in set(TEN.values())},
            "tenors_new": {t: [round(news.get(m, {}).get(t), 0) if news.get(m, {}).get(t) else None
                               for m in months] for t in set(TEN.values())}})
    if b1y:
        _write("bill1y", {"sample": False, "series": [
            {"month": m, "rate": round(sum(v)/len(v), 3)} for m, v in sorted(b1y.items())]})


def fetch_issuance_fwd():
    """月度总发行与国库券前瞻 → issuance_fwd.json。"""
    import issuance_fwd
    issuance_fwd.fetch()


# ---------------------------------------------------------------- 调度注册表
# run.py 按组取用: daily=日度源; intraday=拍卖日快线; weekly=慢频;
# due组=事件账本判定当日到期的文件类抓取
FETCHERS = {
    "daily":    [ensure_seeds, fetch_auctions, fetch_debt, fetch_debt_limit, fetch_tga, fetch_dts_flows, fetch_upcoming,
                 fetch_approps_status, fetch_qra_docs, fetch_buyback_calendar, fetch_issuance_fwd],
    "intraday": [ensure_seeds, fetch_auctions, fetch_upcoming, fetch_buybacks, fetch_issuance_fwd],
    "weekly":   [ensure_seeds, fetch_upcoming, fetch_z1, fetch_mts,
                 fetch_avg_rates, fetch_interest,
                 fetch_mspd, fetch_buybacks, fetch_auctions, fetch_auctions_history,
                 fetch_debt_limit_history, fetch_market, fetch_approps_status,
                 fetch_soma, fetch_debt_long, fetch_supply, fetch_coupon_deep,
                 fetch_local, fetch_tic, fetch_tic_history, fetch_gross, fetch_corp, fetch_fed_corp, fetch_allotments,
                 fetch_annual, fetch_cbo, fetch_issuance_fwd],
    "due:mts":  [fetch_mts, fetch_avg_rates, fetch_interest,
                 fetch_annual],
    "due:mspd": [fetch_mspd],
    "due:tic":  [],   # 接口空置: TIC接入后挂此处
    "due:qra_est": [], "due:qra_stmt": [],   # QRA为HTML文件包, 定性通道维护
}


def run_group(names):
    """执行去重后的抓取器集合, 单项失败不阻塞。"""
    seen, failed = set(), []
    for g in names:
        for job in FETCHERS.get(g, []):
            key = getattr(job, "__name__", repr(job))
            if key in seen: continue
            seen.add(key)
            try:
                print(f"- [{g}] {key}"); job()
            except Exception as e:
                print(f"  !! {key} 失败: {e} (保留上次数据)"); failed.append(key)
    return failed


# ---------------------------------------------------------------- 示例数据

def write_sample():
    print("写入示例数据 (sample=true)")
    import random
    random.seed(11)

    def _mnum(m): y, mm = int(m[:4]), int(m[5:7]); return y*12+mm

    def _interp(knots):
        out = []
        for i in range(len(knots)-1):
            (m0, v0), (m1, v1) = knots[i], knots[i+1]
            n = _mnum(m1) - _mnum(m0)
            for k in range(n):
                t = _mnum(m0) + k
                out.append((f"{(t-1)//12:04d}-{(t-1)%12+1:02d}", v0 + (v1-v0)*k/n))
        out.append(knots[-1]); return out


    # 债务
    s, d0, n = [], date(2025, 8, 8), 52
    for i in range(n + 1):
        d = d0 + timedelta(weeks=i)
        total = 37500 + 2400*i/n + random.uniform(-25, 25)
        ig = 7350 + 150*i/n + random.uniform(-8, 8)
        s.append({"date": d.isoformat(), "total": round(total, 1),
                  "public": round(total-ig, 1), "intragov": round(ig, 1)})
    _write("debt", {"sample": True, "series": s})
    _write("debt_limit", {"sample": True, "series": [
        {"date": ago(3), "subj_limit": 39790.0}]})

    # TGA
    s, i2 = [], 0
    for i in range(150):
        d = TODAY - timedelta(days=149-i)
        if d.weekday() >= 5: continue
        i2 += 1
        drift = 300*math.exp(-((i2-14)**2)/90) - 0.9*i2*(1-i2/105) + max(0, i2-72)*4.6
        s.append({"date": d.isoformat(), "close": round(max(690+drift+random.uniform(-18, 18), 340), 1)})
    _write("tga", {"sample": True, "series": s})

    # MTS 33个月 (FY24全年, FY25全年, FY26至6月), 单位bn
    bal = {  # 月度赤字(-)/盈余(+), FY2020起8个财年
        "2019-10": -134, "2019-11": -209, "2019-12": -13, "2020-01": -33,
        "2020-02": -235, "2020-03": -119, "2020-04": -738, "2020-05": -399,
        "2020-06": -864, "2020-07": -63, "2020-08": -200, "2020-09": -125,
        "2020-10": -284, "2020-11": -145, "2020-12": -144, "2021-01": -163,
        "2021-02": -311, "2021-03": -660, "2021-04": -226, "2021-05": -132,
        "2021-06": -174, "2021-07": -302, "2021-08": -171, "2021-09": -60,
        "2021-10": -165, "2021-11": -191, "2021-12": -21, "2022-01": 119,
        "2022-02": -217, "2022-03": -193, "2022-04": 308, "2022-05": -66,
        "2022-06": -89, "2022-07": -211, "2022-08": -220, "2022-09": -430,
        "2022-10": -88, "2022-11": -249, "2022-12": -85, "2023-01": -39,
        "2023-02": -262, "2023-03": -278, "2023-04": 176, "2023-05": -240,
        "2023-06": -150, "2023-07": -221, "2023-08": -89, "2023-09": -171,
        "2023-10": -67, "2023-11": -314, "2023-12": -129, "2024-01": -22,
        "2024-02": -296, "2024-03": -236, "2024-04": 210, "2024-05": -347,
        "2024-06": -66, "2024-07": -244, "2024-08": -380, "2024-09": 64,
        "2024-10": -257, "2024-11": -367, "2024-12": -87, "2025-01": -129,
        "2025-02": -307, "2025-03": -161, "2025-04": 258, "2025-05": -316,
        "2025-06": -71, "2025-07": -235, "2025-08": -245, "2025-09": 92,
        "2025-10": -240, "2025-11": -350, "2025-12": -95, "2026-01": -60,
        "2026-02": -290, "2026-03": -200, "2026-04": 230, "2026-05": -300,
        "2026-06": -68,
    }
    s = []
    for m, b in bal.items():
        rc = {"01": 513, "02": 300, "03": 370, "04": 850, "05": 373, "06": 526,
              "07": 340, "08": 345, "09": 525, "10": 330, "11": 305, "12": 455}[m[5:]]
        rc = rc + random.uniform(-12, 12)
        s.append({"month": m, "receipts": round(rc, 1),
                  "outlays": round(rc-b, 1), "balance": b})
    _write("mts", {"sample": True, "series": s})

    _write("mts_receipts", {"sample": True, "as_of": "2026-06", "rows": [
        {"id": "rev_ind", "cat": "个人所得税", "fytd": 2400, "fytd_prior": 2280},
        {"id": "rev_pay", "cat": "Payroll(社保税)", "fytd": 1310, "fytd_prior": 1265},
        {"id": "rev_corp", "cat": "企业所得税", "fytd": 380, "fytd_prior": 355},
        {"id": "rev_tariff", "cat": "关税", "fytd": 310, "fytd_prior": 95},
        {"id": "rev_other", "cat": "其他收入", "fytd": 189, "fytd_prior": 182}]})
    _write("mts_outlays", {"sample": True, "as_of": "2026-06", "rows": [
        {"id": "out_ss", "cat": "社会保障", "fytd": 1180, "fytd_prior": 1105},
        {"id": "out_med", "cat": "Medicare", "fytd": 830, "fytd_prior": 770},
        {"id": "out_mcd", "cat": "Medicaid", "fytd": 500, "fytd_prior": 470},
        {"id": "out_incsec", "cat": "收入保障", "fytd": 520, "fytd_prior": 505},
        {"id": "out_othm", "cat": "其他强制性", "fytd": 490, "fytd_prior": 460},
        {"id": "out_def", "cat": "国防(裁量)", "fytd": 660, "fytd_prior": 630},
        {"id": "out_ndd", "cat": "非国防裁量", "fytd": 560, "fytd_prior": 540},
        {"id": "out_int", "cat": "净利息", "fytd": 720, "fytd_prior": 670}]})

    # 年度序列 FY2016-2025 (样例, 量级贴近实际)
    _write("annual", {"sample": True, "years": list(range(2016, 2026)), "series": {
        "rev_ind":   [1546,1587,1684,1718,1609,2044,2632,2176,2426,2621],
        "rev_pay":   [1115,1162,1171,1243,1310,1314,1484,1614,1709,1759],
        "rev_corp":  [300,297,205,230,212,372,425,420,530,524],
        "rev_tariff":[35,34,41,71,69,80,100,80,77,195],
        "rev_other": [272,236,229,201,221,261,255,149,176,190],
        "out_ss":    [916,939,988,1044,1096,1135,1219,1354,1463,1580],
        "out_med":   [588,591,585,644,769,689,747,839,869,930],
        "out_mcd":   [368,375,389,409,458,521,592,616,618,655],
        "out_incsec":[514,503,495,514,1052,1649,865,775,671,640],
        "out_othm":  [400,420,430,450,900,800,600,520,560,420],
        "out_def":   [585,590,623,676,714,742,751,806,874,895],
        "out_ndd":   [600,610,639,661,914,895,910,917,948,960],
        "out_int":   [240,263,325,376,345,352,475,659,882,970]},
        "ngdp": [18695,19477,20533,21381,21060,22996,25744,27360,28781,30136]})

    # DTS 日度流量 近22个交易日
    s, i2 = [], 0
    for i in range(32):
        d = TODAY - timedelta(days=31-i)
        if d.weekday() >= 5: continue
        i2 += 1
        dep = 32 + (55 if d.day in (15, 16) else 0) + random.uniform(-6, 14)
        wd = 36 + (48 if d.day in (1, 2, 3) else 0) + random.uniform(-6, 16)
        s.append({"date": d.isoformat(), "deposits": round(dep, 1), "withdrawals": round(wd, 1)})
    _write("dts_flows", {"sample": True, "series": s})

    # 拍卖
    _write("auctions", {"sample": True, "records": [
        {"auction_date": "2026-08-03", "type": "Bill", "term": "13-Week", "offering_bn": 84, "high_yield": 3.555, "btc": 2.92, "pd_pct": None, "indirect_pct": None, "tail_bp": None},
        {"auction_date": "2026-08-03", "type": "Bill", "term": "26-Week", "offering_bn": 76, "high_yield": 3.500, "btc": 3.01, "pd_pct": None, "indirect_pct": None, "tail_bp": None},
        {"auction_date": "2026-07-29", "type": "Note", "term": "7-Year", "offering_bn": 44, "high_yield": 3.952, "btc": 2.52, "pd_pct": 10.8, "indirect_pct": 71.4, "tail_bp": None},
        {"auction_date": "2026-07-29", "type": "FRN", "term": "2-Year", "offering_bn": 28, "high_yield": 0.130, "btc": 3.34, "pd_pct": None, "indirect_pct": None, "tail_bp": None},
        {"auction_date": "2026-07-28", "type": "Note", "term": "5-Year", "offering_bn": 70, "high_yield": 3.786, "btc": 2.41, "pd_pct": 14.1, "indirect_pct": 66.2, "tail_bp": None},
        {"auction_date": "2026-07-28", "type": "Note", "term": "2-Year", "offering_bn": 69, "high_yield": 3.618, "btc": 2.58, "pd_pct": 12.3, "indirect_pct": 68.9, "tail_bp": None},
        {"auction_date": "2026-07-27", "type": "Bill", "term": "4-Week", "offering_bn": 95, "high_yield": 3.545, "btc": 2.86, "pd_pct": None, "indirect_pct": None, "tail_bp": None}]})
    _write("upcoming", {"sample": True, "records": [
        {"announce": "2026-08-05", "auction_date": "2026-08-11", "issue_date": "2026-08-17", "type": "Note", "term": "3-Year", "offering_bn": None},
        {"announce": "2026-08-05", "auction_date": "2026-08-12", "issue_date": "2026-08-17", "type": "Note", "term": "10-Year", "offering_bn": None},
        {"announce": "2026-08-05", "auction_date": "2026-08-13", "issue_date": "2026-08-17", "type": "Bond", "term": "30-Year", "offering_bn": None},
        {"announce": "2026-08-06", "auction_date": "2026-08-10", "issue_date": "2026-08-13", "type": "Bill", "term": "13-Week", "offering_bn": 84},
        {"announce": "2026-08-06", "auction_date": "2026-08-10", "issue_date": "2026-08-13", "type": "Bill", "term": "26-Week", "offering_bn": 76}]})

    _write("buybacks", {"sample": True, "records": [
        {"op_date": "2026-07-29", "bucket": "TIPS 7.5Y-30Y", "max_bn": 0.5, "accepted_bn": 0.5, "offer_to_max": 2.8},
        {"op_date": "2026-07-22", "bucket": "Nominal 20Y-30Y", "max_bn": 2.0, "accepted_bn": 1.6, "offer_to_max": 1.2},
        {"op_date": "2026-07-15", "bucket": "Nominal 2Y-3Y", "max_bn": 4.0, "accepted_bn": 4.0, "offer_to_max": 2.1},
        {"op_date": "2026-07-08", "bucket": "Nominal 10Y-20Y", "max_bn": 2.0, "accepted_bn": 2.0, "offer_to_max": 3.4}]})

    # 供给结构 2000+: bills份额 + bills存量 + SOMA bills
    shr_k = [("2000-01", 23), ("2004-01", 20), ("2007-06", 21), ("2008-12", 31), ("2010-06", 23),
             ("2013-01", 17), ("2016-06", 11), ("2018-01", 13), ("2019-06", 14.5), ("2020-06", 25),
             ("2021-12", 17), ("2022-12", 15.5), ("2024-01", 21), ("2026-06", 22.3)]
    bo_k = [("2000-01", 616), ("2008-12", 1861), ("2016-06", 1650), ("2020-06", 5100),
            ("2022-12", 3900), ("2026-06", 6600)]
    sb_k = [("2000-01", 180), ("2007-06", 277), ("2009-06", 18), ("2013-01", 0), ("2019-07", 0),
            ("2020-04", 326), ("2022-06", 326), ("2023-06", 290), ("2024-06", 195),
            ("2025-09", 200), ("2026-06", 240)]
    shr, bo, sb = dict(_interp(shr_k)), dict(_interp(bo_k)), dict(_interp(sb_k))
    s = [{"month": m, "tbills_share": round(shr[m], 1), "bills_bn": round(bo[m], 0),
          "soma_bills": round(max(sb[m], 0), 0)} for m in sorted(shr) if m in bo and m in sb]
    _write("supply", {"sample": True, "series": s})

    _write("mspd_structure", {"sample": True, "as_of": "2026-06-30",
        "mix": [{"type": "Bills", "out_bn": 6600}, {"type": "Notes", "out_bn": 15200},
                {"type": "Bonds", "out_bn": 5200}, {"type": "TIPS", "out_bn": 2100},
                {"type": "FRN", "out_bn": 650}],
        "maturity_wall": [{"bucket": "<1y", "bn": 8200}, {"bucket": "1-2y", "bn": 3900},
                          {"bucket": "2-3y", "bn": 3300}, {"bucket": "3-5y", "bn": 4800},
                          {"bucket": "5-7y", "bn": 2900}, {"bucket": "7-10y", "bn": 2600},
                          {"bucket": "10y+", "bn": 4050}],
        "wam_months": 71})

    # 债限内债务历史(月度, 拐点线性插值, 达限期平台)
    knots = [("1993-01", 4150), ("1995-01", 4800), ("1997-01", 5320), ("2000-01", 5660),
             ("2001-06", 5670), ("2002-06", 6100), ("2005-06", 7830), ("2007-09", 9000),
             ("2008-11", 10600), ("2009-12", 12310), ("2011-01", 14000), ("2011-07", 14290), ("2011-09", 14790), ("2012-12", 16390),
             ("2013-05", 16700), ("2014-02", 17200), ("2015-03", 18110), ("2015-10", 18150),
             ("2016-12", 19570), ("2017-09", 20340), ("2019-02", 22020), ("2019-08", 22030),
             ("2020-06", 26480), ("2021-07", 28400), ("2021-12", 28900), ("2022-12", 31300),
             ("2023-05", 31380), ("2024-01", 34000), ("2024-12", 36100), ("2025-06", 36180),
             ("2026-07", 39790)]
    series = []
    for i in range(len(knots)-1):
        (m0, v0), (m1, v1) = knots[i], knots[i+1]
        n = _mnum(m1) - _mnum(m0)
        for k in range(n):
            t = _mnum(m0) + k
            series.append({"month": f"{(t-1)//12:04d}-{(t-1)%12+1:02d}",
                           "actual": round(v0 + (v1-v0)*k/n, 0)})
    series.append({"month": knots[-1][0], "actual": knots[-1][1]})
    _write("debt_limit_history", {"sample": True, "series": series})

    import datetime as _dt
    def _daily(knots, jitter, nd=1):
        pts, kn = [], [( _mnum(m)*30, v) for m, v in knots]
        d0 = _dt.date(1993, 1, 4)
        d = d0
        end = TODAY
        while d <= end:
            if d.weekday() < 5:
                t = (_mnum(d.strftime("%Y-%m")) * 30 + d.day)
                v = None
                for i in range(len(kn)-1):
                    if kn[i][0] <= t <= kn[i+1][0]:
                        f0 = (t - kn[i][0]) / (kn[i+1][0] - kn[i][0])
                        v = kn[i][1] + (kn[i+1][1] - kn[i][1]) * f0
                        break
                if v is None:
                    v = kn[-1][1]
                pts.append([d.isoformat(), round(v * (1 + random.uniform(-jitter, jitter)), nd)])
            d += _dt.timedelta(days=1)
        return pts
    spx_k = [("1993-01", 435), ("1997-01", 740), ("2000-08", 1500), ("2002-09", 815),
             ("2007-10", 1550), ("2009-03", 735), ("2013-01", 1480), ("2016-02", 1870),
             ("2018-09", 2900), ("2018-12", 2500), ("2020-02", 3380), ("2020-03", 2400),
             ("2021-12", 4770), ("2022-10", 3580), ("2024-12", 6040), ("2025-04", 5300),
             ("2026-07", 6850)]
    y10_k = [("1993-01", 6.6), ("1994-11", 8.0), ("1998-10", 4.5), ("2000-01", 6.7),
             ("2003-06", 3.3), ("2006-06", 5.2), ("2008-12", 2.2), ("2010-04", 4.0),
             ("2012-07", 1.5), ("2013-12", 3.0), ("2016-07", 1.4), ("2018-11", 3.2),
             ("2020-08", 0.55), ("2022-10", 4.2), ("2023-10", 4.9), ("2024-09", 3.7),
             ("2026-07", 4.25)]
    _write("market", {"sample": True,
                      "spx": _daily(spx_k, 0.012, 1),
                      "us10y": _daily(y10_k, 0.015, 2)})

    _write("approps_status", {"sample": True, "header": ["Bill", "House Sub", "House Cmte", "House Floor", "Senate Cmte", "Senate Floor", "Law"],
        "rows": [
            {"bill": "Defense", "latest_col": "House Cmte", "latest_val": "6/24/26 (35-27)", "refs": ["119-hr-9105"]},
            {"bill": "MilCon", "latest_col": "House Floor", "latest_val": "7/22/26 (219-207)"},
            {"bill": "Energy", "latest_col": "House Floor", "latest_val": "7/29/26 (214-209)"}]})

    ar_k = [("2001-01", 6.3), ("2004-01", 4.4), ("2007-06", 4.95), ("2010-01", 3.3),
            ("2013-01", 2.0), ("2016-01", 2.03), ("2019-01", 2.55), ("2021-01", 1.61),
            ("2022-06", 1.8), ("2023-06", 2.6), ("2024-06", 3.1), ("2026-07", 3.39)]
    _write("avg_rates", {"sample": True, "series": [
        {"month": m, "rate": round(v, 2)} for m, v in _interp(ar_k)]})
    b1_k = [("2001-01", 5.5), ("2003-06", 1.1), ("2006-06", 5.1), ("2008-12", 0.4),
            ("2015-01", 0.4), ("2019-01", 2.6), ("2020-06", 0.16), ("2022-12", 4.7),
            ("2023-10", 5.4), ("2024-12", 4.2), ("2026-07", 3.55)]
    _write("bill1y", {"sample": True, "series": [
        {"month": m, "rate": round(v, 2)} for m, v in _interp(b1_k)]})

    # QRA历史(每季人工录入): 私人净融资 / 期末TGA假设
    _write("local_fiscal", {"sample": True, "years": list(range(2015, 2025)),
        "series": {
            "fed_rev": [3249,3268,3316,3409,3490,3420,4046,4900,4440,4520],
            "fed_exp": [3688,3853,3982,4109,4447,6552,6818,6262,6371,6750],
            "sl_rev":  [2510,2560,2660,2770,2900,3140,3480,3610,3700,3860],
            "sl_exp":  [2510,2570,2670,2780,2900,3050,3230,3460,3660,3840],
            "grants":  [610,640,660,700,750,940,1240,1080,1060,1090],
            "t_prop":  [488,503,526,547,577,600,630,675,730,762],
            "t_sales": [380,389,400,420,433,428,495,545,560,575],
            "t_ind":   [338,344,371,387,406,393,504,558,505,540],
            "t_corp":  [50,47,48,55,60,64,95,120,105,98]},
        "ngdp": [18206,18695,19477,20533,21381,21060,22996,25744,27360,28781]})
    tic_k = {
        "Japan": [("2000-01",317),("2004-01",690),("2008-01",586),("2012-01",1080),("2016-01",1123),
                  ("2020-01",1211),("2021-11",1330),("2023-10",1098),("2025-06",1135),("2026-06",1125)],
        "China, Mainland": [("2000-01",60),("2004-01",157),("2008-01",490),("2011-07",1315),
                  ("2013-11",1317),("2016-01",1238),("2020-01",1078),("2022-04",1003),
                  ("2024-01",797),("2026-06",758)],
        "United Kingdom": [("2000-01",50),("2008-01",157),("2012-01",112),("2016-01",211),
                  ("2019-01",287),("2021-01",439),("2023-01",656),("2025-01",740),("2026-06",815)],
        "Belgium": [("2000-01",28),("2008-01",13),("2014-03",381),("2016-01",143),("2020-01",210),
                  ("2023-01",332),("2026-06",352)],
        "Luxembourg": [("2000-01",25),("2008-01",70),("2012-01",134),("2016-01",221),("2020-01",255),
                  ("2023-01",329),("2026-06",424)],
        "Cayman Islands": [("2000-01",20),("2008-01",100),("2012-01",75),("2016-01",265),
                  ("2020-01",216),("2023-01",285),("2026-06",432)],
        "Canada": [("2000-01",15),("2010-01",77),("2016-01",67),("2020-01",130),("2023-01",254),("2026-06",402)],
        "France": [("2000-01",25),("2010-01",30),("2016-01",60),("2020-01",131),("2023-01",240),("2026-06",312)],
        "Ireland": [("2000-01",5),("2010-01",42),("2016-01",264),("2020-01",282),("2023-01",255),("2026-06",340)],
        "Switzerland": [("2000-01",18),("2010-01",107),("2016-01",230),("2020-01",238),("2023-01",291),("2026-06",300)],
    }
    allm = [m for m, _ in _interp([("2000-01",0),("2026-06",0)])]
    tser = {}
    for c, kn in tic_k.items():
        d = dict(_interp(kn))
        tser[c] = [round(d[m2], 0) if m2 in d else None for m2 in allm]
    tot = [round(sum(tser[c][i] or 0 for c in tser) * 1.75, 0) for i in range(len(allm))]
    _write("tic_series", {"sample": True, "months": allm, "series": tser, "total": tot})

    corp_k = [("2000-01",45),("2003-01",55),("2007-01",75),("2009-01",95),("2012-01",95),
              ("2015-01",110),("2017-01",120),("2020-04",250),("2021-01",150),("2022-06",90),
              ("2024-01",130),("2025-01",145),("2026-07",135)]
    _write("corp_issuance", {"sample": True, "series": [
        {"month": m, "bn": round(v*(1.15 if m[5:7] in ("01","03","09") else 1.0), 0)}
        for m, v in _interp(corp_k)]})

    g_k = [("2000-01",190),("2004-01",320),("2008-10",750),("2010-01",680),("2014-01",560),
           ("2018-01",780),("2020-04",2450),("2021-01",1650),("2023-06",1900),
           ("2025-01",2250),("2026-07",2400)]
    _write("gross_issuance", {"sample": True, "tsy": [
        {"month": m, "bn": round(v, 0)} for m, v in _interp(g_k)]})

    import random as _rd
    _rd.seed(7)
    CLS = {"Investment funds": (52, 68), "Dealers and brokers": (11, 18),
           "Foreign and international": (8, 16), "SOMA": (0, 20), "Individuals": (0.1, 0.5)}
    alot = {}
    for cls, (lo, hi) in CLS.items():
        alot[cls] = {}
        for y2 in range(2010, 2027):
            drift = (y2-2010)/16
            alot[cls][str(y2)] = {str(mm): round(lo+(hi-lo)*(drift if cls=="Investment funds"
                                  else (1-drift if cls=="Dealers and brokers" else _rd.random())), 1)
                                  for mm in range(1, 13 if y2 < 2026 else 8)}
    _write("allotments", {"sample": True, "note": "Investor Class月度XLS对话转换", "classes": alot})

    _write("tic_holders", {"sample": True, "foreign_total": 9120, "top": [
        {"name": "Japan", "bn": 1125}, {"name": "United Kingdom", "bn": 815},
        {"name": "China, Mainland", "bn": 758}, {"name": "Cayman Islands", "bn": 432},
        {"name": "Luxembourg", "bn": 424}, {"name": "Canada", "bn": 402},
        {"name": "Belgium", "bn": 352}, {"name": "Ireland", "bn": 340},
        {"name": "France", "bn": 312}, {"name": "Switzerland", "bn": 300}]})

    _write("qra_history", {"sample": True, "rows": [
        {"q": "2023Q4", "borrowing": 776, "tga_end": 750}, {"q": "2024Q1", "borrowing": 760, "tga_end": 750},
        {"q": "2024Q2", "borrowing": 243, "tga_end": 750}, {"q": "2024Q3", "borrowing": 740, "tga_end": 850},
        {"q": "2024Q4", "borrowing": 546, "tga_end": 700}, {"q": "2025Q1", "borrowing": 815, "tga_end": 850},
        {"q": "2025Q2", "borrowing": 514, "tga_end": 850}, {"q": "2025Q3", "borrowing": 590, "tga_end": 850},
        {"q": "2025Q4", "borrowing": 569, "tga_end": 850}, {"q": "2026Q1", "borrowing": 823, "tga_end": 900},
        {"q": "2026Q2", "borrowing": 466, "tga_end": 900}, {"q": "2026Q3", "borrowing": 671, "tga_end": 1000},
        {"q": "2026Q4", "borrowing": None, "tga_end": None, "note": "11/2 QRFE公布"}]})

    # coupon尺寸 2007+ (月度, 各期限)
    ck = {"2y": [("2007-01",18),("2009-06",44),("2011-01",35),("2015-01",26),("2019-06",40),("2021-06",60),("2023-06",42),("2024-06",69),("2026-10",69)],
          "3y": [("2007-01",12),("2009-06",40),("2011-01",32),("2015-01",24),("2019-06",38),("2021-06",58),("2023-06",40),("2024-06",58),("2026-10",58)],
          "5y": [("2007-01",13),("2009-06",42),("2011-01",35),("2015-01",35),("2019-06",41),("2021-06",62),("2023-06",43),("2024-06",70),("2026-10",70)],
          "7y": [("2009-03",22),("2010-01",29),("2015-01",29),("2019-06",32),("2021-06",62),("2023-06",35),("2024-06",44),("2026-10",44)],
          "10y": [("2007-01",8),("2009-06",21),("2011-01",24),("2015-01",21),("2019-06",24),("2021-06",41),("2023-06",35),("2024-06",42),("2026-10",42)],
          "20y": [("2020-05",20),("2021-06",27),("2022-06",16),("2024-06",16),("2026-10",16)],
          "30y": [("2007-01",5),("2009-06",13),("2011-01",16),("2015-01",13),("2019-06",16),("2021-06",27),("2023-06",21),("2024-06",25),("2026-10",25)]}
    all_m = [m for m, _ in _interp([("2007-01",0),("2026-10",0)])]
    tenors = {}
    for t, kn in ck.items():
        d = dict(_interp(kn))
        tenors[t] = [round(d[m], 0) if m in d else None for m in all_m]
    _write("coupon_sizes", {"sample": True, "months": all_m, "tenors": tenors})

    # WAM 1980+ (TBAC口径, 每QRA后校准)
    wam_k = [("1980-01",43.5),("1984-01",52),("1988-01",63),("1991-06",67),("1994-01",62),
             ("1997-01",58),("2001-01",70),("2005-06",54),("2008-12",49),("2012-01",62),
             ("2016-01",70),("2019-06",70),("2020-04",62.5),("2023-06",74),("2025-01",72),("2026-07",71)]
    _write("wam", {"sample": True, "series": [
        {"month": m, "wam": round(v, 1)} for m, v in _interp(wam_k)]})

    # 债务长史 1975+
    dl_k = [("1975-01",533),("1980-01",908),("1985-01",1823),("1990-01",3233),("1995-01",4974),
            ("2000-01",5674),("2005-01",7933),("2010-01",13562),("2015-01",18151),
            ("2020-01",23200),("2021-01",27750),("2023-01",31420),("2026-01",39400)]
    ng_k = [("1975-01",1689),("1980-01",2857),("1985-01",4339),("1990-01",5963),("1995-01",7639),
            ("2000-01",10250),("2005-01",13039),("2010-01",15049),("2015-01",18206),
            ("2020-01",21060),("2023-01",27360),("2026-01",30800)]
    dl, ng = dict(_interp(dl_k)), dict(_interp(ng_k))
    yrs = [y for y in range(1975, 2027)]
    _write("debt_long", {"sample": True, "years": yrs,
                         "total": [round(dl[f"{y}-01"], 0) for y in yrs],
                         "ngdp": [round(ng[f"{y}-01"], 0) for y in yrs]})
    ie_k = [("2016-07", 20), ("2019-07", 32), ("2021-07", 33), ("2022-12", 55),
            ("2023-12", 80), ("2024-12", 95), ("2026-07", 92)]
    _write("interest", {"sample": True, "series": [
        {"month": m, "expense_bn": round(v * (1.55 if m[5:7] in ("06", "12") else 1.0), 0)}
        for m, v in _interp(ie_k)]})
    print("示例完成。真实抓取: python scripts/fetch_us.py")


def main():
    if "--sample" in sys.argv:
        write_sample(); return
    run_group(["daily", "intraday", "weekly", "due:mts", "due:mspd"])  # 全量(手动兜底)


if __name__ == "__main__":
    main()
