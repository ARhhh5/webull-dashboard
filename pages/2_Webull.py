import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.express as px
import streamlit as st

from core import db_manager, theme
from core.theme import money, pct
from core.webull_data import (compare_sync_positions, fx_from_metrics, get_dividend_history, get_order_history,
                              get_portfolio, sync_from_webull)

BANGKOK = ZoneInfo("Asia/Bangkok")


def _age(ts):
    minutes = int((datetime.now(timezone.utc) - ts).total_seconds() // 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} min ago"
    if minutes < 48 * 60:
        return f"{minutes // 60} h ago"
    return f"{minutes // 1440} days ago"


def _sync_error(exc):
    # Missing secrets surface as KeyError or Streamlit's secrets-not-found error.
    if isinstance(exc, KeyError) or "Secret" in type(exc).__name__:
        return "Webull credentials not found. Add `[Webull]` AppKey / AppSecret / AccessToken / AccountId to secrets."
    return f"{type(exc).__name__}: {str(exc)[:300]}"


# Page load reads the SQLite cache only; the Webull SDK runs solely from the Sync button below.
data = get_portfolio()
df, m = data["positions"], data["metrics"]
last_synced = data.get("last_synced")

# ---- Header ----
c_title, c_sync = st.columns([3.2, 1.4], vertical_alignment="center")
with c_title:
    if last_synced:
        stale = datetime.now(timezone.utc) - last_synced > pd.Timedelta(days=1)
        status = theme.status_pill("CACHED · SQLite", "#facc15" if stale else "#22c55e")
        sub = (f"{status}&nbsp; Account {data['account_id']} · Last synced "
               f"{last_synced.astimezone(BANGKOK):%Y-%m-%d %H:%M} (Bangkok) · {_age(last_synced)}")
    else:
        sub = f"{theme.status_pill('DEMO DATA', '#facc15')}&nbsp; Never synced · showing sample data"
    theme.page_header("📈 Webull Portfolio", sub)
with c_sync:
    sync_clicked = st.button("🔄 Sync Live Data from Webull", type="primary", width="stretch", key="webull_sync",
                             help="Fetch the latest data from Webull. You may need to approve on the Webull app.")

if sync_clicked:
    result, error = None, None
    with st.spinner("Connecting to Webull and waiting for approval..."):
        try:
            result = sync_from_webull()
        except Exception as exc:  # credentials, 2FA timeout, network or API errors
            error = _sync_error(exc)
    if result:
        st.session_state["webull_sync_result"] = result
        st.rerun()
    try:
        db_manager.log_sync_failure(error, account_id=None if data["is_mock"] else data["account_id"])
    except Exception:
        pass
    st.error(f"Sync failed: {error}" + (" · Previously synced data is kept." if last_synced else ""), icon="⚠️")

sync_result = st.session_state.pop("webull_sync_result", None)
sync_log = db_manager.get_sync_log(limit=200)
ok_syncs = sync_log[sync_log["status"] == "SUCCESS"].reset_index(drop=True) if not sync_log.empty else sync_log
if sync_result:
    orders_note = "" if sync_result["orders"] is None else f", {sync_result['orders']} orders"
    delta_note = ""
    if len(ok_syncs) >= 2:
        cur_t, prev_t = float(ok_syncs.iloc[0]["total_value"]), float(ok_syncs.iloc[1]["total_value"])
        diff_t = cur_t - prev_t
        pct_t = pct(diff_t / prev_t * 100) if prev_t else "—"
        delta_note = f" Total Value: {money(cur_t)} ({money(diff_t, signed=True)} / {pct_t} vs previous sync)"
    st.success(f"Synced {sync_result['positions']} positions{orders_note} from Webull.{delta_note}", icon="✅")
    for warning in sync_result["warnings"]:
        if warning not in (m.get("warnings") or []):  # snapshot warnings are shown below
            st.warning(warning)

if data["is_mock"]:
    st.info("No Webull data saved yet: the figures below are sample data. Press **🔄 Sync Live Data from Webull** "
            "to fetch your account, then approve the request in the Webull app.", icon="🧪")

# Currency audit trail: everything below is USD; show how it got there and anything unverified.
for warning in m.get("warnings") or []:
    st.warning(warning, icon="⚠️")
if not data["is_mock"]:
    snapshot_fx = fx_from_metrics(m)
    parts = [f"Base currency **{m.get('base_currency') or 'USD'}**",
             f"Webull account currency **{m.get('account_currency') or 'not reported'}**",
             f"Cash: {m.get('cash_detail') or '—'}"]
    parts.append(f"FX: {snapshot_fx.label(BANGKOK)}" if snapshot_fx else "FX: not needed (all amounts in USD)")
    st.caption(" · ".join(parts))

st.write("")

tab_overview, tab_positions, tab_history, tab_div, tab_sync = st.tabs([
    "📊 Dashboard Overview", "📈 Position Performance", "📝 Trade History", "💰 Dividends", "🕒 Sync History",
])

with tab_overview:
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Total Account Value", money(m["total_value"]), f"{m['positions']} positions", delta_color="off",
              delta_arrow="off")
    k2.metric("Day PnL", money(m["day_pnl"], signed=True), pct(m["day_pnl_pct"]) if m["day_pnl"] is not None else None)
    k3.metric("Open PnL", money(m["open_pnl"], signed=True), pct(m["open_pnl_pct"]))
    if m["cash"] is None:
        k4.metric("Cash Balance", "—", "Unverified · excluded from total", delta_color="off", delta_arrow="off")
    else:
        cash_share = m["cash"] / m["total_value"] * 100 if m["total_value"] else 0.0
        k4.metric("Cash Balance", money(m["cash"]), f"{cash_share:.1f}% of account", delta_color="off",
                  delta_arrow="off")

    st.write("")
    if df.empty:
        st.info("No open positions in this Webull account.")
    else:
        with theme.card("alloc", "Portfolio Allocation", "Market value by symbol"):
            alloc = df[["Symbol", "Market Value"]].copy()
            if len(alloc) > 10:  # fold the long tail so the donut stays readable
                tail = alloc.iloc[10:]["Market Value"].sum()
                alloc = pd.concat([alloc.iloc[:10], pd.DataFrame([{"Symbol": "Others", "Market Value": tail}])])
            fig = px.pie(alloc, names="Symbol", values="Market Value", hole=0.62,
                         color_discrete_sequence=theme.PALETTE)
            fig.update_traces(textposition="inside", textinfo="percent+label", sort=False,
                              marker=dict(line=dict(color="#131722", width=2)),
                              hovertemplate="<b>%{label}</b><br>$%{value:,.2f}<br>%{percent}<extra></extra>")
            theme.style_fig(fig, 380).update_layout(
                showlegend=False,
                annotations=[dict(text=f"<b>{money(m['market_value'])}</b><br>"
                                       "<span style='font-size:11px'>market value</span>",
                                  x=0.5, y=0.5, showarrow=False, font=dict(size=16, color="#f8fafc"))])
            st.plotly_chart(fig, width="stretch", theme=None, config=theme.PLOTLY_CONFIG)


with tab_positions:
    if df.empty:
        st.info("No open positions in this Webull account.")
    else:
        with theme.card("table", "Current Holdings", "Daily price comparison versus previous trading close (not calendar yesterday); USD per share"):
            table = df[["Symbol", "Quantity", "Avg Cost", "Last Price", "Day PnL", "Day Change %",
                        "Open PnL", "Open PnL %"]].rename(columns={
                            "Avg Cost": "Average Cost", "Last Price": "Current Price", "Day Change %": "Day PnL %"})
            # Day PnL is for the holding; divide by shares for the per-share price move.
            table["Price Change (USD)"] = df["Day PnL"] / df["Quantity"].where(df["Quantity"] > 0)
            table["Previous Close"] = table["Current Price"] - table["Price Change (USD)"]
            table["Price Change (%)"] = df["Day Change %"]
            table = table[[*table.columns[:8], "Previous Close", "Price Change (USD)", "Price Change (%)"]]
            st.dataframe(
                table.style.map(theme.pnl_color, subset=["Day PnL", "Day PnL %", "Open PnL", "Open PnL %",
                                                         "Price Change (USD)", "Price Change (%)"]),
                hide_index=True, width="stretch", column_config={
                    "Quantity": st.column_config.NumberColumn(format="%.4f"),
                    "Average Cost": st.column_config.NumberColumn(format="$%.2f"),
                    "Current Price": st.column_config.NumberColumn(format="$%.2f"),
                    "Day PnL": st.column_config.NumberColumn(format="dollar"),
                    "Day PnL %": st.column_config.NumberColumn(format="%+.2f%%"),
                    "Open PnL": st.column_config.NumberColumn(format="dollar"),
                    "Open PnL %": st.column_config.NumberColumn(format="%+.2f%%"),
                    "Previous Close": st.column_config.NumberColumn(format="$%.2f"),
                    "Price Change (USD)": st.column_config.NumberColumn(
                        format="$%+.2f", help="Current price minus previous trading close, per share (USD)."),
                    "Price Change (%)": st.column_config.NumberColumn(
                        format="%+.2f%%", help="Price change versus previous trading close."),
                })

        with theme.card("pnl", "Open PnL by Position", "Unrealized gain / loss per symbol"):
            pnl = df.sort_values("Open PnL")
            pnl = pnl.assign(Result=["Gain" if v >= 0 else "Loss" for v in pnl["Open PnL"]])
            fig = px.bar(pnl, x="Open PnL", y="Symbol", orientation="h", color="Result",
                         color_discrete_map={"Gain": theme.UP, "Loss": theme.DOWN},
                         custom_data=["Open PnL %", "Market Value"])
            fig.update_traces(hovertemplate="<b>%{y}</b><br>Open PnL $%{x:,.2f} (%{customdata[0]:+.2f}%)"
                                            "<br>Value $%{customdata[1]:,.2f}<extra></extra>")
            theme.style_fig(fig, 380).update_layout(showlegend=False, bargap=0.25)
            fig.update_xaxes(tickformat="$,.0f", title=None)
            fig.update_yaxes(title=None, categoryorder="array", categoryarray=list(pnl["Symbol"]))
            st.plotly_chart(fig, width="stretch", theme=None, config=theme.PLOTLY_CONFIG)


        best, worst = df.loc[df["Open PnL %"].idxmax()], df.loc[df["Open PnL %"].idxmin()]
        winners = int((df["Open PnL"] > 0).sum())
        p1, p2, p3, p4 = st.columns(4)
        p1.metric("🏆 Best Position", best["Symbol"], pct(best["Open PnL %"]))
        p2.metric("📉 Worst Position", worst["Symbol"], pct(worst["Open PnL %"]))
        p3.metric("Win Rate (open)", f"{winners / len(df) * 100:.0f}%", f"{winners} of {len(df)} in profit",
                  delta_color="off", delta_arrow="off")
        top = df.loc[df["Weight %"].idxmax()]
        p4.metric("Largest Weight", top["Symbol"], f"{top['Weight %']:.1f}% of portfolio",
                  delta_color="off", delta_arrow="off")
        st.write("")

        col_ret, col_day = st.columns(2)
        with col_ret, theme.card("ret", "Return % by Position", "Open PnL relative to cost basis"):
            ret = df.sort_values("Open PnL %")
            fig = px.bar(ret, x="Symbol", y="Open PnL %",
                         color=ret["Open PnL %"] >= 0, color_discrete_map={True: theme.UP, False: theme.DOWN})
            fig.update_traces(hovertemplate="<b>%{x}</b><br>%{y:+.2f}%<extra></extra>")
            theme.style_fig(fig, 320).update_layout(showlegend=False, bargap=0.3)
            fig.update_yaxes(ticksuffix="%", title=None)
            fig.update_xaxes(title=None)
            st.plotly_chart(fig, width="stretch", theme=None, config=theme.PLOTLY_CONFIG)
        with col_day, theme.card("day", "Today's Movers", "Day change % from Webull market data"):
            if df["Day Change %"].notna().any():
                day = df.dropna(subset=["Day Change %"]).sort_values("Day Change %")
                fig = px.bar(day, x="Day Change %", y="Symbol", orientation="h",
                             color=day["Day Change %"] >= 0,
                             color_discrete_map={True: theme.UP, False: theme.DOWN}, custom_data=["Day PnL"])
                fig.update_traces(hovertemplate="<b>%{y}</b><br>%{x:+.2f}% · $%{customdata[0]:+,.2f}<extra></extra>")
                theme.style_fig(fig, 320).update_layout(showlegend=False, bargap=0.3)
                fig.update_xaxes(ticksuffix="%", title=None)
                fig.update_yaxes(title=None, categoryorder="array", categoryarray=list(day["Symbol"]))
                st.plotly_chart(fig, width="stretch", theme=None, config=theme.PLOTLY_CONFIG)
            else:
                st.caption("Day change requires Webull market-data permission.")


with tab_history:
    hist = get_order_history()
    orders = hist["orders"]
    if hist["is_mock"]:
        st.info("🧪 DEMO Trade History: never synced, so the orders below are sample data.")
    with theme.card("orders", "Trade History · last 6 months",
                    "Saved at the last Webull sync · dates in Asia/Bangkok"):
        st.caption("Quantity is the requested order size. Price is the executed price; unfilled orders show —.")
        if orders.empty:
            st.info("No orders in the last 6 months.")
        else:
            history = orders[["Symbol", "Side", "Quantity", "Filled Price", "Time"]].copy()
            history["Side"] = history["Side"].str.title()
            history["Filled Price"] = history["Filled Price"].where(orders["Filled Qty"] > 0)
            history["Time"] = history["Time"].dt.tz_convert("Asia/Bangkok").dt.strftime("%Y-%m-%d %H:%M")
            history = history.rename(columns={"Filled Price": "Price", "Time": "Date"})
            st.dataframe(history, hide_index=True, width="stretch", column_config={
                "Quantity": st.column_config.NumberColumn(format="%.4f"),
                "Price": st.column_config.NumberColumn(format="$%.2f"),
            })

# ============ Dividends ============
with tab_div:
    st.caption("Webull TH OpenAPI has no dividend/cash-activity endpoint (US region only), so income is "
               "**estimated** from Yahoo Finance dividend history × your current shares.")
    if df.empty:
        st.info("No positions to estimate dividends for.")
    else:
        # Yahoo dividends are per share in the listing currency; prices here are USD, so only USD-listed
        # holdings give a meaningful yield.
        div_df = df[df["Currency"] == "USD"]
        skipped = len(df) - len(div_df)
        if skipped:
            st.caption(f"{skipped} non-USD holding(s) are excluded from the dividend estimate.")
        divs = get_dividend_history(tuple(div_df["Symbol"]))
        shares = div_df.set_index("Symbol")["Quantity"]
        price = div_df.set_index("Symbol")["Last Price"]
        cutoff = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=365)
        last12 = divs[divs["Date"] >= cutoff].groupby("Symbol")["Dividend"].sum() if not divs.empty else pd.Series()
        income = pd.DataFrame({
            "Symbol": div_df["Symbol"], "Shares": div_df["Quantity"].values,
            "Dividend / Share (TTM)": div_df["Symbol"].map(last12).fillna(0.0).values,
        })
        income["Est. Annual Income"] = income["Shares"] * income["Dividend / Share (TTM)"]
        income["Yield %"] = income["Dividend / Share (TTM)"] / income["Symbol"].map(price) * 100
        income["Yield on Cost %"] = income["Dividend / Share (TTM)"] / income["Symbol"].map(
            div_df.set_index("Symbol")["Avg Cost"]) * 100
        payers = income[income["Est. Annual Income"] > 0].sort_values("Est. Annual Income", ascending=False)

        annual = payers["Est. Annual Income"].sum()
        d1, d2, d3, d4 = st.columns(4)
        d1.metric("Est. Annual Income", money(annual), f"{money(annual / 12)} / month", delta_color="off",
                  delta_arrow="off")
        div_mv = float(div_df["Market Value"].sum())
        d2.metric("Portfolio Yield", f"{annual / div_mv * 100:.2f}%" if div_mv else "—")
        d3.metric("Dividend Payers", f"{len(payers)} / {len(div_df)}")
        d4.metric("Top Payer", payers.iloc[0]["Symbol"] if not payers.empty else "—",
                  money(payers.iloc[0]["Est. Annual Income"]) if not payers.empty else None,
                  delta_color="off", delta_arrow="off")
        st.write("")

        if payers.empty:
            st.info("None of the current holdings paid a dividend in the last 12 months.")
        else:
            col_bar, col_cal = st.columns([1, 1.3])
            with col_bar, theme.card("div-income", "Income by Holding", "Estimated annual, USD"):
                fig = px.bar(payers.sort_values("Est. Annual Income"), x="Est. Annual Income", y="Symbol",
                             orientation="h", color_discrete_sequence=["#facc15"], custom_data=["Yield %"])
                fig.update_traces(hovertemplate="<b>%{y}</b><br>$%{x:,.2f} / yr · yield %{customdata[0]:.2f}%"
                                                "<extra></extra>")
                theme.style_fig(fig, 320).update_layout(bargap=0.3)
                fig.update_xaxes(tickformat="$,.0f", title=None)
                fig.update_yaxes(title=None)
                st.plotly_chart(fig, width="stretch", theme=None, config=theme.PLOTLY_CONFIG)
            with col_cal, theme.card("div-cal", "Dividend Payments · last 12 months",
                                     "Ex-dividend events × current shares"):
                events = divs[(divs["Date"] >= cutoff) & divs["Symbol"].isin(payers["Symbol"])].copy()
                events["Amount"] = events["Dividend"] * events["Symbol"].map(shares)
                events["Month"] = events["Date"].dt.tz_convert(None).dt.to_period("M").dt.to_timestamp()
                cal = events.groupby(["Month", "Symbol"], as_index=False)["Amount"].sum()
                fig = px.bar(cal, x="Month", y="Amount", color="Symbol", color_discrete_sequence=theme.PALETTE)
                fig.update_traces(hovertemplate="%{x|%b %Y}<br>$%{y:,.2f}<extra></extra>")
                theme.style_fig(fig, 320).update_layout(legend=dict(orientation="h", y=1.12, x=0, title=None))
                fig.update_yaxes(tickformat="$,.0f", title=None)
                fig.update_xaxes(title=None, dtick="M1", tickformat="%b")
                st.plotly_chart(fig, width="stretch", theme=None, config=theme.PLOTLY_CONFIG)

            with theme.card("div-table", "Dividend Details", "Per holding, trailing 12 months"):
                st.dataframe(payers, hide_index=True, width="stretch", column_config={
                    "Shares": st.column_config.NumberColumn(format="%.4f"),
                    "Dividend / Share (TTM)": st.column_config.NumberColumn(format="$%.4f"),
                    "Est. Annual Income": st.column_config.NumberColumn(format="dollar"),
                    "Yield %": st.column_config.NumberColumn(format="%.2f%%"),
                    "Yield on Cost %": st.column_config.NumberColumn(format="%.2f%%"),
                })

# ============ Sync History ============
def _sync_notes(row):
    if row["status"] == "FAILED":
        return row.get("error") or "Sync failed"
    raw = row.get("warnings")
    if not raw:
        return "OK"
    try:
        items = json.loads(raw) if isinstance(raw, str) else list(raw)
    except (TypeError, ValueError):
        return str(raw)
    return "; ".join(items) if items else "OK"


def _elapsed_label(before_ts, after_ts):
    if pd.isna(before_ts) or pd.isna(after_ts):
        return ""
    secs = max(0, int((after_ts - before_ts).total_seconds()))
    days, rem = divmod(secs, 86400)
    hours = rem // 3600
    if days >= 1:
        return f"{days}d {hours}h" if hours else f"{days}d"
    mins = (rem % 3600) // 60
    return f"{hours}h {mins}m" if hours else f"{mins}m"


with tab_sync:
    if sync_log.empty:
        st.info("No sync history recorded yet. Every time you press **🔄 Sync Live Data from Webull**, a "
                "timestamped snapshot of your account totals, FX rate, and positions is saved here.")
    else:
        log_df = sync_log.copy()
        ts = pd.to_datetime(log_df["synced_at"], errors="coerce", utc=True)
        ts_bkk = ts.dt.tz_convert(BANGKOK)
        log_df["_ts"] = ts
        log_df["Synced At (Bangkok)"] = ts_bkk.dt.strftime("%Y-%m-%d %H:%M:%S")
        log_df["Short Label"] = ts_bkk.dt.strftime("%d %b %H:%M")
        log_df["Cash"] = pd.to_numeric(log_df["cash"], errors="coerce").where(
            log_df["cash_status"] != "unverified")
        log_df["FX (USD/THB)"] = [
            f"{float(r):,.2f}" + (" (est.)" if est else "") if pd.notna(r) else "—"
            for r, est in zip(log_df["fx_rate"], log_df["fx_estimated"])
        ]
        log_df["Notes"] = [_sync_notes(r) for _, r in log_df.iterrows()]

        # Compute change vs the previous successful sync for each SUCCESS row (log_df is newest-first).
        delta_val, delta_pct = pd.Series(float("nan"), index=log_df.index), pd.Series(float("nan"), index=log_df.index)
        ok_indices = list(log_df.index[log_df["status"] == "SUCCESS"])
        for pos_i, idx in enumerate(ok_indices[:-1]):
            prev_idx = ok_indices[pos_i + 1]
            cur_v = pd.to_numeric(log_df.loc[idx, "total_value"], errors="coerce")
            prv_v = pd.to_numeric(log_df.loc[prev_idx, "total_value"], errors="coerce")
            if pd.notna(cur_v) and pd.notna(prv_v):
                diff_v = float(cur_v) - float(prv_v)
                delta_val.loc[idx] = diff_v
                if prv_v:
                    delta_pct.loc[idx] = diff_v / float(prv_v) * 100
        log_df["Change ($)"] = delta_val
        log_df["Change (%)"] = delta_pct
        ok_log = log_df[log_df["status"] == "SUCCESS"].reset_index(drop=True)

        s1, s2, s3 = st.columns(3)
        failed_count = int((log_df["status"] != "SUCCESS").sum())
        s1.metric("Recorded Syncs", len(log_df), f"{len(ok_log)} succeeded · {failed_count} failed",
                  delta_color="off", delta_arrow="off")
        latest = log_df.iloc[0]
        latest_short = ts_bkk.iloc[0].strftime("%d %b %H:%M") if pd.notna(ts_bkk.iloc[0]) else "—"
        latest_sub = latest["status"] + (f" · {int(latest['positions'])} positions"
                                         if pd.notna(latest["positions"]) else "")
        s2.metric("Latest Sync", latest_short, latest_sub,
                  delta_color="off", delta_arrow="off")
        if len(ok_log) >= 2:
            cur_val, prev_val = float(ok_log.iloc[0]["total_value"]), float(ok_log.iloc[1]["total_value"])
            diff = cur_val - prev_val
            gap = _elapsed_label(ok_log.iloc[1]["_ts"], ok_log.iloc[0]["_ts"])
            sub_pct = pct(diff / prev_val * 100 if prev_val else 0.0) + (f" ({gap})" if gap else "")
            s3.metric("Change vs Previous Sync", money(diff, signed=True), sub_pct)
        else:
            s3.metric("Change vs Previous Sync", "—", "Need 2+ successful syncs",
                      delta_color="off", delta_arrow="off")
        st.write("")

        if len(ok_log) >= 2:
            with theme.card("sync-trend", "Account Value Over Syncs", "USD base · oldest to newest"):
                trend = ok_log.iloc[::-1].copy()
                fig = px.line(trend, x="Synced At (Bangkok)", y=["total_value", "market_value"], markers=True,
                              color_discrete_sequence=["#38bdf8", "#facc15"])
                fig.for_each_trace(lambda t: t.update(
                    name={"total_value": "Total Account Value", "market_value": "Market Value"}.get(t.name, t.name)))
                theme.style_fig(fig, 300).update_layout(legend=dict(orientation="h", y=1.12, x=0, title=None))
                fig.update_yaxes(tickformat="$,.0f", title=None)
                fig.update_xaxes(title=None)
                st.plotly_chart(fig, width="stretch", theme=None, config=theme.PLOTLY_CONFIG)

            with theme.card("sync-compare", "Compare Two Syncs",
                            "Pick any two sync timestamps (e.g. today vs 5 or 15 days ago) to see what went up or down"):
                sync_options = {
                    int(r["id"]): (f"#{int(r['id'])} · {r['Synced At (Bangkok)']} · "
                                   f"{money(r['total_value'])} ({int(r['positions'] or 0)} pos)")
                    for _, r in ok_log.iterrows()
                }
                option_ids = list(sync_options)
                c_before, c_after = st.columns(2)
                before_id = c_before.selectbox("Baseline (Before)", option_ids, index=1,
                                               format_func=sync_options.get, key="sync_cmp_before")
                after_id = c_after.selectbox("Target (After)", option_ids, index=0,
                                             format_func=sync_options.get, key="sync_cmp_after")
                row_b = ok_log.loc[ok_log["id"] == before_id].iloc[0]
                row_a = ok_log.loc[ok_log["id"] == after_id].iloc[0]
                gap = _elapsed_label(row_b["_ts"], row_a["_ts"])
                if gap:
                    st.caption(f"Elapsed: **{gap}** ({row_b['Short Label']} → {row_a['Short Label']})")

                m1, m2, m3, m4 = st.columns(4)
                tv_b, tv_a = float(row_b["total_value"]), float(row_a["total_value"])
                tv_d = tv_a - tv_b
                m1.metric("Total Value", money(tv_a),
                          f"{money(tv_d, signed=True)} ({pct(tv_d / tv_b * 100 if tv_b else 0.0)})")
                mv_b, mv_a = float(row_b["market_value"]), float(row_a["market_value"])
                mv_d = mv_a - mv_b
                m2.metric("Market Value", money(mv_a),
                          f"{money(mv_d, signed=True)} ({pct(mv_d / mv_b * 100 if mv_b else 0.0)})")
                cb_b, cb_a = row_b["Cash"], row_a["Cash"]
                if pd.notna(cb_b) and pd.notna(cb_a):
                    m3.metric("Cash", money(float(cb_a)), money(float(cb_a) - float(cb_b), signed=True))
                else:
                    m3.metric("Cash", money(float(cb_a)) if pd.notna(cb_a) else "—", "Unverified",
                              delta_color="off", delta_arrow="off")
                op_b, op_a = float(row_b["open_pnl"]), float(row_a["open_pnl"])
                m4.metric("Open PnL", money(op_a, signed=True), money(op_a - op_b, signed=True))

                cmp_df = compare_sync_positions(db_manager.get_sync_positions(before_id),
                                                db_manager.get_sync_positions(after_id))
                if not cmp_df.empty:
                    st.dataframe(
                        cmp_df.style.map(theme.pnl_color, subset=["Change ($)", "Change (%)"]),
                        hide_index=True, width="stretch", height=280, column_config={
                            "Before Value": st.column_config.NumberColumn(format="$%.2f"),
                            "After Value": st.column_config.NumberColumn(format="$%.2f"),
                            "Change ($)": st.column_config.NumberColumn(format="$%+.2f"),
                            "Change (%)": st.column_config.NumberColumn(format="%+.2f%%"),
                            "Before Shares": st.column_config.NumberColumn(format="%.4f"),
                            "After Shares": st.column_config.NumberColumn(format="%.4f"),
                            "Before Price": st.column_config.NumberColumn(format="$%.2f"),
                            "After Price": st.column_config.NumberColumn(format="$%.2f"),
                        })

        with theme.card("sync-log", "Sync History Log",
                        "Recorded automatically every time you press Sync (USD base · Bangkok time)"):
            display_log = pd.DataFrame({
                "ID": pd.to_numeric(log_df["id"], errors="coerce").astype("Int64"),
                "Synced At (Bangkok)": log_df["Synced At (Bangkok)"],
                "Status": log_df["status"],
                "Total Value": pd.to_numeric(log_df["total_value"], errors="coerce"),
                "Change ($)": pd.to_numeric(log_df["Change ($)"], errors="coerce"),
                "Change (%)": pd.to_numeric(log_df["Change (%)"], errors="coerce"),
                "Market Value": pd.to_numeric(log_df["market_value"], errors="coerce"),
                "Cash": log_df["Cash"],
                "Open PnL": pd.to_numeric(log_df["open_pnl"], errors="coerce"),
                "Open PnL %": pd.to_numeric(log_df["open_pnl_pct"], errors="coerce"),
                "Day PnL": pd.to_numeric(log_df["day_pnl"], errors="coerce"),
                "Positions": pd.to_numeric(log_df["positions"], errors="coerce").astype("Int64"),
                "Orders": pd.to_numeric(log_df["orders_count"], errors="coerce").astype("Int64"),
                "FX (USD/THB)": log_df["FX (USD/THB)"],
                "Notes": log_df["Notes"],
            })
            st.dataframe(
                display_log.style.map(theme.pnl_color, subset=["Change ($)", "Change (%)"]),
                hide_index=True, width="stretch", height=300, column_config={
                "Total Value": st.column_config.NumberColumn(format="$%.2f"),
                "Change ($)": st.column_config.NumberColumn(format="$%+.2f"),
                "Change (%)": st.column_config.NumberColumn(format="%+.2f%%"),
                "Market Value": st.column_config.NumberColumn(format="$%.2f"),
                "Cash": st.column_config.NumberColumn(format="$%.2f"),
                "Open PnL": st.column_config.NumberColumn(format="$%+.2f"),
                "Open PnL %": st.column_config.NumberColumn(format="%+.2f%%"),
                "Day PnL": st.column_config.NumberColumn(format="$%+.2f"),
            })

        if len(ok_log) == 1:
            with theme.card("sync-snap", "Positions Snapshot at Selected Sync",
                            "Saved automatically at this sync — press Sync again in a few days to compare changes"):
                snap_labels = {
                    int(r["id"]): (f"#{int(r['id'])} · {r['Synced At (Bangkok)']} · "
                                   f"{money(r['total_value'])} · {int(r['positions'] or 0)} positions")
                    for _, r in ok_log.iterrows()
                }
                selected_sync = st.selectbox("Select sync", list(snap_labels), format_func=snap_labels.get,
                                             key="sync_snap_select")
                snap_pos = db_manager.get_sync_positions(selected_sync)
                if snap_pos.empty:
                    st.caption("No per-position snapshot recorded for this sync.")
                else:
                    snap_view = snap_pos[["symbol", "quantity", "avg_cost", "last_price", "market_value",
                                          "open_pnl", "open_pnl_pct", "weight_pct", "currency"]].rename(columns={
                        "symbol": "Symbol", "quantity": "Quantity", "avg_cost": "Avg Cost",
                        "last_price": "Last Price", "market_value": "Market Value",
                        "open_pnl": "Open PnL", "open_pnl_pct": "Open PnL %",
                        "weight_pct": "Weight %", "currency": "Currency",
                    })
                    st.dataframe(snap_view, hide_index=True, width="stretch", column_config={
                        "Quantity": st.column_config.NumberColumn(format="%.4f"),
                        "Avg Cost": st.column_config.NumberColumn(format="$%.2f"),
                        "Last Price": st.column_config.NumberColumn(format="$%.2f"),
                        "Market Value": st.column_config.NumberColumn(format="$%.2f"),
                        "Open PnL": st.column_config.NumberColumn(format="$%+.2f"),
                        "Open PnL %": st.column_config.NumberColumn(format="%+.2f%%"),
                        "Weight %": st.column_config.NumberColumn(format="%.1f%%"),
                    })
