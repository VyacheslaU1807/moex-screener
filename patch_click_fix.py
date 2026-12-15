# -*- coding: utf-8 -*-
"""Фикс нативного фолбэка: клик вне сетки-кэтчера больше не прыгает
на последнюю точку графика. Принимаем только точки невидимой сетки,
Y берём напрямую из события (p['y'] = Y курсора).

Запуск из папки проекта:  python patch_click_fix.py
"""
import io, os

ROOT = os.getcwd() if os.path.exists("app.py") else os.path.dirname(os.path.abspath(__file__))
path = os.path.join(ROOT, "app.py")

OLD = """        if event.selection and event.selection.points:
            pts = event.selection.points
            mesh_pts = [p for p in pts if p.get('curve_number') == mesh_curve]
            if mesh_pts:
                clicked_y = float(mesh_y[mesh_pts[0]['point_number']])
            elif pts[0].get('curve_number') == mesh_curve + 1:
                clicked_y = float(result['current_spread'])
            else:
                clicked_y = float(spread_hist.iloc[pts[0]['point_number']])
            st.session_state[custom_alert_key] = round(clicked_y, 3)
            st.session_state[f"clicked_{chart_key}"] = True
            st.success(f"✅ Уровень установлен: **{round(clicked_y, 3)}** — подтвердите кнопкой «💾 Сохранить алерт» ниже")"""

NEW = """        if event.selection and event.selection.points:
            pts = event.selection.points
            mesh_pts = [p for p in pts if p.get('curve_number') == mesh_curve]
            if mesh_pts:
                # Y точки невидимой сетки = Y курсора (клик в любой точке области)
                clicked_y = round(float(mesh_pts[0]['y']), 3)
                st.session_state[custom_alert_key] = clicked_y
                st.session_state[f"clicked_{chart_key}"] = True
                st.success(f"✅ Уровень установлен: **{clicked_y}** — подтвердите кнопкой «💾 Сохранить алерт» ниже")
            # клик мимо сетки (по линии/маркеру) — игнорируем, алерт НЕ создаётся"""

with io.open(path, encoding="utf-8") as f:
    src = f.read()
if OLD not in src:
    print("[FAIL] фрагмент не найден — app.py уже патчен или версия другая")
    raise SystemExit(1)
src = src.replace(OLD, NEW, 1)
with io.open(path, "w", encoding="utf-8") as f:
    f.write(src)
print("[OK] app.py — нативный фолбэк больше не прыгает на последнюю точку")
