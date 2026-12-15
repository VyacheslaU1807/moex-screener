# -*- coding: utf-8 -*-
"""Патч screener_moex: механика алертов EterSync в вкладке скринера.

Запуск из папки проекта (где app.py):
    python patch_app.py
    powershell -File download_plotly.ps1     (один раз, локальный plotly)
    streamlit run app.py
"""
import io, os, shutil, sys

_cwd = os.getcwd()
ROOT = _cwd if os.path.exists(os.path.join(_cwd, "app.py")) else os.path.dirname(os.path.abspath(__file__))
HERE = os.path.dirname(os.path.abspath(__file__))

ADDITION = 'def update_spread_alert_level(alert_id, level):\n    # Смена уровня алерта (drag линии на графике). last_triggered сбрасывается,\n    # чтобы перенесённый алерт мог сработать заново.\n    conn = sqlite3.connect(DB_PATH)\n    try:\n        conn.execute("UPDATE spread_alerts SET level = ?, last_triggered = NULL WHERE id = ?",\n                     (float(level), int(alert_id)))\n        conn.commit()\n        return True\n    except Exception as _e:\n        print(f"[DB] update_spread_alert_level({alert_id}): {_e}")\n        return False\n    finally:\n        conn.close()'


def patch_file(path, replacements, marker=None, addition=None):
    with io.open(path, encoding="utf-8") as f:
        src = f.read()
    for old, new in replacements:
        if old not in src:
            print(f"[FAIL] фрагмент не найден в {os.path.basename(path)}:\n{old[:120]}...")
            return False
        src = src.replace(old, new, 1)
    if marker and addition and marker not in src:
        src = src.rstrip() + "\n\n\n" + addition + "\n"
    with io.open(path, "w", encoding="utf-8") as f:
        f.write(src)
    print(f"[OK] {os.path.basename(path)}")
    return True


ok = True

# ---------- 1. moex_data.py ----------
moex = os.path.join(ROOT, "moex_data.py")
if os.path.exists(moex):
    ok &= patch_file(moex, [], marker="def update_spread_alert_level", addition=ADDITION)
else:
    print("[FAIL] moex_data.py не найден"); ok = False

# ---------- 2. app.py ----------
app = os.path.join(ROOT, "app.py")
REPL = [
    ("    add_spread_alert, deactivate_spread_alert, get_nearest_future,\n",
     "    add_spread_alert, deactivate_spread_alert, get_nearest_future,\n"
     "    update_spread_alert_level,\n"),
    ('def _display_pair_chart(result, alert_threshold, send_tg, send_sys, chart_key="chart", extra_levels=None):',
     'def _display_pair_chart(result, alert_threshold, send_tg, send_sys, chart_key="chart",\n'
     '                        extra_levels=None, alert_items=None):'),
    ("""    # Невидимая сетка-кэтчер: клик/линия дают Y курсора с точностью 0.001
    y_lo, y_hi = float(spread_hist.min()), float(spread_hist.max())
    pad = (y_hi - y_lo) * 0.05 or max(abs(y_hi) * 0.01, 0.001)""",
     """    # Рабочее пространство: ось Y расширена (~15% пустого места сверху/снизу),
    # чтобы алерт ставился кликом ВЫШЕ/НИЖЕ графика, а не по линии спреда.
    # В диапазон включены все уровни алертов - линии за пределами спреда видны.
    comp_broken = st.session_state.get(f"cmp_broken_{chart_key}", False)
    use_component = _HAS_COMPONENT and not comp_broken
    y_lo, y_hi = float(spread_hist.min()), float(spread_hist.max())
    _ws = [float(v) for v in (extra_levels or [])]
    _cv = st.session_state.get(f"custom_alert_{chart_key}")
    if _cv is not None:
        _ws.append(float(_cv))
    if _ws:
        y_lo, y_hi = min(y_lo, min(_ws)), max(y_hi, max(_ws))
    pad = (y_hi - y_lo) * 0.15 or max(abs(y_hi) * 0.02, 0.001)
    fig.update_yaxes(range=[y_lo - pad, y_hi + pad], autorange=False)"""),
    ("""    if alert_level is not None:
        fig.add_shape(type="line", xref="x", yref="y",""",
     """    if alert_level is not None and not use_component:
        fig.add_shape(type="line", xref="x", yref="y","""),
    ("""    if extra_levels:
        for _lv in extra_levels:""",
     """    if extra_levels and not use_component:
        for _lv in extra_levels:"""),
    ("""    use_component = False  # компонент отключён: CDN plotly в этой сети нестабилен, график пропадал
    if use_component:
        ev = _sc_chart(fig, mesh_idx=mesh_curve, key=f"cmp_{chart_key}")
        if isinstance(ev, dict):
            if ev.get('type') == 'error':
                st.session_state[f"cmp_broken_{chart_key}"] = True
                st.rerun()
            elif ev.get('y') is not None:
                y = round(float(ev['y']), 3)
                st.session_state[custom_alert_key] = y
                st.session_state[f"clicked_{chart_key}"] = True  # синхронизация slider/поля
                st.rerun()
    else:""",
     """    if use_component:
        # alert_items: [{'id','level'}] - drag линии обновляет уровень в БД
        ev = _sc_chart(fig,
                       alert_levels=[float(a['level']) for a in (alert_items or [])],
                       alert_ids=[int(a['id']) for a in (alert_items or [])],
                       custom_level=alert_level, height=500, key=f"cmp_{chart_key}")
        if isinstance(ev, dict):
            et = ev.get('type')
            if et == 'error':
                st.session_state[f"cmp_broken_{chart_key}"] = True
                st.rerun()
            elif et == 'click' and ev.get('y') is not None:
                y = round(float(ev['y']), 3)
                st.session_state[custom_alert_key] = y
                st.session_state[f"clicked_{chart_key}"] = True  # синхронизация slider/поля
                st.rerun()
            elif et == 'drag' and ev.get('y') is not None:
                y = round(float(ev['y']), 3)
                if ev.get('kind') == 'alert' and ev.get('alert_id') is not None:
                    update_spread_alert_level(int(ev['alert_id']), y)
                    st.toast(f"🔔 Алерт №{int(ev['alert_id'])} перенесён на {y}")
                else:
                    st.session_state[custom_alert_key] = y
                    st.session_state[f"clicked_{chart_key}"] = True
                st.rerun()
            elif et == 'delete' and ev.get('alert_id') is not None:
                delete_spread_alert(int(ev['alert_id']))
                st.toast(f"🔕 Алерт №{int(ev['alert_id'])} удалён (dblclick)")
                st.rerun()
            elif et == 'delete_custom':
                st.session_state.pop(custom_alert_key, None)
                _wid = chart_key.replace("wl_chart_", "")
                st.session_state.pop(f"wl_drag_{_wid}", None)
                st.session_state.pop(f"wl_lvl_{_wid}", None)
                st.rerun()
    else:"""),
    ("""                    _display_pair_chart(res_wl, alert_threshold_wl, enable_telegram, enable_system, chart_key=ck,
                                        extra_levels=[a['level'] for a in alerts] if alerts else None)""",
     """                    _display_pair_chart(res_wl, alert_threshold_wl, enable_telegram, enable_system, chart_key=ck,
                                        extra_levels=[a['level'] for a in alerts] if alerts else None,
                                        alert_items=alerts)"""),
]
if os.path.exists(app):
    ok &= patch_file(app, REPL)
else:
    print("[FAIL] app.py не найден"); ok = False

# ---------- 3. spread_chart/ ----------
dst = os.path.join(ROOT, "spread_chart")
if os.path.isdir(os.path.join(HERE, "spread_chart")):
    shutil.copytree(os.path.join(HERE, "spread_chart"), dst, dirs_exist_ok=True)
    print("[OK] spread_chart/ скопирован")

print()
if ok:
    print("Патч применён. Дальше:")
    print("  1) powershell -File download_plotly.ps1   (один раз - локальный plotly.min.js)")
    print("  2) streamlit run app.py")
else:
    print("Патч НЕ применён полностью - проверь, что файлы совпадают с ожидаемыми.")
    sys.exit(1)
