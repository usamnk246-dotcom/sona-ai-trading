import altair as alt
import pandas as pd
import streamlit as st

MARKETS = {"US30 (Dow)": "^DJI", "NASDAQ 100": "^NDX", "Gold futures": "GC=F",
           "Bitcoin": "BTC-USD", "EUR/USD": "EURUSD=X"}
PERIODS = {"5m": "60d", "15m": "60d", "1h": "730d", "1d": "5y"}


def add_indicators(df):
    df = df.copy()
    c = df["Close"]
    df["EMA9"] = c.ewm(span=9, adjust=False).mean()
    df["EMA21"] = c.ewm(span=21, adjust=False).mean()
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    down = (-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    df["RSI"] = 100 * up / (up + down)
    prev = c.shift()
    tr = pd.concat([df["High"] - df["Low"], (df["High"] - prev).abs(),
                    (df["Low"] - prev).abs()], axis=1).max(axis=1)
    df["ATR"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    bull = (df["EMA9"] > df["EMA21"]) & (df["RSI"] > 50)
    bear = (df["EMA9"] < df["EMA21"]) & (df["RSI"] < 50)
    df["SIGNAL"] = 0
    df.loc[bull, "SIGNAL"] = 1
    df.loc[bear, "SIGNAL"] = -1
    return df


STRATEGIES = ["EMA + RSI", "Market structure (BOS)"]


def add_structure(df, n=3):
    """A swing is only known n candles after it forms, so no looking ahead."""
    df = df.copy()
    w = 2 * n + 1
    hi = df["High"].shift(n).where(df["High"].shift(n) == df["High"].rolling(w).max())
    lo = df["Low"].shift(n).where(df["Low"].shift(n) == df["Low"].rolling(w).min())
    df["SwingHigh"], df["SwingLow"] = hi.ffill(), lo.ffill()
    bos = pd.Series(float("nan"), index=df.index)
    bos[df["Close"] > df["SwingHigh"]] = 1
    bos[df["Close"] < df["SwingLow"]] = -1
    df["BOS"] = bos.ffill().fillna(0).astype(int)
    return df


def prepare(df, strategy):
    df = add_structure(add_indicators(df))
    if strategy == STRATEGIES[1]:
        df["SIGNAL"] = df["BOS"]
    return df


def candles(df):
    d = df.tail(60).rename_axis("Time").reset_index()
    d["T"] = d["Time"].dt.strftime("%d %b %H:%M")
    base = alt.Chart(d).encode(x=alt.X("T:O", sort=None, title=None,
                                       axis=alt.Axis(labels=False, ticks=False)))
    y = alt.Scale(zero=False)
    color = alt.condition("datum.Close >= datum.Open",
                          alt.value("#16a34a"), alt.value("#dc2626"))
    wick = base.mark_rule().encode(y=alt.Y("Low:Q", scale=y, title=None), y2="High:Q",
                                   color=color, tooltip=["T", "Open", "High", "Low", "Close"])
    body = base.mark_bar(size=4).encode(y="Open:Q", y2="Close:Q", color=color)
    res = base.mark_line(color="#2563eb", interpolate="step-after").encode(y="SwingHigh:Q")
    sup = base.mark_line(color="#d97706", interpolate="step-after").encode(y="SwingLow:Q")
    return (wick + body + res + sup).properties(height=340)


def backtest(df, spread, sl_mult, tp_mult, start=None):
    """Signal on a closed candle, entry at the next open.
    If stop and target are both hit in one candle, the stop counts."""
    trades, pos, risk = [], None, 0.0
    rows = list(df.itertuples())
    for i in range(30, len(rows)):
        prev, row = rows[i - 1], rows[i]
        if pos is None and (prev.SIGNAL != 0 and prev.SIGNAL != rows[i - 2].SIGNAL
                and (start is None or row.Index >= start)):
            side, entry = prev.SIGNAL, row.Open
            risk = sl_mult * prev.ATR
            pos = (side, entry, entry - side * sl_mult * prev.ATR,
                   entry + side * tp_mult * prev.ATR, row.Index)
        if pos:
            side, entry, stop, target, opened = pos
            hit_stop = row.Low <= stop if side == 1 else row.High >= stop
            hit_target = row.High >= target if side == 1 else row.Low <= target
            if hit_stop:
                # a gap past the stop fills at the open, not at the stop
                price = min(stop, row.Open) if side == 1 else max(stop, row.Open)
            elif hit_target:
                price = target
            else:
                continue
            trades.append({"Opened": opened, "Closed": row.Index,
                           "Side": "BUY" if side == 1 else "SELL",
                           "Entry": entry, "Exit": price,
                           "Points": side * (price - entry) - spread,
                           "R": (side * (price - entry) - spread) / risk})
            pos = None
    t = pd.DataFrame(trades)
    t.attrs["open"] = pos
    return t


def demo_balance(t, capital, risk_pct):
    """Each trade risks risk_pct of the current balance."""
    return capital * (1 + risk_pct / 100 * t["R"]).cumprod()


def auto_demo(tf):
    q = st.query_params
    if "start" not in q:
        st.write("App khud BUY/SELL karegi, sirf nakli paise se.")
        market = st.selectbox("Demo market", list(MARKETS), key="am")
        capital = st.number_input("Demo balance ($)", 100, 1000000, 10000, 100)
        risk = st.slider("Har trade par risk (%)", 0.5, 5.0, 1.0, 0.5)
        strategy = st.selectbox("Strategy", STRATEGIES, key="as")
        if st.button("▶️ Auto trading start"):
            q.update({"start": pd.Timestamp.now(tz="UTC").isoformat(), "m": market,
                      "tf": tf, "s": str(STRATEGIES.index(strategy)), "cap": str(capital), "risk": str(risk)})
            st.rerun()
        return
    show_demo()


@st.fragment(run_every=60)
def show_demo():
    q = st.query_params
    if "start" not in q:
        return
    market, tf = q["m"], q["tf"]
    capital, risk = float(q["cap"]), float(q["risk"])
    df = load(MARKETS[market], tf)
    if len(df) < 50:
        st.error("Data nahi mila.")
        return
    df = prepare(df, STRATEGIES[int(q.get("s", 0))])
    start = pd.Timestamp(q["start"])
    if df.index.tz is None:
        start = start.tz_localize(None).normalize() + pd.Timedelta(days=1)
    price = float(df["Close"].iloc[-1])
    t = backtest(df, price * 0.0001, 1.5, 2.0, start=start)
    balance = demo_balance(t, capital, risk) if len(t) else pd.Series(dtype=float)
    now = balance.iloc[-1] if len(t) else capital
    st.success(f"Auto demo ON · {market} · {tf}")
    a, b = st.columns(2)
    a.metric("Demo balance", f"${now:,.2f}", f"{now - capital:+,.2f}")
    b.metric("Band trades", len(t))
    if len(t):
        st.metric("Win rate", f"{(t['Points'] > 0).mean() * 100:.1f}%")
    pos = t.attrs.get("open")
    if pos:
        side, entry, stop, target, opened = pos
        st.info(f"Khuli trade: {'BUY' if side == 1 else 'SELL'} @ {entry:,.5f} | "
                f"Stop {stop:,.5f} | Target {target:,.5f}")
    else:
        st.info("Naye signal ka intezar hai...")
    if len(t):
        st.dataframe(t.assign(Balance=balance.round(2)), hide_index=True)
    st.caption("Ye page ka link save karo, isi se aapka demo wapas khulega.")
    if st.button("⏹️ Band karo aur reset"):
        q.clear()
        st.rerun(scope="app")


def stats(t):
    wins = t.loc[t["Points"] > 0, "Points"].sum()
    losses = -t.loc[t["Points"] <= 0, "Points"].sum()
    equity = pd.concat([pd.Series([0.0]), t["Points"].cumsum()])
    return {"Trades": len(t), "Win rate": (t["Points"] > 0).mean() * 100,
            "Net": t["Points"].sum(),
            "Profit factor": wins / losses if losses else float("nan"),
            "Max drawdown": (equity.cummax() - equity).max()}


@st.cache_data(ttl=60, show_spinner="Market data aa raha hai...")
def load(symbol, tf):
    import yfinance as yf
    df = yf.download(symbol, period=PERIODS[tf], interval=tf,
                     progress=False, auto_adjust=False)
    if df.empty:
        return df
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df[["Open", "High", "Low", "Close"]].dropna()


def line(data, x, y, color, height=280):
    return alt.Chart(data).mark_line(color=color, strokeWidth=2).encode(
        x=alt.X(x, title=None),
        y=alt.Y(y, title=None, scale=alt.Scale(zero=False))).properties(height=height)


def main():
    st.set_page_config(page_title="SONA Lab", page_icon="📈", layout="centered")
    st.markdown("""<style>
    [data-testid="stAppViewContainer"]{background:#0b1020;color:#e8ecf5}
    [data-testid="stHeader"]{background:transparent}
    h1,h2,h3,p,label,[data-testid="stMetricValue"]{color:#e8ecf5!important}
    [data-testid="stMetric"]{background:#151c33;border:1px solid #273153;
      border-radius:14px;padding:12px}
    .stButton button,.stDownloadButton button{width:100%;border-radius:12px;
      background:#f5b942;color:#111;border:0;font-weight:700}
    .stButton button p,.stDownloadButton button p{color:#111!important}
    [data-testid="stMetricDelta"]{background:#fff}
    [data-testid="stMetricDelta"] *{color:#111!important}
    [data-testid="stAlert"]{background:#fff4cc;border-radius:12px}
    [data-testid="stAlert"] p{color:#111!important}
    </style>""", unsafe_allow_html=True)

    st.title("📈 SONA Lab")
    st.caption("Practice aur testing app. Asli paisa nahi lagta. Ye financial advice nahi.")
    a, b = st.columns(2)
    name = a.selectbox("Market", list(MARKETS))
    tf = b.selectbox("Timeframe", list(PERIODS), index=1)
    st.button("🔄 Refresh")

    try:
        df = load(MARKETS[name], tf)
    except Exception as e:
        st.error(f"Data nahi mila: {e}")
        st.stop()
    if len(df) < 50:
        st.error("Data nahi mila. Thori der baad Refresh karo.")
        st.stop()
    strategy = st.selectbox("Strategy (Market aur Backtest)", STRATEGIES)
    df = prepare(df, strategy)
    last = df.iloc[-1]
    price = float(last["Close"])

    auto, live, test, paper = st.tabs(["🤖 Auto", "Market", "Backtest", "Practice"])
    with auto:
        auto_demo(tf)
    with live:
        x, y, z = st.columns(3)
        x.metric("Price", f"{price:,.5g}" if price < 10 else f"{price:,.2f}",
                 f"{(price / df['Close'].iloc[-2] - 1) * 100:+.2f}%")
        y.metric("RSI", f"{last['RSI']:.1f}")
        z.metric("Trend", {1: "UP", -1: "DOWN", 0: "WAIT"}[int(last["SIGNAL"])])
        st.altair_chart(candles(df), use_container_width=True)
        st.write(f"**Market structure:** {({1: 'BULLISH', -1: 'BEARISH', 0: 'WAIT'})[int(last['BOS'])]}"
                 f" · Resistance {last['SwingHigh']:,.5g} · Support {last['SwingLow']:,.5g}")
        st.caption(f"Aakhri candle: {df.index[-1]} · Yahoo Finance (delay ho sakta hai). "
                   "Trend sirf indicator hai, guarantee nahi.")

    with test:
        spread = st.number_input("Spread / cost (price units)", 0.0, value=round(price * 0.0001, 5),
                                 format="%.5f", key=f"spread_{name}")
        sl = st.slider("Stop loss (x ATR)", 0.5, 4.0, 1.5, 0.5)
        tp = st.slider("Target (x ATR)", 0.5, 6.0, 2.0, 0.5)
        t = backtest(df, spread, sl, tp)
        if t.empty:
            st.info("Koi trade nahi bani.")
        else:
            s = stats(t)
            m = st.columns(3)
            m[0].metric("Trades", s["Trades"])
            m[1].metric("Win rate", f"{s['Win rate']:.1f}%")
            m[2].metric("Profit factor", f"{s['Profit factor']:.2f}")
            m = st.columns(2)
            m[0].metric("Net (price units)", f"{s['Net']:,.5g}")
            m[1].metric("Max drawdown", f"{s['Max drawdown']:,.5g}")
            if s["Net"] <= 0:
                st.warning("Is setting par strategy nuqsan mein hai.")
            if s["Trades"] < 200:
                st.warning("200 se kam trades: nateeje par bharosa mat karo.")
            eq = pd.DataFrame({"Trade": range(1, len(t) + 1), "Total": t["Points"].cumsum()})
            st.altair_chart(line(eq, "Trade:Q", "Total:Q", "#4cc9f0"), use_container_width=True)
            st.download_button("Trades download (CSV)", t.to_csv(index=False), "backtest.csv")

    with paper:
        ss = st.session_state
        ss.setdefault("open", None)
        ss.setdefault("history", [])
        if ss.open is None:
            st.write(f"**{name}** abhi: {price:,.5f}")
            c1, c2 = st.columns(2)
            buy, sell = c1.button("BUY"), c2.button("SELL")
            if buy or sell:
                ss.open = {"Market": name, "Side": 1 if buy else -1, "Entry": price}
                st.rerun()
        else:
            p = ss.open
            now = float(load(MARKETS[p["Market"]], tf)["Close"].iloc[-1])
            pnl = p["Side"] * (now - p["Entry"])
            st.metric(f"{p['Market']} {'BUY' if p['Side'] == 1 else 'SELL'} @ {p['Entry']:,.5f}",
                      f"{now:,.5f}", f"{pnl:+,.5f}")
            if st.button("Trade band karo"):
                ss.history.append({"Market": p["Market"],
                                   "Side": "BUY" if p["Side"] == 1 else "SELL",
                                   "Entry": p["Entry"], "Exit": now, "Points": pnl})
                ss.open = None
                st.rerun()
        if ss.history:
            h = pd.DataFrame(ss.history)
            st.dataframe(h, hide_index=True)
            st.write(f"Jeet: {(h['Points'] > 0).sum()} / {len(h)} (spread shamil nahi)")
            st.download_button("History download", h.to_csv(index=False), "practice.csv")
        st.caption("Page reload hone par practice history mit jati hai, download kar lo.")


if __name__ == "__main__":
    main()
    
