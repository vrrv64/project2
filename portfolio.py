
import json
import math
import uuid

from pathlib import Path
from collections import defaultdict

import pandas as pd


# --------------------------------------------------
# Configuration
# --------------------------------------------------

DEFAULT_CAPITAL = 10000.0
STATE_FILE = "backtest_state.json"


# --------------------------------------------------
# Position sizing
# --------------------------------------------------

def calculate_quantity(
    roe,
    trading_capital,
    entry_price,
    initial_stop
):
    """Calculate quantity using risk on equity (%)."""

    entry_price = float(entry_price)
    initial_stop = float(initial_stop)
    trading_capital = float(trading_capital)
    roe = float(roe)

    risk_per_share = entry_price - initial_stop

    if risk_per_share <= 0:
        raise ValueError(
            "Initial stop must be below entry price."
        )

    if trading_capital <= 0 or roe <= 0:
        raise ValueError(
            "ROE and trading capital must be positive."
        )

    risk_amount = roe / 100.0 * trading_capital

    return math.floor(
        risk_amount / risk_per_share
    )


def calculate_roe(
    quantity,
    trading_capital,
    entry_price,
    initial_stop
):
    """Calculate ROE (%) implied by a given quantity."""

    risk_per_share = (
        float(entry_price) - float(initial_stop)
    )

    if risk_per_share <= 0 or trading_capital <= 0:
        return 0.0

    return (
        int(quantity)
        * risk_per_share
        / float(trading_capital)
        * 100.0
    )


def calculate_quantity_from_position_size(
    position_size_pct,
    trading_capital,
    entry_price
):
    """
    Calculate quantity using position size as a percentage
    of trading capital.
    """

    position_size_pct = float(position_size_pct)
    trading_capital = float(trading_capital)
    entry_price = float(entry_price)

    if position_size_pct <= 0:
        raise ValueError(
            "Position size must be positive."
        )

    if trading_capital <= 0 or entry_price <= 0:
        raise ValueError(
            "Trading capital and entry price must be positive."
        )

    position_value = (
        position_size_pct / 100.0
        * trading_capital
    )

    return math.floor(
        position_value / entry_price
    )


def calculate_position_size(
    quantity,
    trading_capital,
    entry_price
):
    """Calculate position value as a percentage of capital."""

    if trading_capital <= 0 or entry_price <= 0:
        return 0.0

    return (
        int(quantity)
        * float(entry_price)
        / float(trading_capital)
        * 100.0
    )


# --------------------------------------------------
# Position compatibility helpers
# --------------------------------------------------

def _normalise_positions(added_stocks):
    """
    Convert legacy ticker-keyed positions and newer
    position-ID-keyed positions into a common structure.

    Returns:
        {position_id: result}
    """

    positions = {}

    for key, original in added_stocks.items():

        result = dict(original)

        ticker = result.get(
            "ticker",
            str(key)
        )

        ticker = str(ticker).strip()

        position_id = str(
            result.get("position_id", key)
        )

        # Legacy states used ticker as the dictionary key.
        # Give each position a stable identifier.
        if position_id == ticker:
            position_id = str(uuid.uuid5(
                uuid.NAMESPACE_URL,
                (
                    f"{ticker}|"
                    f"{result.get('entry_date', '')}|"
                    f"{result.get('entry_price', '')}"
                )
            ))

        result["ticker"] = ticker
        result["position_id"] = position_id

        result.setdefault("quantity", 0)
        result.setdefault("roe", None)
        result.setdefault("roe_source", "calculated")

        # Legacy positions default to one full position.
        result.setdefault("position_units", 1.0)

        result.setdefault(
            "position_size_pct",
            None
        )

        positions[position_id] = result

    return positions


def _prepare_events(positions):
    """
    Build a consolidated event list from position-level events.

    Events are normalized to include position_id and ticker.
    """

    events = []

    for position_id, result in positions.items():

        ticker = result["ticker"]

        position_events = result.get("events", [])

        for original_event in position_events:

            event = dict(original_event)

            event["position_id"] = position_id
            event["ticker"] = ticker

            events.append(event)

        # Ensure every position has an ENTRY event.
        has_entry = any(
            event.get("type") == "ENTRY"
            for event in position_events
        )

        if not has_entry:

            events.append({
                "type": "ENTRY",
                "date": result["entry_date"],
                "price": float(result["entry_price"]),
                "ticker": ticker,
                "position_id": position_id
            })

    priority = {
        "ENTRY": 0,
        "STOP_RAISED": 1,
        "EXIT": 2
    }

    events.sort(
        key=lambda event: (
            str(event["date"]),
            priority.get(event["type"], 99),
            event["position_id"]
        )
    )

    return events


# --------------------------------------------------
# Portfolio heat helpers
# --------------------------------------------------

def _heat_from_open_positions(opened):
    """
    Return signed portfolio heat.

    Heat is displayed as a negative number.
    A stop above entry therefore produces zero or
    positive locked-in protection rather than negative risk.
    """

    total_risk = 0.0

    for position in opened.values():

        entry_price = position["entry_price"]
        current_stop = position["current_stop"]
        quantity = position["quantity"]

        risk_per_share = min(
            0.0,
            current_stop - entry_price
        )

        total_risk += risk_per_share * quantity

    return min(0.0, total_risk)


def _heat_percentage(heat, trading_capital):

    if trading_capital <= 0:
        return 0.0

    return (
        float(heat)
        / float(trading_capital)
        * 100.0
    )

def _exposure_percentage(invested_amount, cash_balance):

    denominator = (
        float(invested_amount) + float(cash_balance)
    )

    if denominator <= 0:
        return 0.0

    return (
        float(invested_amount)
        / denominator
        * 100.0
    )

# --------------------------------------------------
# Historical price data
# --------------------------------------------------

def load_price_history(ticker, base_directory):
    """Load daily OHLC data for a ticker."""

    ticker = str(ticker).upper()

    if ticker.endswith(".US"):
        ticker = ticker[:-3]

    filename = f"{ticker.lower()}.us.txt"

    matches = list(
        Path(base_directory).rglob(filename)
    )

    if len(matches) != 1:
        raise FileNotFoundError(
            f"Expected one file for {filename}; "
            f"found {len(matches)}"
        )

    columns = [
        "ticker",
        "period",
        "date",
        "time",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "openint"
    ]

    df = pd.read_csv(
        matches[0],
        header=0,
        names=columns
    )

    df["date"] = pd.to_datetime(
        df["date"].astype(str),
        format="%Y%m%d",
        errors="coerce"
    )

    numeric_columns = [
        "open",
        "high",
        "low",
        "close"
    ]

    df[numeric_columns] = df[
        numeric_columns
    ].apply(
        pd.to_numeric,
        errors="coerce"
    )

    return (
        df.dropna(
            subset=["date"] + numeric_columns
        )
        .sort_values("date")
        .drop_duplicates(
            subset=["date"]
        )
        .reset_index(drop=True)
    )


def _get_last_price(
    ticker,
    entry_date,
    selected_date,
    price_cache,
    base_directory
):
    """Get latest available close on or before selected date."""

    if ticker not in price_cache:

        price_cache[ticker] = load_price_history(
            ticker,
            base_directory
        )

    prices = price_cache[ticker]

    entry_date = pd.Timestamp(entry_date).normalize()
    selected_date = pd.Timestamp(selected_date).normalize()

    prices = prices[
        (prices["date"] >= entry_date)
        & (prices["date"] <= selected_date)
    ]

    if prices.empty:
        return None

    return float(
        prices.iloc[-1]["close"]
    )

# --------------------------------------------------
# Portfolio reconstruction
# --------------------------------------------------

def build_portfolio(
    added_stocks,
    selected_date,
    initial_capital,
    base_directory
):
    """
    Reconstruct portfolio as of selected_date.

    Date convention:
      - Entry applies on entry date.
      - Raised stops apply on the event date.
      - Exit applies on the event date.
      - Last price is the latest available close on or
        before selected_date.

    Multiple positions in the same ticker are supported.
    """

    selected_date = pd.Timestamp(
        selected_date
    ).normalize()

    initial_capital = float(initial_capital)

    positions = _normalise_positions(added_stocks)
    events = _prepare_events(positions)

    events = [
        event for event in events
        if pd.Timestamp(event["date"]).normalize()
        <= selected_date
    ]

    grouped_events = defaultdict(list)

    for event in events:

        event_date = pd.Timestamp(
            event["date"]
        ).normalize()

        grouped_events[event_date].append(event)

    opened = {}

    buy_trades = []
    sell_trades = []

    total_buy_amount = 0.0
    total_sell_amount = 0.0

    realized_pnl = 0.0

    price_cache = {}

    # --------------------------------------------------
    # Process events chronologically
    # --------------------------------------------------

    for event_date in sorted(grouped_events):

        daily_events = grouped_events[event_date]

        for sequence, event in enumerate(daily_events):

            event_type = event["type"]
            position_id = event["position_id"]

            result = positions[position_id]

            ticker = result["ticker"]

            entry_price = float(
                result["entry_price"]
            )

            initial_stop = float(
                result["initial_stop_loss"]
            )

            quantity = int(
                result.get("quantity", 0)
            )

            roe = result.get("roe")

            position_size_pct = result.get(
                "position_size_pct"
            )

            if quantity <= 0:
                continue

            # --------------------------------------
            # BUY / ENTRY
            # --------------------------------------

            if event_type == "ENTRY":

                if position_id in opened:
                    continue

                opened[position_id] = {
                    "ticker": ticker,
                    "entry_date": event_date,
                    "entry_price": entry_price,
                    "initial_stop": initial_stop,
                    "current_stop": initial_stop,
                    "quantity": quantity,
                    "roe": roe,
                    "roe_source": result.get(
                        "roe_source",
                        "calculated"
                    ),
                    "position_size_pct": position_size_pct,
                    "position_units": float(
                        result.get("position_units", 1.0)
                    )
                }

                buy_amount = entry_price * quantity

                total_buy_amount += buy_amount

                # Exposure immediately after BUY.
                invested_amount = sum(
                    p["entry_price"] * p["quantity"]
                    for p in opened.values()
                )
                
                cash_balance = (
                    initial_capital
                    - total_buy_amount
                    + total_sell_amount
                )
                
                exposure_pct = _exposure_percentage(
                    invested_amount,
                    cash_balance
                )
                current_heat = _heat_from_open_positions(
                    opened
                )

                current_capital = (
                    initial_capital + realized_pnl
                )

                buy_trades.append({
                    "date": event_date.strftime("%Y-%m-%d"),
                    "ticker": ticker,
                    "position_id": position_id,
                    "type": "BUY",
                    "price": entry_price,
                    "quantity": quantity,
                    "roe": roe,
                    "roe_source": result.get(
                        "roe_source",
                        "calculated"
                    ),
                    "position_size_pct": position_size_pct,
                    "amount": buy_amount,
                    "realized_pnl": None,
                    "r": None,
                    "portfolio_heat": current_heat,
                    "portfolio_heat_pct": _heat_percentage(
                        current_heat,
                        current_capital
                    ),
                    "execution_sequence": sequence,
                    "exposure_pct": exposure_pct
                })

            # --------------------------------------
            # STOP RAISED
            # --------------------------------------

            elif event_type == "STOP_RAISED":

                if position_id not in opened:
                    continue

                new_stop = float(event["stop"])

                opened[position_id]["current_stop"] = max(
                    opened[position_id]["current_stop"],
                    new_stop
                )

            # --------------------------------------
            # SELL / EXIT
            # --------------------------------------

            elif event_type == "EXIT":

                if position_id not in opened:
                    continue

                position = opened[position_id]

                exit_price = float(event["price"])

                entry_price = position["entry_price"]

                quantity = position["quantity"]

                initial_risk = (
                    entry_price - position["initial_stop"]
                )

                if initial_risk <= 0:
                    raise ValueError(
                        f"Invalid initial risk for {ticker}"
                    )

                sale_amount = exit_price * quantity

                pnl = (
                    exit_price - entry_price
                ) * quantity

                pnl_pct = (
                    exit_price - entry_price
                ) / entry_price * 100.0

                r_multiple = (
                    exit_price - entry_price
                ) / initial_risk

                total_sell_amount += sale_amount
                realized_pnl += pnl

                del opened[position_id]

                # Exposure immediately after SELL.
                invested_amount = sum(
                    p["entry_price"] * p["quantity"]
                    for p in opened.values()
                )
                
                cash_balance = (
                    initial_capital
                    - total_buy_amount
                    + total_sell_amount
                )
                
                exposure_pct = _exposure_percentage(
                    invested_amount,
                    cash_balance
                )

                current_heat = _heat_from_open_positions(
                    opened
                )

                current_capital = (
                    initial_capital + realized_pnl
                )

                sell_trades.append({
                    "date": event_date.strftime("%Y-%m-%d"),
                    "ticker": ticker,
                    "position_id": position_id,
                    "type": "SELL",
                    "price": exit_price,
                    "quantity": quantity,
                    "roe": position["roe"],
                    "roe_source": position["roe_source"],
                    "position_size_pct": position[
                        "position_size_pct"
                    ],
                    "amount": sale_amount,
                    "realized_pnl": pnl,
                    "pnl_pct": pnl_pct,
                    "r": r_multiple,
                    "portfolio_heat": current_heat,
                    "portfolio_heat_pct": _heat_percentage(
                        current_heat,
                        current_capital
                    ),
                    "exposure_pct": exposure_pct,
                    "execution_sequence": sequence
                })

    # --------------------------------------------------
    # Build open holdings
    # --------------------------------------------------

    holdings = []

    unrealized_pnl = 0.0

    total_risk = 0.0

    risky_positions = 0.0
    total_position_units = 0.0

    for position_id, position in opened.items():

        ticker = position["ticker"]

        entry_date = position["entry_date"]

        entry_price = position["entry_price"]

        initial_stop = position["initial_stop"]

        current_stop = position["current_stop"]

        quantity = position["quantity"]

        position_units = float(
            position.get("position_units", 1.0)
        )
        
        total_position_units += position_units
        
        if current_stop < entry_price:
            risky_positions += position_units

        last_price = _get_last_price(
            ticker,
            entry_date,
            selected_date,
            price_cache,
            base_directory
        )

        if last_price is None:
            continue

        pnl_per_share = (
            last_price - entry_price
        )

        position_pnl = (
            pnl_per_share * quantity
        )

        pnl_pct = (
            pnl_per_share
            / entry_price
            * 100.0
        )

        initial_risk = (
            entry_price - initial_stop
        )

        r_multiple = (
            pnl_per_share / initial_risk
        )

        # Signed risk per share.
        current_risk = (
            current_stop - entry_price
        )

        # Signed position risk.
        position_risk = (
            current_risk * quantity
        )

        total_risk += position_risk

        unrealized_pnl += position_pnl

        holdings.append({
            "position_id": position_id,
            "ticker": ticker,
            "entry_date": entry_date.strftime(
                "%Y-%m-%d"
            ),
            "entry_price": entry_price,
            "quantity": quantity,
            "roe": position["roe"],
            "roe_source": position["roe_source"],
            "position_size_pct": position[
                "position_size_pct"
            ],
            "last_price": last_price,
            "pnl": position_pnl,
            "pnl_pct": pnl_pct,
            "r": r_multiple,
            "initial_stop": initial_stop,
            "current_stop": current_stop,
            "current_risk": current_risk,
            "position_risk": position_risk,
            "position_units": position_units
        })

    # --------------------------------------------------
    # Capital and cash
    # --------------------------------------------------

    trading_capital = (
        initial_capital + realized_pnl
    )

    cash = (
        initial_capital
        - total_buy_amount
        + total_sell_amount
    )

    # Current invested amount (cost basis of open holdings).
    total_invested_amount = sum(
        p["entry_price"] * p["quantity"]
        for p in opened.values()
    )
    
    exposure_pct = _exposure_percentage(
        total_invested_amount,
        cash
    )

    portfolio_heat = min(
        0.0,
        total_risk
    )

    portfolio_heat_pct = _heat_percentage(
        portfolio_heat,
        trading_capital
    )

    # --------------------------------------------------
    # Trade analytics
    # --------------------------------------------------

    completed_trades = sell_trades

    winning_trades = [
        trade for trade in completed_trades
        if trade["realized_pnl"] > 0
    ]

    losing_trades = [
        trade for trade in completed_trades
        if trade["realized_pnl"] < 0
    ]

    breakeven_trades = [
        trade for trade in completed_trades
        if trade["realized_pnl"] == 0
    ]

    def average(values):

        if not values:
            return 0.0

        return sum(values) / len(values)

    win_rate = (
        len(winning_trades)
        / len(completed_trades)
        * 100.0
        if completed_trades else 0.0
    )

    analytics = {
        "total_trades": len(completed_trades),

        "winning_trades": len(winning_trades),

        "losing_trades": len(losing_trades),

        "breakeven_trades": len(breakeven_trades),

        "win_rate": win_rate,

        "average_win_pct": average([
            trade["pnl_pct"]
            for trade in winning_trades
        ]),

        "average_loss_pct": average([
            trade["pnl_pct"]
            for trade in losing_trades
        ]),

        "average_win_r": average([
            trade["r"]
            for trade in winning_trades
        ]),

        "average_loss_r": average([
            trade["r"]
            for trade in losing_trades
        ])
    }

    # --------------------------------------------------
    # Historical heat
    # --------------------------------------------------

    historical_heat = calculate_historical_heat(
        added_stocks,
        initial_capital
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

        "portfolio_heat_pct": portfolio_heat_pct,

        "historical_heat": historical_heat,

        "risky_positions": risky_positions,

        "total_position_units": total_position_units,
        
        "total_invested_amount": total_invested_amount,
        
        "exposure_pct": exposure_pct,

        "analytics": analytics
    }

# --------------------------------------------------
# Historical portfolio heat
# --------------------------------------------------

def calculate_historical_heat(added_stocks, initial_capital):
    """
    Reconstruct historical portfolio heat from position events.

    One snapshot per event date, after all events on that
    date have been processed.
    """

    positions = _normalise_positions(added_stocks)
    events = _prepare_events(positions)

    # Normalize dates before sorting/grouping.
    grouped = defaultdict(list)

    for event in events:
        event_date = pd.Timestamp(
            event["date"]
        ).normalize()

        grouped[event_date].append(event)

    opened = {}
    realized_pnl = 0.0
    history = {}

    for event_date in sorted(grouped):

        daily_events = sorted(
            grouped[event_date],
            key=lambda e: (
                {
                    "ENTRY": 0,
                    "STOP_RAISED": 1,
                    "EXIT": 2
                }.get(e["type"], 99),
                e["position_id"]
            )
        )

        for event in daily_events:

            position_id = event["position_id"]
            result = positions[position_id]

            event_type = event["type"]

            if event_type == "ENTRY":

                if position_id in opened:
                    continue

                quantity = int(
                    result.get("quantity", 0)
                )

                if quantity <= 0:
                    continue

                opened[position_id] = {
                    "entry_price": float(
                        result["entry_price"]
                    ),
                    "current_stop": float(
                        result["initial_stop_loss"]
                    ),
                    "quantity": quantity
                }

            elif event_type == "STOP_RAISED":

                if position_id in opened:

                    opened[position_id]["current_stop"] = max(
                        opened[position_id]["current_stop"],
                        float(event["stop"])
                    )

            elif event_type == "EXIT":

                if position_id in opened:

                    position = opened[position_id]

                    exit_price = float(event["price"])

                    realized_pnl += (
                        exit_price - position["entry_price"]
                    ) * position["quantity"]

                    del opened[position_id]

        # Calculate heat after processing the entire date.
        heat = _heat_from_open_positions(opened)

        capital = (
            float(initial_capital) + realized_pnl
        )

        history[
            event_date.strftime("%Y-%m-%d")
        ] = {
            "heat": heat,
            "heat_pct": _heat_percentage(
                heat,
                capital
            ),
            "trading_capital": capital
        }

    return history


# --------------------------------------------------
# State persistence
# --------------------------------------------------

def save_state(
    filename,
    initial_capital,
    current_date,
    added_stocks,
    all_events,
    description=""
):
    """Save complete backtest state."""

    positions = _normalise_positions(
        added_stocks
    )

    historical_heat = calculate_historical_heat(
        positions,
        initial_capital
    )

    state = {
        "version": 3,

        "initial_capital": float(
            initial_capital
        ),

        "current_date": str(
            current_date
        ),

        "description": str(
            description
        ),

        "added_stocks": positions,

        "all_events": all_events,

        "historical_heat": historical_heat
    }

    filename = Path(filename)

    filename.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    temporary_file = filename.with_suffix(
        filename.suffix + ".tmp"
    )

    with open(
        temporary_file,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            state,
            file,
            indent=1,
            default=str
        )

    #print(state)
    temporary_file.replace(filename)


def _migrate_positions(added_stocks):
    """
    Migrate old ticker-keyed dictionaries into
    position-ID-keyed dictionaries.
    """

    migrated = {}

    for key, original in added_stocks.items():

        result = dict(original)

        ticker = str(
            result.get("ticker", key)
        ).strip()

        entry_date = str(
            result.get("entry_date", "")
        )

        entry_price = result.get(
            "entry_price",
            0
        )

        # Keep existing position IDs where available.
        position_id = result.get(
            "position_id"
        )

        if not position_id:

            position_id = str(uuid.uuid5(
                uuid.NAMESPACE_URL,
                (
                    f"{ticker}|"
                    f"{entry_date}|"
                    f"{entry_price}"
                )
            ))

        result["position_id"] = str(
            position_id
        )

        result["ticker"] = ticker

        result.setdefault(
            "quantity",
            0
        )

        result.setdefault(
            "roe",
            None
        )

        result.setdefault(
            "roe_source",
            "calculated"
        )

        result.setdefault(
            "position_size_pct",
            None
        )

        result.setdefault(
            "events",
            []
        )

        migrated[str(position_id)] = result

    return migrated


def _migrate_all_events(all_events, positions):
    """
    Attach position IDs to consolidated events.

    Existing Version 2 events only identified the ticker.
    Match events against the corresponding position events.
    """

    migrated_events = []

    for original_event in all_events:

        event = dict(original_event)

        if event.get("position_id"):

            migrated_events.append(event)
            continue

        ticker = event.get("ticker")

        event_date = str(
            event.get("date", "")
        )

        matching = []

        for position_id, result in positions.items():

            if result["ticker"] != ticker:
                continue

            for position_event in result.get(
                "events", []
            ):

                if (
                    position_event.get("type")
                    == event.get("type")
                    and str(position_event.get("date"))
                    == event_date
                ):

                    matching.append(position_id)
                    break

        if len(matching) == 1:

            event["position_id"] = matching[0]

        elif len(matching) > 1:

            # Prefer an exact price/stop match.
            exact_matches = []

            for position_id in matching:

                result = positions[position_id]

                for position_event in result.get(
                    "events", []
                ):

                    if (
                        position_event.get("type")
                        != event.get("type")
                        or str(position_event.get("date"))
                        != event_date
                    ):
                        continue

                    field = (
                        "stop"
                        if event["type"] == "STOP_RAISED"
                        else "price"
                    )

                    if event.get(field) == position_event.get(field):
                        exact_matches.append(position_id)
                        break

            if len(exact_matches) == 1:
                event["position_id"] = exact_matches[0]

        migrated_events.append(event)

    return migrated_events

def load_state(filename):
    """Load and migrate a previously saved backtest."""

    with open(
        filename,
        "r",
        encoding="utf-8"
    ) as file:

        state = json.load(file)

    state.setdefault(
        "initial_capital",
        DEFAULT_CAPITAL
    )

    state.setdefault(
        "current_date",
        str(pd.Timestamp.today().date())
    )

    state.setdefault(
        "added_stocks",
        {}
    )

    state.setdefault(
        "all_events",
        []
    )

    state.setdefault(
        "description",
        ""
    )

    # Migrate positions.
    state["added_stocks"] = _migrate_positions(
        state["added_stocks"]
    )

    # Migrate consolidated events.
    state["all_events"] = _migrate_all_events(
        state["all_events"],
        state["added_stocks"]
    )

    # Recalculate historical heat if missing.
    state["historical_heat"] = calculate_historical_heat(
        state["added_stocks"],
        state["initial_capital"]
    )

    # Attach position IDs to legacy consolidated events.
    for event in state["all_events"]:
    
        if event.get("position_id"):
            continue
   
        matching = [
            position_id
            for position_id, result in state["added_stocks"].items()
            if result["ticker"] == event.get("ticker")
        ]
    
        if len(matching) == 1:
            event["position_id"] = matching[0]
    
    state.setdefault("historical_heat", {})

    state["version"] = 3

    return state


# --------------------------------------------------
# Multiple backtest registry
# --------------------------------------------------

def load_backtest_index(filename):
    """
    Load the registry containing all available backtests.
    """

    filename = Path(filename)

    if not filename.exists():

        return {
            "backtests": [],
            "active_id": None
        }

    with open(
        filename,
        "r",
        encoding="utf-8"
    ) as file:

        index = json.load(file)

    index.setdefault(
        "backtests",
        []
    )

    index.setdefault(
        "active_id",
        None
    )

    return index


def save_backtest_index(
    filename,
    backtests,
    active_id
):
    """Save the multiple-backtest registry."""

    filename = Path(filename)

    filename.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    index = {
        "backtests": backtests,
        "active_id": active_id
    }

    temporary_file = filename.with_suffix(
        filename.suffix + ".tmp"
    )

    with open(
        temporary_file,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            index,
            file,
            indent=4
        )

    temporary_file.replace(filename)


# --------------------------------------------------
# End of portfolio.py
# --------------------------------------------------
