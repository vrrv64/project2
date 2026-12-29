import sys
import json

from pathlib import Path
import numpy as np
import pandas as pd


def calculate_trade_return(
    ticker: str,
    entry_date: str,
    stop_loss: float,
    base_directory: str,
    entry_price: float = None,
    slippage_pct: float = 0.001,
    random_slippage: bool = True,
    seed: int = None,
):
    """
    Simulate a long trade using daily OHLC data and weekly trailing stops.

    Parameters
    ----------
    ticker : str
        Ticker symbol, e.g. 'SPY'.

    entry_date : str
        Entry date in YYYY-MM-DD format.

    stop_loss : float
        Initial stop loss price.

    base_directory : str
        Root directory containing ticker.us.txt files.

    entry_price : float, optional
        Entry price. If None, uses the daily closing price on entry_date.

    slippage_pct : float
        Maximum slippage percentage. For random slippage, a value of
        0.001 means slippage between 0% and 0.1%.

    random_slippage : bool
        If True, apply random slippage. Otherwise, use maximum slippage.

    seed : int, optional
        Random seed for reproducibility.

    Returns
    -------
    dict
        Trade exit details and return metrics.
    """

    # --------------------------------------------------
    # 1. Locate ticker file
    # --------------------------------------------------

    filename = f"{ticker.lower()}.us.txt"

    matches = list(
        Path(base_directory).rglob(filename)
    )

    if not matches:
        raise FileNotFoundError(
            f"Could not find {filename} under {base_directory}"
        )

    if len(matches) > 1:
        raise ValueError(
            f"Multiple files found for {filename}: {matches}"
        )

    file_path = matches[0]

    # --------------------------------------------------
    # 2. Load daily OHLC data
    # --------------------------------------------------

    columns = [
        "ticker", "period", "date", "time",
        "open", "high", "low", "close",
        "volume", "openint"
    ]

    df = pd.read_csv(file_path, header=0, names=columns)

    df["date"] = pd.to_datetime(
        df["date"].astype(str),
        format="%Y%m%d"
    )

    numeric_columns = [
        "open", "high", "low", "close"
    ]

    df[numeric_columns] = df[numeric_columns].apply(
        pd.to_numeric, errors="coerce"
    )

    df = (
        df.dropna(subset=["date"] + numeric_columns)
        .sort_values("date")
        .drop_duplicates(subset=["date"])
        .reset_index(drop=True)
    )

    entry_date = pd.Timestamp(entry_date)

    df = df[df["date"] >= entry_date].copy()

    if df.empty:
        raise ValueError("No price data available from entry date.")

    # --------------------------------------------------
    # 3. Determine entry price
    # --------------------------------------------------

    if entry_price is None:
        entry_rows = df[df["date"] == entry_date]

        if entry_rows.empty:
            raise ValueError(
                "Entry date is not a trading day. "
                "Please provide a valid entry date or entry price."
            )

        entry_price = float(entry_rows.iloc[0]["close"])

    entry_price = float(entry_price)
    stop_loss = float(stop_loss)

    if entry_price <= stop_loss:
        raise ValueError(
            "Entry price must be greater than initial stop loss."
        )

    risk = entry_price - stop_loss
    
    # --------------------------------------------------
    # 4. Create weekly OHLC data
    # --------------------------------------------------
    
    weekly = (
        df.set_index("date")
        .resample("W-FRI")
        .agg({
            "open": "first",
            "high": "max",
            "low": "min",
            "close": "last"
        })
        .dropna()
    )
    
    # Track R milestones that have already triggered
    triggered_r_levels = set()
    
    weekly_stops = {}
    
    current_stop = stop_loss
    
    for week_date, week in weekly.iterrows():
    
        weekly_close = week["close"]
        weekly_low = week["low"]
    
        # Calculate achieved R multiple using weekly CLOSE
        achieved_r = int(
            np.floor(
                (weekly_close - entry_price) / risk
            )
        )
    
        # Check all milestones achieved this week
        for r_level in range(1, achieved_r + 1):
    
            # Only trigger each R level once
            if r_level not in triggered_r_levels:
    
                triggered_r_levels.add(r_level)
    
                # Raise stop to this week's low
                current_stop = max(
                    current_stop,
                    weekly_low
                )
    
        weekly_stops[week_date] = current_stop

    # --------------------------------------------------
    # 5. Simulate daily stop-loss execution
    # --------------------------------------------------

    rng = np.random.default_rng(seed)

    active_stop = stop_loss

    # Chronological trade event history
    events = [
        {
            "type": "ENTRY",
            "date": entry_date.strftime("%Y-%m-%d"),
            "price": round(entry_price, 4)
        }
    ]

    for _, row in df.iterrows():

        date = row["date"]

        # Apply stop calculated from the previous
        # completed trading week.
        previous_weeks = [
            week_date
            for week_date in weekly_stops
            if week_date < date
        ]

        if previous_weeks:
            latest_week = max(previous_weeks)

            new_stop = weekly_stops[latest_week]

            # Record only actual stop increases
            if new_stop > active_stop:

                active_stop = new_stop

                events.append({
                    "type": "STOP_RAISED",
                    "date": date.strftime("%Y-%m-%d"),
                    "stop": round(active_stop, 4)
                })

        daily_open = row["open"]
        daily_low = row["low"]

        # Check if stop loss was hit
        if daily_low <= active_stop:

            # Gap down: execute at opening price
            if daily_open < active_stop:
                raw_exit_price = daily_open
                gap_down = True

            else:
                raw_exit_price = active_stop
                gap_down = False

            # Simulate adverse slippage for a sell
            if random_slippage:
                slippage = rng.uniform(
                    0, slippage_pct
                )
            else:
                slippage = slippage_pct

            exit_price = raw_exit_price * (1 - slippage)

            pnl = exit_price - entry_price

            # Record exit event
            events.append({
                "type": "EXIT",
                "date": date.strftime("%Y-%m-%d"),
                "price": round(exit_price, 4)
            })

            return {
                "ticker": ticker,
                "entry_date": entry_date.date().strftime("%Y-%m-%d"),
                "entry_price": entry_price,
                "initial_stop_loss": stop_loss,
                "initial_risk": risk,
                "exit_date": date.date().strftime("%Y-%m-%d"),
                "exit_price": round(exit_price, 4),
                "raw_exit_price": round(raw_exit_price, 4),
                "active_stop": round(active_stop, 4),
                "gap_down": gap_down,
                "slippage_pct": round(slippage * 100, 4),
                "pnl_per_share": round(pnl, 4),
                "return_pct": round(
                    (pnl / entry_price) * 100, 4
                ),
                "return_r": round(pnl / risk, 4),
                "exit_reason": "STOP_LOSS",
                "events": events
            }

    # --------------------------------------------------
    # 6. No stop loss hit
    # --------------------------------------------------

    return {
        "ticker": ticker,
        "entry_date": entry_date.date(),
        "entry_price": entry_price,
        "initial_stop_loss": stop_loss,
        "initial_risk": risk,
        "exit_date": None,
        "exit_price": None,
        "active_stop": round(active_stop, 4),
        "gap_down": None,
        "pnl_per_share": None,
        "return_pct": None,
        "return_r": None,
        "exit_reason": "STILL_OPEN",
        "events": events
    }
