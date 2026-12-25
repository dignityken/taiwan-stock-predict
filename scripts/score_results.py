"""結算已留存的歷史預測（非重新訓練、非實盤損益）。
python scripts/score_results.py [--start YYYY-MM-DD] [--end YYYY-MM-DD]
"""
import argparse
import io
import json
import math
import os
import re
import sys
import time
from datetime import date, timedelta, datetime
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
try:
    from trading_calendar import is_session as scheduled_session
except ImportError:
    scheduled_session = None
HORIZONS = (1, 3, 5)
TARGET_RETURN = .015
OC_TARGET = .006
LIMIT_RETURN = .095
TOP_N = 10
GRADES = ("A 強訊號", "B XGB獨立", "C Tree獨立", "D 無訊號")


def price(value):
    try:
        n = float(str(value).replace(",", ""))
        return n if math.isfinite(n) and n > 0 else None
    except (TypeError, ValueError):
        return None


def get_json(url, params, retries=3):
    for attempt in range(retries):
        try:
            with urlopen(Request(url + "?" + urlencode(params),
                                 headers={"User-Agent": "Mozilla/5.0"}), timeout=30) as r:
                return json.load(r)
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(2 ** attempt)


def fetch_day_quotes(d):
    """Only an explicit no-data response from both exchanges is a non-session.
    Invalid schemas and a partial market fail rather than shift horizons.
    """
    tw = get_json("https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX",
                  {"date": d.strftime("%Y%m%d"), "type": "ALLBUT0999", "response": "json"})
    tp = get_json("https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes",
                  {"date": d.strftime("%Y/%m/%d"), "response": "json"})
    markets = []
    for j, title, keys in [(tw, "每日收盤行情", ("證券代號", "開盤價", "最高價", "最低價", "收盤價")),
                           (tp, "上櫃股票行情", ("代號", "開盤", "最高", "最低", "收盤"))]:
        table = next((t for t in j.get("tables", []) if title in (t.get("title") or "")), None)
        if table is None or not table.get("data"):
            stat = str(j.get("stat", "")) + str(j.get("message", ""))
            if (table is not None and table.get("data") == [] and
                    str(j.get("stat", "")).lower() == "ok" and j.get("date") == d.strftime("%Y%m%d")) or any(
                        s in stat for s in ("沒有符合", "查無資料", "無資料", "no data")):
                markets.append({})
                continue
            raise ValueError(f"{d}: {title} 資料格式異常／缺少行情")
        if j.get("date") != d.strftime("%Y%m%d"):
            raise ValueError(f"{d}: {title} 日期不符")
        ix = [table["fields"].index(k) for k in keys]
        quotes = {}
        for row in table["data"]:
            sid = str(row[ix[0]]).strip()
            if re.fullmatch(r"\d{4}", sid):
                quotes[sid] = tuple(price(row[k]) for k in ix[1:])
        if not quotes:
            raise ValueError(f"{d}: {title} 無有效代號")
        markets.append(quotes)
    if bool(markets[0]) != bool(markets[1]):
        raise ValueError(f"{d}: 僅單一市場有行情，停止避免交易日位移")
    return {**markets[0], **markets[1]} or None


def load_day_quotes(d, cache_dir):
    # Separate cache from old implementation, which stored failed responses
    # as empty files. Do not cache no-data responses.
    path = cache_dir / (d.strftime("%Y%m%d") + ".csv")
    if path.exists() and path.stat().st_size:
        data = pd.read_csv(path, dtype={"sid": str})
        return {r.sid: tuple(price(x) for x in (r.open, r.high, r.low, r.close))
                for r in data.itertuples()}
    quotes = fetch_day_quotes(d)
    time.sleep(.5)
    if quotes:
        pd.DataFrame([(sid, *q) for sid, q in quotes.items()],
                     columns=["sid", "open", "high", "low", "close"]).to_csv(path, index=False)
    return quotes


def read_predictions(files, start=None, end=None):
    frames = []
    for f in files:
        m = re.search(r"_(\d{8})\.xlsx$", f.name)
        if not m:
            continue
        file_date = pd.Timestamp(m.group(1)).normalize()
        if start and file_date < pd.Timestamp(start) or end and file_date > pd.Timestamp(end):
            continue
        df = pd.read_excel(f, sheet_name="全部", dtype={"代號": str})
        df["代號"] = df["代號"].str.replace(r"\.0$", "", regex=True).str.zfill(4)
        df["檔案日"] = file_date
        # Historical files without a model date use the filename assumption.
        df["基準日"] = pd.to_datetime(df.get("模型資料日", file_date), errors="coerce")
        df["基準日"] = df["基準日"].dt.normalize()
        df["產出時間"] = df.get("產出時間", pd.NA)
        df["資料日來源"] = "模型資料日" if "模型資料日" in df.columns else "檔名推定"
        for col in ("XGB信心%", "漲停候選分數%", "預測日收盤"):
            df[col] = pd.to_numeric(df.get(col, pd.NA), errors="coerce")
        frames.append(df[["檔案日", "基準日", "資料日來源", "等級", "代號", "股名",
                          "XGB信心%", "預測日收盤", "漲停候選分數%", "產出時間"]])
    if not frames:
        raise ValueError("沒有符合日期的預測檔")
    df = pd.concat(frames, ignore_index=True)
    # Reject invalid or stale model dates instead of scoring them against an
    # earlier session before the report could have become available.
    df["資料狀態"] = "正常"
    df.loc[df["基準日"].isna(), "資料狀態"] = "模型日期缺失"
    df.loc[df["基準日"].notna() & df["基準日"].ne(df["檔案日"]), "資料狀態"] = "模型日期與檔案日不同"
    df.loc[~df["代號"].str.fullmatch(r"\d{4}", na=False), "資料狀態"] = "代號異常"
    dup = df.duplicated(["檔案日", "代號"], keep=False)
    df.loc[dup, "資料狀態"] = "同日重複預測"
    return df


def evaluate(pred, quotes, fee_bps=60, horizons=HORIZONS, top_n=TOP_N, delivery_times=None):
    """quotes keys are verified trading dates only; values map sid to OHLC.
    A missing ticker must not move the entry/exit to a later day.
    """
    dates = sorted(quotes)
    p = pred.copy()
    p.loc[p["資料狀態"].eq("正常") & ~p["基準日"].isin(dates), "資料狀態"] = "非交易基準日／缺行情"
    valid = p["資料狀態"].eq("正常")
    p["XGB前N"] = False
    p["漲停前N"] = False
    # Rank all available signals before knowing any outcomes; tie-break by code.
    for col, flag in [("XGB信心%", "XGB前N"), ("漲停候選分數%", "漲停前N")]:
        ranked = p.loc[valid & p[col].notna()].sort_values(
            ["檔案日", col, "代號"], ascending=[True, False, True])
        p.loc[ranked.groupby("檔案日").head(top_n).index, flag] = True
    index = {d: i for i, d in enumerate(dates)}
    results = []
    for _, r in p.iterrows():
        sid, base = r["代號"], r["基準日"]
        row = r.to_dict()
        i = index.get(base)
        if row["資料狀態"] == "正常":
            actual = quotes[base].get(sid)
            if not actual or not price(actual[3]) or not price(r["預測日收盤"]):
                row["資料狀態"] = "基準收盤缺失"
            elif not math.isclose(actual[3], r["預測日收盤"], rel_tol=1e-5, abs_tol=.01):
                row["資料狀態"] = "基準收盤不符"
        for h in horizons:
            out = {**row, "持有交易日": h, "狀態": row["資料狀態"]}
            if out["狀態"] == "正常":
                if i + h >= len(dates):
                    out["狀態"] = "尚未到期"
                else:
                    entry, exit = dates[i + 1], dates[i + h]
                    out.update({"進場日": entry, "結算日": exit})
                    cutoff = entry.tz_localize("Asia/Taipei") + pd.Timedelta(hours=9)
                    delivered = (delivery_times or {}).get(r["檔案日"])
                    produced = pd.to_datetime(r.get("產出時間"), errors="coerce")
                    out["開盤前可用"] = "未核實"
                    if delivered is not None:
                        out["開盤前可用"] = "已核實" if delivered < cutoff else "開盤後發送"
                    elif not pd.isna(produced) and produced.tzinfo is not None and produced >= cutoff:
                        out["開盤前可用"] = "開盤後產出"
                    daily = [quotes[d].get(sid) for d in dates[i + 1:i + h + 1]]
                    q1, qn = daily[0], daily[-1]
                    if any(q is None or not price(q[3]) for q in daily) or not price(q1[0]):
                        out["狀態"] = "個股行情缺失／停牌"
                    else:
                        o, c = q1[0], qn[3]
                        out.update({"狀態": "已結算", "進場開": o, "出場收": c,
                                    "開收報酬%": (c / o - 1) * 100,
                                    "開收扣成本%": (c / o - 1) * 100 - fee_bps / 100,
                                    "收收報酬%": (c / r["預測日收盤"] - 1) * 100})
                        if h == 1:
                            out["開收達標"] = int((c / o - 1) >= OC_TARGET - 1e-12)
                            if price(q1[1]):
                                out["達標"] = int(q1[1] >= r["預測日收盤"] * (1 + TARGET_RETURN))
                                out["漲停達標"] = int(q1[1] >= r["預測日收盤"] * (1 + LIMIT_RETURN))
            results.append(out)
    detail = pd.DataFrame(results)
    # Ensure even a wholly immature sample has a useful report.
    for col in ("開收報酬%", "開收扣成本%", "收收報酬%", "達標", "開收達標", "漲停達標"):
        if col not in detail:
            detail[col] = float("nan")
    groups = [("全部（預測池基準）", detail)]
    groups += [(g, detail.loc[detail["等級"].eq(g)]) for g in GRADES]
    groups += [(f"每日XGB信心前{top_n}", detail.loc[detail["XGB前N"]]),
               ("有漲停分數的全部（基準）", detail.loc[detail["漲停候選分數%"].notna()]),
               (f"每日漲停分數前{top_n}", detail.loc[detail["漲停前N"]])]
    summary = []
    for label, group in groups:
        for h in horizons:
            g = group[group["持有交易日"].eq(h)]
            done = g[g["狀態"].eq("已結算")]
            gross, net = done["開收報酬%"], done["開收扣成本%"]
            by_day = done.groupby("檔案日")["開收扣成本%"].mean()
            summary.append({"分組": label, "持有交易日": h, "預測筆數": len(g),
                            "結算筆數": len(done), "尚未到期": int(g["狀態"].eq("尚未到期").sum()),
                            "其他無法結算": len(g) - len(done) - int(g["狀態"].eq("尚未到期").sum()),
                            "已結算日期數": len(by_day),
                            "達標率%": done["達標"].mean() * 100,
                            "開收達標率%": done["開收達標"].mean() * 100,
                            "漲停率%": done["漲停達標"].mean() * 100,
                            "開收平均%": gross.mean(), "開收中位%": gross.median(),
                            "開收勝率%": (gross > 0).mean() * 100,
                            "收收平均%": done["收收報酬%"].mean(),
                            "扣成本平均%": net.mean(), "扣成本中位%": net.median(),
                            "扣成本勝率%": (net > 0).mean() * 100,
                            "每日等權扣成本平均%": by_day.mean()})
    return pd.DataFrame(summary).round(4), detail


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--as-of", type=date.fromisoformat,
                        default=datetime.now(ZoneInfo("Asia/Taipei")).date() - timedelta(days=1),
                        help="最後可使用的已完成日行情；預設台灣昨日")
    parser.add_argument("--delivery-csv", type=Path, help="選填：檔案日,發送時間（需有時區，例如 +08:00）的已核實紀錄")
    parser.add_argument("--cost-bps", type=float, default=60,
                        help="假設往返總成本（基點），非實際費率；預設 60")
    parser.add_argument("--results-dir", type=Path, default=ROOT / "results")
    parser.add_argument("--cache-dir", type=Path, default=ROOT / "scripts" / ".price_cache" / "v2")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not math.isfinite(args.cost_bps) or args.cost_bps < 0:
        parser.error("cost-bps 必須為非負有限值")
    if args.as_of >= datetime.now(ZoneInfo("Asia/Taipei")).date():
        parser.error("as-of 必須早於台灣今天，避免未收盤行情")
    p = read_predictions(sorted(args.results_dir.glob("*.xlsx")), args.start, args.end)
    if p["基準日"].dropna().empty:
        raise ValueError("沒有有效模型日期")
    args.cache_dir.mkdir(parents=True, exist_ok=True)
    quotes = {}
    d = p["檔案日"].min().date()
    while d <= args.as_of:
        if d.weekday() < 5:
            q = load_day_quotes(d, args.cache_dir)
            if scheduled_session is not None:
                try:
                    expected = scheduled_session(d)
                except ValueError:  # historical dates outside reviewed years
                    expected = None
                if expected is True and not q:
                    raise ValueError(f"{d}: 公告開市卻無兩市場行情；停止以免交易日位移")
                if expected is False and q:
                    raise ValueError(f"{d}: 公告休市卻有行情；請核對交易日曆")
            if q:
                quotes[pd.Timestamp(d)] = q
        d += timedelta(days=1)
    if not quotes:
        raise ValueError("沒有已確認行情；不產生結算報告")
    delivery_times = {}
    if args.delivery_csv:
        deliveries = pd.read_csv(args.delivery_csv, dtype=str)
        for _, r in deliveries.iterrows():
            d = pd.Timestamp(r.get("檔案日", r.get("base_date"))).normalize()
            ts = pd.Timestamp(r.get("發送時間", r.get("published_at")))
            if pd.isna(d) or pd.isna(ts) or ts.tzinfo is None or d in delivery_times:
                raise ValueError("發送時間需含時區且檔案日不得重複")
            delivery_times[d] = ts
    summary, detail = evaluate(p, quotes, args.cost_bps, delivery_times=delivery_times)
    pre_days = detail.loc[detail.get("開盤前可用", pd.Series(index=detail.index, dtype=str)).eq("已核實"), "檔案日"].unique()
    pre_summary = None
    if len(pre_days):
        pre_summary, _ = evaluate(p[p["檔案日"].isin(pre_days)], quotes, args.cost_bps, delivery_times=delivery_times)
    eras = []
    for label, mask in [
        ("早期（6/20以前）", p["檔案日"] < pd.Timestamp("2026-06-21")),
        ("舊目標（6/22–7/2）", p["檔案日"].between(pd.Timestamp("2026-06-22"), pd.Timestamp("2026-07-02"))),
        ("新目標（7/6起）", p["檔案日"] >= pd.Timestamp("2026-07-06")),
    ]:
        if mask.any():
            ss, _ = evaluate(p[mask], quotes, args.cost_bps, delivery_times=delivery_times)
            ss.insert(0, "版本區間（日期推定）", label)
            eras.append(ss)
    notes = pd.DataFrame({"說明": [
        "已保存訊號的事後評估，非重新訓練；不代表實盤或可成交績效。",
        "同基準日檔案可能曾被重跑覆寫；發送紀錄不保證目前檔案內容和當時完全一致。",
        "假設訊號於基準日下一個共同交易日開盤前可用；歷史排程可能延遲，未核實逐日發送時間。",
        "T+1/T+3/T+5：皆下一交易日開盤假設進場，第 N 個交易日收盤假設出場。",
        f"扣成本 = 毛報酬減往返假設成本 {args.cost_bps:g} bps，非實際稅費／成交價。",
        "未計入滑價、漲跌停無法成交、配息除權息、流動性、資金限制及持倉重疊；不可視為投資組合累積收益。",
        "達標與漲停率是次日最高價門檻 +1.5%／+9.5%，不是實際成交或實際漲停（不同漲跌幅限制未核實）。",
        "全部基準是留存的候選股池，不是大盤；排名先於結算，不補缺股；每日等權是已結算訊號平均。",
        "舊檔用檔名推定基準日；模型日期不符、非交易日、基準收盤不符、重複資料及缺行情另列。",
        "版本日期區間依 Git 歷史推定，6/21、7/3–7/5 等切換期不分配，非逐檔版本驗證。",
        "核實開盤前發送表（選填 --delivery-csv）只代表已核實送達時間符合開盤前假設，並不保證成交。",
        "截至：" + str(args.as_of) + "；未到期樣本保留，不計入已結算報酬。",
    ]})
    out = args.output or args.results_dir / "結算報告.xlsx"
    with pd.ExcelWriter(out, engine="openpyxl") as writer:
        summary.to_excel(writer, sheet_name="總結", index=False)
        detail.to_excel(writer, sheet_name="明細", index=False)
        if pre_summary is not None:
            pre_summary.to_excel(writer, sheet_name="核實開盤前發送", index=False)
        if eras:
            pd.concat(eras).to_excel(writer, sheet_name="模型版本推定區間", index=False)
        notes.to_excel(writer, sheet_name="口徑說明", index=False)
    print(summary.to_string(index=False))
    print(f"已儲存：{out}")


if __name__ == "__main__":
    main()
