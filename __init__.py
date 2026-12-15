"""Компонент spread_chart: график спреда с механикой алертов EterSync.

- клик в ЛЮБОЙ точке области (включая пустоту выше/ниже графика) = точный Y
- drag линии алерта прямо на графике -> событие в Python (уровень пишется в БД)
- двойной клик по линии = удаление; по пустому месту = сброс зума
- зум колесом: зона под графиком = X, слева = Y, центр = обе оси
plotly.js грузится ЛОКАЛЬНО (frontend/plotly.min.js), CDN — только фолбэк.
Если index.html битый (<500 байт) — возвращаем {'type': 'error'} и приложение
само переходит на нативный st.plotly_chart (сетка-кэтчер).
"""
import os
import streamlit.components.v1 as components

_FRONTEND = os.path.join(os.path.dirname(os.path.abspath(__file__)), "frontend")
_INDEX = os.path.join(_FRONTEND, "index.html")


def _index_healthy():
    try:
        return os.path.exists(_INDEX) and os.path.getsize(_INDEX) >= 500
    except Exception:
        return False


if _index_healthy():
    _component = components.declare_component("spread_chart", path=_FRONTEND)
else:
    _component = None


def spread_chart(fig, alert_levels=None, alert_ids=None, custom_level=None,
                 height=500, key=None):
    """Рендерит figure, возвращает последнее событие (или None):

    {'type': 'click', 'y': float}                                   — клик по области
    {'type': 'drag', 'kind': 'alert', 'alert_id': int, 'y': float}  — перетащили сохранённый
    {'type': 'drag', 'kind': 'custom', 'y': float}                  — перетащили оранжевый
    {'type': 'delete', 'alert_id': int}                              — dblclick по сохранённому
    {'type': 'delete_custom'}                                       — dblclick по оранжевому
    {'type': 'error'}  — plotly недоступен: использовать нативный chart
    """
    if _component is None:
        return {"type": "error"}
    ev = _component(fig=fig.to_plotly_json(),
                    alert_levels=[float(x) for x in (alert_levels or [])],
                    alert_ids=[int(x) for x in (alert_ids or [])],
                    custom_level=custom_level,
                    height=int(height), key=key, default=None)
    if isinstance(ev, dict) and ev.get("type") == "error":
        return {"type": "error"}
    return ev
