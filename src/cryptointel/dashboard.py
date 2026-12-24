"""
Read-only dashboard for the paper account. Start it with `cryptointel-dashboard`.

It opens the same database as the MCP server, so both always show the same account.
"""

import asyncio
import subprocess
import sys

from cryptointel.app import App
from cryptointel.errors import CryptoIntelError

REFRESH = "15s"
LINE = {"light": "#257de0", "dark": "#338ced"}


async def collect() -> dict:
    app = App()
    try:
        report = await app.broker.portfolio()
        try:
            records = await app.analyst.track_record()
        except CryptoIntelError:
            records = []
        return {
            "report": report, "curve": app.ledger.equity_curve(), "orders": [dict(o) for o in app.ledger.orders(50)],
            "rules": app.alerts.rules(), "events": app.alerts.events(unread_only=False, mark_read=False),
            "records": records,
        }  # fmt: skip
    finally:
        await app.close()


def render() -> None:
    import altair as alt
    import pandas as pd
    import streamlit as st

    st.set_page_config(page_title="CryptoIntel", page_icon=":material/monitoring:", layout="wide")
    st.title("CryptoIntel paper account")

    def money(value: float | None, sign: bool = False) -> str:
        if value is None:
            return "Unavailable"
        return f"{'-' if value < 0 else '+' if sign and value > 0 else ''}${abs(value):,.2f}"

    @st.fragment(run_every=REFRESH)
    def body() -> None:
        data = asyncio.run(collect())
        r = data["report"]
        if r.trading_halted:
            st.warning("Buying is halted.", icon=":material/block:")
        if r.equity_usd is None:
            st.warning(
                "A holding has no live price, so the account cannot be valued right now.", icon=":material/warning:"
            )

        tiles = st.columns(5)
        tiles[0].metric("Equity", money(r.equity_usd))
        tiles[1].metric(
            "Total P&L",
            money(r.total_pnl_usd, True),
            None if r.total_return_pct is None else f"{r.total_return_pct:+.2f}%",
        )
        tiles[2].metric("Today", money(r.today_pnl_usd, True))
        tiles[3].metric("Cash", money(r.cash_usd))
        tiles[4].metric("Fees paid", money(r.fees_paid_usd))

        st.subheader("Equity over time")
        curve = pd.DataFrame(data["curve"], columns=["Time", "Equity"])
        if len(curve) < 2:
            st.caption("The curve appears after the account has been valued a few times.")
        else:
            hover = alt.selection_point(nearest=True, on="pointerover", fields=["Time"], empty=False)
            base = alt.Chart(curve).encode(
                x=alt.X("Time:T", title=None, axis=alt.Axis(grid=False)),
                y=alt.Y(
                    "Equity:Q", title=None, scale=alt.Scale(zero=False), axis=alt.Axis(format="$,.0f", tickCount=5)
                ),
                tooltip=[alt.Tooltip("Time:T", format="%d %b %Y %H:%M"), alt.Tooltip("Equity:Q", format="$,.2f")],
            )
            color = LINE["dark" if st.context.theme.type == "dark" else "light"]
            points = base.mark_point(size=90, filled=True, color=color).encode(
                opacity=alt.condition(hover, alt.value(1), alt.value(0))
            )
            st.altair_chart(base.mark_line(strokeWidth=2, color=color) + points.add_params(hover))

        holdings, orders, alerts, signals = st.tabs(["Holdings", "Orders", "Alerts", "Signal track record"])

        def table(rows: list[dict], empty: str) -> None:
            if rows:
                frame = pd.DataFrame(rows).rename(
                    columns=lambda c: (
                        c.replace("_", " ")
                        .capitalize()
                        .replace(" usd", " (USD)")
                        .replace("pnl", "P&L")
                        .replace(" pct", " (%)")
                    )
                )
                st.dataframe(frame, hide_index=True)
            else:
                st.caption(empty)

        with holdings:
            table([h.model_dump() for h in r.holdings], "No positions.")
        with orders:
            table([{k: float(v) if k in ("requested", "filled", "average_price", "fee", "realized_pnl") and v is not None else v
                    for k, v in o.items()} for o in data["orders"]], "No orders yet.")  # fmt: skip
        with alerts:
            st.caption("Alerts are checked while the MCP server runs, or on a schedule if you set one up.")
            table([a.model_dump(include={"pair", "condition", "threshold", "last_fired_at", "last_error"}) for a in data["rules"]],
                  "No active alerts.")  # fmt: skip
            table([e.model_dump(include={"time", "message", "read"}) for e in data["events"]], "Nothing has fired.")
        with signals:
            table([t.model_dump() for t in data["records"]], "No signals have been logged yet.")

    body()


def main() -> None:
    try:
        import streamlit  # noqa: F401
    except ImportError:
        sys.exit("The dashboard needs its extra: install cryptointel[dashboard].")
    sys.exit(subprocess.call([sys.executable, "-m", "streamlit", "run", __file__, *sys.argv[1:]]))


if __name__ == "__main__":
    render()
