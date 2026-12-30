
import json
import math
from pathlib import Path

import pandas as pd


DEFAULT_CAPITAL = 100000.0
STATE_FILE = "backtest_state.json"


def calculate_quantity(roe, trading_capital, entry_price, initial_stop):
    """Calculate whole-share quantity from risk on equity (%)."""

    risk_per_share = float(entry_price) - float(initial_stop)

    if risk_per_share <= 0:
        raise ValueError("Initial stop must be below entry price.")

    risk_amount = float(roe) / 100.0 * float(trading_capital)

    if risk_amount <= 0:
        raise ValueError("ROE and trading capital must be positive.")

    return math.floor(risk_amount / risk_per_share)


def calculate_roe(quantity, trading_capital, entry_price, initial_stop):
    """Calculate ROE (%) implied by a manually entered quantity."""

    risk_per_share = float(entry_price) - float(initial_stop)

    if risk_per_share <= 0 or trading_capital <= 0:
        return 0.0

    return (
        int(quantity) * risk_per_share
        / float(trading_capital) * 100.0
    )


def load_price_history(ticker, base_directory):
    """Load daily OHLC data using the same format as util.py."""

    ticker = ticker.upper()

    if ticker.endswith(".US"):
        ticker = ticker[:-3]

    filename = f"{ticker.lower()}.us.txt"
    matches = list(Path(base_directory).rglob(filename))

    if len(matches) != 1:
        raise FileNotFoundError(
            f"Expected one file for {filename}; found {len(matches)}"
        )

    columns = [
        "ticker", "period", "date", "time",
        "open", "high", "low", "close",
        "volume", "openint"
    ]

    df = pd.read_csv(matches[0], header=0, names=columns)

    df["date"] = pd.to_datetime(
        df["date"].astype(str),
        format="%Y%m%d",
        errors="coerce"
    )

    df["close"] = pd.to_numeric(df["close"], errors="coerce")

    return (
        df.dropna(subset=["date", "close"])
        .sort_values("date")
        .drop_duplicates(subset=["date"])
        .reset_index(drop=True)
    )


def build_portfolio(
    added_stocks,
    selected_date,
    initial_capital,
    base_directory
):
    """
    Reconstruct portfolio as of selected_date.

    Date convention:
      - Entry is active on entry date.
      - Stop changes apply only when selected_date > event date.
      - Exit is recognized only when selected_date > exit date.
    """

    selected_date = pd.Timestamp(selected_date).normalize()
    initial_capital = float(initial_capital)

    holdings = []
    buy_trades = []
    sell_trades = []

    total_buy_amount = 0.0
    total_sell_amount = 0.0
    realized_pnl = 0.0
    unrealized_pnl = 0.0
    total_risk = 0.0

    for stock, result in added_stocks.items():

        entry_date = pd.Timestamp(
            result["entry_date"]
        ).normalize()

        if selected_date < entry_date:
            continue

        entry_price = float(result["entry_price"])
        initial_stop = float(result["initial_stop_loss"])
        quantity = int(result["quantity"])

        if quantity <= 0:
            continue

        initial_risk = entry_price - initial_stop

        if initial_risk <= 0:
            raise ValueError(
                f"Invalid initial stop for {stock}"
            )

        roe = result.get("roe")
        roe_source = result.get("roe_source", "calculated")

        buy_amount = entry_price * quantity
        total_buy_amount += buy_amount

        buy_trades.append({
            "date": entry_date.strftime("%Y-%m-%d"),
            "ticker": stock,
            "price": entry_price,
            "quantity": quantity,
            "roe": roe,
            "roe_source": roe_source,
            "amount": buy_amount
        })

        current_stop = initial_stop
        exit_event = None

        events = sorted(
            result.get("events", []),
            key=lambda event: event["date"]
        )

        for event in events:

            event_date = pd.Timestamp(
                event["date"]
            ).normalize()

            # Strictly greater than the event date.
            if selected_date <= event_date:
                continue

            if event["type"] == "STOP_RAISED":

                current_stop = max(
                    current_stop,
                    float(event["stop"])
                )

            elif event["type"] == "EXIT":

                exit_event = event

        # Position is closed only after the exit event date.
        if exit_event is not None:

            exit_price = float(exit_event["price"])
            exit_date = pd.Timestamp(
                exit_event["date"]
            ).normalize()

            sale_amount = exit_price * quantity
            pnl = (exit_price - entry_price) * quantity
            r_multiple = (
                (exit_price - entry_price) / initial_risk
            )

            total_sell_amount += sale_amount
            realized_pnl += pnl

            sell_trades.append({
                "date": exit_date.strftime("%Y-%m-%d"),
                "ticker": stock,
                "price": exit_price,
                "quantity": quantity,
                "roe": roe,
                "roe_source": roe_source,
                "amount": sale_amount,
                "realized_pnl": pnl,
                "r": r_multiple
            })

            continue

        # Open position: use latest close on or before selected date.
        prices = load_price_history(stock, base_directory)

        prices = prices[
            (prices["date"] >= entry_date) &
            (prices["date"] <= selected_date)
        ]

        if prices.empty:
            continue

        last_price = float(prices.iloc[-1]["close"])

        pnl_per_share = last_price - entry_price
        position_pnl = pnl_per_share * quantity

        pnl_pct = (
            pnl_per_share / entry_price * 100.0
        )

        r_multiple = pnl_per_share / initial_risk

        # Signed current risk per share as requested.
        current_risk = current_stop - entry_price

        # Positive risk amount for portfolio heat.
#        position_risk = max(
#            0.0,
#            entry_price - current_stop
#        ) * quantity
        position_risk = current_risk * quantity

        total_risk += position_risk
        unrealized_pnl += position_pnl

        holdings.append({
            "ticker": stock,
            "entry_date": entry_date.strftime("%Y-%m-%d"),
            "entry_price": entry_price,
            "quantity": quantity,
            "roe": roe,
            "roe_source": roe_source,
            "last_price": last_price,
            "pnl": position_pnl,
            "pnl_pct": pnl_pct,
            "r": r_multiple,
            "initial_stop": initial_stop,
            "current_stop": current_stop,
            "current_risk": current_risk,
            "position_risk": position_risk
        })

    trading_capital = initial_capital + realized_pnl

    cash = (
        initial_capital
        - total_buy_amount
        + total_sell_amount
    )

    # Display portfolio heat as a negative number.
    portfolio_heat = min(0, total_risk)

    portfolio_heat_pct = (
        -total_risk / trading_capital * 100.0
        if trading_capital > 0 else 0.0
    )

    return {
        "initial_capital": initial_capital,
        "trading_capital": trading_capital,
        "cash": cash,
        "realized_pnl": realized_pnl,
        "unrealized_pnl": unrealized_pnl,
        "holdings": holdings,
        "buy_trades": buy_trades,
        "sell_trades": sell_trades,
        "total_risk": total_risk,
        "portfolio_heat": portfolio_heat,
        "portfolio_heat_pct": portfolio_heat_pct
    }


def save_state(
    filename,
    initial_capital,
    current_date,
    added_stocks,
    all_events
):
    """Save complete backtest state."""

    state = {
        "version": 2,
        "initial_capital": float(initial_capital),
        "current_date": str(current_date),
        "added_stocks": added_stocks,
        "all_events": all_events
    }

    filename = Path(filename)
    filename.parent.mkdir(parents=True, exist_ok=True)

    temporary_file = filename.with_suffix(
        filename.suffix + ".tmp"
    )

    with open(temporary_file, "w", encoding="utf-8") as file:
        json.dump(state, file, indent=4, default=str)

    temporary_file.replace(filename)


def load_state(filename):
    """Load a previously saved backtest state."""

    with open(filename, "r", encoding="utf-8") as file:
        state = json.load(file)

    state.setdefault("added_stocks", {})
    state.setdefault("all_events", [])
    state.setdefault("initial_capital", DEFAULT_CAPITAL)

    # Compatibility with trades saved before quantity/ROE support.
    for result in state["added_stocks"].values():
        result.setdefault("quantity", 0)
        result.setdefault("roe", None)
        result.setdefault("roe_source", "calculated")

    return state
