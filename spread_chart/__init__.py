# spread_chart — кастомный Streamlit-компонент для графика спреда.
# Возможности, которых нет у st.plotly_chart:
#   - колесо мыши над осью X -> зум только по X, над осью Y -> только по Y
#   - линия алерта перетаскивается мышью прямо на графике
#   - клик возвращает Y курсора (через невидимую сетку mesh_index)
# Возвращает None или {'type': 'click'|'drag', 'y': float} / {'type': 'error'}.
import os
import streamlit as st
import streamlit.components.v1 as components

_FRONTEND = os.path.join(os.path.dirname(os.path.abspath(__file__)), "frontend")


@st.cache_resource
def _component():
    idx = os.path.join(_FRONTEND, "index.html")
    if not os.path.exists(idx) or os.path.getsize(idx) < 500:
        # битый/пустой frontend — сразу None, чтобы приложение ушло в нативный фолбэк
        return None
    return components.declare_component("spread_chart", path=_FRONTEND)


def spread_chart(fig, alert_levels=None, alert_ids=None, key=None):
    """Компонент графика: drag-линии алертов, dblclick-удаление, click=уровень.
    Возвращает {'type': 'click'|'drag'|'delete'|'error', ...}."""
    try:
        func = _component()
        if func is None:
            return {"type": "error"}
        return func(fig=fig.to_json(),
                    alert_levels=list(alert_levels or []),
                    alert_ids=list(alert_ids or []),
                    key=key, default=None)
    except Exception:
        return {"type": "error"}
