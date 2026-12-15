# app.py (ПОЛНАЯ ЗАМЕНА - ВЕРСИЯ БЕЗ ОШИБОК)
import streamlit as st
import plotly.graph_objects as go
import pandas as pd
import time
import numpy as np
from datetime import datetime
from screener_logic import (
    calculate_pairs_zscore, scan_all_pairs, calculate_triple_spread,
    calculate_futures_basis, get_cny_arbitrage_signal, check_and_send_alert, PREDEFINED_PAIRS,
    calculate_currency_futures_fair_value, analyze_funding_for_ticker, DEFAULT_RATES
, calculate_cny_synthetic_spread)
from moex_data import (
    get_data_freshness, get_db_stats, manual_cleanup, cleanup_old_data, RETENTION_DAYS,
    get_all_tickers, get_current_price, get_everlasting_futures, get_funding_history,
    get_watchlist, get_spread_alerts, add_watchlist_pair, remove_watchlist_pair,
    add_spread_alert, deactivate_spread_alert, get_nearest_future,
    TICKER_LOAD_ERRORS,
    delete_spread_alert, update_spread_alert_level,
    lot_factor, get_lot_size, is_market_open_now,
    reset_ticker_cache, builtin_items
)

st.set_page_config(page_title="MOEX Arb Screener Pro", layout="wide")
st.title("📊 MOEX Arbitrage Screener Pro")
st.caption("🕐 Локальное время: " + datetime.now().strftime('%H:%M:%S') + " | Источник: MOEX ISS API | Хранение: 2 суток")

def _display_pair_chart(result, alert_threshold, send_tg, send_sys, chart_key="chart", extra_levels=None, alert_items=None):
    ticker1 = result.get('ticker1')
    if not ticker1:
        tickers_str = str(result.get('tickers', ''))
        parts = tickers_str.split()
        ticker1 = parts[0] if parts else 'UNKNOWN'

    last_fetch, source = get_data_freshness(ticker1, result['timeframe'])
    source_label = {'moex': '🟢 MOEX ISS', 'finam': '🟠 Finam', None: '⚪ Нет данных'}.get(source, '⚪ Нет данных')
    if last_fetch:
        age_min = int((datetime.now() - last_fetch).total_seconds() / 60)
        freshness = (f"🟢 Свежие ({age_min} мин)" if age_min < 10 else
                     (f"🟡 {age_min} мин" if age_min < 60 else f"🔴 {age_min} мин (память)"))
        st.caption(f"Источник: **{source_label}** | {freshness}")
    else:
        st.caption(f"Источник: **{source_label}** | Данных в кэше нет")

    st.metric("Текущий Z-Score", str(result['current_z']))
    fair_value = result.get('fair_value', result.get('mean'))
    st.info(f"**💎 Справедливая стоимость (медиана):** {float(fair_value):.3f} | "
            f"5%-95%: **{result['hist_p05']:.3f} → {result['hist_p95']:.3f}** | Макс Z: **{result['hist_max_z']}**")
    if result['is_anomaly']:
        st.warning(f"🚨 **АНОМАЛИЯ!** {result['signal']} (уведомления шлёт watcher)")
    else:
        st.success("✅ Спред в пределах исторической нормы")

    _hist = result['history'].sort_index()
    _hist = _hist[~_hist.index.duplicated(keep='last')]
    spread_hist = _hist['Spread']
    y_lo, y_hi = float(spread_hist.min()), float(spread_hist.max())

    fig = go.Figure()
    fig.add_trace(go.Scatter(x=spread_hist.index, y=spread_hist, name='Спред (P₁/P₂)',
                             line=dict(color='#3fd8c7', width=2), mode='lines'))
    fig.add_hline(y=float(fair_value), line_dash="solid", line_color="purple", line_width=3,
                  annotation_text=f"💎 FV {float(fair_value):.3f}", annotation_position="top left")
    fig.add_hline(y=result['hist_p95'], line_dash="dash", line_color="red",
                  annotation_text=f"95% {result['hist_p95']:.3f}", annotation_position="top right")
    fig.add_hline(y=result['hist_p05'], line_dash="dash", line_color="green",
                  annotation_text=f"5% {result['hist_p05']:.3f}", annotation_position="bottom right")
    fig.add_trace(go.Scatter(x=[spread_hist.index[-1]], y=[result['current_spread']],
                             mode='markers', marker=dict(color='red', size=12, symbol='diamond'),
                             name='Текущее значение'))

    # невидимая сетка-кэтчер: вся область графика кликабельна
    n_y, n_x = 240, 25
    y_span = (y_hi - y_lo) or max(abs(y_hi) * 0.05, 0.01)
    y_lo_m, y_hi_m = y_lo - y_span * 1.0, y_hi + y_span * 1.0
    y_grid = np.linspace(y_lo_m, y_hi_m, n_y)
    step = max(1, len(spread_hist) // n_x)
    x_idx = list(range(0, len(spread_hist), step))
    if x_idx[-1] != len(spread_hist) - 1:
        x_idx.append(len(spread_hist) - 1)
    mesh_x = [spread_hist.index[k] for k in x_idx for _ in y_grid]
    mesh_y = list(y_grid) * len(x_idx)
    mesh_curve = len(fig.data)
    fig.add_trace(go.Scatter(x=mesh_x, y=mesh_y, mode='markers',
                             marker=dict(size=8, opacity=0.08, color='#ffffff'),
                             hoverinfo='none', showlegend=False))

    custom_alert_key = f"custom_alert_{chart_key}"
    alert_level = st.session_state.get(custom_alert_key)
    if alert_level is not None:
        _xfull = list(spread_hist.index)
        fig.add_trace(go.Scatter(x=_xfull, y=[float(alert_level)] * len(_xfull),
                                 mode="lines", line=dict(color="orange", width=2),
                                 showlegend=False, hoverinfo="skip",
                                 name=f"⚠️ {float(alert_level):.4f}"))

    # сохранённые алерты — зелёные линии через весь график
    if extra_levels:
        _xfull = list(spread_hist.index)
        for _lv in extra_levels:
            fig.add_trace(go.Scatter(x=_xfull, y=[float(_lv)] * len(_xfull),
                                     mode="lines", line=dict(color="#66ff66", width=2.5),
                                     showlegend=False, hoverinfo="skip",
                                     name=f"алерт {_lv}"))

    fig.update_layout(title=f"Спред P₁/P₂ ({result['timeframe']})", xaxis_title="Дата / Время",
                      yaxis_title="Отношение цен (P₁/P₂)", height=500, hovermode="closest")
    fig.update_yaxes(tickformat=".3f", range=[y_lo_m, y_hi_m])
    # категориальная ось всегда: ночи/выходные не растягивают график
    fig.update_xaxes(type="category")
    _tfmin = {'1m': 60, '5m': 12, '15m': 4, '1h': 1, '4h': 1, '1d': 1}.get(result['timeframe'], 1)
    fig.update_xaxes(dtick=_tfmin)  # метка ~раз в час

    event = st.plotly_chart(fig, width="stretch", key=chart_key, on_select="rerun", selection_mode="points",
                            config={"scrollZoom": True, "displayModeBar": False})
    if event.selection and event.selection.points:
        pts = event.selection.points
        def _cn(p): return p.get('curve_number', p.get('curveNumber'))
        def _pn(p): return p.get('point_number', p.get('pointNumber', 0))
        mesh_pts = [p for p in pts if _cn(p) == mesh_curve]
        if mesh_pts:
            clicked_y = float(mesh_y[_pn(mesh_pts[0])])
        else:
            y0 = pts[0].get('y')
            clicked_y = float(y0) if y0 is not None else float(result['current_spread'])
        st.session_state[f"dbg_{chart_key}"] = str(pts[:2])
        _sig = (round(clicked_y, 6), str(pts[0].get('x')), _pn(pts[0]))
        if st.session_state.get(f"lastclk_{chart_key}") != _sig:
            st.session_state[f"lastclk_{chart_key}"] = _sig
            st.session_state[f"clkcnt_{chart_key}"] = st.session_state.get(f"clkcnt_{chart_key}", 0) + 1
            st.session_state[custom_alert_key] = round(clicked_y, 4)
            st.session_state[f"clicked_{chart_key}"] = True
    _p0 = (event.selection.points[0].get('curve_number', event.selection.points[0].get('curveNumber'))
           if event.selection and event.selection.points else "—")
    st.caption("🐞 кликов: " + str(st.session_state.get(f"clkcnt_{chart_key}", 0)) +
               " | трейс: " + str(_p0) + " (2=сетка, 0=линия)" +
               " | событие: " + st.session_state.get(f"dbg_{chart_key}", "нет") +
               " | уровень: " + str(st.session_state.get(custom_alert_key, "—")))

def extract_ticker_code(s):
    """Из '[АКЦИЯ] SBER - Сбербанк' достаёт 'SBER'."""
    if not s:
        return ""
    if '] ' in s:
        s = s.split('] ', 1)[1]
    return s.split(' - ')[0] if ' - ' in s else s


def _show_ticker_errors():
    """Показывает баннер, если загрузка списка тикеров с MOEX дала ошибки."""
    if TICKER_LOAD_ERRORS:
        st.warning("⚠️ Проблемы загрузки тикеров с MOEX: " + "; ".join(TICKER_LOAD_ERRORS[:3])
                   + ". Показан резервный/частичный список. Проверь доступность iss.moex.com.")
with st.sidebar:
    st.header("⚙️ Настройки уведомлений")
    enable_telegram = st.checkbox("Отправлять в Telegram", value=False)
    enable_system = st.checkbox("Системные уведомления Windows", value=True)
    if enable_telegram:
        st.info("💡 Убедитесь, что в `.env` указаны `TELEGRAM_BOT_TOKEN` и `TELEGRAM_CHAT_ID`")

tab0, tab1, tab2, tab3 = st.tabs([
    "⭐ Мой скринер",
    "💸 Фандинг (бессрочные)", "🇨🇳 Юань (CNY)", "🗄 База данных"
])


def _get_tickers_cached():
    """Список тикеров: один запрос на сессию браузера + TTL 10 мин; квартальные
    из встроенного списка гарантированно присутствуют всегда."""
    if ("all_tickers_cached" not in st.session_state
            or time.time() - st.session_state.get("all_tickers_ts", 0) > 600):
        st.session_state.all_tickers_cached = get_all_tickers()
        st.session_state.all_tickers_ts = time.time()
    return sorted(set(st.session_state.all_tickers_cached) | set(builtin_items()))


with tab0:
    st.caption("build: v3.4 | 2026-12-14 | восстановленная версия после отката файлов")
    st.subheader("Мои спреды: отслеживание + алерты уровней")
    st.info("Добавьте пару → откройте график → кликните по графику или введите числом уровень алерта.")
    with st.expander("⚙️ Настройки алертов", expanded=False):
        alert_threshold_wl = st.slider("Порог Z-Score для алерта", min_value=1.0, max_value=3.0, value=2.0, step=0.1, key="alert_threshold_wl")
    
    all_tickers_wl = _get_tickers_cached()

    def _filter_tickers(items, mode):
        if mode == "Все":
            return items
        out = []
        for it in items:
            sid = extract_ticker_code(it)
            if mode == "Акции" and it.startswith("[АКЦИЯ]"):
                out.append(it)
            elif mode == "Квартальные фьючерсы" and it.startswith("[ФЬЮЧ]") and "-" in sid:
                out.append(it)
            elif mode == "Вечные фьючерсы" and it.startswith("[ФЬЮЧ]") and "-" not in sid:
                out.append(it)
            elif mode == "Валюта" and it.startswith("[ВАЛЮТА]"):
                out.append(it)
        return out

    _fr = st.columns([6, 1])
    with _fr[0]:
        _flt = st.radio("Инструменты:", ["Все", "Акции", "Квартальные фьючерсы", "Вечные фьючерсы", "Валюта"],
                        horizontal=True, key="wl_filter")
    with _fr[1]:
        st.write(" "); st.write(" ")
        if st.button("🔄 Обновить список", key="wl_refresh_tickers"):
            reset_ticker_cache()
            if "all_tickers_cached" in st.session_state:
                del st.session_state["all_tickers_cached"]
            st.rerun()
    tickers_f = _filter_tickers(all_tickers_wl, _flt)
    if not tickers_f and all_tickers_wl:
        st.caption("⚠️ По фильтру ничего не нашлось — обновите список")
        tickers_f = all_tickers_wl
    _show_ticker_errors()
    with st.expander("➕ Добавить спред в скринер", expanded=True):
        c1, c2, c3, c4 = st.columns([2, 2, 1, 1])
        wl_t1 = c1.selectbox("Тикер 1 (P₁)", tickers_f, index=0 if tickers_f else None, key="wl_t1")
        wl_t2 = c2.selectbox("Тикер 2 (P₂)", tickers_f, index=1 if len(tickers_f) > 1 else (0 if tickers_f else None), key="wl_t2")
        wl_tf = c3.selectbox("Таймфрейм", ['1m', '5m', '15m', '1h', '4h', '1d'], index=3, key="wl_tf")
        if c4.button("Добавить", key="wl_add"):
            code1 = extract_ticker_code(wl_t1)
            code2 = extract_ticker_code(wl_t2)
            if code1 and code2 and code1 != code2:
                if add_watchlist_pair(code1, code2, wl_tf):
                    st.success(f"✅ Добавлено: {code1} / {code2} ({wl_tf})")
                    st.rerun()
            else:
                st.error("Выберите два разных тикера")
    
    watchlist = get_watchlist()
    if not watchlist:
        st.warning("Список пуст. Добавьте первый спред выше.")
    else:
        st.markdown(f"### 📋 В скринере: {len(watchlist)} спредов")
        for item in watchlist:
            wid = item['id']
            label = f"{item['ticker1']} / {item['ticker2']} ({item['timeframe']})"
            alerts = get_spread_alerts(watch_id=wid, active_only=True)
            alert_note = f"  |  🔔 {len(alerts)} алертов" if alerts else ""
            with st.expander(label + alert_note, expanded=False, key=f"wlexp_{wid}"):
                col_info, col_del = st.columns([4, 1])
                with col_del:
                    if st.button("🗑 Удалить", key=f"wl_del_{wid}"):
                        remove_watchlist_pair(wid)
                        st.rerun()
                with col_info:
                    res_wl = calculate_pairs_zscore(item['ticker1'], item['ticker2'], timeframe=item['timeframe'])
                    if not res_wl:
                        st.error(f"Нет данных по паре {label}")
                        continue
                    ck = f"wl_chart_{wid}"
                    custom_key = f"custom_alert_{ck}"
                    alerts = get_spread_alerts(watch_id=wid, active_only=True)
                    _display_pair_chart(res_wl, alert_threshold_wl, enable_telegram, enable_system, chart_key=ck,
                                        extra_levels=[a['level'] for a in alerts] if alerts else None,
                                        alert_items=alerts)
                    ca, cb = st.columns([3, 1])
                    with ca:
                        # one-shot: после клика по графику синхронизируем ПОЛЕ с уровнем клика
                        if st.session_state.pop(f"clicked_{ck}", False):
                            st.session_state[f"wl_lvl_{wid}"] = round(float(st.session_state[custom_key]), 4)
                        if f"wl_lvl_{wid}" not in st.session_state:
                            st.session_state[f"wl_lvl_{wid}"] = round(float(res_wl['current_spread']), 3)
                        new_level = st.number_input("Уровень алерта (точное значение)",
                                                    step=0.0001, format="%.4f",
                                                    key=f"wl_lvl_{wid}")
                        st.session_state[custom_key] = float(new_level)
                    with cb:
                        st.write(" "); st.write(" ")
                        if st.button("💾 Сохранить алерт", key=f"wl_save_{wid}"):
                            _yl = st.session_state.get(f"wl_lvl_{wid}")
                            if _yl is not None and add_spread_alert(wid, round(float(_yl), 3)):
                                st.success(f"✅ Алерт сохранён: уровень {round(float(_yl), 3)}")
                                st.rerun()
                            else:
                                st.warning("Такой активный алерт уже есть (или уровень не выбран)")
                    st.markdown("**🧮 Лотность**")
                    _legs = [(item["ticker1"], float(res_wl["history"]["P1"].iloc[-1]), lot_factor(item["ticker1"])),
                             (item["ticker2"], float(res_wl["history"]["P2"].iloc[-1]), lot_factor(item["ticker2"]))]
                    if item.get("ticker3") and "P3" in res_wl["history"].columns:
                        _legs.append((item["ticker3"], float(res_wl["history"]["P3"].iloc[-1]),
                                      lot_factor(item["ticker3"])))
                    lots1 = st.number_input("Лоты P₁ (стартовая нога)", min_value=0.001, value=1.0,
                                            step=1.0, format="%.3f", key=f"lots1_{wid}")
                    lots_rows = []
                    _p1, _f1 = _legs[0][1], _legs[0][2]
                    _sz1 = get_lot_size(item["ticker1"]) if _f1 == 1 else 1
                    _notion = _p1 * _f1 * _sz1 * lots1
                    for _k, (_t, _p, _f) in enumerate(_legs):
                        _sz = get_lot_size(_t) if _f == 1 else 1
                        _lots = lots1 if _k == 0 else _notion / (_p * _f * _sz)
                        lots_rows.append((_t, _p, _f, _sz, _lots))
                    st.dataframe(pd.DataFrame(lots_rows, columns=["Тикер", "Цена", "Множ.", "Лот (шт)", "Лоты"])
                                 .style.format({"Цена": "{:.2f}", "Множ.": "{:.0f}",
                                                "Лот (шт)": "{:.0f}", "Лоты": "{:.3f}"}),
                                 width="stretch", hide_index=True)
                    st.caption("Лоты N = лоты₁ × (цена₁×множ₁×лот₁) / (цена N×множ N×лот N). Квартал ×1 (CNY ×10), вечные ×1000, акции — лот с MOEX.")
                    _mv = st.number_input("Движение спреда, %", value=0.5, step=0.1, format="%.2f", key=f"mv_{wid}")
                    st.metric("Теор. P&L (при возврате к FV)", f"{_notion * _mv / 100.0:,.0f} руб".replace(",", " "))
                    if alerts:
                        st.markdown("**Активные алерты:**")
                        _em, _en = st.columns(2)
                        with _em:
                            _edit = st.selectbox("Переместить алерт", options=[a['id'] for a in alerts],
                                                 format_func=lambda i: f"уровень {round(next(a['level'] for a in alerts if a['id'] == i), 4)}",
                                                 key=f"ed_{wid}")
                        with _en:
                            _elvl = st.number_input("Новый уровень", step=0.0001, format="%.4f",
                                                    value=float(round(next(a['level'] for a in alerts if a['id'] == _edit), 4)),
                                                    key=f"en_{wid}")
                            if st.button("✅ Применить перемещение", key=f"eb_{wid}"):
                                update_spread_alert_level(_edit, round(float(_elvl), 3))
                                st.rerun()
                        for a in alerts:
                            ac1, ac2 = st.columns([3, 1])
                            note = f"  |  сраб.: {str(a['last_triggered'])[:16]}" if a['last_triggered'] else ""
                            ac1.write(f"🔔 Уровень **{round(a['level'], 4)}**{note}")
                            if ac2.button("❌", key=f"wl_aloff_{a['id']}", help="Удалить алерт"):
                                delete_spread_alert(a['id'])
                                st.rerun()

with tab1:
    st.subheader("💸 Фандинг бессрочных фьючерсов MOEX")
    st.info("**Бессрочные фьючерсы** (SBER0, IMOEX0, CNY0) — аналог крипто-перпетуалов.")
    everlasting = get_everlasting_futures() or [{'ticker': 'SBER0', 'shortname': 'Сбербанк'}, {'ticker': 'IMOEX0', 'shortname': 'Индекс'}, {'ticker': 'CNY0', 'shortname': 'Юань'}]
    
    mode_funding = st.radio("Режим:", ["📊 Обзор всех", "🔍 Детальный анализ одного"], horizontal=True)
    if mode_funding == "📊 Обзор всех":
        if st.button("🔄 Обновить все ставки", key="refresh_all_funding"): st.rerun()
        funding_data, progress_bar = [], st.progress(0)
        for i, fut in enumerate(everlasting):
            analysis = analyze_funding_for_ticker(fut['ticker'])
            if analysis and analysis.get('available'):
                funding_data.append({'Тикер': fut['ticker'], 'Название': fut['shortname'], 'Текущая (руб.)': analysis['current_rate'], 'Средняя (руб.)': analysis['avg_rate'], 'Макс (руб.)': analysis['max_rate'], 'Мин (руб.)': analysis['min_rate'], 'Периодов': analysis['periods_count']})
            progress_bar.progress((i + 1) / len(everlasting))
        progress_bar.empty()
        
        if funding_data:
            df_funding = pd.DataFrame(funding_data).sort_values(by='Текущая (руб.)', key=abs, ascending=False)
            def highlight_funding(val):
                try:
                    v = float(val)
                    if v > 0: return 'background-color: #6e2b2b'
                    elif v < 0: return 'background-color: #1f4d2e'
                except: pass
                return ''
            # ИСПРАВЛЕНО: map вместо applymap
            st.dataframe(df_funding.style.map(highlight_funding, subset=['Текущая (руб.)']), use_container_width=True, hide_index=True)
            
            st.markdown("### 📊 Топ-10 по абсолютному значению ставки")
            top10 = df_funding.head(10)
            fig = go.Figure(go.Bar(x=top10['Тикер'], y=top10['Текущая (руб.)'], marker_color=['red' if x > 0 else 'green' for x in top10['Текущая (руб.)']], text=[f"{round(x, 4)} руб" for x in top10['Текущая (руб.)']], textposition='outside'))
            fig.update_layout(title="Текущие ставки фандинга (топ-10)", yaxis_title="Ставка фандинга (%)", height=400)
            st.plotly_chart(fig, use_container_width=True)
        else:
            st.warning("⚠️ Не удалось получить данные по ставкам фандинга.")
    else:
        ticker_options = [f['ticker'] + ' - ' + f['shortname'] for f in everlasting]
        selected = st.selectbox("Выберите бессрочный фьючерс", ticker_options)
        selected_ticker = selected.split(' - ')[0]
        if st.button("🔍 Анализировать", key="analyze_funding"):
            with st.spinner("Загрузка истории ставок..."):
                analysis = analyze_funding_for_ticker(selected_ticker)
            if analysis and analysis.get('available'):
                col1, col2, col3, col4 = st.columns(4)
                col1.metric("Текущая ставка", f"{analysis['current_rate']} руб")
                col2.metric("Средняя", f"{analysis['avg_rate']} руб")
                col3.metric("Макс", f"{analysis['max_rate']} руб")
                col4.metric("Мин", f"{analysis['min_rate']} руб")
                
                
                df_hist = analysis['history']
                funding_col = analysis['funding_col']
                if df_hist is None or df_hist.empty:
                    st.warning("История ставок пуста — график доступен только в торговую сессию.")
                else:
                    x_values = df_hist.index if ('datetime' in df_hist.columns or df_hist.index.name == 'datetime') else range(len(df_hist))
                    fig = go.Figure(go.Scatter(x=x_values, y=df_hist[funding_col] * 100, mode='lines+markers', name='Ставка фандинга', line=dict(color='blue', width=2)))
                    fig.add_hline(y=analysis['avg_rate'], line_dash="dash", line_color="orange", annotation_text=f"Средняя: {analysis['avg_rate']}%")
                    fig.add_hline(y=0, line_dash="dot", line_color="gray")
                    fig.update_layout(title=f"История ставок фандинга: {selected_ticker}", xaxis_title="Время", yaxis_title="Ставка (%)", height=400)
                    st.plotly_chart(fig, use_container_width=True)
                
                if analysis['current_rate'] > 0.05: st.warning("🔴 **Высокая положительная ставка** — лонгисты платят шортистам.")
                elif analysis['current_rate'] < -0.05: st.success("🟢 **Высокая отрицательная ставка** — шортисты платят лонгистам.")
                else: st.info("ℹ️ Ставка в пределах нормы.")
            else:
                st.error(f"❌ Не удалось получить данные для {selected_ticker}")

with tab2:
    st.subheader("🇨🇳 Арбитраж CNY/RUB")
    with st.expander("💱 Спот CNY/RUB (MOEX) vs фьючерс на юань", expanded=True):
        if st.button("🔄 Рассчитать спот/фьючерс", key="cny_spot_fut_btn"):
            with st.spinner("Загрузка..."):
                sig = get_cny_arbitrage_signal(force_refresh=True)
            if not sig:
                st.error("❌ Не удалось получить данные (вне сессии или сеть)")
            else:
                c1, c2, c3, c4 = st.columns(4)
                c1.metric("Спот CNY/RUB", sig["spot_waprice"], sig["spot_source"])
                c2.metric("Фьючерс CNY/RUB", sig["futures_waprice"], sig["futures_ticker"])
                c3.metric("Отклонение", f"{sig['deviation_pct']:+.3f}%")
                c4.metric("Курс ЦБ РФ", sig["cbr_rate"] if sig["cbr_rate"] else "N/A")
                if abs(sig["deviation_pct"]) > 0.5:
                    st.warning("⚠️ Неэффективность: спред выше 0.5%")
                else:
                    st.success("Спред в пределах нормы (±0.5%)")
    st.markdown("---")
    st.subheader("MOEX Фьючерсы vs USD/CNY (синтетика)")
    col_t1, col_t2 = st.columns(2)
    _cny_default = get_nearest_future('CNY') or "CNY-3.27"
    _si_default = get_nearest_future('SI') or "Si-3.27"
    cny_fut_ticker = col_t1.text_input("Тикер фьючерса на юань (MOEX)", value=_cny_default).upper().strip()
    usd_fut_ticker = col_t2.text_input("Тикер фьючерса на доллар (MOEX)", value=_si_default).upper().strip()
    with st.expander("📈 История синтетического спреда (по свечам, до 7 дней)", expanded=False):
        if st.button("📈 Построить историю", key="cny_hist_btn"):
            from screener_logic import calculate_cny_synthetic_history
            _hr = calculate_cny_synthetic_history(cny_fut_ticker, usd_fut_ticker, timeframe='1h', days=7)
            if 'error' in _hr:
                st.error("❌ " + _hr['error'])
            else:
                _hdf = _hr['history']
                st.success(f"Последнее отклонение: {_hr['last']:+.3f}% | макс |отклонение|: {_hr['max_abs']:.3f}%")
                _fh = go.Figure()
                _fh.add_trace(go.Scatter(x=_hdf.index, y=_hdf['spread_pct'], mode='lines',
                                         name='Спред, %', line=dict(color='#3fd8c7', width=1.6)))
                _fh.add_hline(y=0.3, line_dash='dash', line_color='red')
                _fh.add_hline(y=-0.3, line_dash='dash', line_color='green')
                _fh.update_xaxes(type='category')
                _fh.update_layout(height=350, title="Синтетический спред CNY, % (пороги ±0.3%)")
                st.plotly_chart(_fh, width="stretch", config={"displayModeBar": False}, key="cny_hist_chart")
    if st.button("🔄 Рассчитать синтетический спред", type="primary", key="calc_cny_synthetic"):
        with st.spinner("Загрузка данных..."):
            result = calculate_cny_synthetic_spread(cny_fut_ticker, usd_fut_ticker)
        if 'error' in result:
            st.error("❌ " + result['error'])
        else:
            col1, col2, col3, col4 = st.columns(4)
            col1.metric("MOEX CNY/RUB (фьюч)", str(result['cnyrub_price']))
            col2.metric("MOEX USD/RUB (фьюч)", str(result['usdrub_price']))
            col3.metric(f"USDT/CNH ({result.get('cnh_source', '?')})", str(result['usdt_cnh_price']))
            col4.metric("1 CNH в USDT", str(result['cnh_per_usd']))
            col_a, col_b = st.columns(2)
            col_a.metric("💎 Синтетический CNY/RUB", str(result['synthetic_cnyrub']))
            sign = "+" if result['spread_rub'] > 0 else ""
            col_b.metric(f"📊 СПРЕД: {sign}{result['spread_rub']} RUB ({sign}{result['spread_pct']}%)",
                         "⚠️ АНОМАЛИЯ!" if result['is_anomaly'] else "В пределах нормы")
            if result['is_anomaly']:
                if result['spread_pct'] > 0.3:
                    st.warning("Сигнал: CNY/RUB на MOEX ПЕРЕОЦЕНЕН. Шорт фьючерса CNY + Лонг USDT/CNH.")
                else:
                    st.success("Сигнал: CNY/RUB на MOEX НЕДООЦЕНЕН. Лонг фьючерса CNY + Шорт USDT/CNH.")
            else:
                st.info("Спред в пределах нормы (±0.3%).")


with tab3:
    st.subheader("🗄 Локальная база данных")
    st.info("Хранение интрадейных свечей. Политика: **2 суток** для всех таймфреймов.")
    st.success("✅ Источник данных: MOEX ISS API (бесплатно, без токенов, без блокировок)")
    
    if st.button("🔄 Обновить статистику", key="db_stats_btn"): st.rerun()
    stats = get_db_stats()
    
    col1, col2, col3 = st.columns(3)
    col1.metric("📦 Размер БД", f"{stats['file_size_mb']} МБ")
    col2.metric("📊 Всего записей", f"{stats['total_records']:,}".replace(",", " "))
    col3.metric("📅 Диапазон", f"{stats['oldest'][:10] if stats['oldest'] else '—'} → {stats['newest'][:10] if stats['newest'] else '—'}")
    
    if stats['by_timeframe']:
        tf_data = [{"Таймфрейм": tf, "Записей": f"{count:,}".replace(",", " "), "Хранение": f"{RETENTION_DAYS.get(tf, 2)} дней"} for tf, count in stats['by_timeframe'].items()]
        st.dataframe(pd.DataFrame(tf_data), use_container_width=True, hide_index=True)
    else:
        st.warning("⚠️ База данных пуста. Запустите `python watcher.py` для сбора данных.")
    
    st.markdown("---\n### 🧹 Очистка данных")
    col_a, col_b = st.columns(2)
    with col_a:
        if st.button("🗑 Удалить старые данные", key="cleanup_btn"):
            with st.spinner("Очистка..."):
                deleted = cleanup_old_data()
                st.success(f"✅ Удалено {deleted:,} записей.".replace(",", " "))
                st.rerun()
    with col_b:
        if st.button("⚠️ ПОЛНАЯ ОЧИСТКА", key="full_cleanup_btn"):
            st.warning("Удалит ВСЕ сохранённые данные!")
            if st.checkbox("Подтверждаю", key="confirm_full_cleanup"):
                if st.button("🔥 УДАЛИТЬ ВСЁ", key="confirm_delete_btn"):
                    if manual_cleanup():
                        st.success("✅ База данных полностью очищена.")
                        st.rerun()