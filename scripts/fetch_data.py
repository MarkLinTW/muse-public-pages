#!/usr/bin/env python3
"""台美股大盤公開快照（完整版）：抓取最新數據，維護三份 JSON。

- docs/tai-mei-gu/data.json：當下快照（頁面報價卡用），格式與舊版相容，
  內容以 history 的最新點為準，保證快照與走勢圖一致。
- docs/tai-mei-gu/history.json：9 條日序列。種子資料是 2026-12-04 從
  Muse 私人空間「台美股大盤監控」匯出的近一年日資料；之後每次執行
  只增補／覆寫最近的點，不刪舊資料，序列會自己往後長。
- docs/tai-mei-gu/reference.json：崩盤史（人工策展，不自動更動）與
  歷年極值表。極值的單日漲幅／跌幅（gain/loss）會在每次執行後用
  最新一個交易日的漲跌幅挑戰前 5 名，擠進就插入並重排 rank；
  最大回撤（drawdown）牽涉長時間窗計算，不自動更新。

資料來源（2026-12-04 實測）：
- Yahoo Finance chart API：^TWII ^GSPC ^IXIC ^DJI ^SOX ^VIX，HTTP 200。
  每次抓最近 10 天日 OHLC 併入 history，舊資料不重抓。
- 證交所 BFI82U（三大法人買賣金額統計表）：HTTP 200，只有當日一筆，
  併入 foreign_net series（單位：億元）。
  注意：同一天「外資買超」有兩個公開數字。BFI82U 的
  「外資及陸資(不含外資自營商)」列 12/3 為 343.77 億；時報／工商等
  引述證交所盤後新聞稿的數字是 363.21 億。兩者不是算錯，是不同表。
  本腳本用 BFI82U（機器可抓），頁面明確標示來源。
- 期交所 TAIFEX 台指 VIX 月檔（Big5）：HTTP 200。月檔內每一列
  （日期、時間、臺指選擇權波動率指數、收盤前1分鐘平均指數）都併入
  vix_tw series，不再只取最新一筆；月初會連上月檔一起抓，避免斷點。
- CNN 恐懼與貪婪 graphdata：裸請求（預設 UA）會被擋（HTTP 418），
  但帶完整瀏覽器標頭即可通過，本機與 GitHub runner 皆實測成功
  （2026-12-04）。抓不到時不報錯，沿用 history／data.json 裡
  上一次的分數與日期並標示未更新，絕不假裝是新值。

口徑規則（2026-12-04 凌晨 01:06 那版把盤中誤標收盤的教訓）：
- 台股：台北時間 13:30 後且資料日期是今天，才標「收盤」；否則「盤中」。
- 美股：美東時間 16:00 後且資料日期是今天，才標「收盤」；否則「盤中」。
  Yahoo 日線在盤中也會更新，最後一根 bar 的 close 在盤中只是現價。
  腳本只用 Yahoo 回傳的日期與市場時間判斷，不猜。
- history 的日期：台股用台北日期、美股用美東日期，與交易日對齊。

只需要 Python 標準函式庫，不需安裝套件。
用法：python3 scripts/fetch_data.py  （從 repo 根目錄執行）
"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UA = {"User-Agent": "Mozilla/5.0 (muse-public-pages)"}
# CNN 的端點會擋「不像瀏覽器」的請求（裸請求回 HTTP 418）；帶完整瀏覽器標頭可通過（2026-12-04 實測）。
CNN_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Referer": "https://www.cnn.com/markets/fear-and-greed",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}
TAIPEI = ZoneInfo("Asia/Taipei")
NEW_YORK = ZoneInfo("America/New_York")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGE_DIR = os.path.join(ROOT, "docs", "tai-mei-gu")
DATA_PATH = os.path.join(PAGE_DIR, "data.json")
HISTORY_PATH = os.path.join(PAGE_DIR, "history.json")
REFERENCE_PATH = os.path.join(PAGE_DIR, "reference.json")

# series key -> (Yahoo symbol, 該市場交易日所屬時區)
YAHOO_SERIES = {
    "twii": ("^TWII", TAIPEI),
    "spx": ("^GSPC", NEW_YORK),
    "ixic": ("^IXIC", NEW_YORK),
    "dji": ("^DJI", NEW_YORK),
    "sox": ("^SOX", NEW_YORK),
    "vix_us": ("^VIX", NEW_YORK),
}
INDEX_KEYS = ["twii", "spx", "ixic", "dji", "sox"]
TAIFEX_SOURCE = "期交所台指選擇權波動率指數月檔"
TWSE_SOURCE = "證交所 BFI82U 三大法人買賣金額統計表"


def get_json(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def get_text(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def load_json(path, default):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def merge_points(existing, new_points):
    """以日期合併：新點覆寫同日舊點，結果依日期排序。只增改不刪。"""
    by_date = {p["date"]: p for p in existing}
    for p in new_points:
        by_date[p["date"]] = p
    return [by_date[d] for d in sorted(by_date)]


# ---------------------------------------------------------------- Yahoo

def fetch_yahoo_series(symbol, tz):
    """抓最近 10 天日線，回傳 [{date, value, high, low}]（date 為市場當地日期）。"""
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           + urllib.request.quote(symbol, safe="")
           + "?range=10d&interval=1d")
    data = get_json(url)
    result = data["chart"]["result"][0]
    ts = result["timestamp"]
    quote = result["indicators"]["quote"][0]
    closes = quote["close"]
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    points = []
    for i, c in enumerate(closes):
        if c is None:
            continue
        dt_utc = datetime.fromtimestamp(ts[i], tz=timezone.utc)
        points.append({
            "date": dt_utc.astimezone(tz).strftime("%Y-%m-%d"),
            "value": round(c, 2),
            "high": round(highs[i], 2) if i < len(highs) and highs[i] is not None else None,
            "low": round(lows[i], 2) if i < len(lows) and lows[i] is not None else None,
        })
    return points


# ---------------------------------------------------------------- 證交所

def parse_twse_number(raw):
    return int(str(raw).replace(",", "").strip() or 0)


def fetch_twse_foreign():
    """BFI82U：外資及陸資(不含外資自營商) 買賣差額，單位億元。只有當日一筆。"""
    url = "https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json&type=day"
    data = get_json(url)
    if data.get("stat") != "OK":
        raise RuntimeError("TWSE BFI82U stat=%s" % data.get("stat"))
    date = data["date"]  # YYYYMMDD
    foreign = None
    foreign_exact = None
    proprietary = None
    for row in data["data"]:
        if row[0] == "外資及陸資(不含外資自營商)":
            foreign_exact = parse_twse_number(row[3])
            foreign = foreign_exact / 1e8
        elif row[0] == "外資自營商":
            proprietary = parse_twse_number(row[3]) / 1e8
    if foreign is None:
        raise RuntimeError("TWSE BFI82U 找不到外資列")
    return {
        "date": "%s-%s-%s" % (date[0:4], date[4:6], date[6:8]),
        "net_exact_twd": foreign_exact,
        "net_buy_sell_100m_twd": round(foreign, 2),
        "foreign_proprietary_100m_twd": round(proprietary, 2) if proprietary is not None else None,
        "source": TWSE_SOURCE,
    }


# ---------------------------------------------------------------- 期交所

def parse_taifex_month(yyyymm):
    """期交所 VIX 月檔全部資料列 -> [{date, value, high: None, low: None}]。"""
    url = ("https://www.taifex.com.tw/file/taifex/Dailydownload/vix/log2data/"
           + yyyymm + "new.txt")
    raw = get_text(url).decode("big5", errors="replace")
    points = []
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0].isdigit() and len(parts[0]) == 8:
            d = parts[0]
            points.append({
                "date": "%s-%s-%s" % (d[0:4], d[4:6], d[6:8]),
                "value": float(parts[2]),
                "high": None,
                "low": None,
            })
    return points


def fetch_taifex_vix_points():
    """抓本月月檔的全部日期；月初（7 號前）連上月一起抓，本月檔抓不到時退回上月。"""
    now = datetime.now(TAIPEI)
    months = [now.strftime("%Y%m")]
    if now.day <= 7:
        prev_month = (now.replace(day=1) - timedelta(days=1)).strftime("%Y%m")
        months.append(prev_month)
    points = []
    for m in months:
        try:
            points.extend(parse_taifex_month(m))
        except Exception:  # noqa: BLE001 - 單一月檔失敗不中斷，靠另一個月或歷史資料
            pass
    if not points:
        prev_month = (now.replace(day=1) - timedelta(days=1)).strftime("%Y%m")
        points = parse_taifex_month(prev_month)
    if not points:
        raise RuntimeError("TAIFEX VIX 月檔無資料列")
    return points


# ---------------------------------------------------------------- CNN

def fg_rating(score):
    """CNN 區間：0-24 極度恐懼、25-44 恐懼、45-55 中立、56-74 貪婪、75-100 極度貪婪。"""
    if score is None:
        return None
    if score <= 24:
        return "Extreme Fear"
    if score <= 44:
        return "Fear"
    if score <= 55:
        return "Neutral"
    if score <= 74:
        return "Greed"
    return "Extreme Greed"


def fetch_cnn_fear_greed():
    """成功時回傳 (歷史點 list, 最新資訊 dict)；失敗直接 raise，由呼叫端降級。"""
    url = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
    req = urllib.request.Request(url, headers=CNN_HEADERS)
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read().decode("utf-8"))
    points = []
    for pt in data.get("fear_and_greed_historical", {}).get("data", []):
        dt_utc = datetime.fromtimestamp(pt["x"] / 1000, tz=timezone.utc)
        points.append({
            "date": dt_utc.astimezone(NEW_YORK).strftime("%Y-%m-%d"),
            "value": round(float(pt["y"]), 2),
            "high": None,
            "low": None,
        })
    fg = data["fear_and_greed"]
    ts = fg.get("timestamp", "")
    latest_date = ts[:10] if ts else (points[-1]["date"] if points else None)
    score = int(round(float(fg["score"])))
    if latest_date:
        points.append({"date": latest_date, "value": round(float(fg["score"]), 2),
                       "high": None, "low": None})
    info = {
        "score": score,
        "rating": fg.get("rating") or fg_rating(score),
        "as_of": latest_date,
        "status": "updated",
    }
    return points, info


# ---------------------------------------------------------------- 極值

def update_extremes(reference, series):
    """用五個指數最新一個交易日的漲跌幅挑戰 gain/loss 前 5 名；drawdown 不動。

    同一日期重跑先移除舊紀錄再插入，保證冪等。回傳本次採用的最新交易日。
    """
    extremes = reference.get("extremes", [])
    latest_dates = []
    for key in INDEX_KEYS:
        pts = series.get(key, [])
        if len(pts) < 2:
            continue
        last, prev = pts[-1], pts[-2]
        if not prev["value"]:
            continue
        pct = (last["value"] / prev["value"] - 1) * 100
        points = last["value"] - prev["value"]
        latest_dates.append(last["date"])
        if pct == 0:
            continue
        kind = "gain" if pct > 0 else "loss"
        group = [e for e in extremes if e["indexKey"] == key and e["kind"] == kind]
        group = [e for e in group if e["date"] != last["date"]]
        group.append({
            "date": last["date"], "endDate": None, "indexKey": key, "kind": kind,
            "pct": pct, "peakValue": None, "points": points,
            "rank": 0, "troughValue": None,
        })
        group.sort(key=lambda e: e["pct"], reverse=(kind == "gain"))
        group = group[:5]
        for i, e in enumerate(group):
            e["rank"] = i + 1
        extremes = [e for e in extremes
                    if not (e["indexKey"] == key and e["kind"] == kind)] + group
    # 固定輸出順序：指數 -> gain, loss, drawdown，與種子資料一致方便 diff
    kind_order = {"gain": 0, "loss": 1, "drawdown": 2}
    extremes.sort(key=lambda e: (INDEX_KEYS.index(e["indexKey"]) if e["indexKey"] in INDEX_KEYS else 99,
                                 kind_order.get(e["kind"], 9), e.get("rank") or 99))
    reference["extremes"] = extremes
    if latest_dates:
        reference["extremes_as_of"] = max(latest_dates)
    return reference.get("extremes_as_of")


# ---------------------------------------------------------------- 口徑

def taiwan_state(today, data_date):
    """資料日期早於今天（已是過去交易日）或今天台北 13:30 後 -> 收盤，否則盤中。"""
    now = datetime.now(TAIPEI)
    if data_date < today or (data_date == today and (now.hour, now.minute) >= (13, 30)):
        return "收盤"
    return "盤中"


def us_state(today_ny, data_date):
    """資料日期早於今天（美東日期，已是過去交易日）或今天美東 16:00 後 -> 收盤，否則盤中。"""
    now = datetime.now(NEW_YORK)
    if data_date < today_ny or (data_date == today_ny and (now.hour, now.minute) >= (16, 0)):
        return "收盤"
    return "盤中"


def change_pct(last, prev):
    if not prev:
        return None
    return round((last / prev - 1) * 100, 2)


# ---------------------------------------------------------------- 主流程

def main():
    history = load_json(HISTORY_PATH, {"series": {}})
    series = history.setdefault("series", {})
    reference = load_json(REFERENCE_PATH, {"crashes": [], "extremes": []})
    previous_data = load_json(DATA_PATH, {})

    now_tpe = datetime.now(TAIPEI)
    today_tpe = now_tpe.strftime("%Y-%m-%d")
    today_ny = datetime.now(NEW_YORK).strftime("%Y-%m-%d")

    # 1) Yahoo 六條序列：最近 10 天併入 history
    for key, (symbol, tz) in YAHOO_SERIES.items():
        pts = fetch_yahoo_series(symbol, tz)
        series[key] = merge_points(series.get(key, []), pts)

    # 2) 台股 VIX：期交所月檔整月併入
    vix_points = fetch_taifex_vix_points()
    series["vix_tw"] = merge_points(series.get("vix_tw", []), vix_points)

    # 3) 外資買賣超：BFI82U 當日一筆併入
    foreign = fetch_twse_foreign()
    series["foreign_net"] = merge_points(series.get("foreign_net", []), [{
        "date": foreign["date"],
        "value": foreign["net_buy_sell_100m_twd"],
        "high": None, "low": None,
        "exact": foreign["net_exact_twd"],
    }])

    # 4) CNN 恐懼與貪婪：抓得到就併入歷史；抓不到沿用上一次並標示
    try:
        fg_points, fg = fetch_cnn_fear_greed()
        if fg_points:
            series["fear_greed"] = merge_points(series.get("fear_greed", []), fg_points)
    except Exception as e:  # noqa: BLE001 - 來源異常時降級沿用上一次值，不報錯
        last_fg = (series.get("fear_greed") or [{}])[-1]
        prev_fg = previous_data.get("fear_greed") or {}
        score = last_fg.get("value", prev_fg.get("score"))
        fg = {
            "score": int(round(score)) if score is not None else None,
            "rating": fg_rating(score) if score is not None else prev_fg.get("rating"),
            "as_of": last_fg.get("date", prev_fg.get("as_of")),
            "status": "CNN 來源目前無法取得，顯示最近一次分數",
        }

    # 5) 極值：最新交易日挑戰 gain/loss 前 5
    update_extremes(reference, series)

    # 6) data.json：以 history 最新點為準
    tw_pts = series["twii"]
    tw, tw_prev = tw_pts[-1], tw_pts[-2]

    def us_block(key):
        pts = series[key]
        return {"close": pts[-1]["value"],
                "change_pct": change_pct(pts[-1]["value"], pts[-2]["value"])}

    spx_pts = series["spx"]
    vix_tw_last = series["vix_tw"][-1]
    out = {
        "generated_at_taipei": now_tpe.strftime("%Y-%m-%d %H:%M"),
        "taiwan": {
            "date": tw["date"],
            "state": taiwan_state(today_tpe, tw["date"]),
            "close": tw["value"], "prev_close": tw_prev["value"],
            "change_pct": change_pct(tw["value"], tw_prev["value"]),
            "high": tw["high"], "low": tw["low"],
        },
        "us": {
            "date": spx_pts[-1]["date"],
            "state": us_state(today_ny, spx_pts[-1]["date"]),
            "sp500": us_block("spx"),
            "nasdaq": us_block("ixic"),
            "dow": us_block("dji"),
            "sox": us_block("sox"),
            "vix_us": series["vix_us"][-1]["value"],
        },
        "taiwan_vix": {
            "date": vix_tw_last["date"],
            "close": vix_tw_last["value"],
            "source": TAIFEX_SOURCE,
        },
        "foreign": foreign,
        "fear_greed": fg,
        "notes": [
            "台股／美股「盤中／收盤」以市場當地時間判斷，盤中價只是現價。",
            "外資買賣超取證交所 BFI82U；同日新聞稿口徑（12/3 為 363.21 億）與此表不同，見 README。",
        ],
    }

    history["last_updated_taipei"] = now_tpe.strftime("%Y-%m-%d %H:%M")
    save_json(HISTORY_PATH, history)
    save_json(REFERENCE_PATH, reference)
    save_json(DATA_PATH, out)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

