#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
auctions_src.py — 拍卖数据的唯一入口: FiscalData + TreasuryDirect 双源。

背景(2026-12-30查实): FiscalData 的 auctions_query / upcoming_auctions 自2026-10中旬起上游停更,
接口仍返回200和旧数据, 所以抓取一直"成功"、页面却停住。TreasuryDirect (TA_WS) 每场拍卖后即更新。
做法: 历史取 FiscalData, 其最后一场之前10天起由 TreasuryDirect 补齐, 同一场(cusip+交割日)以 TreasuryDirect 为准;
FiscalData 恢复后两边自然重合, 不需要改代码。

字段统一成 FiscalData 的名字。校准: 同一场 2026-09-30 17周, 两源逐项金额完全一致。
TreasuryDirect 的 auctionDate 字段为空, 拍卖日在 competitiveAuctionCloseDate。
"""
from datetime import date, timedelta

TD = "https://www.treasurydirect.gov/TA_WS/securities/"
_cache = {}

# TreasuryDirect → FiscalData
_MAP = {
    "cusip": "cusip", "securityTerm": "security_term", "originalSecurityTerm": "original_security_term",
    "reopening": "reopening", "offeringAmount": "offering_amt", "grandTotalParAwarded": "total_accepted",
    "somaNoncompetitiveParAwarded": "soma_accepted", "highRate": "high_discnt_rate",
    "investmentRate": "high_investment_rate", "highYield": "high_yield", "highDiscountMargin": "high_discnt_margin",
    "bidToCoverRatio": "bid_to_cover_ratio", "privateHoldings": "est_pub_held_mat_by_type_amt",
    "somaHoldings": "soma_holdings", "maturingSecuritiesType": "mat_type",
    "primaryDealersCompetitiveParAwarded": "primary_dealer_accepted",
    "indirectBiddersCompetitiveParAwarded": "indirect_bidder_accepted",
    "directBiddersCompetitiveParAwarded": "direct_bidder_accepted",
    "floatingRate": "floating_rate", "inflationProtected": "inflation_index_security",
    "cashManagementBill": "cash_management_bill_cmb",
}
_DATES = {"competitiveAuctionCloseDate": "auction_date", "announcementDate": "announcemt_date",
          "issueDate": "issue_date", "maturityDate": "maturity_date", "maturingDate": "mat_date"}


def _norm(r):
    o = {b: (r.get(a) or None) for a, b in _MAP.items()}
    o.update({b: (r.get(a) or "")[:10] or None for a, b in _DATES.items()})
    # FiscalData口径: TIPS/FRN的security_type也是Note/Bond, 用旗标列区分; CMB归Bill
    o["security_type"] = {"TIPS": "Note", "FRN": "Note", "CMB": "Bill"}.get(r.get("type"), r.get("type"))
    if r.get("type") == "TIPS" and (r.get("originalSecurityTerm") or "").startswith("30"):
        o["security_type"] = "Bond"
    o["kind"] = r.get("type")
    return o


def _get(path, params, tries=3):
    import time
    import requests
    for i in range(tries):
        try:
            r = requests.get(TD + path, params=dict(params, format="json"), timeout=60)
            r.raise_for_status()
            d = r.json()
            if not isinstance(d, list):
                raise RuntimeError(f"返回非列表: {str(d)[:120]}")
            return d
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(3 * (i + 1))


def td_search(start, end):
    """交割日区间内的全部场次(含已公告未拍卖)。"""
    key = (start, end)
    if key not in _cache:
        _cache[key] = [_norm(r) for r in _get("search", {"startDate": start, "endDate": end, "dateFieldName": "issueDate"})]
    return _cache[key]


def td_upcoming():
    return [_norm(r) for r in _get("upcoming", {})]


def kind(r):
    """Bill | CMB | Note | Bond | TIPS | FRN"""
    if r.get("kind"): return r["kind"]
    yes = lambda k: str(r.get(k) or "").lower() in ("yes", "y", "true")
    if yes("cash_management_bill_cmb"): return "CMB"
    if yes("inflation_index_security"): return "TIPS"
    if yes("floating_rate"): return "FRN"
    return r.get("security_type")


def merge(fd, today=None, start=None):
    """fd: FiscalData记录(升序或降序均可) → 补齐到今天的记录, 按拍卖日升序; 未拍卖的已公告场次不计入。"""
    today = today or date.today()
    clean = lambda r: {k: (None if v == "null" else v) for k, v in r.items()}
    fd = [clean(r) for r in fd]
    last = max((r["auction_date"] for r in fd if r.get("auction_date")), default=None)
    lo = date.fromisoformat(last) - timedelta(days=10) if last else (start or today - timedelta(days=400))
    td = td_search(lo.isoformat(), (today + timedelta(days=20)).isoformat())
    td = [r for r in td if r.get("total_accepted") and (r.get("auction_date") or "9") <= today.isoformat()]
    out = {(r.get("cusip"), r.get("issue_date") or r.get("auction_date")): r for r in fd}
    n0 = len(out)
    for r in td:
        k = (r["cusip"], r["issue_date"])
        out[k] = {**out.get(k, {}), **{a: b for a, b in r.items() if b is not None}}
    if len(out) > n0:
        print(f"    拍卖: FiscalData 止于 {last}, TreasuryDirect 补 {len(out) - n0} 场")
    return sorted(out.values(), key=lambda r: r.get("auction_date") or "")
