# finam_connector.py — запасной источник данных Finam Trade API (api.finam.ru)
# Используется автоматически, когда MOEX ISS недоступен.
# Настройка: создайте секрет на портале api.finam.ru (раздел «Токены»),
# положите его в .env: FINAM_SECRET=...
import os
import time
import requests
import pandas as pd
from datetime import datetime, timedelta, timezone
from dotenv import load_dotenv

load_dotenv()  # FINAM_SECRET из .env подхватывается и в изолированных скриптах

BASE = "https://api.finam.ru"

_secret = os.getenv("FINAM_SECRET") or None
_token_cache = {"token": None, "expires": 0.0}
_TF_RESOLVED = {}

# Подтверждённый вариант дневок — TIME_FRAME_D. Внутридневные перебираем
# (REST-спека финама не раскрывает enum в открытой документации — самолечение).
_TF_CANDIDATES = {
    '1m': ["TIME_FRAME_1M", "TIME_FRAME_M1"],
    '5m': ["TIME_FRAME_5M", "TIME_FRAME_M5"],
    '15m': ["TIME_FRAME_15M", "TIME_FRAME_M15"],
    '1h': ["TIME_FRAME_H1", "TIME_FRAME_1H", "TIME_FRAME_60M"],
    '4h': ["TIME_FRAME_H4", "TIME_FRAME_4H"],
    '1d': ["TIME_FRAME_D"],
}


def set_secret(secret):
    global _secret
    _secret = secret


def _get_token(force=False):
    """JWT: обмен секрета через POST /v1/sessions (официальный REST-метод Auth).
    Возвращает None, если обмен невозможен."""
    if not _secret:
        return None
    now = time.time()
    if not force and _token_cache["token"] and now < _token_cache["expires"] - 300:
        return _token_cache["token"]
    try:
        r = requests.post(f"{BASE}/v1/sessions", json={"secret": _secret}, timeout=15)
        if r.status_code == 200:
            t = r.json().get("token")
            if t:
                _token_cache.update(token=t, expires=now + 24 * 3600)
                return t
    except Exception:
        pass
    return None


def _get(path, params=None, retry_auth=True):
    """Возвращает (status_code, json|None). None-status = сетевая ошибка."""
    t = _get_token()
    if not t:
        return None, None
    try:
        r = requests.get(f"{BASE}{path}", params=params,
                         headers={"Authorization": f"Bearer {t}"}, timeout=15)
        if r.status_code == 401 and retry_auth:
            _get_token(force=True)
            return _get(path, params, retry_auth=False)
        if r.status_code != 200:
            return r.status_code, None
        return 200, r.json()
    except Exception:
        return None, None


def to_finam_symbol(ticker):
    """MOEX-тикер -> символ Finam. Акции/фьючерсы/валюта — 'TICKER@MISX'."""
    t = str(ticker).upper().strip()
    if "@" in t:
        return t
    return f"{t}@MISX"


def _num(x):
    if isinstance(x, dict):
        x = x.get("value")
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _to_dt(x):
    if isinstance(x, dict):
        try:
            return datetime.fromtimestamp(int(x.get("seconds", 0)), tz=timezone.utc).replace(tzinfo=None)
        except Exception:
            return None
    try:
        return pd.to_datetime(x).to_pydatetime().replace(tzinfo=None)
    except Exception:
        return None


def get_bars(symbol, timeframe='1d', days=60):
    """Свечи в формате проекта: DataFrame[close, volume, open, high, low] с datetime-индексом."""
    sym = to_finam_symbol(symbol)
    end = datetime.utcnow()
    start = end - timedelta(days=days)
    base = {
        "interval.start_time": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "interval.end_time": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    candidates = _TF_CANDIDATES.get(timeframe, ["TIME_FRAME_D"])
    if timeframe in _TF_RESOLVED:
        candidates = [_TF_RESOLVED[timeframe]] + [c for c in candidates if c != _TF_RESOLVED[timeframe]]
    for tf_name in candidates:
        p = dict(base)
        p["timeframe"] = tf_name
        status, js = _get(f"/v1/instruments/{sym}/bars", params=p)
        if status is None:
            return pd.DataFrame()  # сеть мертва — перебирать бессмысленно
        if status != 200:
            continue  # 400/404 — возможно, неверное имя таймфрейма, пробуем следующее
        bars = (js or {}).get("bars", [])
        rows = []
        for b in bars:
            rows.append((_to_dt(b.get("timestamp")),
                         _num(b.get("close")), _num(b.get("volume")) or 0.0,
                         _num(b.get("open")), _num(b.get("high")), _num(b.get("low"))))
        df = pd.DataFrame(rows, columns=['datetime', 'close', 'volume', 'open', 'high', 'low'])
        df = df.dropna(subset=['datetime', 'close']).set_index('datetime').sort_index()
        _TF_RESOLVED[timeframe] = tf_name
        return df
    return pd.DataFrame()


def get_last_price(symbol):
    """Последняя котировка (float) или None."""
    sym = to_finam_symbol(symbol)
    status, js = _get(f"/v1/instruments/{sym}/quotes/latest")
    if status != 200 or not js:
        return None
    quote = js.get("quote") or js
    if not isinstance(quote, dict):
        return None
    for key in ("price", "last_price", "last", "close", "value"):
        v = _num(quote.get(key))
        if v is not None:
            return v
    for v in quote.values():
        v = _num(v)
        if v is not None:
            return v
    return None


def selftest():
    print("1) FINAM_SECRET:", "установлен" if _secret else "НЕ НАЙДЕН (проверь .env)")
    if not _secret:
        return
    try:
        r = requests.post(f"{BASE}/v1/sessions", json={"secret": _secret}, timeout=15)
        print(f"2) POST /v1/sessions (обмен на JWT): status={r.status_code}")
    except Exception as e:
        print(f"2) POST /v1/sessions: СЕТЕВАЯ ОШИБКА {type(e).__name__}: {e}")
    t = _get_token()
    print(f"3) JWT получен: {'да' if t else 'НЕТ'}")
    if t:
        status, js = _get("/v1/instruments/SBER@MISX/quotes/latest")
        print(f"4) GET quotes/latest: status={status}, тело={str(js)[:150]}")
        status, js = _get("/v1/instruments/SBER@MISX/bars",
                          params={"timeframe": "TIME_FRAME_D",
                                  "interval.start_time": "2026-12-01T00:00:00Z",
                                  "interval.end_time": "2026-12-11T00:00:00Z"})
        print(f"5) GET bars (D): status={status}, bars={len((js or {}).get('bars', []))}")
        status, js = _get("/v1/assets", params={"cursor": 0})
        assets = _extract_assets(js)
        info = (f"status={status}, "
                f"ключи={list(js.keys()) if isinstance(js, dict) else type(js).__name__}")
        print(f"6) GET /v1/assets/all: {info}, извлечено={len(assets)}")
        if assets:
            print(f"   пример: {assets[0]}")
        else:
            print(f"   сырое тело: {str(js)[:400]}")


def _extract_assets(js):
    """Найти список инструментов в любом виде ответа Finam."""
    if isinstance(js, list):
        return [a for a in js if isinstance(a, dict) and a.get("symbol")]
    if isinstance(js, dict):
        for k in ("assets", "data", "items", "result", "securities", "instruments"):
            v = js.get(k)
            if isinstance(v, list):
                got = [a for a in v if isinstance(a, dict) and a.get("symbol")]
                if got:
                    return got
        for v in js.values():
            if isinstance(v, dict):
                got = _extract_assets(v)
                if got:
                    return got
    return []


def _extract_next_cursor(js):
    if isinstance(js, dict):
        for k in ("next_cursor", "nextCursor", "next"):
            if k in js and js[k] not in (None, 0, "0"):
                try:
                    return int(js[k])
                except (TypeError, ValueError):
                    return None
    return None


_ASSETS_CANDIDATES = ["/v1/assets/all", "/v1/assets", "/v1/instruments",
                      "/v1/instruments/all", "/v1/assets/", "/v1/securities",
                      "/v1/catalog", "/v1/instrument-list"]
_ASSETS_PATH = [None]


def _find_assets_path():
    if _ASSETS_PATH[0]:
        return _ASSETS_PATH[0], None
    for p in _ASSETS_CANDIDATES:
        status, js = _get(p, params={"only_active": "true"})
        if status == 200 and js and _extract_assets(js):
            _ASSETS_PATH[0] = p
            return p, js
    return None, None


def get_all_assets(max_pages=50):
    """Справочник инструментов Finam. Путь авто-определяется пробным списком."""
    path, first_js = _find_assets_path()
    if not path:
        return []
    assets, cursor = [], None
    first = True
    for _ in range(max_pages):
        params = {"only_active": "true"}
        if cursor:
            params["cursor"] = cursor
        if first and first_js is not None:
            js, first = first_js, False
        else:
            status, js = _get(path, params=params)
            if status != 200 or not js:
                break
        batch = _extract_assets(js)
        if not batch:
            break
        for a in batch:
            assets.append({"symbol": str(a.get("symbol", "")),
                           "name": str(a.get("name") or a.get("description") or ""),
                           "mic": str(a.get("mic", ""))})
        nxt = _extract_next_cursor(js)
        if not nxt or str(nxt) == str(cursor):
            break
        cursor = str(nxt)
    return assets

def _extract_assets(js):
    """Найти список инструментов в любом виде ответа Finam."""
    if isinstance(js, list):
        return [a for a in js if isinstance(a, dict) and a.get("symbol")]
    if isinstance(js, dict):
        for k in ("assets", "data", "items", "result", "securities", "instruments"):
            v = js.get(k)
            if isinstance(v, list):
                got = [a for a in v if isinstance(a, dict) and a.get("symbol")]
                if got:
                    return got
        for v in js.values():
            if isinstance(v, dict):
                got = _extract_assets(v)
                if got:
                    return got
    return []


def _extract_next_cursor(js):
    if isinstance(js, dict):
        for k in ("next_cursor", "nextCursor", "next"):
            if k in js and js[k] not in (None, 0, "0"):
                try:
                    return int(js[k])
                except (TypeError, ValueError):
                    return None
    return None


