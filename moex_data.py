# moex_data.py (ПОЛНАЯ ЗАМЕНА - ВЕРСИЯ СО ВСЕМИ ТИКЕРАМИ)
import requests
import urllib3
import pandas as pd
import streamlit as st
import sqlite3
from datetime import datetime, timedelta
import os

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "moex_cache.db")

TICKER_LOAD_ERRORS = []

MOEX_INTERVALS = {'1m': 1, '5m': 10, '15m': 10, '1h': 60, '4h': 60, '1d': 24}
RETENTION_DAYS = {'1m': 2, '5m': 2, '15m': 2, '1h': 2, '4h': 2, '1d': 2}

def _safe_get(row, columns, key, default=None):
    try:
        idx = columns.index(key)
        return row[idx]
    except (ValueError, IndexError):
        return default

def _row_to_dict(row, columns):
    return {columns[i]: row[i] for i in range(min(len(row), len(columns)))}

def _init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute('''CREATE TABLE IF NOT EXISTS intraday_cache (
        ticker TEXT, timeframe TEXT, board TEXT, datetime TEXT, close REAL, volume REAL,
        source TEXT, fetched_at TEXT, PRIMARY KEY (ticker, timeframe, board, datetime))''')
    conn.execute('''CREATE INDEX IF NOT EXISTS idx_lookup ON intraday_cache(ticker, timeframe, board)''')
    conn.commit()
    conn.close()

def _save_to_cache(ticker, timeframe, board, df, source='moex'):
    if df.empty: return
    conn = sqlite3.connect(DB_PATH)
    now = datetime.now().isoformat()
    records = [(ticker, timeframe, board, idx.isoformat(), float(row['close']), float(row['volume']), source, now) for idx, row in df.iterrows()]
    conn.executemany('''INSERT OR REPLACE INTO intraday_cache (ticker, timeframe, board, datetime, close, volume, source, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)''', records)
    conn.commit()
    conn.close()

def _load_from_cache(ticker, timeframe, board):
    conn = sqlite3.connect(DB_PATH)
    try:
        if board is None:
            df = pd.read_sql_query('''SELECT datetime, close, volume, source, fetched_at FROM intraday_cache WHERE ticker=? AND timeframe=? ORDER BY datetime''', conn, params=(ticker, timeframe))
        else:
            df = pd.read_sql_query('''SELECT datetime, close, volume, source, fetched_at FROM intraday_cache WHERE ticker=? AND timeframe=? AND board=? ORDER BY datetime''', conn, params=(ticker, timeframe, board))
        if df.empty:
            df = pd.read_sql_query('''SELECT datetime, close, volume, source, fetched_at FROM intraday_cache WHERE ticker=? AND timeframe=? ORDER BY datetime''', conn, params=(ticker, timeframe))
        if df.empty: return pd.DataFrame(), None, None
        df['datetime'] = pd.to_datetime(df['datetime'])
        df = df.set_index('datetime')
        return df[['close', 'volume']], pd.to_datetime(df['fetched_at'].max()), df['source'].iloc[-1]
    except Exception:
        return pd.DataFrame(), None, None
    finally:
        conn.close()

def get_data_freshness(ticker, timeframe, board="TQBR"):
    _, last_fetch, source = _load_from_cache(ticker, timeframe, board)
    return last_fetch, source

@st.cache_data(ttl=3600)
def _resolve_security(ticker):
    """Определяет engine/market/board тикера: акции -> фьючерсы -> валюта."""
    ticker = ticker.upper()
    for engine, market, board in [("stock", "shares", "TQBR"),
                                ("futures", "forts", "RFUD"),
                                ("currency", "selt", "CETS")]:
        try:
            url = (f"https://iss.moex.com/iss/engines/{engine}/markets/{market}"
                   f"/boards/{board}/securities/{ticker}.json?iss.only=securities&limit=1")
            r = requests.get(url, timeout=15, verify=False).json()
            if r.get('securities', {}).get('data'):
                return engine, market, board
        except Exception:
            continue
    return "stock", "shares", "TQBR"

@st.cache_data(ttl=60)


def _finam_intraday(ticker, timeframe, days):
    """Фолбэк на Finam Trade API при недоступности ISS."""
    try:
        from finam_connector import get_bars
        if timeframe == '1d':
            df = get_bars(ticker, '1d', days=days)
        else:
            df = get_bars(ticker, '1m', days=days)
            if df.empty:
                return df
            rule = {'5m': '5min', '15m': '15min', '1h': '1h', '4h': '4h'}.get(timeframe)
            if rule:
                df = df.resample(rule).agg({'open': 'first', 'high': 'max', 'low': 'min',
                                            'close': 'last', 'volume': 'sum'}).dropna()
        return df[['close', 'volume']] if not df.empty else df
    except Exception as e:
        print(f"[FINAM] фолбэк недоступен ({ticker}): {e}")
        return pd.DataFrame()

def get_intraday_history(ticker, timeframe='1h', board=None, days=2):
    ticker = ticker.upper()
    http_ticker = _alias_secid(ticker)  # SHORTNAME фьючерса (Si-3.27) -> SECID (SiH7)
    interval = MOEX_INTERVALS.get(timeframe, 24)
    engine, market, board = _resolve_security(http_ticker)
    cached_df, last_fetch, _ = _load_from_cache(ticker, timeframe, board)
    if not cached_df.empty and last_fetch and (datetime.now() - last_fetch).total_seconds() < 60:
        fdf = _finam_intraday(ticker, timeframe, days)
        if not fdf.empty:
            _save_to_cache(ticker, timeframe, board, fdf, source='finam')
            return fdf
        return cached_df

    url = (f"https://iss.moex.com/iss/engines/{engine}/markets/{market}/boards/{board}"
           f"/securities/{http_ticker}/candles.json"
           f"?from={(datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')}"
           f"&till={datetime.now().strftime('%Y-%m-%d')}&interval={interval}")
    try:
        response = requests.get(url, timeout=15, verify=False).json()
        data, columns = response['candles']['data'], response['candles']['columns']
        if not data:
            fdf = _finam_intraday(ticker, timeframe, days)
            if not fdf.empty:
                _save_to_cache(ticker, timeframe, board, fdf, source='finam')
                return fdf
            return cached_df
        df = pd.DataFrame(data, columns=columns)
        df['datetime'] = pd.to_datetime(df['begin'], format='%Y-%m-%d %H:%M:%S')
        df = df.set_index('datetime').sort_index()
        if timeframe == '5m': df = df.resample('5min').agg({'open': 'first', 'high': 'max', 'low': 'min', 'close': 'last', 'volume': 'sum'}).dropna()
        elif timeframe == '15m': df = df.resample('15min').agg({'open': 'first', 'high': 'max', 'low': 'min', 'close': 'last', 'volume': 'sum'}).dropna()
        elif timeframe == '4h': df = df.resample('4h').agg({'open': 'first', 'high': 'max', 'low': 'min', 'close': 'last', 'volume': 'sum'}).dropna()
        _save_to_cache(ticker, timeframe, board, df[['close', 'volume']], source='moex')
        return df[['close', 'volume']]
    except Exception as e:
        print(f"[MOEX] Ошибка интрадей ({ticker}): {e}")
        return cached_df

@st.cache_data(ttl=300)
def get_history(ticker, board=None, days=60):
    ticker = ticker.upper()
    http_ticker = _alias_secid(ticker)  # SHORTNAME фьючерса -> SECID
    engine, market, board = _resolve_security(http_ticker)
    url = (f"https://iss.moex.com/iss/history/engines/{engine}/markets/{market}"
           f"/boards/{board}/securities/{http_ticker}.json"
           f"?from={(datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')}"
           f"&till={datetime.now().strftime('%Y-%m-%d')}")
    try:
        response = requests.get(url, timeout=15, verify=False).json()
        data, columns = response['history']['data'], response['history']['columns']
        if not data: return pd.DataFrame()
        df = pd.DataFrame(data, columns=columns)
        df['TRADEDATE'] = pd.to_datetime(df['TRADEDATE'])
        df = df.sort_values('TRADEDATE').set_index('TRADEDATE')
        close = df['CLOSE'] if 'CLOSE' in df.columns else None
        vol = df['VOLUME'] if 'VOLUME' in df.columns else pd.Series(0, index=df.index)
        if close is None: return pd.DataFrame()
        return pd.DataFrame({'close': pd.to_numeric(close, errors='coerce'),
                             'volume': pd.to_numeric(vol, errors='coerce')}).dropna(subset=['close'])
    except Exception as e:
        print(f"[MOEX] Ошибка get_history ({ticker}): {e}")
        return pd.DataFrame()

@st.cache_data(ttl=60)
def get_current_price(ticker, engine="stock", market="shares", board="TQBR"):
    ticker = ticker.upper()
    url = f"https://iss.moex.com/iss/engines/{engine}/markets/{market}/boards/{board}/securities/{ticker}.json"
    try:
        response = requests.get(url, timeout=15, verify=False).json()
        md_cols, md_data = response['marketdata']['columns'], response['marketdata']['data'][0]
        wap, last = _safe_get(md_data, md_cols, 'WAPRICE'), _safe_get(md_data, md_cols, 'LAST')
        return float(wap) if wap else (float(last) if last else None)
    except Exception:
        return None

@st.cache_data(ttl=300)
def get_futures_data(futures_ticker):
    futures_ticker = futures_ticker.upper()
    url = f"https://iss.moex.com/iss/derivatives/contracts/{futures_ticker}.json"
    try:
        response = requests.get(url, timeout=15, verify=False).json()
        data, columns = response['contract']['data'][0], response['contract']['columns']
        price, expiry_str = _safe_get(data, columns, 'PREVPRICE'), _safe_get(data, columns, 'EXPIREDATE')
        if not price or not expiry_str: return None, None
        return float(price), max(1, (datetime.strptime(expiry_str, '%Y-%m-%d') - datetime.now()).days)
    except Exception:
        return None, None

@st.cache_data(ttl=60)
def get_cny_spot_moex():
    url = "https://iss.moex.com/iss/engines/currency/markets/selt/boards/CETS/securities/CNYRUB_TOM.json"
    try:
        response = requests.get(url, timeout=15, verify=False).json()
        columns, data = response['marketdata']['columns'], response['marketdata']['data'][0]
        waprice, last = _safe_get(data, columns, 'WAPRICE'), _safe_get(data, columns, 'LAST')
        if waprice or last:
            return {'waprice': float(waprice) if waprice else None, 'last': float(last) if last else None, 'source': 'MOEX', 'update_time': datetime.now().strftime('%H:%M:%S')}
        cbr_rate = get_cbr_cny_rate()
        if cbr_rate: return {'waprice': float(cbr_rate), 'last': float(cbr_rate), 'source': 'CBR (fallback)', 'update_time': datetime.now().strftime('%H:%M:%S')}
        return None
    except Exception:
        cbr_rate = get_cbr_cny_rate()
        return {'waprice': float(cbr_rate), 'last': float(cbr_rate), 'source': 'CBR (fallback)', 'update_time': datetime.now().strftime('%H:%M:%S')} if cbr_rate else None

@st.cache_data(ttl=60)
def get_active_cny_futures_moex():
    try:
        response = requests.get("https://iss.moex.com/iss/engines/futures/markets/forts/boards/RFUD/securities.json", timeout=15, verify=False).json()
        data, columns = response['securities']['data'], response['securities']['columns']
        cny_futures = [row for row in data if _safe_get(row, columns, 'secid') and str(_safe_get(row, columns, 'secid')).startswith('CNY-')]
        if not cny_futures: return None
        
        today = datetime.now().date()
        valid = []
        for row in cny_futures:
            exp = _safe_get(row, columns, 'EXPIRATION') or _safe_get(row, columns, 'EXPIREDATE')
            if exp:
                try:
                    if datetime.strptime(str(exp), '%Y-%m-%d').date() >= today:
                        valid.append((datetime.strptime(str(exp), '%Y-%m-%d').date(), row))
                except ValueError: pass
        
        active_row = valid[0][1] if valid else cny_futures[-1]
        active_ticker = _safe_get(active_row, columns, 'secid')
        
        price_response = requests.get(f"https://iss.moex.com/iss/engines/futures/markets/forts/boards/RFUD/securities/{active_ticker}.json", timeout=15, verify=False).json()
        p_columns, p_data = price_response['marketdata']['columns'], price_response['marketdata']['data'][0]
        waprice, last = _safe_get(p_data, p_columns, 'WAPRICE'), _safe_get(p_data, p_columns, 'LAST')
        price = float(waprice) if waprice else (float(last) if last else None)
        if price is None: return None
        
        return {'ticker': active_ticker, 'waprice': (price / 1000 if price > 100 else price), 'source': 'MOEX Futures', 'update_time': datetime.now().strftime('%H:%M:%S')}
    except Exception:
        return None

@st.cache_data(ttl=3600)
def get_cbr_cny_rate():
    try:
        return requests.get("https://www.cbr-xml-daily.ru/daily_json.js", timeout=15, verify=False).json()['Valute']['CNY']['Value']
    except Exception:
        return None

# === ИСПРАВЛЕНИЕ: ЗАГРУЗКА ВСЕХ ТИКЕРОВ (АКЦИИ + ФЬЮЧЕРСЫ + ВАЛЮТА) ===

def _fetch_all_securities(url):
    """Полный список инструментов с постраничной загрузкой.
    MOEX ISS отдаёт максимум 100 строк за запрос — без пагинации список усечён."""
    all_rows, start = [], 0
    while True:
        try:
            r = requests.get(f"{url}?start={start}&limit=100", timeout=15, verify=False).json()
            data = r['securities']['data']
            if not data:
                break
            all_rows.extend(data)
            if len(data) < 100:
                break
            start += 100
        except Exception as e:
            TICKER_LOAD_ERRORS.append(f"{url.split('/iss/')[1][:60]}: {type(e).__name__}: {e}")
            break
    return all_rows

TICKER_LOAD_ERRORS = []
_TICKER_ALIAS = {}
TICKERS_REFRESHING = False
_BG_REFRESH_DONE = [False]
MAX_PAGES = 20
SNAPSHOT_PATH = os.path.join(os.path.dirname(DB_PATH), "tickers_snapshot.json")


def _alias_secid(ticker):
    return _TICKER_ALIAS.get(str(ticker).upper(), ticker)


def _ticker_cache_read():
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute('''CREATE TABLE IF NOT EXISTS ticker_cache (
            market TEXT, secid TEXT, shortname TEXT, fetched_at TEXT,
            PRIMARY KEY (market, secid))''')
        n = conn.execute("SELECT COUNT(*) FROM ticker_cache").fetchone()[0]
        if not n:
            conn.close()
            return None
        rows = conn.execute("SELECT market, secid, shortname FROM ticker_cache ORDER BY secid").fetchall()
        conn.close()
        return rows
    except Exception:
        return None


def _ticker_cache_save(items):
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute("DELETE FROM ticker_cache")
        conn.executemany("INSERT OR REPLACE INTO ticker_cache VALUES (?, ?, ?, ?)",
                         [(m, s, n, datetime.now().isoformat()) for m, s, n in items])
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"[tickers] ОШИБКА СОХРАНЕНИЯ КЭША: {e}")


def _snapshot_save(raw):
    try:
        import json
        with open(SNAPSHOT_PATH, 'w', encoding='utf-8') as f:
            json.dump(raw, f, ensure_ascii=False)
    except Exception:
        pass


def _snapshot_load():
    try:
        import json
        with open(SNAPSHOT_PATH, encoding='utf-8') as f:
            raw = json.load(f)
        return raw if raw else None
    except Exception:
        return None


BUILTIN_TICKERS = []
for _s in ("SBER SBERP GAZP LKOH ROSN GMKN NLMK CHMF VTBR MTSS YDEX TCSG MGNT FIVE "
           "AFLT NVTK TATN TATNP SIBN ALRS SNGS SNGSP MTLR MTLRP PLZL POLY RUAL HYDR "
           "PHOR MOEX TRNFP AGRO AFKS BANE BSPB CARM CBOM DSKY ENPG ETLN FEES "
           "FESH FIXP IRAO KMAZ LENT LNGZ LSR MAGN MGLN MSNG").split():
    BUILTIN_TICKERS.append(("АКЦИЯ", _s, _s))
_FUT_ROOTS = ("Si Eu CNY UCNY ED TR HKD AED SR GAZR LKOH ROSN GMKN VTBR YDEX MGNT TATN "
              "AFLT MIX MXIK IMOEX BR GOLD PLT PLD SPY NASD RIU RZU").split()
for _f in _FUT_ROOTS:
    for _exp in ("12.26", "3.27", "6.27", "9.27"):
        _code = f"{_f}-{_exp}"
        BUILTIN_TICKERS.append(("ФЬЮЧ", _code, _code))
for _f in ("USDRUBF", "CNYRUBF", "SBERF", "IMOEX0", "GOLD0", "BTCUSDF", "ETHUSDF",
           "GLDRUBF", "SLVRUBF"):
    BUILTIN_TICKERS.append(("ФЬЮЧ", _f, _f))
for _c in "USD000UTSTOM EURRUB_TOM CNYRUB_TOM TRYRUB_TOM AEDRUB_TOM HKDRUB_TOM USDCNY_TOM EURUSD_TOM".split():
    BUILTIN_TICKERS.append(("ВАЛЮТА", _c, _c))


def builtin_items():
    return sorted({f"[{m}] {n}" if m == "ФЬЮЧ" else f"[{m}] {s}" + (f" - {n}" if n else "")
                   for m, s, n in BUILTIN_TICKERS})


def reset_ticker_cache():
    global _BG_REFRESH_DONE, TICKERS_REFRESHING
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute("DELETE FROM ticker_cache")
        conn.commit()
        conn.close()
    except Exception:
        pass
    try:
        if os.path.exists(SNAPSHOT_PATH):
            os.remove(SNAPSHOT_PATH)
    except Exception:
        pass
    _BG_REFRESH_DONE[0] = False
    TICKERS_REFRESHING = False
    TICKER_LOAD_ERRORS.clear()
    return True


def _fetch_markets_sync():
    items, raw = [], []
    for url, prefix, market in [
        ("https://iss.moex.com/iss/engines/stock/markets/shares/boards/TQBR/securities.json", "[АКЦИЯ]", "АКЦИЯ"),
        ("https://iss.moex.com/iss/engines/futures/markets/forts/boards/RFUD/securities.json", "[ФЬЮЧ]", "ФЬЮЧ"),
        ("https://iss.moex.com/iss/engines/currency/markets/selt/boards/CETS/securities.json", "[ВАЛЮТА]", "ВАЛЮТА")
    ]:
        try:
            rows, columns = _fetch_all_securities(url)
            names, secids = [], []
            for row in rows:
                secid = _safe_get(row, columns, 'secid')
                shortname = _safe_get(row, columns, 'shortname', '')
                if secid and not str(secid).startswith(' '):
                    secids.append(str(secid))
                    names.append(str(shortname))
                    if market == "ФЬЮЧ":
                        items.append(f"{prefix} {shortname}")
                        raw.append((market, str(secid), str(shortname)))
                        _TICKER_ALIAS[str(shortname).upper()] = str(secid)
                    else:
                        items.append(f"{prefix} {secid} - {shortname}")
                        raw.append((market, str(secid), str(shortname)))
            if market == "ФЬЮЧ" and rows:
                if not any("-" in n for n in names):
                    TICKER_LOAD_ERRORS.append("ФЬЮЧ: нет квартальных кодов (прокси?) — кэш не обновлён")
                    return [], []
        except Exception as e:
            TICKER_LOAD_ERRORS.append(f"{prefix}: {type(e).__name__}: {e}")
    return items, raw


def _refresh_tickers_background():
    global TICKERS_REFRESHING
    if _BG_REFRESH_DONE[0]:
        return
    _BG_REFRESH_DONE[0] = True
    TICKERS_REFRESHING = True
    def _work():
        global TICKERS_REFRESHING
        try:
            for _attempt in range(12):
                items, raw = _fetch_markets_sync()
                if raw:
                    _ticker_cache_save(raw)
                    _snapshot_save(raw)
                    print(f"[tickers] фоновое обновление: {len(raw)} тикеров")
                    return
                import time
                time.sleep(300)
        except Exception as e:
            TICKER_LOAD_ERRORS.append(f"background: {e}")
        finally:
            TICKERS_REFRESHING = False
    import threading
    threading.Thread(target=_work, daemon=True).start()


def get_all_tickers():
    """Цепочка: SQLite-кэш -> синхронный ISS -> снапшот -> BUILTIN (мгновенно).
    Фоновый поток сам докачает полный список и обновит кэш."""
    cached = _ticker_cache_read()
    if cached:
        for m, s, n in cached:
            if m == "ФЬЮЧ":
                _TICKER_ALIAS[str(n).upper()] = s
        _refresh_tickers_background()
        base = [f"[{m}] {n}" if m == "ФЬЮЧ" else f"[{m}] {s} - {n}" for m, s, n in cached]
        return sorted(set(base) | set(builtin_items()))
    items, raw = _fetch_markets_sync()
    if raw:
        _ticker_cache_save(raw)
        _snapshot_save(raw)
        return sorted(set(items))
    snap = _snapshot_load()
    if snap:
        _refresh_tickers_background()
        return sorted(set(f"[{m}] {n}" for m, s, n in snap) | set(builtin_items()))
    _refresh_tickers_background()
    return builtin_items()

def get_everlasting_futures():
    """Бессрочные (вечные) фьючерсы: LASTTRADEDATE = 2100-01-01, коды вида USDRUBF, CNYRUBF."""
    try:
        rows, columns = _fetch_all_securities("https://iss.moex.com/iss/engines/futures/markets/forts/boards/RFUD/securities.json")
        everlasting = []
        for row in rows:
            secid = _safe_get(row, columns, 'secid')
            exp = str(_safe_get(row, columns, 'LASTTRADEDATE', '') or '')
            if secid and exp.startswith('2100'):
                everlasting.append({'ticker': str(secid),
                                    'shortname': str(_safe_get(row, columns, 'shortname', secid))})
        static = [{'ticker': t, 'shortname': t} for t in (
            'USDRUBF', 'EURRUBF', 'CNYRUBF', 'SBERF', 'BTCUSDF', 'ETHUSDF',
            'XRPUSDF', 'TRXUSDF', 'LTCUSDF', 'SOLUSDF', 'GLDRUBF', 'SLVRUBF')]
        have = {e['ticker'] for e in everlasting}
        return everlasting + [s for s in static if s['ticker'] not in have]
    except Exception:
        pass
    return [{'ticker': t, 'shortname': t} for t in (
        'USDRUBF', 'EURRUBF', 'CNYRUBF', 'SBERF', 'BTCUSDF', 'ETHUSDF',
        'XRPUSDF', 'TRXUSDF', 'LTCUSDF', 'SOLUSDF', 'GLDRUBF', 'SLVRUBF')]

@st.cache_data(ttl=60)
def get_funding_history(ticker, days=3):
    ticker = ticker.upper()
    try:
        response = requests.get("https://iss.moex.com/iss/statistics/engines/futures/markets/forts/everlasting.json", timeout=15, verify=False).json()
        if 'everlasting' in response:
            data, columns = response['everlasting']['data'], response['everlasting']['columns']
            records = [_row_to_dict(row, columns) for row in data if _safe_get(row, columns, 'secid') == ticker]
            if records:
                df = pd.DataFrame(records)
                if 'begintime' in df.columns:
                    df['datetime'] = pd.to_datetime(df['begintime'])
                    df = df.set_index('datetime').sort_index()
                return df
    except Exception: pass
    return pd.DataFrame()

def cleanup_old_data():
    conn = sqlite3.connect(DB_PATH)
    total_deleted = 0
    try:
        now = datetime.now()
        for timeframe, days in RETENTION_DAYS.items():
            cursor = conn.execute('DELETE FROM intraday_cache WHERE timeframe = ? AND datetime < ?', (timeframe, (now - timedelta(days=days)).isoformat()))
            total_deleted += cursor.rowcount
        conn.commit()
        conn.execute('VACUUM')
    except Exception: pass
    finally:
        conn.close()
    return total_deleted

def manual_cleanup():
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute('DELETE FROM intraday_cache')
        conn.commit()
        conn.execute('VACUUM')
        conn.commit()
        return True
    except Exception as e:
        print(f"Ошибка manual_cleanup: {e}")
        return False
    finally:
        conn.close()

def get_db_stats():
    if not os.path.exists(DB_PATH): return {'file_size_mb': 0, 'total_records': 0, 'by_timeframe': {}, 'by_source': {}, 'oldest': None, 'newest': None}
    conn = sqlite3.connect(DB_PATH)
    try:
        total = conn.execute('SELECT COUNT(*) FROM intraday_cache').fetchone()[0]
        by_timeframe = {row[0]: row[1] for row in conn.execute('SELECT timeframe, COUNT(*) FROM intraday_cache GROUP BY timeframe').fetchall()}
        by_source = {row[0]: row[1] for row in conn.execute('SELECT source, COUNT(*) FROM intraday_cache GROUP BY source').fetchall()}
        oldest = conn.execute('SELECT MIN(datetime) FROM intraday_cache').fetchone()[0]
        newest = conn.execute('SELECT MAX(datetime) FROM intraday_cache').fetchone()[0]
        return {'file_size_mb': round(os.path.getsize(DB_PATH) / (1024 * 1024), 2), 'total_records': total, 'by_timeframe': by_timeframe, 'by_source': by_source, 'oldest': oldest, 'newest': newest}
    except Exception:
        return {'file_size_mb': 0, 'total_records': 0, 'by_timeframe': {}, 'by_source': {}, 'oldest': None, 'newest': None}
    finally:
        conn.close()

def _init_watchlist_tables():
    conn = sqlite3.connect(DB_PATH)
    conn.execute('''CREATE TABLE IF NOT EXISTS spread_watchlist (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ticker1 TEXT NOT NULL, ticker2 TEXT NOT NULL,
        timeframe TEXT DEFAULT '1h', added_at TEXT, last_spread REAL, last_checked TEXT,
        UNIQUE(ticker1, ticker2, timeframe))''')
    conn.execute('''CREATE TABLE IF NOT EXISTS spread_alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, watch_id INTEGER NOT NULL REFERENCES spread_watchlist(id) ON DELETE CASCADE,
        level REAL NOT NULL, active INTEGER DEFAULT 1, created_at TEXT, last_triggered TEXT)''')
    # починка висячего FK (после RENAME ссылка указывала на spread_watchlist_old -> DELETE падал)
    try:
        fk_rows = conn.execute("PRAGMA foreign_key_list(spread_alerts)").fetchall()
        if any(str(r[2]) != 'spread_watchlist' for r in fk_rows):
            conn.execute("ALTER TABLE spread_alerts RENAME TO spread_alerts_old")
            conn.execute('''CREATE TABLE spread_alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                watch_id INTEGER NOT NULL REFERENCES spread_watchlist(id) ON DELETE CASCADE,
                level REAL NOT NULL, active INTEGER DEFAULT 1,
                created_at TEXT, last_triggered TEXT)''')
            conn.execute('''INSERT INTO spread_alerts (id, watch_id, level, active, created_at, last_triggered)
                            SELECT id, watch_id, level, active, created_at, last_triggered FROM spread_alerts_old''')
            conn.execute("DROP TABLE spread_alerts_old")
            print("[DB] spread_alerts пересобран: висячий FK устранён")
    except Exception as _e:
        print(f"[DB] проверка FK: {_e}")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.commit()
    conn.close()

def add_watchlist_pair(ticker1, ticker2, timeframe='1h'):
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute('INSERT OR IGNORE INTO spread_watchlist (ticker1, ticker2, timeframe, added_at) VALUES (?, ?, ?, ?)',
                     (ticker1.upper(), ticker2.upper(), timeframe, datetime.now().isoformat()))
        conn.commit()
        return True
    except Exception:
        return False
    finally:
        conn.close()

def remove_watchlist_pair(watch_id):
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("DELETE FROM spread_alerts WHERE watch_id = ?", (watch_id,))
        conn.execute("DELETE FROM spread_watchlist WHERE id = ?", (watch_id,))
        conn.commit()
        return True
    except Exception:
        return False
    finally:
        conn.close()

def get_watchlist():
    conn = sqlite3.connect(DB_PATH)
    try:
        rows = conn.execute('SELECT id, ticker1, ticker2, timeframe, added_at, last_spread, last_checked FROM spread_watchlist ORDER BY id').fetchall()
        return [{'id': r[0], 'ticker1': r[1], 'ticker2': r[2], 'timeframe': r[3], 'added_at': r[4], 'last_spread': r[5], 'last_checked': r[6]} for r in rows]
    except Exception:
        return []
    finally:
        conn.close()

def update_watchlist_spread(watch_id, spread_value):
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute('UPDATE spread_watchlist SET last_spread = ?, last_checked = ? WHERE id = ?',
                     (spread_value, datetime.now().isoformat(), watch_id))
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()

def add_spread_alert(watch_id, level):
    conn = sqlite3.connect(DB_PATH)
    try:
        dup = conn.execute('SELECT id FROM spread_alerts WHERE watch_id = ? AND active = 1 AND ABS(level - ?) < 0.000001', (watch_id, level)).fetchone()
        if dup: return False
        conn.execute('INSERT INTO spread_alerts (watch_id, level, active, created_at) VALUES (?, ?, 1, ?)', (watch_id, level, datetime.now().isoformat()))
        conn.commit()
        return True
    except Exception:
        return False
    finally:
        conn.close()

def get_spread_alerts(watch_id=None, active_only=True):
    conn = sqlite3.connect(DB_PATH)
    try:
        q = "SELECT id, watch_id, level, active, created_at, last_triggered FROM spread_alerts"
        params, cond = [], []
        if watch_id is not None: cond.append("watch_id = ?"); params.append(watch_id)
        if active_only: cond.append("active = 1")
        if cond: q += " WHERE " + " AND ".join(cond)
        rows = conn.execute(q, params).fetchall()
        return [{'id': r[0], 'watch_id': r[1], 'level': r[2], 'active': r[3], 'created_at': r[4], 'last_triggered': r[5]} for r in rows]
    except Exception:
        return []
    finally:
        conn.close()

def deactivate_spread_alert(alert_id):
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute("UPDATE spread_alerts SET active = 0 WHERE id = ?", (alert_id,))
        conn.commit()
        return True
    except Exception:
        return False
    finally:
        conn.close()

def mark_alert_triggered(alert_id):
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute("UPDATE spread_alerts SET last_triggered = ? WHERE id = ?", (datetime.now().isoformat(), alert_id))
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()

@st.cache_data(ttl=3600)
def get_nearest_future(prefix):
    """Ближайший непросроченный фьючерс с префиксом (CNY, Si, ED...)."""
    try:
        data = _fetch_all_securities("https://iss.moex.com/iss/engines/futures/markets/forts/boards/RFUD/securities.json")
        columns = requests.get("https://iss.moex.com/iss/engines/futures/markets/forts/boards/RFUD/securities.json",
                               timeout=15, verify=False).json()['securities']['columns']
        today = datetime.now().date()
        best = None
        for row in data:
            secid = _safe_get(row, columns, 'secid')
            if not secid or not str(secid).upper().startswith(prefix.upper() + '-'):
                continue
            exp = _safe_get(row, columns, 'EXPIRATION') or _safe_get(row, columns, 'EXPIREDATE')
            if not exp:
                continue
            try:
                exp_d = datetime.strptime(str(exp), '%Y-%m-%d').date()
            except ValueError:
                continue
            if exp_d >= today and (best is None or exp_d < best[0]):
                best = (exp_d, str(secid))
        return best[1] if best else None
    except Exception:
        return None

_init_db()
_init_watchlist_tables()

def delete_spread_alert(alert_id):
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute("DELETE FROM spread_alerts WHERE id = ?", (alert_id,))
        conn.commit()
        return True
    except Exception as _e:
        print(f"[DB] delete_spread_alert: {_e}")
        return False
    finally:
        conn.close()


def update_spread_alert_level(alert_id, level):
    """Перемещение алерта: новый уровень + сброс last_triggered."""
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute("UPDATE spread_alerts SET level=?, last_triggered=NULL WHERE id=?",
                     (float(level), alert_id))
        conn.commit()
        return True
    except Exception as _e:
        print(f"[DB] update_spread_alert_level: {_e}")
        return False
    finally:
        conn.close()


_FUT_ROOT_FACTOR = {'SI': 1, 'EU': 1, 'ED': 1, 'TR': 1, 'CNY': 10, 'UCNY': 10,
                    'HKD': 10, 'AED': 10, 'SR': 1, 'GAZR': 1, 'LKOH': 1, 'ROSN': 1,
                    'GMKN': 1, 'VTBR': 1, 'YDEX': 1, 'MGNT': 1, 'TATN': 1, 'AFLT': 1,
                    'MIX': 1, 'MXIK': 1, 'IMOEX': 1, 'BR': 1, 'GOLD': 1, 'PLT': 1, 'PLD': 1,
                    'SPY': 1, 'NASD': 1, 'RIU': 1, 'RZU': 1}
# Вечные (бессрочные): RUB-номинал у металлов = 1; акционные = 100 акций;
# валютные пары *RUBF = лот 1000 ед., цена за 1 ед. -> x1000.
_PERP_FACTOR = {'GLDRUBF': 1, 'SLVRUBF': 1, 'SBERF': 100,
                'BTCUSDF': 1, 'ETHUSDF': 1, 'XRPUSDF': 1, 'TRXUSDF': 1,
                'LTCUSDF': 1, 'SOLUSDF': 1}


def lot_factor(ticker):
    """Множитель цены -> рублёвый номинал контракта (спецификация MOEX).
    Квартальные: цена = руб/1000 ед., фактор = лот/1000 (Si 1000->x1, CNY/AED/HKD 10000->x10).
    Вечные: *RUBF (USDRUBF, CNYRUBF) -> x1000; металлы GLDRUBF/SLVRUBF -> x1; SBERF -> x100."""
    t = str(ticker).upper()
    if '-' in t:
        return float(_FUT_ROOT_FACTOR.get(t.split('-')[0], 1))
    if t.endswith('F'):
        if t in _PERP_FACTOR:
            return float(_PERP_FACTOR[t])
        if 'RUBF' in t:
            return 1000.0
        return 1.0
    return 1.0


_lot_size_cache = {}


def get_lot_size(ticker, board="TQBR"):
    """Размер лота (акции из ISS LOTSIZE, остальное = 1)."""
    t = str(ticker).upper()
    if t in _lot_size_cache:
        return _lot_size_cache[t]
    lot = 1
    try:
        r = requests.get(f"https://iss.moex.com/iss/engines/stock/markets/shares/boards/{board}/securities/{t}.json?iss.only=securities&limit=1",
                         timeout=(3, 8), verify=False).json()
        data = r.get('securities', {}).get('data', [])
        cols = r.get('securities', {}).get('columns', [])
        if data and 'LOTSIZE' in cols and data[0][cols.index('LOTSIZE')]:
            lot = int(data[0][cols.index('LOTSIZE')])
    except Exception:
        pass
    _lot_size_cache[t] = lot
    return lot


from datetime import timezone as _tz
MSK_TZ = _tz(timedelta(hours=3))


def is_market_open_now():
    """Сессия МСК: пн-пт 10:00-23:59, сб-вс 10:00-18:59."""
    now = datetime.now(MSK_TZ)
    if now.weekday() >= 5:
        return 10 <= now.hour < 19
    return 10 <= now.hour < 24


# ================== ФИНАЛЬНЫЙ СЛОЙ (переопределяет ранние версии) ==================
from concurrent.futures import ThreadPoolExecutor as _TPE
import time as _time

ISS_HOSTS = ["iss.moex.com", "www.moex.com"]
MAX_PAGES = 20


def _fetch_page(url, start):
    path = url.split('/iss/', 1)[-1] if '/iss/' in url else url
    last_err = None
    for host in ISS_HOSTS:
        for _a in ((1, 2) if host == ISS_HOSTS[0] else (1,)):
            try:
                r = requests.get(f"https://{host}/iss/{path}?start={start}&limit=100",
                                 timeout=(5, 15), verify=False).json()
                if 'securities' not in r:
                    raise ValueError('no securities')
                return r, None
            except Exception as e:
                last_err = e
                _time.sleep(0.5)
    return None, last_err


def _fetch_all_securities(url):
    """Пагинация с параллельными страницами, стоп по дубликатам/ошибкам."""
    t0 = _time.time()
    first, err = _fetch_page(url, 0)
    if err or first is None or 'securities' not in first:
        TICKER_LOAD_ERRORS.append(f"{url.split('/iss/')[1][:50]}: {err or 'bad'}")
        return [], []
    columns = first['securities']['columns']
    data = first['securities']['data']
    if not data:
        return [], columns
    secid_idx = columns.index('secid') if 'secid' in columns else 0
    seen, rows = set(), []

    def _add(resp):
        d = resp['securities']['data']
        new = 0
        for row in d:
            key = row[secid_idx] if len(row) > secid_idx else str(row)
            if key not in seen:
                seen.add(key)
                rows.append(row)
                new += 1
        return len(d), new

    _add(first)
    total = None
    cur = first.get('securities.cursor', {})
    if cur.get('data'):
        try:
            total = int(cur['data'][0][1])
        except Exception:
            total = None
    target = min(int(total), 100 * MAX_PAGES) if total else 100 * MAX_PAGES
    starts = [s for s in range(100, target, 100)]
    stale, errs = 0, 0
    with _TPE(max_workers=8) as ex:
        for i in range(0, len(starts), 4):
            if stale >= 3 or errs >= 3:
                break
            for r_, e_ in ex.map(lambda s: _fetch_page(url, s), starts[i:i + 4]):
                if e_ or r_ is None:
                    errs += 1
                    continue
                n, nnew = _add(r_)
                stale = stale + 1 if nnew == 0 else 0
    return rows, columns


_BOARD_TO_MARKET = {'TQBR': ('stock', 'shares'), 'TQPI': ('stock', 'shares'),
                    'RFUD': ('futures', 'forts'), 'CETS': ('currency', 'selt')}
_RESOLVE_FULL_CACHE = {}


def _resolve_by_search(code):
    try:
        r = requests.get(f"https://iss.moex.com/iss/securities.json?q={code}&limit=5",
                         timeout=(3, 8), verify=False).json()
        cols, data = r['securities']['columns'], r['securities']['data']
        if not data:
            return None
        secid = _safe_get(data[0], cols, 'secid')
        if not secid:
            return None
        rb = requests.get(f"https://iss.moex.com/iss/securities/{secid}.json?iss.only=boards",
                          timeout=(3, 8), verify=False).json()
        bcols = rb['boards']['columns']
        for row in rb['boards']['data']:
            if _safe_get(row, bcols, 'is_primary'):
                em = _BOARD_TO_MARKET.get(_safe_get(row, bcols, 'boardid'))
                if em:
                    return (em[0], em[1], _safe_get(row, bcols, 'boardid'), str(secid))
    except Exception:
        return None
    return None


def resolve_for_request(ticker):
    t = str(ticker).upper().strip()
    cached = _RESOLVE_FULL_CACHE.get(t)
    if cached and len(cached) == 4:
        return cached
    secid = _alias_secid(t)
    engine, market, board = _resolve_security(secid)
    if (engine, market, board) == ("stock", "shares", "TQBR") and ("-" in t or secid != t):
        found = _resolve_by_search(t)
        if found:
            engine, market, board, secid = found
    result = (engine, market, board, secid)
    _RESOLVE_FULL_CACHE[t] = result
    return result


def _init_watchlist_tables():
    conn = sqlite3.connect(DB_PATH)
    conn.execute('''CREATE TABLE IF NOT EXISTS spread_watchlist (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ticker1 TEXT NOT NULL, ticker2 TEXT NOT NULL, ticker3 TEXT,
        timeframe TEXT DEFAULT '1h',
        w1 REAL DEFAULT 1.0, w2 REAL DEFAULT -1.0, w3 REAL DEFAULT 0.0,
        added_at TEXT, last_spread REAL, last_checked TEXT,
        UNIQUE(ticker1, ticker2, ticker3, timeframe, w1, w2, w3))''')
    conn.execute('''CREATE TABLE IF NOT EXISTS spread_alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        watch_id INTEGER NOT NULL REFERENCES spread_watchlist(id) ON DELETE CASCADE,
        level REAL NOT NULL, active INTEGER DEFAULT 1, created_at TEXT, last_triggered TEXT)''')
    existing = {r[1] for r in conn.execute("PRAGMA table_info(spread_watchlist)").fetchall()}
    for col, sql in {"ticker3": "ALTER TABLE spread_watchlist ADD COLUMN ticker3 TEXT",
                     "w1": "ALTER TABLE spread_watchlist ADD COLUMN w1 REAL DEFAULT 1.0",
                     "w2": "ALTER TABLE spread_watchlist ADD COLUMN w2 REAL DEFAULT -1.0",
                     "w3": "ALTER TABLE spread_watchlist ADD COLUMN w3 REAL DEFAULT 0.0"}.items():
        if col not in existing:
            conn.execute(sql)
    tbl = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='spread_watchlist'").fetchone()
    if tbl and "UNIQUE(ticker1, ticker2, ticker3, timeframe, w1, w2, w3)" not in (tbl[0] or ""):
        conn.execute("ALTER TABLE spread_watchlist RENAME TO spread_watchlist_old")
        conn.execute('''CREATE TABLE spread_watchlist (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ticker1 TEXT NOT NULL, ticker2 TEXT NOT NULL, ticker3 TEXT,
            timeframe TEXT DEFAULT '1h',
            w1 REAL DEFAULT 1.0, w2 REAL DEFAULT -1.0, w3 REAL DEFAULT 0.0,
            added_at TEXT, last_spread REAL, last_checked TEXT,
            UNIQUE(ticker1, ticker2, ticker3, timeframe, w1, w2, w3))''')
        conn.execute('''INSERT INTO spread_watchlist
            (id, ticker1, ticker2, ticker3, timeframe, w1, w2, w3, added_at, last_spread, last_checked)
            SELECT id, ticker1, ticker2, ticker3, timeframe, w1, w2, w3, added_at, last_spread, last_checked
            FROM spread_watchlist_old''')
        conn.execute("DROP TABLE spread_watchlist_old")
        print("[DB] spread_watchlist пересобран (UNIQUE с весами)")
    try:
        fk = conn.execute("PRAGMA foreign_key_list(spread_alerts)").fetchall()
        if any(str(r[2]) != 'spread_watchlist' for r in fk):
            conn.execute("ALTER TABLE spread_alerts RENAME TO spread_alerts_old")
            conn.execute('''CREATE TABLE spread_alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                watch_id INTEGER NOT NULL REFERENCES spread_watchlist(id) ON DELETE CASCADE,
                level REAL NOT NULL, active INTEGER DEFAULT 1,
                created_at TEXT, last_triggered TEXT)''')
            conn.execute('''INSERT INTO spread_alerts (id, watch_id, level, active, created_at, last_triggered)
                            SELECT id, watch_id, level, active, created_at, last_triggered FROM spread_alerts_old''')
            conn.execute("DROP TABLE spread_alerts_old")
            print("[DB] spread_alerts пересобран (висячий FK)")
    except Exception as _e:
        print(f"[DB] FK check: {_e}")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.commit()
    conn.close()


def add_watchlist_pair(ticker1, ticker2, timeframe='1h', ticker3=None, w1=1.0, w2=-1.0, w3=0.0):
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute('''INSERT OR IGNORE INTO spread_watchlist
            (ticker1, ticker2, ticker3, timeframe, w1, w2, w3, added_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
            (ticker1.upper(), ticker2.upper(),
             ticker3.upper() if ticker3 else None,
             timeframe, float(w1), float(w2), float(w3), datetime.now().isoformat()))
        conn.commit()
        return True
    except Exception:
        return False
    finally:
        conn.close()


def update_watchlist_weights(watch_id, w1, w2, w3):
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute("UPDATE spread_watchlist SET w1=?, w2=?, w3=? WHERE id=?",
                     (float(w1), float(w2), float(w3), watch_id))
        conn.commit()
        return True
    except Exception:
        return False
    finally:
        conn.close()


def get_watchlist():
    conn = sqlite3.connect(DB_PATH)
    try:
        rows = conn.execute('''SELECT id, ticker1, ticker2, ticker3, timeframe,
            w1, w2, w3, added_at, last_spread, last_checked
            FROM spread_watchlist ORDER BY id''').fetchall()
        return [{'id': r[0], 'ticker1': r[1], 'ticker2': r[2], 'ticker3': r[3],
                 'timeframe': r[4], 'w1': r[5], 'w2': r[6], 'w3': r[7],
                 'added_at': r[8], 'last_spread': r[9], 'last_checked': r[10]} for r in rows]
    except Exception:
        return []
    finally:
        conn.close()


def get_perpetual_marketdata(ticker=None):
    url = "https://iss.moex.com/iss/engines/futures/markets/forts/boards/RFUD/securities.json"
    try:
        r = requests.get(url, timeout=15, verify=False).json()
        cols, data = r['marketdata']['columns'], r['marketdata']['data']
        out = []
        for row in data:
            sec = _safe_get(row, cols, 'SECID')
            swap = _safe_get(row, cols, 'SWAPRATE')
            if ticker:
                if str(sec).upper() != str(ticker).upper():
                    continue
            elif swap is None and not str(sec or '').endswith('F'):
                continue
            out.append({'secid': sec, 'last': _safe_get(row, cols, 'LAST'),
                        'lastchange_prcnt': _safe_get(row, cols, 'LASTCHANGEPRCNT'),
                        'swaprate': swap, 'swaprate_curr': _safe_get(row, cols, 'SWAPRATE_CURR'),
                        'voltoday': _safe_get(row, cols, 'VOLTODAY'),
                        'updatetime': _safe_get(row, cols, 'UPDATETIME')})
        return out
    except Exception:
        return []


def _init_funding_table():
    conn = sqlite3.connect(DB_PATH)
    conn.execute('''CREATE TABLE IF NOT EXISTS funding_cache (
        ticker TEXT, ts TEXT, swaprate REAL, PRIMARY KEY (ticker, ts))''')
    conn.commit()
    conn.close()


def save_funding_snapshot():
    rows = get_perpetual_marketdata()
    now = datetime.now().isoformat()
    recs = [(str(r['secid']), now, float(r['swaprate']))
            for r in rows if r.get('swaprate') is not None and r.get('secid')]
    if not recs:
        return 0
    conn = sqlite3.connect(DB_PATH)
    conn.executemany("INSERT OR IGNORE INTO funding_cache VALUES (?, ?, ?)", recs)
    conn.commit()
    conn.close()
    return len(recs)


def get_funding_history_local(ticker=None, days=7):
    cutoff = (datetime.now() - timedelta(days=days)).isoformat()
    conn = sqlite3.connect(DB_PATH)
    try:
        if ticker:
            rows = conn.execute("SELECT ts, swaprate FROM funding_cache WHERE ticker=? AND ts>=? ORDER BY ts",
                                (str(ticker).upper(), cutoff)).fetchall()
            df = pd.DataFrame(rows, columns=['datetime', 'swaprate'])
        else:
            rows = conn.execute("SELECT ts, ticker, swaprate FROM funding_cache WHERE ts>=? ORDER BY ts",
                                (cutoff,)).fetchall()
            df = pd.DataFrame(rows, columns=['datetime', 'ticker', 'swaprate'])
        if df.empty:
            return df
        df['datetime'] = pd.to_datetime(df['datetime'])
        return df.set_index('datetime')
    finally:
        conn.close()


_init_funding_table()


# ================== СЛОЙ 3: точные лоты FORTS + get_intraday_history v2 ==================
_fort_lot_cache = {}


def _forts_lotsize(ticker):
    """LOTSIZE инструмента с FORTS (ед. базового актива на контракт)."""
    t = str(ticker).upper()
    if t in _fort_lot_cache:
        return _fort_lot_cache[t]
    lot = None
    try:
        secid = _alias_secid(t)
        engine, market, board = _resolve_security(secid)
        if engine != 'stock':
            r = requests.get(f"https://iss.moex.com/iss/engines/{engine}/markets/{market}"
                             f"/boards/{board}/securities/{secid}.json?iss.only=securities&limit=1",
                             timeout=(3, 8), verify=False).json()
            data = r.get('securities', {}).get('data', [])
            cols = r.get('securities', {}).get('columns', [])
            if data and 'LOTSIZE' in cols and data[0][cols.index('LOTSIZE')]:
                lot = int(data[0][cols.index('LOTSIZE')])
    except Exception:
        pass
    _fort_lot_cache[t] = lot
    return lot


def lot_factor(ticker):
    """Множитель цены -> рублёвый номинал контракта.
    Приоритет: точный LOTSIZE с FORTS/ISS; иначе таблица спецификаций."""
    t = str(ticker).upper()
    lot = _forts_lotsize(t)
    if '-' in t:
        if lot:
            return lot / 1000.0   # квартал: цена = руб/1000 ед.
        return float(_FUT_ROOT_FACTOR.get(t.split('-')[0], 1))
    if t.endswith('F'):
        if t in _PERP_FACTOR:
            return float(_PERP_FACTOR[t])
        if 'RUBF' in t:
            return float(lot) if lot else 1000.0
        return 1.0
    return 1.0


def get_intraday_history(ticker, timeframe='1h', board=None, days=2):
    """Свечи: кэш -> ISS (с фолбэком 1м для 5m/15m) -> Finam -> кэш.
    В сессию — свежий запрос; вне сессии — сразу память."""
    ticker = ticker.upper()
    http_ticker = _alias_secid(ticker)
    market_open = is_market_open_now()
    cached_df, last_fetch, _ = _load_from_cache(ticker, timeframe, None)
    if not cached_df.empty and last_fetch:
        age = (datetime.now() - last_fetch).total_seconds()
        if age < 60 or not market_open:
            return cached_df
    engine, market, board_r, secid = resolve_for_request(ticker)
    cached_df, last_fetch, _ = _load_from_cache(ticker, timeframe, board_r)

    def _fetch(interval):
        url = (f"https://iss.moex.com/iss/engines/{engine}/markets/{market}/boards/{board_r}"
               f"/securities/{secid}/candles.json"
               f"?from={(datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')}"
               f"&till={datetime.now().strftime('%Y-%m-%d')}&interval={interval}")
        try:
            resp = requests.get(url, timeout=15, verify=False).json()
            data, columns = resp['candles']['data'], resp['candles']['columns']
            if not data:
                return pd.DataFrame()
            df = pd.DataFrame(data, columns=columns)
            df['datetime'] = pd.to_datetime(df['begin'], format='%Y-%m-%d %H:%M:%S')
            return df.set_index('datetime').sort_index()
        except Exception as e:
            print(f"[MOEX] Ошибка интрадей ({ticker}, {timeframe}): {e}")
            return pd.DataFrame()

    interval = MOEX_INTERVALS.get(timeframe, 24)
    df = _fetch(interval)
    if df.empty and timeframe in ('5m', '15m'):
        df = _fetch(1)  # фолбэк: минутки + ресемпл (ISS иногда не отдаёт interval=10)
    if df.empty:
        fdf = _finam_intraday(ticker, timeframe, days)
        if not fdf.empty:
            _save_to_cache(ticker, timeframe, board_r, fdf, source='finam')
            return fdf
        return cached_df

    if timeframe in ('5m', '15m', '4h'):
        rule = {'5m': '5min', '15m': '15min', '4h': '4h'}.get(timeframe)
        df = df.resample(rule).agg({'open': 'first', 'high': 'max', 'low': 'min',
                                    'close': 'last', 'volume': 'sum'}).dropna()
    result = df[['close', 'volume']]
    _save_to_cache(ticker, timeframe, board_r, result, source='moex')
    return result
