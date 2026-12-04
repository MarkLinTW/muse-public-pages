#!/usr/bin/env python3
"""台美股大盤公開快照：抓取最新數據，寫入 docs/tai-mei-gu/data.json。

測試版範圍：只做「今日快照」這一頁需要的數字（指數收盤／盤中價、
美台 VIX、CNN 恐懼與貪婪、外資買賣超）。歷年極值與崩盤史是私人空間裡
的靜態策展內容，不在這支腳本的範圍內，日後要搬再整份複製過來。

資料來源（2026-12-04 實測）：
- Yahoo Finance chart API：^TWII ^GSPC ^IXIC ^DJI ^SOX ^VIX，HTTP 200。
- 證交所 BFI82U（三大法人買賣金額統計表）：HTTP 200。
  注意：同一天「外資買超」有兩個公開數字。BFI82U 的
  「外資及陸資(不含外資自營商)」列 12/3 為 343.77 億；時報／工商等
  引述證交所盤後新聞稿的數字是 363.21 億（投信 90.96、自營 72.30，
  合計 526.47 億，三數相加完全吻合）。兩者不是算錯，是不同表：
  BFI82U 各列相加為 508.39 億。本腳本用 BFI82U（機器可抓），頁面
  明確標示來源；要不要改用新聞稿口徑，由使用者決定。
- 期交所 TAIFEX 台指 VIX 月檔（Big5）：HTTP 200。
- CNN 恐懼與貪婪 graphdata：從機房 IP 抓會被擋（HTTP 418），在
  Muse 空間的執行環境則可抓。本腳本抓不到時不報錯，沿用
  docs/tai-mei-gu/data.json 裡上一次的分數，並標示未更新與其日期。

口徑規則（2026-12-04 凌晨 01:06 那版把盤中誤標收盤的教訓）：
- 台股：台北時間 13:30 後且資料日期是今天，才標「收盤」；否則「盤中」。
- 美股：美東時間 16:00 後且資料日期是今天，才標「收盤」；否則「盤中」。
  Yahoo 日線在盤中也會更新，最後一根 bar 的 close 在盤中只是現價。
  腳本只用 Yahoo 回傳的日期與市場時間判斷，不猜。

只需要 Python 標準函式庫，不需安裝套件。
用法：python3 scripts/fetch_data.py  （從 repo 根目錄執行）
"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

UA = {"User-Agent": "Mozilla/5.0 (muse-public-pages)"}
TAIPEI = ZoneInfo("Asia/Taipei")
NEW_YORK = ZoneInfo("America/New_York")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_PATH = os.path.join(ROOT, "docs", "tai-mei-gu", "data.json")

YAHOO_SYMBOLS = {
    "taiwan": "^TWII",
    "sp500": "^GSPC",
    "nasdaq": "^IXIC",
    "dow": "^DJI",
    "sox": "^SOX",
    "vix_us": "^VIX",
}


def get_json(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def get_text(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def fetch_yahoo(symbol):
    """回傳最近兩個有收盤價的交易日：日期、收盤、高、低、前收。"""
    url = ("https://query2.finance.yahoo.com/v8/finance/chart/"
           + urllib.request.quote(symbol, safe="")
           + "?range=5d&interval=1d")
    data = get_json(url)
    result = data["chart"]["result"][0]
    meta = result.get("meta", {})
    ts = result["timestamp"]
    quote = result["indicators"]["quote"][0]
    closes = quote["close"]
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    days = []
    for i, c in enumerate(closes):
        if c is None:
            continue
        dt_utc = datetime.fromtimestamp(ts[i], tz=timezone.utc)
        days.append({
            "date": dt_utc.astimezone(TAIPEI).strftime("%Y-%m-%d"),
            "date_ny": dt_utc.astimezone(NEW_YORK).strftime("%Y-%m-%d"),
            "close": round(c, 2),
            "high": round(highs[i], 2) if i < len(highs) and highs[i] is not None else None,
            "low": round(lows[i], 2) if i < len(lows) and lows[i] is not None else None,
        })
    latest, prev = days[-1], days[-2]
    latest["prev_close"] = prev["close"]
    latest["change_pct"] = round((latest["close"] / prev["close"] - 1) * 100, 2)
    latest["market_state"] = meta.get("marketState")
    return latest


def taiwan_state(today, data_date):
    """台北 13:30 後且資料是今天 → 收盤，否則盤中。"""
    now = datetime.now(TAIPEI)
    if data_date == today and (now.hour, now.minute) >= (13, 30):
        return "收盤"
    return "盤中"


def us_state(today_ny, data_date):
    """美東 16:00 後且資料是今天（美東日期）→ 收盤，否則盤中。"""
    now = datetime.now(NEW_YORK)
    if data_date == today_ny and (now.hour, now.minute) >= (16, 0):
        return "收盤"
    return "盤中"


def parse_twse_number(raw):
    return int(str(raw).replace(",", "").strip() or 0)


def fetch_twse_foreign():
    """BFI82U：外資及陸資(不含外資自營商) 買賣差額，單位億元。"""
    url = "https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json&type=day"
    data = get_json(url)
    if data.get("stat") != "OK":
        raise RuntimeError("TWSE BFI82U stat=%s" % data.get("stat"))
    date = data["date"]  # YYYYMMDD
    foreign = None
    proprietary = None
    for row in data["data"]:
        if row[0] == "外資及陸資(不含外資自營商)":
            foreign = parse_twse_number(row[3]) / 1e8
        elif row[0] == "外資自營商":
            proprietary = parse_twse_number(row[3]) / 1e8
    if foreign is None:
        raise RuntimeError("TWSE BFI82U 找不到外資列")
    return {
        "date": "%s-%s-%s" % (date[0:4], date[4:6], date[6:8]),
        "net_buy_sell_100m_twd": round(foreign, 2),
        "foreign_proprietary_100m_twd": round(proprietary, 2) if proprietary is not None else None,
        "source": "證交所 BFI82U 三大法人買賣金額統計表",
    }


def fetch_taifex_vix():
    """期交所台指 VIX 月檔最後一列的收盤值（Big5 編碼）。"""
    now = datetime.now(TAIPEI)
    yyyymm = now.strftime("%Y%m")
    url = ("https://www.taifex.com.tw/file/taifex/Dailydownload/vix/log2data/"
           + yyyymm + "new.txt")
    raw = get_text(url).decode("big5", errors="replace")
    last = None
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0].isdigit() and len(parts[0]) == 8:
            last = parts
    if last is None:
        raise RuntimeError("TAIFEX VIX 月檔無資料列")
    date = last[0]
    return {
        "date": "%s-%s-%s" % (date[0:4], date[4:6], date[6:8]),
        "close": float(last[2]),
        "source": "期交所台指選擇權波動率指數月檔",
    }


def fetch_cnn_fear_greed(previous):
    """CNN graphdata；機房 IP 常被擋，失敗時沿用上一次的分數並標示。"""
    url = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
    try:
        data = get_json(url)
        fg = data["fear_and_greed"]
        ts = fg.get("timestamp", "")
        return {
            "score": round(float(fg["score"]), 1),
            "rating": fg.get("rating"),
            "as_of": ts[:10] if ts else None,
            "status": "updated",
        }
    except Exception as e:  # noqa: BLE001 - 任何失敗都視為本次抓不到
        prev = (previous or {}).get("fear_greed") or {}
        return {
            "score": prev.get("score"),
            "rating": prev.get("rating"),
            "as_of": prev.get("as_of"),
            "status": "unavailable (%s)；沿用上次 %s 的分數" % (
                type(e).__name__, prev.get("as_of") or "無紀錄"),
        }


def main():
    previous = {}
    if os.path.exists(DATA_PATH):
        with open(DATA_PATH, encoding="utf-8") as f:
            previous = json.load(f)

    now_tpe = datetime.now(TAIPEI)
    today_tpe = now_tpe.strftime("%Y-%m-%d")
    today_ny = datetime.now(NEW_YORK).strftime("%Y-%m-%d")

    yahoo = {k: fetch_yahoo(s) for k, s in YAHOO_SYMBOLS.items()}
    tw = yahoo["taiwan"]
    tw["state"] = taiwan_state(today_tpe, tw["date"])
    for key in ("sp500", "nasdaq", "dow", "sox", "vix_us"):
        # 美股 bar 以美東日期判斷：美東 16:00 後且 bar 是今天 → 收盤。
        yahoo[key]["state"] = us_state(today_ny, yahoo[key]["date_ny"])

    foreign = fetch_twse_foreign()
    vix_tw = fetch_taifex_vix()
    fg = fetch_cnn_fear_greed(previous)

    out = {
        "generated_at_taipei": now_tpe.strftime("%Y-%m-%d %H:%M"),
        "taiwan": {
            "date": tw["date"], "state": tw["state"],
            "close": tw["close"], "prev_close": tw["prev_close"],
            "change_pct": tw["change_pct"],
            "high": tw["high"], "low": tw["low"],
        },
        "us": {
            "date": yahoo["sp500"]["date_ny"],
            "state": yahoo["sp500"]["state"],
            "sp500": {"close": yahoo["sp500"]["close"], "change_pct": yahoo["sp500"]["change_pct"]},
            "nasdaq": {"close": yahoo["nasdaq"]["close"], "change_pct": yahoo["nasdaq"]["change_pct"]},
            "dow": {"close": yahoo["dow"]["close"], "change_pct": yahoo["dow"]["change_pct"]},
            "sox": {"close": yahoo["sox"]["close"], "change_pct": yahoo["sox"]["change_pct"]},
            "vix_us": yahoo["vix_us"]["close"],
        },
        "taiwan_vix": vix_tw,
        "foreign": foreign,
        "fear_greed": fg,
        "notes": [
            "台股／美股「盤中／收盤」以市場當地時間判斷，盤中價只是現價。",
            "外資買賣超取證交所 BFI82U；同日新聞稿口徑（12/3 為 363.21 億）與此表不同，見 README。",
        ],
    }
    os.makedirs(os.path.dirname(DATA_PATH), exist_ok=True)
    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
