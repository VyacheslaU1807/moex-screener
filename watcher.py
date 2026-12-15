# watcher.py
"""
Фоновый сборщик данных MOEX ISS API.
Запускается каждые 5 минут во время торговой сессии.
В 03:00 выполняет автоочистку БД от старых данных.
"""
import time
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(__file__))

from moex_data import (
    get_intraday_history, cleanup_old_data,
    get_cny_spot_moex, get_active_cny_futures_moex, get_watchlist, save_funding_snapshot
)
from screener_logic import (PREDEFINED_PAIRS, calculate_pairs_zscore,
                            check_and_send_alert, check_watchlist_alerts)

TIMEFRAMES_TO_COLLECT = ['1m', '5m', '15m', '1h', '4h']
DAYS_PER_TF = {'1m': 2, '5m': 3, '15m': 3, '1h': 5, '4h': 7}
ALERT_THRESHOLD = 2.0

def is_trading_hours():
    from datetime import timezone as _tz, timedelta as _td
    now = datetime.now(_tz(_td(hours=3)))
    if now.weekday() >= 5:
        return 10 <= now.hour < 19
    return 10 <= now.hour < 24

def collect_intraday_data():
    tickers = set()
    for t1, t2 in PREDEFINED_PAIRS:
        tickers.add(t1)
        tickers.add(t2)
    for item in get_watchlist():
        tickers.add(item['ticker1'])
        tickers.add(item['ticker2'])
        if item.get('ticker3'):
            tickers.add(item['ticker3'])
    
    print(f"[{datetime.now().isoformat()}] Сбор данных для {len(tickers)} тикеров "
          f"(MOEX ISS API, 8 потоков)...")

    from concurrent.futures import ThreadPoolExecutor

    def _collect_ticker(ticker):
        for tf in TIMEFRAMES_TO_COLLECT:
            try:
                df = get_intraday_history(ticker, timeframe=tf, days=DAYS_PER_TF.get(tf, 7))
                print(f"  ✓ {ticker} ({tf}): {len(df)} свечей", flush=True)
            except Exception as e:
                print(f"  ✗ {ticker} ({tf}): {e}", flush=True)

    with ThreadPoolExecutor(max_workers=8) as _pool:
        list(_pool.map(_collect_ticker, sorted(tickers)))

def check_alerts():
    print(f"[{datetime.now().isoformat()}] Проверка алертов...")
    try:
        n = save_funding_snapshot()
        if n:
            print(f"  📥 Фандинг: {n} ставок SWAPRATE")
    except Exception as e:
        print(f"  ✗ Фандинг-снимок: {e}")
    for t1, t2 in PREDEFINED_PAIRS:
        try:
            result = calculate_pairs_zscore(t1, t2, timeframe='1h')
            if result and result['is_anomaly']:
                sent = check_and_send_alert(result, ALERT_THRESHOLD,
                                            send_telegram=True, send_system=True)
                if sent:
                    print(f"  🚨 АЛЕРТ: {t1}/{t2} Z={result['current_z']}")
        except Exception as e:
            print(f"  ✗ Ошибка {t1}/{t2}: {e}")

    try:
        hits = check_watchlist_alerts(send_telegram=True, send_system=True)
        for h in hits:
            print(f"  🎯 АЛЕРТ УРОВНЯ: {h['item']['ticker1']}/{h['item']['ticker2']} "
                  f"спред={h['spread']} (отправлено: {h['sent']})")
    except Exception as e:
        print(f"  ✗ Ошибка проверки вотчлиста: {e}")

def run_once():
    """Один цикл сбора+проверки (для GitHub Actions). True = была торговая сессия."""
    now = datetime.now()
    if not is_trading_hours():
        print(f"[{now.isoformat()}] Вне торговой сессии — пропуск")
        return False
    collect_intraday_data()
    check_alerts()
    return True


def main():
    print("=" * 60)
    print("MOEX Screener Watcher запущен")
    print("Источник данных: MOEX ISS API")
    print("=" * 60)

    last_cleanup_date = None
    while True:
        try:
            now = datetime.now()
            if now.hour == 3 and last_cleanup_date != now.date():
                print(f"\n[{now.isoformat()}] Плановая очистка БД...")
                deleted = cleanup_old_data()
                last_cleanup_date = now.date()
                print(f"[{now.isoformat()}] Удалено записей: {deleted}\n")
            run_once()
            time.sleep(300)
        except KeyboardInterrupt:
            print("\nОстановка")
            break
        except Exception as e:
            print(f"Критическая ошибка: {e}")
            time.sleep(60)


if __name__ == "__main__":
    import sys as _sys
    if "--once" in _sys.argv:
        run_once()
    else:
        main()
