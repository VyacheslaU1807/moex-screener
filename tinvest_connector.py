# tinvest_connector.py — резервный источник: Т-Инвестиции API (T-Invest).
# Справочник инструментов (акции/фьючерсы/валюты), свечи, последние цены.
# Настройка: токен read-only из приложения Т-Инвестиции -> .env: TINVEST_TOKEN=...
import os
import re
import requests
import pandas as pd
from datetime import datetime, timedelta
from dotenv import load_dotenv

load_dotenv()

_HOSTS = ["https://invest-public-api.tinkoff.ru/rest",
          "https://invest-public-api.t-bank.ru/rest"]
_token = os.getenv("TINVEST_TOKEN") or None

# лимиты интервалов T-Invest (макс. окно запроса)
_INTERVALS = {'1m': ('CANDLE_INTERVAL_1_MIN', 1), '5m': ('CANDLE_INTERVAL_5_MIN', 7),
              '15m': ('CANDLE_INTERVAL_15_MIN', 7), '1h': ('CANDLE_INTERVAL_HOUR', 30),
              '4h': ('CANDLE_INTERVAL_HOUR', 30), '1d': ('CANDLE_INTERVAL_DAY', 365)}


def set_token(t):
    global _token
    _token = t


def _get(path, params=None):
    if not _token:
        return None, {"_error": "no token"}
    last_err = None
    for host in _HOSTS:
        try:
            r = requests.get(f"{host}{path}", params=params,
                             headers={"Authorization": f"Bearer {_token}"}, timeout=15)
            if r.status_code != 200:
                return r.status_code, {"_error": f"HTTP {r.status_code}: {r.text[:150]}"}
            return 200, r.json()
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
    return None, {"_error": last_err or "unknown"}


def _money(x):
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x)
    try:
        return float(x.get("units", 0)) + float(x.get("nano", 0)) / 1e9
    except Exception:
        return None


def get_directory():
    """Справочник MOEX: список dict {market, code, name, figi, ticker}.
    code для фьючерсов — человеческий SHORTNAME (Si-12.26), если распознан."""
    out = []
    endpoints = [("/v1/instruments/shares", "АКЦИЯ", {"instrument_status": "BASE"}),
                 ("/v1/instruments/futures", "ФЬЮЧ", {}),
                 ("/v1/instruments/currencies", "ВАЛЮТА", {})]
    for path, market, params in endpoints:
        status, js = _get(path, params=params)
        if status != 200 or not js:
            continue
        for ins in js.get("instruments", []):
            ticker = str(ins.get("ticker", "") or "").upper()
            name = str(ins.get("name", "") or "")
            if not ticker:
                continue
            code = ticker
            if market == "ФЬЮЧ":
                m = re.search(r"\b([A-Z0-9]{1,6}-\d{1,2}\.\d{2})\b", name)
                if m:
                    code = m.group(1).upper()
            out.append({"market": market, "code": code, "name": name,
                        "figi": ins.get("figi", ""), "ticker": ticker})
    return out


def get_candles_df(ticker, timeframe='1h', days=7, figi_map=None, alias_map=None):
    """Свечи в формате проекта: DataFrame[close, volume, open, high, low], datetime-индекс."""
    t = str(ticker).upper()
    figi = (figi_map or {}).get(t) or (figi_map or {}).get((alias_map or {}).get(t, t), "")
    if not figi:
        return pd.DataFrame()
    interval, max_days = _INTERVALS.get(timeframe, ('CANDLE_INTERVAL_HOUR', 30))
    days = min(days, max_days)
    end = datetime.utcnow()
    start = end - timedelta(days=days)
    status, js = _get("/v1/market/candles", params={
        "figi": figi, "from": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "to": end.strftime("%Y-%m-%dT%H:%M:%SZ"), "interval": interval})
    if status != 200 or not js:
        return pd.DataFrame()
    rows = []
    for c in js.get("candles", []):
        try:
            ts = pd.to_datetime(c.get("time")).to_pydatetime().replace(tzinfo=None)
        except Exception:
            continue
        rows.append((ts, _money(c.get("close")), float(c.get("volume") or 0),
                     _money(c.get("open")), _money(c.get("high")), _money(c.get("low"))))
    df = pd.DataFrame(rows, columns=['datetime', 'close', 'volume', 'open', 'high', 'low'])
    df = df.dropna(subset=['datetime', 'close']).set_index('datetime').sort_index()
    if timeframe == '4h' and not df.empty:
        df = df.resample('4h').agg({'open': 'first', 'high': 'max', 'low': 'min',
                                    'close': 'last', 'volume': 'sum'}).dropna()
    return df


def get_last_price(ticker, figi_map=None, alias_map=None):
    t = str(ticker).upper()
    figi = (figi_map or {}).get(t) or (figi_map or {}).get((alias_map or {}).get(t, t), "")
    if not figi:
        return None
    status, js = _get("/v1/market/lastprices", params={"figi": figi})
    if status != 200 or not js or not js.get("lastPrices"):
        return None
    return _money(js["lastPrices"][0].get("price"))


def selftest():
    print("1) TINVEST_TOKEN:", "установлен" if _token else "НЕ НАЙДЕН (проверь .env)")
    if not _token:
        return
    status, js = _get("/v1/instruments/shares", params={"instrument_status": "BASE"})
    n = len(js.get("instruments", [])) if js and status == 200 else 0
    err = (js or {}).get("_error", "")
    print(f"2) GET /v1/instruments/shares: status={status}, акций={n}" + (f", ошибка: {err}" if err else ""))
    status, js = _get("/v1/instruments/futures")
    n = len(js.get("instruments", [])) if js and status == 200 else 0
    ex = js["instruments"][0] if js and js.get("instruments") else {}
    print(f"3) GET /v1/instruments/futures: status={status}, фьючерсов={n}")
    if ex:
        print(f"   пример: ticker={ex.get('ticker')}, name={str(ex.get('name'))[:60]}")
    d = get_directory()
    print(f"4) get_directory(): всего инструментов={len(d)}")
