"""Графики профиля маршрута (Plotly)."""
import plotly.graph_objects as go

_LAYOUT = dict(
    hovermode="x unified",
    height=300,
    margin=dict(l=18, r=18, t=48, b=38),
    uirevision=True,
    dragmode="pan",
    legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
)
_LINE = dict(width=2)


def _line(profile, column, label, y_format=".2f"):
    return go.Scatter(
        x=profile["dist_km"],
        y=profile[column],
        mode="lines",
        name=label,
        line=dict(_LINE, shape="vh"),
        hovertemplate=f"%{{x:.2f}} км<br>%{{y:{y_format}}}<extra></extra>",
    )


def _chart(profile, traces, title, y_title):
    figure = go.Figure(traces)
    figure.update_layout(title=title, **_LAYOUT)
    figure.update_xaxes(title_text="Расстояние, км", range=[0, float(profile["dist_km"].iloc[-1])])
    figure.update_yaxes(title_text=y_title)
    return figure


def speed_chart(profile):
    traces = [
        _line(profile, "speed", "Расчётная скорость", y_format=".0f"),
    ]
    return _chart(profile, traces, "Профиль скорости", "км/ч")


def fuel_chart(profile):
    return _chart(
        profile,
        [_line(profile, "fuel", "Расход", y_format=".2f")],
        "Расход топлива по участкам",
        "л/100 км",
    )
