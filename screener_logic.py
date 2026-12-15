# screener_logic.py
import numpy as np
import pandas as pd
import requests
from datetime import datetime
from moex_data import (
    get_history, get_intraday_history, get_current_price, get_futures_data,
    get_cny_spot_moex, get_active_cny_futures_moex, get_cbr_cny_rate,
    get_everlasting_futures, get_funding_history, update_watchlist_spread, mark_alert_triggered
)
from telegram_alert import send_telegram_alert, send_system_notification, send_notification

PREDEFINED_PAIRS = [
    ("SBER", "SBERP"), ("GAZP", "SIBN"), ("LKOH", "ROSN"),
    ("GMKN", "NLMK"), ("VTBR", "SBER"), ("YNDX", "TCSG"),
    ("MGNT", "FIVE"), ("CHMF", "NLMK"), ("AFLT", "SNGSP"),
    ("MTSS", "SBER"), ("NVTK", "TATN")
]

DEFAULT_RATES = {'RUB': 0.21, 'USD': 0.045, 'CNY': 0.0345, 'EUR': 0.04, 'TRY': 0.50, 'AED': 0.055}
DAY_BASES = {'RUB': 365, 'USD': 360, 'EUR': 360, 'CNY': 365, 'TRY': 365, 'AED': 360}
FUNDING_PERIOD_HOURS = 4

def calculate_pairs_zscore(ticker1, ticker2, timeframe='1d', days=60, board="TQBR"):
    ticker1, ticker2 = ticker1.upper(), ticker2.upper()
    if timeframe == '1d':
        df1, df2 = get_history(ticker1, board=board, days=days), get_history(ticker2, board=board, days=days)
    else:
        actual_days = {'1m': 2, '5m': 3, '15m': 3, '1h': 5, '4h': 7}.get(timeframe, 2)
        df1 = get_intraday_history(ticker1, timeframe=timeframe, board=board, days=actual_days)
        df2 = get_intraday_history(ticker2, timeframe=timeframe, board=board, days=actual_days)
    
    if df1.empty or df2.empty: return None
    df = pd.concat([df1['close'], df2['close']], axis=1).dropna()
    df.columns = ['P1', 'P2']
    df['Spread'] = df['P1'] / df['P2']
    
    mean, std, median = df['Spread'].mean(), df['Spread'].std(), df['Spread'].median()
    if std == 0 or pd.isna(std): return None
    
    current_spread = df['Spread'].iloc[-1]
    z_score = (current_spread - mean) / std
    hist_p05, hist_p95 = np.percentile(df['Spread'], 5), np.percentile(df['Spread'], 95)
    hist_max_abs_z = float(np.max(np.abs((df['Spread'] - mean) / std)))
    
    is_anomaly = (current_spread > hist_p95) or (current_spread < hist_p05)
    is_extreme_z = abs(z_score) >= (hist_max_abs_z * 0.9)
    
    signal = "Нет"
    if is_anomaly and z_score > 0: signal = f"Шорт {ticker1} / Лонг {ticker2}"
    elif is_anomaly and z_score < 0: signal = f"Лонг {ticker1} / Шорт {ticker2}"
    elif is_extreme_z: signal = "Внимание: близко к истор. максимуму"

    return {'ticker1': ticker1, 'ticker2': ticker2, 'timeframe': timeframe, 'current_z': round(float(z_score), 2),
            'current_spread': round(float(current_spread), 4), 'fair_value': round(float(median), 4), 'mean': round(float(mean), 4),
            'hist_p05': round(float(hist_p05), 4), 'hist_p95': round(float(hist_p95), 4), 'hist_max_z': round(float(hist_max_abs_z), 2),
            'signal': signal, 'is_anomaly': bool(is_anomaly or is_extreme_z), 'history': df}

def scan_all_pairs(timeframe='1d', days=60, board="TQBR"):
    results = [res for t1, t2 in PREDEFINED_PAIRS if (res := calculate_pairs_zscore(t1, t2, timeframe=timeframe, days=days, board=board))]
    return sorted(results, key=lambda x: abs(x['current_z']), reverse=True)

def calculate_futures_basis(spot_ticker, futures_ticker, board="TQBR"):
    spot_ticker, futures_ticker = spot_ticker.upper(), futures_ticker.upper()
    spot_price = get_current_price(spot_ticker, board=board)
    fut_price, days_to_expiry = get_futures_data(futures_ticker)
    if not spot_price or not fut_price or days_to_expiry <= 0: return None
    basis_annualized = ((fut_price / spot_price) - 1) * (365 / days_to_expiry) * 100
    return {'spot': float(spot_price), 'futures': float(fut_price), 'days_to_expiry': int(days_to_expiry), 'basis_annualized_pct': round(float(basis_annualized), 2)}

def calculate_currency_futures_fair_value(currency_pair, spot_price, futures_price, days_to_expiry, r_rub=None, r_fcy=None, convexity_adj=0.0, funding_cost=0.0, infrastructure_risk=0.0):
    if not spot_price or not futures_price or days_to_expiry <= 0: return None
    base_ccy = currency_pair.split('/')[0]
    r_rub, r_fcy = r_rub or DEFAULT_RATES.get('RUB', 0.21), r_fcy or DEFAULT_RATES.get(base_ccy, 0.05)
    base_rub, base_fcy = DAY_BASES.get('RUB', 365), DAY_BASES.get(base_ccy, 360)
    
    fair_value = spot_price * ((1 + r_rub * days_to_expiry / base_rub) / (1 + r_fcy * days_to_expiry / base_fcy))
    fair_value_with_convexity = fair_value + convexity_adj
    fair_value_net = fair_value_with_convexity - (funding_cost * spot_price + infrastructure_risk)
    
    market_vs_fv = futures_price - fair_value_with_convexity
    market_vs_fv_pct = (market_vs_fv / fair_value_with_convexity) * 100
    
    signal, direction = "Нет", ""
    if market_vs_fv_pct > 0.5: signal, direction = "Прямой арбитраж", "Фьючерс ДОРОЖЕ → Шорт фьючерс + Лонг спот"
    elif market_vs_fv_pct < -0.5: signal, direction = "Обратный арбитраж", "Фьючерс ДЕШЕВЛЕ → Лонг фьючерс + Шорт спот"
    
    return {'currency_pair': currency_pair, 'spot_price': round(float(spot_price), 4), 'futures_price': round(float(futures_price), 4),
            'days_to_expiry': int(days_to_expiry), 'r_rub': round(float(r_rub) * 100, 2), 'r_fcy': round(float(r_fcy) * 100, 2),
            'fair_value': round(float(fair_value), 4), 'fair_value_with_convexity': round(float(fair_value_with_convexity), 4),
            'fair_value_net': round(float(fair_value_net), 4), 'market_vs_fv': round(float(market_vs_fv), 4),
            'market_vs_fv_pct': round(float(market_vs_fv_pct), 3), 'arbitrage_signal': signal, 'arbitrage_direction': direction,
            'convexity_adj': round(float(convexity_adj), 4), 'funding_cost': round(float(funding_cost) * 100, 2), 'infrastructure_risk': round(float(infrastructure_risk), 4)}

def get_cny_arbitrage_signal(force_refresh=False):
    if force_refresh:
        get_cny_spot_moex.clear()
        get_active_cny_futures_moex.clear()
        get_cbr_cny_rate.clear()
    
    spot_cny, cny_fut, cbr_rate = get_cny_spot_moex(), get_active_cny_futures_moex(), get_cbr_cny_rate()
    if not spot_cny or not cny_fut: return None
    
    real_cny, fut_cny = float(spot_cny['waprice']), float(cny_fut['waprice'])
    return {'spot_waprice': round(real_cny, 4), 'spot_source': spot_cny.get('source', 'N/A'), 'futures_waprice': round(fut_cny, 4),
            'futures_ticker': str(cny_fut['ticker']), 'deviation_pct': round(((real_cny - fut_cny) / fut_cny) * 100, 3),
            'cbr_rate': round(float(cbr_rate), 4) if cbr_rate else None, 'last_update': pd.Timestamp.now().strftime('%Y-%m-%d %H:%M:%S')}

_alert_last_sent = {}
ALERT_COOLDOWN_SEC = 1800

def check_and_send_alert(result, alert_threshold=2.0, send_telegram=True, send_system=True):
    if not result or not result.get('is_anomaly') or abs(result['current_z']) < alert_threshold:
        return False

    key = result.get('ticker1') or result.get('tickers', 'unknown')
    now_ts = datetime.now().timestamp()
    if now_ts - _alert_last_sent.get(key, 0) < ALERT_COOLDOWN_SEC:
        return False
    _alert_last_sent[key] = now_ts

    message = f"🚨 *Арбитражный алерт MOEX*\n📊 Пара: {key}\n⏱ Таймфрейм: {result['timeframe']}\n📈 Z-Score: {result['current_z']}\n💡 Сигнал: {result['signal']}"
    sent = False
    if send_telegram: sent = send_telegram_alert(message) or sent
    if send_system: sent = send_system_notification("Арбитражный алерт", f"{key} Z={result['current_z']}") or sent
    return sent

def check_watchlist_alerts(send_telegram=True, send_system=True):
    from moex_data import get_watchlist, get_spread_alerts
    triggered = []
    for item in get_watchlist():
        res = calculate_pairs_zscore(item['ticker1'], item['ticker2'], timeframe=item['timeframe'])
        if not res:
            continue
        current = float(res['current_spread'])
        prev = item['last_spread']

        for a in get_spread_alerts(watch_id=item['id'], active_only=True):
            level = float(a['level'])
            crossed, direction = False, ""
            if prev is not None:
                if prev < level <= current:
                    crossed, direction = True, "вверх ↑"
                elif prev > level >= current:
                    crossed, direction = True, "вниз ↓"
            if not crossed:
                continue

            key = f"wl_{a['id']}"
            now_ts = datetime.now().timestamp()
            if now_ts - _alert_last_sent.get(key, 0) < ALERT_COOLDOWN_SEC:
                continue
            _alert_last_sent[key] = now_ts
            mark_alert_triggered(a['id'])

            msg = (f"🔔 *Алерт уровня спреда (MOEX)*\n"
                   f"Пара: {item['ticker1']} / {item['ticker2']} ({item['timeframe']})\n"
                   f"Уровень: {level}\nТекущий спред: {current} ({direction})\n"
                   f"Z-Score: {res['current_z']}")
            sent = False
            if send_telegram:
                sent = send_notification(msg) or sent
            if send_system:
                sent = send_system_notification(
                    "Алерт спреда",
                    f"{item['ticker1']}/{item['ticker2']} = {current} ({direction} {level})") or sent
            triggered.append({'alert': a, 'item': item, 'spread': current, 'sent': sent})

        update_watchlist_spread(item['id'], current)
    return triggered

def calculate_triple_spread(ticker1, ticker2, ticker3, weights=(1.0, -1.0, 0.0), timeframe='1d', days=60, board="TQBR"):
    ticker1, ticker2, ticker3 = ticker1.upper(), ticker2.upper(), ticker3.upper()
    if timeframe == '1d':
        df1, df2, df3 = get_history(ticker1, board=board, days=days), get_history(ticker2, board=board, days=days), get_history(ticker3, board=board, days=days)
    else:
        actual_days = {'1m': 2, '5m': 3, '15m': 3, '1h': 5, '4h': 7}.get(timeframe, 2)
        df1 = get_intraday_history(ticker1, timeframe=timeframe, board=board, days=actual_days)
        df2 = get_intraday_history(ticker2, timeframe=timeframe, board=board, days=actual_days)
        df3 = get_intraday_history(ticker3, timeframe=timeframe, board=board, days=actual_days)
    
    if df1.empty or df2.empty or df3.empty: return None
    df = pd.concat([df1['close'], df2['close'], df3['close']], axis=1).dropna()
    df.columns = ['P1', 'P2', 'P3']
    df['Spread'] = (df['P1'] ** weights[0]) * (df['P2'] ** weights[1]) * (df['P3'] ** weights[2])
    
    mean, std, median = df['Spread'].mean(), df['Spread'].std(), df['Spread'].median()
    if std == 0 or pd.isna(std): return None
    
    current_spread = df['Spread'].iloc[-1]
    z_score = (current_spread - mean) / std
    hist_p05, hist_p95 = np.percentile(df['Spread'], 5), np.percentile(df['Spread'], 95)
    hist_max_abs_z = float(np.max(np.abs((df['Spread'] - mean) / std)))
    
    is_anomaly = (current_spread > hist_p95) or (current_spread < hist_p05)
    is_extreme_z = abs(z_score) >= (hist_max_abs_z * 0.9)
    
    signal = "Нет"
    if is_anomaly and z_score > 0: signal = f"Шорт корзину (перевес {ticker1})"
    elif is_anomaly and z_score < 0: signal = f"Лонг корзину (перевес {ticker1})"
    elif is_extreme_z: signal = "Внимание: близко к истор. максимуму"
    
    return {'tickers': f"{ticker1} + {ticker2} + {ticker3}", 'weights': weights, 'timeframe': timeframe, 'current_z': round(float(z_score), 2),
            'current_spread': round(float(current_spread), 4), 'fair_value': round(float(median), 4), 'mean': round(float(mean), 4),
            'hist_p05': round(float(hist_p05), 4), 'hist_p95': round(float(hist_p95), 4), 'hist_max_z': round(float(hist_max_abs_z), 2),
            'signal': signal, 'is_anomaly': bool(is_anomaly or is_extreme_z), 'history': df}

def analyze_funding_for_ticker(ticker):
    ticker = ticker.upper()
    df = get_funding_history(ticker, days=3)
    
    funding_col = next((col for col in ['fundingrate', 'funding_rate', 'rate', 'RATE', 'FUNDINGRATE', 'funding', 'FUNDING'] if col in df.columns), None)
    
    if not funding_col or df.empty:
        return {'ticker': ticker, 'available': False,
                'message': 'Ставки фандинга не найдены в ответе API (endpoint недоступен вне сессии или изменился)',
                'columns': list(df.columns) if not df.empty else []}

    df[funding_col] = pd.to_numeric(df[funding_col], errors='coerce')
    df = df.dropna(subset=[funding_col])
    if df.empty:
        return {'ticker': ticker, 'available': True, 'current_rate': 0.0, 'avg_rate': 0.0, 'max_rate': 0.0, 'min_rate': 0.0, 'annualized_pct': 0.0, 'periods_count': 0, 'history': pd.DataFrame(), 'funding_col': funding_col}
    
    now = datetime.now()
    if 'datetime' in df.columns or df.index.name == 'datetime':
        df = df[df.index >= (now - pd.Timedelta(days=3))]
    
    current_rate, avg_rate, max_rate, min_rate = float(df[funding_col].iloc[-1]), float(df[funding_col].mean()), float(df[funding_col].max()), float(df[funding_col].min())
    annualized = current_rate * (24 / FUNDING_PERIOD_HOURS) * 365 * 100
    
    return {'ticker': ticker, 'available': True, 'current_rate': round(current_rate * 100, 4), 'avg_rate': round(avg_rate * 100, 4),
            'max_rate': round(max_rate * 100, 4), 'min_rate': round(min_rate * 100, 4), 'annualized_pct': round(annualized, 2),
            'periods_count': len(df), 'history': df, 'funding_col': funding_col}

def calculate_cny_synthetic_spread(cny_fut_ticker, usd_fut_ticker):
    try:
        url_cny = f"https://iss.moex.com/iss/engines/futures/markets/forts/boards/RFUD/securities/{cny_fut_ticker}.json"
        resp_cny = requests.get(url_cny, timeout=15, verify=False).json()
        cny_columns, cny_row = resp_cny['marketdata']['columns'], resp_cny['marketdata']['data'][0]
        cnyrub_price = float(cny_row[cny_columns.index('LAST')]) if cny_row[cny_columns.index('LAST')] else None

        url_usd = f"https://iss.moex.com/iss/engines/futures/markets/forts/boards/RFUD/securities/{usd_fut_ticker}.json"
        resp_usd = requests.get(url_usd, timeout=15, verify=False).json()
        usd_columns, usd_row = resp_usd['marketdata']['columns'], resp_usd['marketdata']['data'][0]
        usdrub_price = float(usd_row[usd_columns.index('LAST')]) if usd_row[usd_columns.index('LAST')] else None

        binance_url = "https://api.binance.com/api/v3/ticker/price?symbol=USDCNH"
        resp_binance = requests.get(binance_url, timeout=15).json()
        usdt_cnh_price = float(resp_binance['price'])

        if not all([cnyrub_price, usdrub_price, usdt_cnh_price]):
            return {'error': 'Не удалось получить все данные. Проверьте тикеры и подключение.'}

        cnh_per_usd = 1.0 / usdt_cnh_price
        synthetic_cnyrub = usdrub_price * cnh_per_usd
        spread_rub = cnyrub_price - synthetic_cnyrub
        spread_pct = (spread_rub / synthetic_cnyrub) * 100
        
        return {'success': True, 'cnyrub_price': round(cnyrub_price, 4), 'usdrub_price': round(usdrub_price, 2),
                'usdt_cnh_price': round(usdt_cnh_price, 4), 'cnh_per_usd': round(cnh_per_usd, 4),
                'synthetic_cnyrub': round(synthetic_cnyrub, 4), 'spread_rub': round(spread_rub, 4),
                'spread_pct': round(spread_pct, 4), 'is_anomaly': abs(spread_pct) > 0.3,
                'timestamp': datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    except Exception as e:
        return {'error': f"Ошибка расчета: {str(e)}"}

def analyze_funding_for_ticker(ticker):
    """Фандинг: приоритет — недельная накопленная история, дневки ISS-history,
    иначе текущий SWAPRATE (снапшот)."""
    from moex_data import get_perpetual_marketdata, _alias_secid, get_funding_history_local, get_funding_history
    ticker = str(ticker).upper()
    secid = str(_alias_secid(ticker))
    hist = get_funding_history_local(secid, days=7)
    if not hist.empty and len(hist) >= 5:
        rates = pd.to_numeric(hist['swaprate'], errors='coerce').dropna()
        if len(rates) >= 5:
            return {'ticker': ticker, 'available': True,
                    'current_rate': round(float(rates.iloc[-1]), 4),
                    'avg_rate': round(float(rates.mean()), 4),
                    'max_rate': round(float(rates.max()), 4),
                    'min_rate': round(float(rates.min()), 4),
                    'annualized_pct': round(float(rates.iloc[-1]) * (24 / FUNDING_PERIOD_HOURS) * 365, 2),
                    'periods_count': len(rates), 'history': hist[['swaprate']],
                    'funding_col': 'swaprate', 'is_weekly': True}
    dfh = get_funding_history(ticker, days=7)
    if not dfh.empty:
        col = dfh.columns[0]
        rates = pd.to_numeric(dfh[col], errors='coerce').dropna()
        if len(rates) >= 2:
            return {'ticker': ticker, 'available': True,
                    'current_rate': round(float(rates.iloc[-1]), 4),
                    'avg_rate': round(float(rates.mean()), 4),
                    'max_rate': round(float(rates.max()), 4),
                    'min_rate': round(float(rates.min()), 4),
                    'annualized_pct': round(float(rates.iloc[-1]) * (24 / FUNDING_PERIOD_HOURS) * 365, 2),
                    'periods_count': len(rates),
                    'history': dfh.rename(columns={col: 'swaprate'}),
                    'funding_col': 'swaprate', 'is_weekly': True, 'source': 'iss-history'}
    rows = get_perpetual_marketdata(secid)
    r = rows[0] if rows else {}
    swap = r.get('swaprate')
    if swap is None:
        return {'ticker': ticker, 'available': False,
                'message': 'Истории нет, SWAPRATE пуст (вне сессии)',
                'columns': ['swaprate'], 'last': r.get('last')}
    rate_pct = float(swap)
    return {'ticker': ticker, 'available': True,
            'current_rate': round(rate_pct, 4), 'avg_rate': round(rate_pct, 4),
            'max_rate': round(rate_pct, 4), 'min_rate': round(rate_pct, 4),
            'annualized_pct': round(rate_pct * (24 / FUNDING_PERIOD_HOURS) * 365, 2),
            'periods_count': 1, 'history': pd.DataFrame(),
            'funding_col': 'swaprate', 'is_weekly': False,
            'last': r.get('last'), 'lastchange_prcnt': r.get('lastchange_prcnt')}


def _md_last(ticker):
    from moex_data import resolve_for_request
    engine, market, board, secid = resolve_for_request(ticker)
    url = f"https://iss.moex.com/iss/engines/{engine}/markets/{market}/boards/{board}/securities/{secid}.json"
    resp = requests.get(url, timeout=15, verify=False).json()
    data = resp['marketdata']['data']
    if not data:
        return None
    cols = resp['marketdata']['columns']
    last = data[0][cols.index('LAST')]
    return float(last) if last else None


def calculate_cny_synthetic_spread(cny_fut_ticker, usd_fut_ticker):
    try:
        cnyrub_price = _md_last(cny_fut_ticker)
        usdrub_price = _md_last(usd_fut_ticker)
        if not cnyrub_price:
            return {'error': f'Нет котировок по {cny_fut_ticker} (вне сессии или неверный код)'}
        if not usdrub_price:
            return {'error': f'Нет котировок по {usd_fut_ticker} (вне сессии или неверный код)'}
        usdt_cnh_price, cnh_source = None, None
        try:
            from moex_data import get_current_price
            _usd = get_current_price('USD000UTSTOM', engine='currency', market='selt', board='CETS')
            _cny = get_current_price('CNYRUB_TOM', engine='currency', market='selt', board='CETS')
            if _usd and _cny:
                usdt_cnh_price = _usd / _cny
                cnh_source = 'MOEX (USD/CNY impl)'
        except Exception:
            usdt_cnh_price = None
        if not usdt_cnh_price:
            try:
                from moex_data import get_current_price
                usdt_cnh_price = get_current_price('USDCNY_TOM', engine='currency', market='selt', board='CETS')
                if usdt_cnh_price:
                    cnh_source = 'MOEX CETS'
            except Exception:
                usdt_cnh_price = None
        if not usdt_cnh_price:
            try:
                resp = requests.get("https://api.binance.com/api/v3/ticker/price?symbol=USDCNH", timeout=10)
                js = resp.json()
                p = js.get('price')
                if p:
                    usdt_cnh_price = float(p)
                    cnh_source = 'Binance'
            except Exception:
                usdt_cnh_price = None
        if not usdt_cnh_price:
            return {'error': 'Нет курса USD/CNY (MOEX CETS и Binance недоступны)'}
        cnh_per_usd = 1.0 / usdt_cnh_price
        synthetic_cnyrub = usdrub_price * cnh_per_usd
        spread_rub = cnyrub_price - synthetic_cnyrub
        spread_pct = (spread_rub / synthetic_cnyrub) * 100
        return {'success': True, 'cnyrub_price': round(cnyrub_price, 4),
                'usdrub_price': round(usdrub_price, 2),
                'usdt_cnh_price': round(usdt_cnh_price, 4),
                'cnh_per_usd': round(cnh_per_usd, 4),
                'synthetic_cnyrub': round(synthetic_cnyrub, 4),
                'spread_rub': round(spread_rub, 4), 'spread_pct': round(spread_pct, 4),
                'is_anomaly': abs(spread_pct) > 0.3, 'cnh_source': cnh_source,
                'timestamp': datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    except Exception as e:
        return {'error': f"Ошибка расчета: {str(e)}"}


def calculate_cny_synthetic_history(cny_fut_ticker, usd_fut_ticker, timeframe='1h', days=7):
    from moex_data import get_intraday_history
    try:
        df_cny = get_intraday_history(cny_fut_ticker, timeframe=timeframe, days=days)
        df_usd = get_intraday_history(usd_fut_ticker, timeframe=timeframe, days=days)
        df_us = get_intraday_history('USD000UTSTOM', timeframe=timeframe, days=days)
        df_cs = get_intraday_history('CNYRUB_TOM', timeframe=timeframe, days=days)
        if df_cny.empty or df_usd.empty or df_us.empty or df_cs.empty:
            return {'error': 'Недостаточно истории (нужна сессия или кэш watcher)'}
        df = pd.concat([df_cny['close'].rename('cny_fut'), df_usd['close'].rename('usd_fut'),
                        df_us['close'].rename('usd_spot'), df_cs['close'].rename('cny_spot')],
                       axis=1).dropna()
        if df.empty:
            return {'error': 'Нет общих меток времени'}
        df['synthetic'] = df['usd_fut'] / (df['usd_spot'] / df['cny_spot'])
        df['spread_pct'] = (df['cny_fut'] - df['synthetic']) / df['synthetic'] * 100
        return {'history': df, 'timeframe': timeframe,
                'last': round(float(df['spread_pct'].iloc[-1]), 3),
                'max_abs': round(float(df['spread_pct'].abs().max()), 3)}
    except Exception as e:
        return {'error': f'{type(e).__name__}: {e}'}
