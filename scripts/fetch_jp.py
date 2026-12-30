"""日本财政数据抓取 (data/jp)。稳定源自动; Excel/PDF源为对话锚。金额单位: ¥T(T¥)除注明外。"""
import json, sys, time, os
from pathlib import Path
from datetime import date, datetime, timedelta

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "jp"
OUT.mkdir(parents=True, exist_ok=True)
TODAY = date.today()


def _write(name, obj):
    obj["fetched_at"] = datetime.utcnow().isoformat(timespec="seconds")
    (OUT / f"{name}.json").write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    print(f"  data/jp/{name}.json")


def _mnum(m): return int(m[:4])*12 + int(m[5:7])


def _interp(knots):
    out = []
    for (m0, v0), (m1, v1) in zip(knots, knots[1:]):
        a, b = _mnum(m0), _mnum(m1)
        for k in range(a, b):
            y, mm = divmod(k-1, 12)
            out.append((f"{y}-{mm+1:02d}", v0 + (v1-v0)*(k-a)/(b-a)))
    out.append(knots[-1]); return out


def _era_to_iso(s):
    """和暦(S/H/R+年.月.日)→ISO; 已是西暦则原样。"""
    s = s.strip()
    if not s: return None
    if s[0] in "SHR":
        base = {"S": 1925, "H": 1988, "R": 2018}[s[0]]
        parts = s[1:].split(".")
        if len(parts) == 3:
            return f"{base+int(parts[0])}-{int(parts[1]):02d}-{int(parts[2]):02d}"
        return None
    for fmt in ("%Y/%m/%d", "%Y-%m-%d", "%Y.%m.%d"):
        try: return datetime.strptime(s, fmt).date().isoformat()
        except ValueError: pass
    return None


# ---------------------------------------------------------------- 真实抓取
def fetch_jgb_yields():
    """財務省 国債金利情報 CSV(Shift-JIS, 和暦): 当年+全史。日频, 1974+。"""
    import requests, csv, io
    urls = ["https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/historical/jgbcme_all.csv",
            "https://www.mof.go.jp/jgbs/reference/interest_rate/jgbcme.csv",
            "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/jgbcme.csv",
            "https://www.mof.go.jp/jgbs/reference/interest_rate/jgbcm.csv"]
    # 累积档: 历史文件若不可得, 当月文件逐日并入
    p_arch = OUT / "jgb_yields.json"
    if p_arch.exists():
        arch = json.loads(p_arch.read_text(encoding="utf-8"))
        if not arch.get("sample"):
            for i, d in enumerate(arch.get("dates", [])):
                byd_prev = {k: arch["series"][k][i] for k in arch["series"] if arch["series"][k][i] is not None}
                if byd_prev: globals().setdefault("_ARCH", {})[d] = byd_prev
    TEN = {"1年": "1y", "2年": "2y", "5年": "5y", "10年": "10y", "20年": "20y", "30年": "30y", "40年": "40y"}
    byd = dict(globals().get("_ARCH", {}))
    got = 0
    diag = []
    for u in urls:
        try:
            r = requests.get(u, headers={"User-Agent": "Mozilla/5.0"}, timeout=90)
            diag.append(f"URL {u.rsplit('/',1)[-1]} status={r.status_code} bytes={len(r.content)} ctype={r.headers.get('content-type')}")
            if r.status_code != 200: continue
            text = r.content.decode("shift_jis", "ignore")
            rows = list(csv.reader(io.StringIO(text)))
            diag.append("首5行: " + " || ".join(",".join(x)[:120] for x in rows[:5]))
            diag.append("末2行: " + " || ".join(",".join(x)[:120] for x in rows[-2:]))
            hdr_i = next((i for i, row in enumerate(rows) if any(("10年" in c) or (c.strip().upper() == "10Y") for c in row)), None)
            if hdr_i is None: continue
            hdr = [c.strip() for c in rows[hdr_i]]
            idx = {TEN[h]: i for i, h in enumerate(hdr) if h in TEN}
            if not idx:   # 英文表头
                EN = {"1Y": "1y", "2Y": "2y", "5Y": "5y", "10Y": "10y", "20Y": "20y", "30Y": "30y", "40Y": "40y"}
                idx = {EN[h.upper()]: i for i, h in enumerate(hdr) if h.upper() in EN}
            for row in rows[hdr_i+1:]:
                if not row or not row[0].strip(): continue
                d = _era_to_iso(row[0])
                if not d: continue
                rec = {}
                for k, i in idx.items():
                    try: rec[k] = float(row[i])
                    except (ValueError, IndexError): pass
                if rec: byd[d] = rec; got += 1
        except Exception as e:
            print(f"  jgb csv 失败 {u.rsplit('/',1)[-1]}: {e}")
    (OUT / "_debug_jgb.txt").write_text(f"parsed={len(byd)} got={got}\n" + "\n".join(diag), encoding="utf-8")
    if got == 0:
        print("  !! JGB利率零命中, 保留上一版"); return
    if len(byd) < 500:
        print(f"  JGB利率累积档 {len(byd)}日 (历史文件未得, 逐日增长)")
    ds = sorted(byd)
    _write("jgb_yields", {"sample": False, "dates": ds,
                          "series": {k: [byd[d].get(k) for d in ds] for k in TEN.values()}})


def _fred_csv(sid):
    import requests, csv, io
    r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv", params={"id": sid}, timeout=60)
    r.raise_for_status()
    out = []
    for row in csv.DictReader(io.StringIO(r.text)):
        d = row.get("DATE") or row.get("observation_date"); v = row.get(sid)
        if d and v and v != ".": out.append((d, float(v)))
    return out


def fetch_macro_jp():
    """FRED镜像 + IMF WEO: 名目GDP, 债务/GDP, 财政收支, BOJ总资产 (weekly)。"""
    import requests
    out = {"sample": False}
    try:
        g = _fred_csv("JPNNGDP")           # 季度SAAR, 十亿円
        byy = {}
        for d, v in g: byy.setdefault(int(d[:4]), []).append(v)
        out["ngdp"] = {str(y): round(sum(v)/len(v)/1000, 1) for y, v in byy.items()}   # →¥T
    except Exception as e: print(f"  JPNNGDP失败: {e}")
    try:
        out["boj_assets"] = [{"month": d[:7], "t_yen": round(v/10000, 1)} for d, v in _fred_csv("JPNASSETS")]  # 億→兆
    except Exception as e: print(f"  JPNASSETS失败: {e}")
    try:
        out["jgb10y_m"] = [{"month": d[:7], "rate": round(v, 3)} for d, v in _fred_csv("IRLTLT01JPM156N")]
    except Exception as e: print(f"  IRLTLT失败: {e}")
    for key, ind in (("debt_gdp", "GGXWDG_NGDP"), ("bal_gdp", "GGXCNL_NGDP"), ("pb_gdp", "GGXONLB_NGDP")):
        try:
            r = requests.get(f"https://www.imf.org/external/datamapper/api/v1/{ind}/JPN", timeout=60)
            vals = (r.json().get("values") or {}).get(ind, {}).get("JPN", {})
            out[key] = {y: round(v, 1) for y, v in vals.items()}
        except Exception as e: print(f"  IMF {ind}失败: {e}")
    if len(out) < 4:
        print("  !! macro_jp不足, 保留上一版"); return
    _write("macro_jp", out)


# ---------------------------------------------------------------- 尽力自动三项 (2026-11 接入)
UA = {"User-Agent": "fiscal-monitor (+https://github.com/infiniteprogress27/fiscal-monitor)"}
MOF = "https://www.mof.go.jp"


def _debug(name, obj):
    (OUT / f"_debug_{name}.json").write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def _flat(html):
    """HTML→单行纯文本: 去标签/空白, 全角数字→半角, ▲→负号。"""
    import re, html as H
    t = re.sub(r"<script.*?</script>|<style.*?</style>|<!--.*?-->", "", html, flags=re.S)
    t = H.unescape(re.sub(r"<[^>]+>", "", t))
    t = t.translate(str.maketrans("０１２３４５６７８９．，", "0123456789.,"))
    return re.sub(r"[\s　|]+", "", t).replace("▲", "-")


def _oku(s):
    """'1兆5,126億円' → 15126 (億円)。"""
    import re
    m = re.search(r"(?:(\d+)兆)?([\d,]+)億(?:([\d,]+)万)?円", s or "") or re.search(r"(\d+)兆()()円", s or "")
    if not m: return None
    return int(m.group(1) or 0)*10000 + int((m.group(2) or "0").replace(",", "")) + int((m.group(3) or "0").replace(",", ""))/10000


def _jp_tenor(name):
    """招标对象名 → 期限标签; 国库短期证券(T-bill)不收。"""
    import re
    n = name.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    if "国庫短期証券" in n: return None
    if "流動性供給" in n:
        m = re.search(r"(\d+)年超(\d+)年", n)
        return f"流动性供给{m.group(1)}-{m.group(2)}年" if m else "流动性供给"
    m = re.search(r"(\d+)年", n)
    if not m: return None
    if "物価連動" in n: return f"{m.group(1)}年物价联动"
    if "クライメート" in n: return f"{m.group(1)}年GX"
    if "利付国債" in n: return f"{m.group(1)}年"
    return None


def _auction_result(txt):
    """逐场结果页纯文本 → btc/tail_bp/size_t。字段校准(2026-11, resul20261110/20261022):
    利付债: 6.价格竞争 应募额/募入决定额/(募入最高利回り)/(募入平均利回り); 7.第Ⅰ非价格 募入决定额。
    流动性供给: 应募额/募入决定额/募入最大利回格差/募入平均利回格差(▲=负, 也有+号)。
    40年(利回り竞争)与GX(单一价格)无平均利回り, 尾差留空。
    倍数=应募额/价格竞争募入决定额; 尾差=(最高-平均)利回り×100bp; 规模=价格竞争+第Ⅰ非价格(不含第Ⅱ)。"""
    import re
    out = {}
    i_nc = txt.find("第Ⅰ非価格", max(txt.find("応募額"), 0))   # 导语句也含"第Ⅰ非価格", 从应募额之后找
    comp_part = txt[:i_nc] if i_nc > 0 else txt
    bid = _oku(comp_part[comp_part.find("応募額"):][:40]) if "応募額" in comp_part else None
    j = comp_part.find("募入決定額")
    alloc = _oku(comp_part[j:j+40]) if j >= 0 else None
    nc1 = None
    if i_nc > 0:
        k = txt.find("募入決定額", i_nc)
        nc1 = _oku(txt[k:k+40]) if k >= 0 else None
    if bid and alloc:
        out["btc"] = round(bid/alloc, 2)
        out["size_t"] = round((alloc + (nc1 or 0))/10000, 2)
    hi = re.search(r"募入最高利回り）?（?([+-]?[\d.]+)％", txt) or re.search(r"募入最大利回格差（?([+-]?[\d.]+)％", txt)
    av = re.search(r"募入平均利回り）?（?([+-]?[\d.]+)％", txt) or re.search(r"募入平均利回格差（?([+-]?[\d.]+)％", txt)
    if hi and av:
        out["tail_bp"] = round((float(hi.group(1)) - float(av.group(1)))*100, 1)
        if "利回格差" not in txt: out["yield"] = float(av.group(1))
    return out


def parse_outlook(txt, ym):
    """「当月中見込」表: 当月公募発行見込合计 + 次月各期限单场区间。ym='YYYY-MM'(当月)。"""
    import re
    t = re.sub(r"[\s　|]+", "", txt.translate(str.maketrans("０１２３４５６７８９．", "0123456789.")))
    n = int(ym[:4])*12 + int(ym[5:]); nxt = f"{n // 12}-{n % 12 + 1:02d}"
    m = re.search(r"公募発行見込額約([\d.]+)兆円", t)
    det = [[k + ("年" if u == "年" else "个月"), float(a), float(b or a), int(c)]
           for k, u, a, b, c in re.findall(r"(\d+)(ヶ月|か月|カ月|年)約([\d.]+)(?:[～〜~]([\d.]+))?兆円[×x](\d+)回", t[t.find("公募発行見込額は次のとおり"):] if "公募発行見込額は次のとおり" in t else "")]
    return ([{"month": ym, "tbill_total_t": float(m[1])}] if m else []) + ([{"month": nxt, "detail": det}] if det else [])


def fetch_flows_jp():
    """財政資金対民間収支: 逐月实绩(YYYYMM.xls) + 当月、次月国库短期证券公募发行见込(YYYYMMa.xlsx)。每月第2个工作日前后公布。"""
    import io, re, xlrd, openpyxl
    p = OUT / "treasury_flows.json"
    old = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    have = {r["month"]: r for r in old.get("series", [])}
    base = f"{MOF}/policy/exchequer/reference/receipts_payments"
    idx = _get(f"{base}/data.htm").content.decode("utf-8", "ignore")
    for ym in sorted(set(re.findall(r'href="[^"]*?(20\d{4})\.xls"', idx))):
        k = f"{ym[:4]}-{ym[4:]}"
        if k in have or k < "2023-04": continue
        ws = xlrd.open_workbook(file_contents=_get(f"{base}/{ym}.xls").content).sheet_by_index(0)
        rows = [[x for x in ws.row_values(i) if x not in ("", None)] for i in range(ws.nrows)]
        def row(test):                               # 行标签后依次为 受(实绩,前年) 払(实绩,前年) 収支尻(实绩,前年,差)
            r = next(r for r in rows if test("".join(str(x) for x in r if isinstance(x, str)).replace("\u3000", "").replace(" ", "")))
            return [round(x / 10000, 2) for x in r if isinstance(x, float)]
        a, g = row(lambda s: "（1＋2）" in s), row(lambda s: s.startswith("国債（1年超"))
        b, z = row(lambda s: s == "国庫短期証券"), row(lambda s: "（7＋8）" in s)
        have[k] = {"month": k, "receipts": a[0], "payments": a[2], "jgb_gross": g[0], "jgb_redeem": g[2],
                   "tbill_gross": b[0], "tbill_redeem": b[2], "balance": z[4]}
    out = old.get("outlook", {})
    la = max(re.findall(r'href="[^"]*?(20\d{4})a\.xlsx"', idx) or [None])
    if la:
        wb = openpyxl.load_workbook(io.BytesIO(_get(f"{base}/{la}a.xlsx").content), data_only=True)
        txt = "\n".join("|".join(str(c) for c in r if c is not None) for r in wb.worksheets[0].iter_rows(values_only=True))
        ms = parse_outlook(txt, f"{la[:4]}-{la[4:]}")
        if len(ms) == 2: out = {"as_of": _wareki(txt.translate(str.maketrans("０１２３４５６７８９", "0123456789"))) or la, "url": f"{base}/{la}a.pdf", "months": ms}
        else: _debug("flows_jp", {"url": la, "text": txt[-1500:]}); print("  !! 国库短期证券发行见込解析不全, 保留上一版")
    ser = [have[k] for k in sorted(have)]
    _write("treasury_flows", {**{k: v for k, v in old.items() if k in ("note", "seed_version")}, "sample": False, "as_of": f"{ser[-1]['month']} 实绩",
                              "series": ser, "outlook": out})
    print(f"  flows_jp: {len(ser)}月, 末 {ser[-1]['month']}, 见込 {[m['month'] for m in out.get('months', [])]}")


def _wareki(s):
    """'令和9年3月15日' → 2027-03-15"""
    import re
    m = re.search(r"令和(\d+|元)年(\d+)月(\d+)日", s or "")
    return date(2018 + (1 if m[1] == "元" else int(m[1])), int(m[2]), int(m[3])).isoformat() if m else None


def _get(u, tries=3):
    import requests
    for k in range(tries):
        try: return requests.get(u, headers=UA, timeout=30)
        except requests.RequestException:
            if k == tries - 1: raise
            time.sleep(2)


def fetch_tbill_jp():
    """国库短期证券: 財務省入札カレンダー(提前约3个月给日期) + 发行预定额(约提前一周) + 结果页(规模/发行日/償還期限)。累积档按招标日+期限保留。"""
    import re
    p = OUT / "tbill_jp.json"
    old = {(r["date"], r["tenor"]): r for r in (json.loads(p.read_text(encoding="utf-8")).get("records", []) if p.exists() else [])}
    lo_have = min([k[0] for k in old] or ["9999"])
    n0 = TODAY.year*12 + TODAY.month - 1
    rows, fails = [], []
    for k in range(-2 if lo_have <= (TODAY - timedelta(days=700)).isoformat() else -24, 4):     # 24个月: 1年期到期量需要
        y, m = divmod(n0 + k, 12); m += 1
        r = _get(f"{MOF}/jgbs/auction/calendar/{y % 100:02d}{m:02d}.htm")
        if r.status_code != 200: continue
        h = r.content.decode("utf-8", "ignore")
        for tr in re.findall(r"<tr.*?</tr>", h, flags=re.S):
            t = _flat(tr).translate(str.maketrans("０１２３４５６７８９", "0123456789"))
            dm, tn = re.search(r"(\d+)月(\d+)日", t), re.search(r"国庫短期証券（(\d+)(ヶ月|か月|カ月|ヵ月|年)", t)
            if not dm or not tn: continue
            tenor = tn[1] + ("年" if tn[2] == "年" else "个月")
            res, ann = re.search(r"tbill/tbill_nyusatsu/resul\d{8}[a-z]?\.htm", tr), re.search(r"tbill/tbill_auct/auct\d{8}[a-z]?\.htm", tr)
            rows.append((date(y, int(dm[1]), int(dm[2])).isoformat(), tenor, res and res[0], ann and ann[0]))
    if not rows: print("  !! 国库短期证券日历零命中, 保留上一版"); return
    keep = {k: v for k, v in old.items() if v.get("done")}

    def one(row):
        d, tenor, res, ann = row
        rec = {"date": d, "tenor": tenor, "size_t": None, "issue": None, "maturity": None, "done": False}
        try:
            if res and d <= TODAY.isoformat():
                t = _flat(_get(f"{MOF}/jgbs/auction/calendar/{res}").content.decode("utf-8", "ignore"))
                b = t[t.rfind("名称及び記号"):]
                al = [_oku(b[x.start():x.start() + 40]) for x in re.finditer("募入決定額", b)]
                al = [a for a in al if a]
                rec.update(size_t=round(sum(al[:2]) / 10000, 3) if al else None, issue=_wareki(b[b.find("発行日"):][:30]), maturity=_wareki(b[b.find("償還期限"):][:30]))
                rec["done"] = bool(al and rec["issue"] and rec["maturity"])
                y_ = re.search(r"募入平均利回り）?\s*（?([+-]?[\d.]+)％", b); rec["yield"] = float(y_[1]) if y_ else None
                if not rec["done"]: fails.append({"url": res, "text": b[:500]})
            elif ann:
                t = _flat(_get(f"{MOF}/jgbs/auction/calendar/{ann}").content.decode("utf-8", "ignore"))
                m_ = re.search(r"発行予定額額面金額で([\d,兆億万]+円)", t)
                v = _oku(m_[1]) if m_ else None
                i, j = t.rfind("発行予定日"), t.rfind("償還予定日")
                rec.update(size_t=round(v / 10000, 3) if v else None, issue=_wareki(t[i:i + 30]) if i > 0 else None, maturity=_wareki(t[j:j + 30]) if j > 0 else None, announced=bool(v))
                if not v: fails.append({"url": ann, "text": t[-1500:-500]})
            time.sleep(0.15)
        except Exception as e:
            fails.append({"url": res or ann, "err": str(e)})
        return rec
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(4) as ex:
        for rec in ex.map(one, [r for r in rows if (r[0], r[1]) not in keep]): keep[(rec["date"], rec["tenor"])] = rec
    out = [r for r in sorted(keep.values(), key=lambda r: (r["date"], r["tenor"])) if r["date"] >= (TODAY - timedelta(days=800)).isoformat()]
    if fails: _debug("tbill_jp", {"fails": fails[:20]})
    _write("tbill_jp", {"sample": False, "records": out})
    print(f"  tbill_jp: {len(out)}场, 结果{sum(r['done'] for r in out)}, 已公告{sum(bool(r.get('announced')) for r in out)}, 失败{len(fails)}")


def fetch_auctions_jp():
    """財務省 入札カレンダー(YYMM.htm) → 利付债/物价联动/GX/流动性供给 逐场; 已过场次抓结果页, 未来场次抓发行预定额。
    累积档: 已有真实记录按(date,tenor)保留, 只补抓缺结果的场次。"""
    import re
    p = OUT / "auctions_jp.json"
    old = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    keep = {(r["date"], r["tenor"]): r for r in (old.get("records", []) if not old.get("sample") else [])}
    months = []
    lo_have = min([k[0] for k in keep] or ["9999"])      # 首次补13个月历史, 之后只滚动近端; 日历提前公布约3个月
    for k in range(-2 if lo_have <= (TODAY - timedelta(days=330)).isoformat() and all(r.get("issue") for r in keep.values() if r.get("btc")) else -12, 4):
        y, m = divmod(TODAY.year*12 + TODAY.month - 1 + k, 12)
        months.append((y, m + 1))
    rows, diag, skipped = [], [], []
    for y, m in months:
        u = f"{MOF}/jgbs/auction/calendar/{y % 100:02d}{m:02d}.htm"
        try:
            r = _get(u)
            diag.append(f"{u.rsplit('/', 1)[-1]} status={r.status_code} bytes={len(r.content)}")
            if r.status_code != 200: continue
            html = r.content.decode("utf-8", "ignore")
        except Exception as e:
            diag.append(f"{u} 失败 {e}"); continue
        # 只取第一张表((1)国债入札), 买入消却/借入金表不收
        t0 = html.find("<table"); t1 = html.find("</table>", t0)
        for tr in re.findall(r"<tr.*?</tr>", html[t0:t1], flags=re.S):
            cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, flags=re.S)
            if len(cells) < 3: continue
            dm = re.search(r"(\d+)月(\d+)日", _flat(cells[0]))
            if not dm: continue
            name = _flat(cells[1]); tenor = _jp_tenor(name)
            if not tenor:
                if "国庫短期証券" not in name: skipped.append(name)
                continue
            d = date(y, int(dm.group(1)), int(dm.group(2))).isoformat()
            res = re.search(r"/jgbs/auction/calendar/nyusatsu/resul\d{8}[a-z]?\.html?", tr)
            yot = re.search(r"/jgbs/auction/calendar/yotei/auct\d{8}[a-z]?\.htm", tr)
            rows.append({"date": d, "tenor": tenor, "name": name,
                         "res": MOF + res.group(0) if res else None, "yot": MOF + yot.group(0) if yot else None})
    if not rows:
        _debug("auctions_jp", {"diag": diag, "skipped": skipped[:40]})
        print("  !! JP招标日历零命中, 保留上一版"); return
    recs, fails = dict(keep), []
    def one(row):
        key = (row["date"], row["tenor"])
        cur = dict(recs.get(key) or {"date": row["date"], "tenor": row["tenor"], "size_t": None, "btc": None, "tail_bp": None})
        if cur.get("btc") is not None and cur.get("issue"):
            return key, cur
        try:
            if row["res"] and row["date"] <= TODAY.isoformat():
                txt = _flat(_get(row["res"]).content.decode("utf-8", "ignore"))
                got = _auction_result(txt)
                if got.get("btc") is None: fails.append({"url": row["res"], "text": txt[txt.find("記"):][:600]})
                k = txt.find("発行日")
                cur.update({x: v for x, v in got.items() if v is not None or x not in cur}, issue=_wareki(txt[k:k + 22]) if k >= 0 else None)
            elif row["yot"] and not (cur.get("size_t") and cur.get("issue")):
                txt = _flat(_get(row["yot"]).content.decode("utf-8", "ignore"))
                m = re.search(r"発行予定額額面金額で([\d,兆億万]+円)", txt)   # 面包屑也含"発行予定額"
                v = _oku(m.group(1)) if m else None
                if v: cur["size_t"] = round(v/10000, 2)
                k = txt.rfind("発行予定日"); cur["issue"] = _wareki(txt[k:k + 22]) if k >= 0 else None
            time.sleep(0.15)
        except Exception as e:
            fails.append({"url": row["res"] or row["yot"], "err": str(e)})
        return key, cur
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(4) as ex:
        for key, cur in ex.map(one, rows): recs[key] = cur
    _debug("auctions_jp", {"diag": diag, "calendar_rows": len(rows), "skipped": skipped[:40], "fails": fails[:20]})
    out = sorted(recs.values(), key=lambda r: (r["date"], r["tenor"]))
    lo = (TODAY - timedelta(days=730)).isoformat()
    out = [r for r in out if r["date"] >= lo]
    n_res = sum(1 for r in out if r.get("btc") is not None)
    if n_res == 0:
        print("  !! JP招标结果零解析, 保留上一版 (见_debug_auctions_jp)"); return
    _write("auctions_jp", {"sample": False, "records": out,
        "note": "财务省入札カレンダー+逐场结果页(利付债/物价联动/GX/流动性供给, 不含国库短期证券); 倍数=应募额/价格竞争募入决定额; "
                "尾差=(募入最高-平均)利回り bp, 流动性供给为利回格差之差; 规模=价格竞争+第Ⅰ非价格(¥T)"})
    print(f"  JP招标 {len(out)}场 (结果{n_res} · 解析失败{len(fails)})")


TAX_IDX = f"{MOF}/tax_policy/reference/taxes_and_stamp_revenues/data.htm"


def _tax_sheet(content, fname):
    """収入額調 单月文件 → (fy, month_label, rows{税目: (预算, 累计, 前年度决算)})。
    字段校准(2026-11): 表头第0行标题'令和N年度 [M年]K月末'; 一般会计分计/所得税計/法人税/消費税行;
    列2=预算额(补正后), 列4=累计(出纳整理月为决算额概数), 列6=前年度决算额(仅常规月, 出纳整理月列6为上年同月)。单位百万円。
    文件名: YYYYMMs=新年度4/5月, 无s的YYYY04/05=上年度出纳整理期; 2023-03前为.xlsx; 标题数字可能全角。"""
    import re
    if fname.endswith(".xlsx"):
        import openpyxl, io
        ws = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True).worksheets[0]
        grid = [[("" if c is None else c) for c in row] for row in ws.iter_rows(values_only=True)]
    else:
        import xlrd
        sh = xlrd.open_workbook(file_contents=content).sheet_by_index(0)
        grid = [sh.row_values(r) for r in range(sh.nrows)]
    title = "".join(str(c) for row in grid[:2] for c in row)
    t = re.search(r"令和\s*(\d+)\s*年度.*?(\d+)\s*月末", title)
    if not t: return None
    fy = 2018 + int(t.group(1)); mon = int(t.group(2))
    settle = (mon in (4, 5)) and fy < int(fname[:4])          # 出纳整理期(上年度4/5月)
    hdr = "".join(str(c) for row in grid[3:8] for c in row)
    rows = {}
    for row in grid:
        a, b = str(row[0]).strip(), str(row[1]).strip() if len(row) > 1 else ""
        key = {"一般会計分計": "total", "法人税": "corp", "消費税": "vat"}.get(a.replace(" ", "")) or ("income" if b == "計" else None)
        if not key or key in rows: continue
        def num(i):
            try: return float(row[i])
            except (ValueError, TypeError, IndexError): return None
        if mon == 4 and not settle:   # 新年度4月文件少一组累计列: 列3=4月分即累计(常为负, 退税), 无前年度决算列
            rows[key] = (num(2), num(3), None)
        else:
            rows[key] = (num(2), num(4), None if settle else num(6))
    if "total" not in rows: return None
    return {"fy": fy, "month": mon, "settle": settle, "revised": "補正" in hdr, "rows": rows}


def fetch_tax_jp():
    """財務省 租税及び印紙収入、収入額調(月度Excel, 2023-02起) → 各财年累计路径+最新税种进度。"""
    import requests, re
    r = requests.get(TAX_IDX, headers=UA, timeout=60)
    if r.status_code != 200:
        _debug("tax_jp", {"index_status": r.status_code}); print(f"  !! 税收目录 {r.status_code}, 保留上一版"); return
    files = sorted(set(re.findall(r'href="\./(\d{6}s?\.xlsx?)"', r.content.decode("utf-8", "ignore"))))
    parsed, bad = [], []
    for f in files:
        try:
            c = requests.get(TAX_IDX.rsplit("/", 1)[0] + "/" + f, headers=UA, timeout=60)
            s = _tax_sheet(c.content, f) if c.status_code == 200 else None
            (parsed.append(s) if s else bad.append({"file": f, "status": c.status_code}))
        except Exception as e:
            bad.append({"file": f, "err": str(e)})
        time.sleep(0.3)
    _debug("tax_jp", {"files": len(files), "parsed": len(parsed), "bad": bad[:20]})
    if not parsed:
        print("  !! 税收Excel零解析, 保留上一版"); return
    order = [4, 5, 6, 7, 8, 9, 10, 11, 12, 1, 2, 3]
    paths, settle = {}, {}
    for s in parsed:
        tot = s["rows"]["total"][1]
        if tot is None: continue
        if s["settle"]:
            if s["month"] == 5: settle[s["fy"]] = round(tot/1e6, 1)
            continue
        paths.setdefault(s["fy"], {})[order.index(s["month"])] = round(tot/1e6, 1)
    cur = max(paths)
    fys = sorted(fy for fy, p in paths.items() if fy == cur or len(p) >= 10)[-4:]   # 4月新年度多为"－", 不以4月判全
    latest = max((s for s in parsed if s["fy"] == cur and not s["settle"]), key=lambda s: order.index(s["month"]))
    bud = latest["rows"]["total"][0]
    series = {}
    for fy in fys:
        p = paths[fy]; n = max(p) + 1
        lab = f"FY{fy}(实绩)" if fy == cur else f"FY{fy}(决算{settle[fy]:.1f})" if fy in settle else f"FY{fy}"
        if fy == cur:
            series[f"FY{fy}({'补正后' if latest['revised'] else '当初'}预算)"] = [round(bud/1e6, 1)]*12
        series[lab] = [p.get(i) for i in range(n)]
    # 实绩线放最后(视图以'实绩'加粗, '当初'虚线)
    series = dict(sorted(series.items(), key=lambda kv: ("实绩" in kv[0], "预算" in kv[0], kv[0])))
    R = latest["rows"]
    def trio(k):
        v = R.get(k, (None, None, None)); return v
    oth = tuple((R["total"][i] - sum((R.get(k, (0, 0, 0))[i] or 0) for k in ("income", "corp", "vat"))) if R["total"][i] is not None else None
                for i in range(3))
    by = []
    for nm, v in (("所得税", trio("income")), ("法人税", trio("corp")), ("消费税", trio("vat")), ("其他", oth), ("合计", R["total"])):
        b, c, pr = v
        by.append((nm, round(b/1e6, 2) if b else None, round(pr/1e6, 2) if pr else None, round(c/1e6, 2) if c is not None else None))
    mlab = f"{latest['month']}月末"
    _write("tax_progress", {"sample": False, "months": ["4月", "5月", "6月", "7月", "8月", "9月", "10月", "11月", "12月", "1月", "2月", "3月"],
        "fys": series, "by_tax": by, "fy": cur, "cum_label": mlab, "settle": {str(k): v for k, v in settle.items()},
        "as_of": f"FY{cur} {mlab}实绩",
        "note": f"财务省収入額調(一般会计分, ¥T); 曲线为4月起各月末累计, 止于3月末——4/5月出纳整理期另计入当年度决算, 故3月末低于决算约两成; "
                f"预算线={'补正后' if latest['revised'] else '当初'}预算额"})
    print(f"  JP税收 {len(parsed)}文件 · FY{cur} {mlab} ¥{R['total'][1]/1e6:.1f}T")


FOF_API = "https://www.stat-search.boj.or.jp/api/v1/getDataCode"
# 资金循环 国債・財投債(A311)+国庫短期証券(A310), 资产侧存量(億円)。部门码: 110中央银行 120存款取扱机构 130保险·年金基金
# 424公的年金(社会保障基金内, 与130不重叠) 500海外 700合计; 家庭·其他=合计-前五。
FOF_SECTORS = [("日本银行", "110"), ("银行等", "120"), ("保险·年金", "130"), ("海外", "500"), ("公的年金", "424")]


def fetch_holders_jp():
    """日银 时系列统计检索站 API (db=FF, JSON) → 国债+国库短期证券持有者份额, 2012Q1+。"""
    import requests
    codes = [f"FOF_FFAS{s}A{i}" for _, s in FOF_SECTORS + [("合计", "700")] for i in ("311", "310")]
    r = requests.get(FOF_API, params={"format": "json", "lang": "jp", "db": "FF", "startDate": "201201", "code": ",".join(codes)},
                     headers=UA, timeout=90)
    try: js = r.json()
    except ValueError: js = {}
    res = {x["SERIES_CODE"]: dict(zip(x["VALUES"]["SURVEY_DATES"], x["VALUES"]["VALUES"])) for x in js.get("RESULTSET", []) if x.get("VALUES")}
    if len(res) < len(codes):
        _debug("holders_jp", {"status": r.status_code, "msg": js.get("MESSAGE"), "got": sorted(res), "want": codes, "head": r.text[:800]})
        print(f"  !! 资金循环API缺序列({len(res)}/{len(codes)}), 保留上一版"); return
    def amt(sec, q):
        a, b = res[f"FOF_FFAS{sec}A311"].get(q), res[f"FOF_FFAS{sec}A310"].get(q)
        return None if a is None or b is None else a + b
    qs = sorted(q for q in res["FOF_FFAS700A311"] if amt("700", q))
    shares = {k: [] for k, _ in FOF_SECTORS}; shares["家庭·其他"] = []; tot = []
    for q in qs:
        T = amt("700", q); acc = 0
        for k, s in FOF_SECTORS:
            v = amt(s, q); shares[k].append(round(100*v/T, 1) if v is not None else None); acc += v or 0
        shares["家庭·其他"].append(round(100*(T-acc)/T, 1)); tot.append(round(T/10000, 1))
    upd = max(x.get("LAST_UPDATE", 0) for x in js["RESULTSET"])
    _write("holders_jp", {"sample": False, "quarters": [f"{str(q)[:4]}Q{int(str(q)[4:])}" for q in qs], "shares": shares, "total_t": tot,
        "as_of": f"{str(qs[-1])[:4]}Q{int(str(qs[-1])[4:])} · 日银更新{upd}",
        "note": "资金循环统计(日银, 季度存量): 国债·财投债+国库短期证券合计, 资产侧持有者份额%; 银行等=存款取扱机构(含邮储), 公的年金=社会保障基金内公的年金, 家庭·其他=合计减前五"})
    print(f"  JP持有者 {len(qs)}季 · 最新{qs[-1]} 日银{shares['日本银行'][-1]}%")



# ---------------------------------------------------------------- 人工锚的版本覆盖
# 机制: 人工核实的锚在 SEED_VERSION 里登记核实日。data/jp/<名>.json 缺失, 或文件里的 seed_version 早于登记值(旧文件没有该字段, 视为最早)
#       → 用代码里的内容覆盖; 相等或更新则不动。覆盖后文件带上 seed_version, 之后每次运行不再重写。
# 更新方法: 改对应 seed_xxx 的内容 → 把 SEED_VERSION 里该项改成核实当天 → 下次 Actions 运行(任一模式)自动写入 data/jp。不要手改 data/jp。
# 保护: 只有登记在 SEED_VERSION 的锚参与覆盖; 文件标明 sample: False(已由抓取器写入真实数据)的一律不覆盖。
#       税收/持有者/招标/利率/宏观 由抓取器维护, 不登记, 缺失时才播种示例。
SEED_VERSION = {n: "2026-12-30" for n in (
    "budget_jp", "supplementary", "mlt_projection", "issuance_plan", "tenor_history",
    "treasury_flows", "local_jp", "debt_long_jp", "interest_jp", "boj_plan")}


def _anchor(name, d):
    _write(name, {"sample": True, "kind": "人工锚", "seed_version": SEED_VERSION[name], **d})


def ensure_seeds_jp():
    """文件缺失 → 播种; 人工锚的代码版本新于文件版本 → 覆盖(规则见上)。"""
    for n, fn in SEEDS.items():
        p = OUT / f"{n}.json"
        if not p.exists():
            fn(); print(f"  播种: {n}"); continue
        if n not in SEED_VERSION: continue
        old = json.loads(p.read_text(encoding="utf-8"))
        if old.get("sample") is False: continue
        if str(old.get("seed_version") or "") < SEED_VERSION[n]:
            fn(); print(f"  锚更新: {n} {old.get('seed_version') or '无版本'} → {SEED_VERSION[n]}")


# ---------------------------------------------------------------- 锚/样例生成器
def seed_budget():
    # 财务省 令和9年度予算政府案 budget/fy2027/seifuan2027/01.pdf 02.pdf 04.pdf 24.pdf
    _anchor("budget_jp", {"fy": 2027, "as_of": "2026-12-25 政府案(阁议决定, 国会未审议)",
        "total": 151.7, "revenue": [
            ("税收(租税及印花收入)", 99.8), ("所得税", 32.0), ("法人税", 29.0), ("消费税", 26.3), ("其他税", 12.5),
            ("其他收入", 12.4), ("公债金(新规国债)", 39.5), ("建设国债", 12.3), ("特例国债", 27.2)],
        "outlay": [("一般歳出(政策支出)", 91.2), ("社会保障", 41.5), ("防卫", 13.3), ("公共事业", 8.4),
                   ("文教科技", 8.4), ("其他政策支出", 19.6), ("国债费", 34.7), ("债务偿还费", 18.7),
                   ("利息支付等", 16.0), ("地方交付税等", 25.8)],
        "pb_initial": -5.2,
        "prev": {"fy": 2026, "total": 122.3, "tax": 83.7, "other_rev": 9.0, "bonds": 29.6, "construction": 6.7, "special": 22.9,
                 "policy": 70.2, "debt_service": 31.3, "lat": 20.9, "pb_initial": 1.3, "assumed_rate": 3.0},
        "bond_dependence": 26.1, "assumed_rate": 3.9,
        "note": "总额比FY2026当初(¥122.3T)增¥29.4T(+24.0%); 一般会计基本财政收支由+¥1.3T转为-¥5.2T; 公债依存度26.1%(FY2026当初24.2%); "
                "预算假定利率3.9%(报道口径, FY2026为3.0%)。其他政策支出含一般预备费¥1.5T、国际情势等应对预备费¥3.0T。税种与支出子项为其中数"})


def seed_supplementary():
    # FY2025: 财务省 yosetu07.pdf; FY2026第2号: budget/fy2026/hosei261225a-d.pdf; FY2019-2024沿用旧录入, 未复核
    _anchor("supplementary", {"rows": [
        {"fy": 2019, "amount": 4.5, "count": 1}, {"fy": 2020, "amount": 73.0, "count": 3},
        {"fy": 2021, "amount": 36.0, "count": 1}, {"fy": 2022, "amount": 31.6, "count": 2},
        {"fy": 2023, "amount": 13.2, "count": 1}, {"fy": 2024, "amount": 13.9, "count": 1},
        {"fy": 2025, "amount": 18.3, "count": 1},
        {"fy": 2026, "amount": 17.2, "count": 2, "note": "第1号¥3.1T(6/5成立) + 第2号¥14.1T(12/25阁议决定, 截至12/30国会未通过)"}],
        "reserve": [{"fy": 2020, "t": 11.5}, {"fy": 2021, "t": 5.0}, {"fy": 2022, "t": 5.5}, {"fy": 2023, "t": 5.0},
                    {"fy": 2024, "t": 1.0}, {"fy": 2025, "t": 1.0}, {"fy": 2026, "t": 5.5}, {"fy": 2027, "t": 4.5}],
        "note": "FY2026=第1号¥3.1T(已成立)+第2号¥14.1T(阁议决定, 国会未通过)。FY2026预备费=当初¥1.0T+第1号中东应对¥2.5T+第2号中东应对¥2.0T(计入额, 未扣使用)。FY2019-2024为沿用数, 未复核原件"})


def seed_mlt():
    # 内阁府: 1月版 r8chuuchouki2601.pdf(2026-01-22); 7月版 2607hontai.pdf + keisuuhyo.xlsx(2026-07-30)
    _anchor("mlt_projection", {"years": list(range(2025, 2036)),
        "versions": [{"id": "2026-01", "name": "2026年1月版"}, {"id": "2026-07", "name": "2026年7月版"}],
        "data": {"2026-01": {"pb_growth": [-1.0, -0.1, 0.6, 1.1, 1.3, 1.4, 1.6, 1.7, 1.7, 1.8, 1.8],
                             "pb_base": [-1.0, -0.1, 0.6, 0.9, 1.0, 1.0, 1.0, 0.9, 0.9, 0.9, 0.8],
                             "debt_growth": [192.8, 186.6, 183.3, 180.1, 176.9, 173.5, 170.5, 167.9, 165.8, 164.0, 162.6],
                             "debt_base": [192.8, 186.6, 185.1, 184.4, 184.2, 184.1, 184.3, 184.8, 185.4, 186.3, 187.5]},
                 "2026-07": {"pb_growth": [0.0, -0.2, 0.2, 0.6, 0.7, 0.7, 0.7, 0.8, 0.9, 1.0, 1.0],
                             "pb_base": [0.0, -0.2, 0.2, 0.5, 0.6, 0.6, 0.5, 0.5, 0.4, 0.4, 0.3],
                             "debt_growth": [188.4, 187.6, 182.9, 180.8, 179.0, 177.6, 176.2, 175.0, 174.0, 173.1, 172.4],
                             "debt_base": [188.4, 187.6, 182.9, 181.5, 180.5, 180.1, 180.1, 180.4, 181.0, 181.8, 182.9]}},
        "note": "中央+地方, PB/GDP与公债等残高/GDP(%)。成长实现: 1月版=成长移行情形, 7月版=成长战略实现①; 基线: 1月版=过去投影情形, 7月版=现状投影情形。"
                "两版情形定义不同, 不宜当作同一情形的修正。7月版假设FY2027起每年追加实质¥10T财政支出(试算假设, 非预算上限), 有偿还财源的过桥国债不计入PB与债务; "
                "7月版早于FY2027预算案, 未反映一般会计PB -¥5.2T"})


def seed_issuance_plan():
    # 财务省 jgbs/issuance_plan/fy2027/ 与 fy2026/ 的 issuanceplan261225 / calendar261225 / highlight261225.pdf; 单位¥T, 市场发行按额面
    _anchor("issuance_plan", {"fy": 2027, "as_of": "2026-12-25 政府案",
        "cur_label": "FY2027当初", "prev_label": "FY2026当初", "rev_label": "FY2026二次补正后",
        "table": [("新规国债", 39.5, 29.6), ("其中 建设国债", 12.3, 6.7), ("其中 特例国债", 27.2, 22.9),
                  ("再融资国债", 135.5, 135.8), ("财投债", 10.0, 13.0), ("复兴债", 0.2, 0.0),
                  ("GX经济转型债", 1.6, 1.0), ("儿童特例债", 0.1, 0.5), ("半导体·AI债", 0.2, 0.8),
                  ("危机管理投资·成长投资促进债(暂称, 新设)", 1.9, 0.0), ("发行总额", 189.0, 180.7),
                  ("其中 日历基准市中发行额", 168.5, 168.5), ("其中 个人向国债", 15.5, 5.9),
                  ("提前发行债限额", 50.0, 50.0)],
        "revised": {"新规国债": 32.7, "其中 建设国债": 7.5, "其中 特例国债": 25.2, "再融资国债": 133.9, "财投债": 13.0, "复兴债": 0.0,
                    "GX经济转型债": 1.0, "儿童特例债": 0.5, "半导体·AI债": 0.8, "危机管理投资·成长投资促进债(暂称, 新设)": 0.0,
                    "发行总额": 181.9, "其中 日历基准市中发行额": 166.6, "其中 个人向国债": 10.6},
        "calendar": [("2年", 2.6, 12), ("5年", 2.5, 12), ("10年", 2.6, 12), ("20年", 0.7, 12),
                     ("30年", 0.6, 12), ("40年", 0.3, 6), ("物价联动10年", 0.25, 4), ("GX(CT)10年", 0.3, 2), ("GX(CT)5年", 0.3, 2),
                     ("流动性供给(全年合计)", 11.7, 1), ("割引短期国债(6个月+1年, 全年合计)", 44.8, 1)],
        "calendar_by_fy": {"fy": [2018, 2019, 2020, 2021, 2022, 2023, 2024, 2025, 2026, 2027],
                           "合计": [134.2, 129.4, 212.3, 212.2, 203.1, 191.3, 173.4, 178.7, 166.6, 168.5],
                           "割引短期国债": [21.6, 21.6, 82.5, 74.0, 64.6, 50.7, 40.8, 49.2, 40.2, 44.8],
                           "2年": [25.2, 24.0, 33.0, 36.0, 33.9, 34.8, 31.2, 32.1, 33.2, 31.2],
                           "5年": [24.0, 22.8, 28.2, 30.0, 30.0, 30.0, 27.6, 29.1, 30.0, 30.0],
                           "10年": [26.4, 25.2, 29.7, 31.2, 32.4, 32.4, 31.2, 31.2, 31.2, 31.2],
                           "20-40年": [22.8, 21.6, 26.7, 28.8, 29.4, 28.8, 27.0, 21.4, 17.4, 17.4],
                           "发行总额": [148.3, 154.2, 256.9, 210.7, 212.3, 193.5, 180.9, 182.1, 181.9, 189.0]},
        "note": "日历基准=按预定额度定期招标的市场发行(4月至次年3月, 额面)。与FY2026二次补正后(¥166.6T)比, FY2027日历基准+¥1.9T: 割引短期国债+4.6, 2年债-2.0, 流动性供给-0.9, GX债+0.2, 其余期限不变。"
                "割引短期国债只公布全年合计, 单场规模与期限弹性安排; 它与政府短期证券合并为国库短期证券招标, 所以国库短期证券的实际招标总量远大于此数。"
                "浮息国债计划2027年1月起发行, FY2027规模待6月前后确定。单场规模图: 2018-04至2025-03的2/5/10年为年度计划额÷12, 2025-04起为计划单场规模(财年内调整月份按计划场次先后排列); 20/30/40年自2025-04起"})


def seed_tenor_history():
    """各期限单场规模: 2025-04起为计划单场规模; 此前仅2/5/10年, 为年度日历基准额÷12。来源同 issuance_plan。"""
    months = [f"{2018 + (3 + i)//12}-{(3 + i) % 12 + 1:02d}" for i in range(120)]     # 2018-04 → 2028-03
    avg = {"2y": [25.2, 24.0, 33.0, 36.0, 33.9, 34.8, 31.2], "5y": [24.0, 22.8, 28.2, 30.0, 30.0, 30.0, 27.6],
           "10y": [26.4, 25.2, 29.7, 31.2, 32.4, 32.4, 31.2]}
    step = {"2y": [2.6]*6 + [2.7]*3 + [2.8]*3 + [2.8]*10 + [2.6]*2 + [2.6]*12, "5y": [2.4]*9 + [2.5]*27, "10y": [2.6]*36,
            "20y": [1.0]*3 + [0.8]*9 + [0.7]*24, "30y": [0.8]*3 + [0.7]*9 + [0.6]*24, "40y": [0.5]*3 + [0.4]*9 + [0.3]*24}
    ser = {t: ([round(a/12, 2) for a in avg[t] for _ in range(12)] if t in avg else [None]*84) + s for t, s in step.items()}
    _anchor("tenor_history", {"months": months, "tenors": ser})


def seed_tax():
    """月度税收累计: FY2023决算/FY2024决算/FY2025决算(预估)/FY2026当初; 4月起累计。"""
    prof = [0.03, 0.10, 0.17, 0.24, 0.30, 0.36, 0.43, 0.50, 0.58, 0.68, 0.78, 1.00]  # 月度累计占比(含3月集中)
    def path(total, n=12): return [round(total*p, 1) for p in prof[:n]]
    _write("tax_progress", {"sample": True, "months": ["4月", "5月", "6月", "7月", "8月", "9月", "10月", "11月", "12月", "1月", "2月", "3月"],
        "fys": {"FY2023(决算)": path(72.1), "FY2024(决算)": path(75.2), "FY2025(决算见込)": path(80.3), "FY2026(当初预算)": path(83.7),
                "FY2026(实绩)": path(83.7, 4)},
        "by_tax": [("所得税", 25.3, 23.8), ("法人税", 20.7, 19.5), ("消费税", 26.7, 25.6), ("其他", 11.0, 11.4)],
        "as_of": "2026-07实绩(9月上旬公布)", "note": "税收超收=决算-当初; 近年连续超收, 决算剩余金回流补充预算/防卫财源"})


_FLOWS = [   # 月, 受入, 支付, 国债(1年超)发行, 同偿还, 国库短期证券发行, 同偿还, 总收支尻(正=受入超过); 单位¥T
    ('2023-04', 15.17, 26.9, 11.84, 0.6, 32.7, 30.75, 1.23), ('2023-05', 15.08, 11.29, 13.0, 2.2, 32.7, 31.69, 15.42),
    ('2023-06', 18.39, 22.98, 12.06, 7.64, 32.7, 32.43, 0.09), ('2023-07', 15.64, 13.12, 12.84, 0.69, 37.0, 38.94, 12.63),
    ('2023-08', 15.56, 18.19, 11.7, 1.64, 30.7, 32.63, 5.0), ('2023-09', 18.69, 15.92, 12.51, 6.19, 30.1, 32.31, 6.9),
    ('2023-10', 12.63, 17.28, 12.14, 1.06, 35.5, 36.91, 4.87), ('2023-11', 14.64, 13.54, 12.91, 1.01, 29.9, 30.34, 12.43),
    ('2023-12', 17.14, 19.6, 12.11, 6.27, 29.9, 29.24, 4.33), ('2024-01', 13.03, 9.88, 12.06, 2.18, 29.9, 29.76, 13.13),
    ('2024-02', 16.02, 16.97, 13.61, 1.16, 30.5, 29.64, 12.29), ('2024-03', 17.9, 30.85, 12.41, 6.84, 30.7, 29.69, -6.25),
    ('2024-04', 16.04, 27.7, 10.95, 1.44, 30.39, 29.87, -1.69), ('2024-05', 25.07, 10.9, 12.56, 1.69, 30.39, 30.18, 24.92),
    ('2024-06', 20.52, 23.53, 11.21, 7.18, 29.19, 30.49, -0.55), ('2024-07', 19.87, 11.96, 12.84, 1.61, 33.19, 35.77, 16.68),
    ('2024-08', 15.21, 19.65, 11.86, 1.55, 26.79, 30.41, 2.34), ('2024-09', 18.63, 17.47, 12.33, 6.51, 29.99, 35.09, 1.89),
    ('2024-10', 13.3, 16.13, 11.52, 1.51, 24.19, 28.23, 2.95), ('2024-11', 14.07, 14.73, 12.04, 1.85, 23.88, 27.35, 5.97),
    ('2024-12', 18.3, 19.12, 11.1, 5.7, 23.87, 25.8, 2.59), ('2025-01', 14.36, 9.42, 12.4, 2.8, 24.66, 24.74, 14.48),
    ('2025-02', 17.76, 20.28, 11.03, 2.22, 24.66, 24.4, 6.47), ('2025-03', 17.48, 26.06, 11.64, 7.13, 29.16, 28.49, -3.22),
    ('2025-04', 16.87, 28.89, 11.81, 1.5, 24.66, 24.68, -2.11), ('2025-05', 14.72, 9.84, 12.26, 1.51, 24.66, 24.68, 14.5),
    ('2025-06', 21.21, 24.3, 11.25, 5.57, 28.75, 29.17, 1.69), ('2025-07', 15.1, 11.67, 11.76, 1.15, 23.85, 24.67, 12.56),
    ('2025-08', 15.66, 20.58, 10.82, 2.43, 23.85, 24.67, 1.45), ('2025-09', 19.35, 15.57, 11.42, 4.98, 28.14, 28.76, 9.51),
    ('2025-10', 13.67, 16.09, 10.94, 1.06, 23.84, 23.87, 7.7), ('2025-11', 14.34, 14.8, 12.17, 1.7, 23.84, 23.86, 10.81),
    ('2025-12', 19.45, 20.14, 10.76, 5.83, 23.83, 23.86, 4.47), ('2026-01', 14.31, 9.78, 11.95, 1.65, 25.82, 23.85, 17.48),
    ('2026-02', 16.94, 18.19, 11.76, 1.62, 25.81, 23.85, 11.71), ('2026-03', 19.09, 29.33, 12.86, 7.26, 30.3, 28.14, -1.74),
    ('2026-04', 16.62, 29.63, 11.22, 1.27, 25.11, 25.44, -4.21), ('2026-05', 27.8, 11.67, 12.53, 1.58, 24.51, 25.44, 24.79),
    ('2026-06', 23.61, 26.39, 10.88, 4.82, 27.0, 30.12, -0.37), ('2026-07', 16.65, 12.07, 11.65, 1.61, 21.41, 25.33, 10.29),
    ('2026-08', 32.19, 19.7, 11.7, 1.14, 24.79, 29.11, 18.75), ('2026-09', 19.83, 17.48, 12.12, 5.45, 19.4, 23.32, 4.92),
    ('2026-10', 14.13, 18.19, 11.56, 1.63, 18.5, 22.12, 2.71), ('2026-11', 16.46, 14.96, 13.72, 1.99, 20.5, 25.51, 8.91),
]


def seed_flows():
    # 财务省 財政資金対民間収支 exchequer/reference/receipts_payments/data.htm 逐月 YYYYMM.xls(每月第2个工作日前后公布上月实绩与当月见込)
    ks = ("month", "receipts", "payments", "jgb_gross", "jgb_redeem", "tbill_gross", "tbill_redeem", "balance")
    _anchor("treasury_flows", {"series": [dict(zip(ks, r)) for r in _FLOWS], "as_of": "2026年11月实绩(2026-12-02公布)",
        "outlook": {"as_of": "2026-12-02", "url": "https://www.mof.go.jp/policy/exchequer/reference/receipts_payments/202612a.pdf",
                    "months": [{"month": "2026-12", "tbill_total_t": 14.2, "detail": [["3个月", 3.1, 3.2, 3], ["6个月", 3.0, 3.1, 1], ["1年", 1.7, 1.7, 1]]},
                               {"month": "2027-01", "tbill_total_t": None, "detail": [["3个月", 2.1, 4.1, 4], ["6个月", 1.5, 4.5, 1], ["1年", 0.7, 2.7, 1]]}],
                    "cols": ["期限", "单场下限¥T", "单场上限¥T", "场次"]},
        "note": "财务省财政资金对民间收支, 月度实绩, ¥T; 受入与支付为一般会计+特别会计等小计, 不含国债、国库短期证券与借入金"})


def seed_local_jp():
    # 总务省 地方財政計画歳入歳出一覧(通常収支分): FY2021-26各年计划; FY2027为2026-12-25地方财政对策(概数), 正式计划约2027年2月
    _anchor("local_jp", {"years": list(range(2021, 2028)),
        "series": {"plan_total": [89.8, 90.6, 92.0, 93.6, 97.1, 102.4, 119.3],
                   "local_tax": [38.3, 41.2, 42.9, 42.7, 45.4, 47.8, 52.4],
                   "lat": [17.4, 18.1, 18.4, 18.7, 19.0, 20.2, 24.7],
                   "grants": [14.8, 14.9, 15.0, 15.8, 17.2, 17.7, 21.5],
                   "local_bond": [11.2, 7.6, 6.8, 6.3, 6.0, 6.1, 8.7]},
        "note": "地方财政计划, 通常收支分, ¥T。FY2025为国会修正后; FY2027为2026-12-25地方财政对策的概数, 正式计划通常次年2月公布。地方税不含地方让与税; 央地转移=地方交付税+国库支出金"})


def seed_debt_long():
    # 财务省 令和9年度政府案 04.pdf(我が国の財政事情) 公债残高累增表; 名义GDP由残高÷公表的GDP比倒算
    early = [0, 1, 2, 2, 2, 3, 4, 6, 8, 10]                                             # FY1965-74, 公表为整数, 无GDP比
    debt = [149731, 220767, 319024, 426158, 562513, 705098, 822734, 964822, 1096947, 1216936, 1344314, 1451267, 1518093,
            1567803, 1609100, 1663379, 1716473, 1783681, 1925393, 2066046, 2251847, 2446581, 2579875, 2952491, 3316687, 3675547,
            3924341, 4210991, 4569736, 4990137, 5269279, 5317015, 5414584, 5459356, 5939717, 6363117, 6698674, 7050072, 7438676,
            7740831, 8054182, 8305733, 8531789, 8740434, 8866945, 9466468, 9914111, 10270973, 10536526, 10797344, 11042984,
            11442540, 11765311]                                                         # FY1975-2027, 亿円
    pct = [9.1, 11.9, 15.5, 18.9, 23.1, 26.6, 29.2, 32.7, 35.5, 37.1, 38.5, 39.9, 39.3, 37.9, 36.5, 34.7, 34.0, 34.7, 37.5, 39.6,
           42.1, 44.5, 46.7, 54.6, 61.8, 67.3, 73.3, 79.4, 85.8, 93.3, 97.8, 98.0, 99.6, 104.5, 118.6, 125.0, 132.9, 139.7, 143.3,
           145.0, 145.9, 149.3, 150.3, 153.4, 155.4, 170.7, 172.1, 173.6, 169.3, 166.3, 162.5, 162.6, 160.9]
    _anchor("debt_long_jp", {"years": list(range(1965, 2028)),
        "jgb": early + [round(v/10000, 1) for v in debt],
        "ngdp": [None]*len(early) + [round(v/100/p, 1) for v, p in zip(debt, pct)], "pct": [None]*len(early) + pct,
        "note": "普通国债残高(财年末, ¥T)。FY2025及以前为实绩, FY2026为二次补正后见込, FY2027为政府案见込; 含提前发行的再融资国债。名义GDP由财务省公布的残高与GDP比倒算, FY1974及以前未公布该比率"})


def seed_holders_jp():
    qs = [f"{y}Q{q}" for y in range(2012, 2027) for q in (1, 2, 3, 4)][:58]
    n = len(qs)
    def ramp(a, b): return [round(a + (b-a)*i/(n-1), 1) for i in range(n)]
    boj = [round(v, 1) for v in ramp(11, 53)]
    for i in range(n-8, n): boj[i] = round(53 - (i-(n-9))*0.9, 1)   # 2024后减持
    _write("holders_jp", {"sample": True, "quarters": qs,
        "shares": {"日本银行": boj, "银行等": ramp(40, 12), "保险·年金": ramp(23, 20), "海外": ramp(8, 13),
                   "公的年金": ramp(8, 4), "家庭·其他": [round(100-a-b-c-d-e, 1) for a, b, c, d, e in
                                                   zip(boj, ramp(40, 12), ramp(23, 20), ramp(8, 13), ramp(8, 4))]},
        "total_t": ramp(950, 1250), "note": "资金循环统计(BOJ季度): 国债·国库短期证券合计持有者份额%"})


def seed_interest_jp():
    # 利息与利率: 令和9年度政府案 04.pdf; 平均剩余期限: issuance_plan/fy2027/highlight261225.pdf; FY2026假定利率: outlook/sy2026a.htm
    _anchor("interest_jp", {"years": list(range(2001, 2028)),
        "interest_t": [9.4, 8.6, 7.8, 7.3, 7.0, 7.0, 7.4, 7.6, 7.7, 7.9, 8.1, 8.0, 8.1, 8.3, 8.3, 8.2, 7.9, 7.8, 7.6, 7.4, 7.2, 7.1, 7.4, 7.9, 9.1, 11.8, 15.9],
        "avg_rate": [2.3, 2.0, 1.7, 1.5, 1.4, 1.4, 1.4, 1.4, 1.4, 1.3, 1.2, 1.2, 1.2, 1.1, 1.1, 1.0, 1.0, 0.9, 0.9, 0.8, 0.8, 0.8, 0.8, 0.8, 1.0, None, None],
        "assumed_rate": [2.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.3, 2.3, 2.0, 2.0, 2.0, 2.0, 1.8, 1.8, 1.8, 1.6, 1.1, 1.1, 1.1, 1.1, 1.1, 1.1, 1.1, 1.9, 2.0, 3.0, 3.9],
        "wam_yr": [4.9, 4.9, 4.9, 5.1, 5.3, 5.8, 6.0, 6.3, 6.4, 6.7, 7.0, 7.3, 7.6, 8.0, 8.4, 8.6, 8.8, 9.0, 9.2, 8.9, 9.0, 9.2, 9.4, 9.5, 9.4, 9.3, 9.1],
        "note": "利息支付(¥T): FY2025及以前为决算, FY2026为二次补正后预算案, FY2027为政府案; 存量加权利率公布至FY2025。预算假定利率: FY2026 3.0%为财务省原件, FY2027 3.9%为报道口径, FY2025及以前沿用旧录入、未复核。平均剩余期限为财年末存量, FY2026-27为见込"})


def seed_boj_plan():
    # 日银 2026-06-16 公表文 k260616b.pdf 及附表
    _anchor("boj_plan", {"as_of": "2026-06-16决定(8人中7人赞成)",
        "path": [("2024Q3", 5.3), ("2024Q4", 4.9), ("2025Q1", 4.5), ("2025Q2", 4.1), ("2025Q3", 3.7), ("2025Q4", 3.3),
                 ("2026Q1", 2.9), ("2026Q2", 2.7), ("2026Q3", 2.5), ("2026Q4", 2.3), ("2027Q1", 2.1), ("2027Q2", 2.0),
                 ("2027Q3", 2.0), ("2027Q4", 2.0), ("2028Q1", 2.0)],
        "holdings_outlook": [["2027-03", 480, 480], ["2028-03", 430, 440], ["2029-03", 390, 400], ["2030-03", 350, 370]],
        "note": "月度长期国债购入预定额(¥T)。2024年7月为5.7, 8-9月为5.3(图中2024Q3取5.3)。2027年4月起每月约2.0, 不再安排中期评估, 但可在决定会合上按需调整; 该额度无终止日, 图画至2028Q1。"
                "日银对自身长期国债持有额的估计: 2027年3月末约480, 2028年430-440, 2029年390-400, 2030年350-370"})


def seed_auctions_jp():
    import random; random.seed(5)
    rows = []
    d = TODAY - timedelta(days=60)
    tenors = ["10年", "30年", "5年", "20年", "2年", "40年", "流动性供给"]
    while d <= TODAY + timedelta(days=30):
        if d.weekday() in (1, 3):
            t = tenors[(d.toordinal()) % len(tenors)]
            rows.append({"date": d.isoformat(), "tenor": t, "size_t": {"10年": 2.6, "30年": 0.7, "5年": 2.4, "20年": 0.9, "2年": 2.6, "40年": 0.5, "流动性供给": 0.6}[t],
                         "btc": round(random.uniform(2.6, 3.9), 2) if d <= TODAY else None,
                         "tail_bp": round(random.uniform(0.1, 3.5), 1) if d <= TODAY else None})
        d += timedelta(days=1)
    _write("auctions_jp", {"sample": True, "records": rows, "note": "招标结果(財務省逐场页面, 尽力解析待接入); btc=倍数, tail=平均-最低价差"})




def seed_yields():
    kn = {"2y": [("2000-01", 0.5), ("2006-06", 0.9), ("2010-01", 0.15), ("2016-06", -0.3), ("2021-01", -0.13), ("2023-12", 0.05), ("2025-06", 0.75), ("2026-08", 1.05)],
          "10y": [("2000-01", 1.7), ("2006-06", 1.9), ("2010-01", 1.3), ("2016-06", -0.2), ("2021-01", 0.03), ("2023-12", 0.65), ("2025-06", 1.45), ("2026-08", 1.62)],
          "30y": [("2000-01", 2.4), ("2006-06", 2.5), ("2010-01", 2.2), ("2016-06", 0.3), ("2021-01", 0.65), ("2023-12", 1.65), ("2025-06", 2.95), ("2026-08", 3.25)]}
    ms = {t: dict(_interp(k)) for t, k in kn.items()}
    dates, ser = [], {t: [] for t in kn}
    d = date(2000, 1, 4)
    while d <= TODAY:
        if d.weekday() < 5:
            m = d.strftime("%Y-%m"); dates.append(d.isoformat())
            for t in kn: ser[t].append(round(ms[t].get(m, list(ms[t].values())[-1]) + 0.02*((d.day % 7) - 3)/3, 3))
        d += timedelta(days=1)
    _write("jgb_yields", {"sample": True, "dates": dates, "series": ser})


def seed_macro():
    _write("macro_jp", {"sample": True, "ngdp": {str(y): v for y, v in zip(range(2015, 2027), [540, 545, 553, 556, 558, 539, 553, 562, 597, 610, 628, 640])},
                        "debt_gdp": {str(y): v for y, v in zip(range(2015, 2027), [228, 232, 231, 232, 236, 258, 253, 248, 240, 237, 234, 232])},
                        "pb_gdp": {str(y): v for y, v in zip(range(2015, 2027), [-3.6, -3.4, -2.8, -2.2, -2.9, -8.6, -5.6, -3.6, -2.1, -1.5, -0.9, -0.5])}})

SEEDS = {"budget_jp": seed_budget, "supplementary": seed_supplementary, "mlt_projection": seed_mlt,
         "issuance_plan": seed_issuance_plan, "tenor_history": seed_tenor_history, "tax_progress": seed_tax,
         "treasury_flows": seed_flows, "local_jp": seed_local_jp, "debt_long_jp": seed_debt_long,
         "holders_jp": seed_holders_jp, "interest_jp": seed_interest_jp, "boj_plan": seed_boj_plan,
         "auctions_jp": seed_auctions_jp, "jgb_yields": seed_yields, "macro_jp": seed_macro}


def write_sample():
    for n, fn in SEEDS.items(): fn()
    print("日本示例完成")


GROUPS = {"daily": [ensure_seeds_jp, fetch_jgb_yields, fetch_auctions_jp, fetch_tbill_jp, fetch_flows_jp],
          "weekly": [ensure_seeds_jp, fetch_jgb_yields, fetch_macro_jp, fetch_auctions_jp, fetch_tbill_jp, fetch_flows_jp, fetch_tax_jp, fetch_holders_jp],
          "intraday": [ensure_seeds_jp]}


def run_group(mode):
    for fn in GROUPS.get(mode, []):
        print(f"- [jp:{mode}] {fn.__name__}")
        try: fn()
        except Exception as e: print(f"  !! {fn.__name__} 失败: {e} (保留上次数据)")


if __name__ == "__main__":
    if "--sample" in sys.argv: write_sample()
    else: run_group(sys.argv[1] if len(sys.argv) > 1 else "daily")
