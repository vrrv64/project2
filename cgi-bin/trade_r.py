"""
Individual BUY-lot R tracking.

Each BUY transaction is an independent lot.

FIFO SELL allocations determine how much of each BUY lot
has been sold. Stock splits adjust the quantities and prices
of the affected lots.

Historical episode records are retained separately for
read-only legacy history compatibility.
"""

from collections import defaultdict

EPSILON = 0.000000001


def get_trade_r_history(db, portfolio_id):
    """
    Read-only access to legacy episode history.

    This function does not create, update or synchronize
    episodes. It is retained temporarily for compatibility
    with previously archived historical records.
    """

    rows = db.execute("""
        SELECT
            h.*,
            COALESCE((
                SELECT SUM(
                    sa.quantity * s.price
                    - sa.cost_basis
                    - (
                        COALESCE(s.fees, 0) * sa.quantity
                        / NULLIF(s.quantity, 0)
                    )
                )
                FROM trade_r_episode_buys eb
                JOIN sale_allocations sa
                    ON sa.buy_trade_id = eb.buy_trade_id
                JOIN trades s
                    ON s.id = sa.sell_trade_id
                WHERE eb.episode_id = h.episode_id
            ), 0) AS realized_pl
        FROM trade_r_history h
        WHERE h.portfolio_id = ?
        ORDER BY h.closed_date DESC, h.episode_id DESC
    """, (portfolio_id,)).fetchall()

    result = []

    for row in rows:
        item = dict(row)

        risk = float(item["total_initial_risk_amount"])
        realized = float(item["realized_pl"])

        item["realized_r"] = (
            realized / risk
            if risk > 0
            else None
        )

        result.append(item)

    return result

def build_trade_lots(db, portfolio_id, symbol=None):
    """
    Reconstruct BUY lots using the application's authoritative
    sale_allocations table.

    Sale quantities are applied at the share basis applicable
    on the date of each SELL. Subsequent splits adjust only
    quantities still held.
    """

    params = [portfolio_id]
    symbol_filter = ""

    if symbol:
        symbol_filter = " AND symbol = ?"
        params.append(symbol)

    trades = db.execute("""
        SELECT *
        FROM trades
        WHERE portfolio_id = ?
        """ + symbol_filter + """
        ORDER BY symbol, trade_date, id
    """, params).fetchall()

    allocation_rows = db.execute("""
        SELECT
            sa.sell_trade_id,
            sa.buy_trade_id,
            sa.quantity,
            sa.unit_cost,
            sa.cost_basis,
            s.price AS sell_price,
            s.fees AS sell_fees,
            s.quantity AS sell_quantity,
            s.trade_date AS sell_date
        FROM sale_allocations sa
        JOIN trades s
            ON s.id = sa.sell_trade_id
        WHERE s.portfolio_id = ?
        ORDER BY s.trade_date, s.id, sa.id
    """, (portfolio_id,)).fetchall()

    allocations_by_sell = {}

    for allocation in allocation_rows:
        allocations_by_sell.setdefault(
            allocation["sell_trade_id"], []
        ).append(dict(allocation))

    results = []
    lots_by_id = {}
    open_by_symbol = {}

    for trade in trades:

        symbol = trade["symbol"]
        trade_type = trade["type"]

        if trade_type == "BUY":

            quantity = float(trade["quantity"])
            price = float(trade["price"])
            buy_fees = float(trade["fees"] or 0)

            if quantity <= EPSILON:
                continue

            effective_entry_price = price

            lot = {
                "buy_trade_id": trade["id"],
                "portfolio_id": portfolio_id,
                "symbol": symbol,
                "trade_date": trade["trade_date"],

                "original_quantity": quantity,
                "opening_quantity": quantity,
                "remaining_quantity": quantity,
                "sold_quantity": 0.0,

                "original_entry_price": effective_entry_price,
                "entry_price": effective_entry_price,
                "buy_fees": buy_fees,

                "split_multiplier": 1.0,
                "applied_split_ids": [],

                "realized_proceeds": 0.0,
                "realized_cost_basis": 0.0,
                "realized_pl": 0.0,

                "sales": [],
                "last_sell_date": None
            }

            results.append(lot)
            lots_by_id[trade["id"]] = lot

            open_by_symbol.setdefault(symbol, []).append(lot)

        elif trade_type == "SPLIT":

            numerator = float(trade["split_numerator"])
            denominator = float(trade["split_denominator"])

            multiplier = numerator / denominator

            if multiplier <= 0:
                raise ValueError("Invalid stock split.")

            for lot in open_by_symbol.get(symbol, []):

                if lot["remaining_quantity"] <= EPSILON:
                    continue

                lot["applied_split_ids"].append(trade["id"])

                lot["remaining_quantity"] *= multiplier
                lot["opening_quantity"] *= multiplier
                lot["entry_price"] /= multiplier
                lot["split_multiplier"] *= multiplier

        elif trade_type == "SELL":

            allocations = allocations_by_sell.get(
                trade["id"], []
            )

            allocated_quantity = sum(
                float(a["quantity"]) for a in allocations
            )

            sell_quantity = float(trade["quantity"])

            if abs(allocated_quantity - sell_quantity) > EPSILON:
                raise ValueError(
                    "FIFO allocations do not match SELL "
                    "transaction #{}".format(trade["id"])
                )

            for allocation in allocations:

                lot = lots_by_id.get(
                    allocation["buy_trade_id"]
                )

                if not lot or lot["symbol"] != symbol:
                    raise ValueError(
                        "Invalid BUY allocation for SELL #{}".format(
                            trade["id"]
                        )
                    )

                consumed = float(allocation["quantity"])

                if consumed <= EPSILON:
                    continue

                if consumed > lot["remaining_quantity"] + EPSILON:
                    raise ValueError(
                        "SELL allocation exceeds remaining "
                        "quantity for BUY #{}".format(
                            lot["buy_trade_id"]
                        )
                    )

                lot["remaining_quantity"] = max(
                    0.0,
                    lot["remaining_quantity"] - consumed
                )

                gross_proceeds = (
                    consumed * float(allocation["sell_price"])
                )

                allocated_sell_fees = (
                    float(allocation["sell_fees"] or 0)
                    * consumed
                    / float(allocation["sell_quantity"])
                )

                proceeds = gross_proceeds - allocated_sell_fees

                cost_basis = float(allocation["cost_basis"])

                # Allocate BUY fees proportionately.
                # consumed is expressed in the share quantity
                # applicable on this SELL date. Convert it
                # back to original BUY quantity before allocation.
                original_quantity_sold = (
                    consumed / lot["split_multiplier"]
                )

                allocated_buy_fees = (
                    float(lot["buy_fees"])
                    * original_quantity_sold
                    / float(lot["original_quantity"])
                )

                realized_pl = (
                    proceeds
                    - cost_basis
                    - allocated_buy_fees
                )

                lot["sold_quantity"] += (
                    consumed / lot["split_multiplier"]
                )

                lot["realized_proceeds"] += proceeds
                lot["realized_cost_basis"] += cost_basis
                lot["realized_pl"] += realized_pl

                lot["last_sell_date"] = allocation["sell_date"]

                lot["sales"].append({
                    "sell_trade_id": allocation["sell_trade_id"],
                    "sell_date": allocation["sell_date"],
                    "quantity": consumed,
                    "sell_price": float(allocation["sell_price"]),
                    "proceeds": proceeds,
                    "cost_basis": cost_basis,
                    "gross_proceeds": gross_proceeds,
                    "buy_fees": allocated_buy_fees,
                    "sell_fees": allocated_sell_fees,
                    "realized_pl": realized_pl
                })

    return results


def get_trade_lot_performance(
    db,
    portfolio_id,
    symbol=None
):
    """
    Return individual BUY lot performance, including
    partially sold and fully closed lots.
    """

    lots = build_trade_lots(
        db,
        portfolio_id,
        symbol
    )

    results = []

    for lot in lots:

        config = get_trade_lot_config(
            db,
            lot["buy_trade_id"]
        )

        config = normalize_trade_lot_config(
            config,
            lot
        )

        remaining = float(lot["remaining_quantity"])
        initial_risk = None
        realized_r = None
        remaining_initial_risk = None

        if config:

            initial_risk = float(
                config["total_initial_risk_amount"]
            )

            if initial_risk > EPSILON:
                realized_r = (
                    lot["realized_pl"] / initial_risk
                )

            remaining_initial_risk = (
                float(config["initial_risk_per_share"])
                * remaining
            )

        acquisition_cost = (
            float(lot["original_entry_price"])
            * float(lot["original_quantity"])
        )

        return_percent = (
            lot["realized_pl"] / acquisition_cost * 100.0
            if acquisition_cost > EPSILON
            else None
        )

        closed = remaining <= EPSILON

        results.append({
            **lot,

            "status": "CLOSED" if closed else "OPEN",

            "closed_date": (
                lot["last_sell_date"] if closed else None
            ),

            "config": config,

            "r_configured": config is not None,

            "initial_risk": initial_risk,

            "remaining_initial_risk": remaining_initial_risk,

            "return_percent": return_percent,

            "realized_r": realized_r,

            "realized_quantity_percent": (
                lot["sold_quantity"]
                / lot["original_quantity"] * 100.0
                if lot["original_quantity"] > EPSILON
                else None
            )
        })

    return results


def get_trade_lot_config(db, buy_trade_id):
    row = db.execute("""
        SELECT *
        FROM trade_r_lot_configs
        WHERE buy_trade_id = ?
    """, (buy_trade_id,)).fetchone()

    return dict(row) if row else None

def normalize_trade_lot_config(config, lot):
    """
    Return an R configuration using fee-exclusive entry
    and risk calculations.

    Existing stop prices are preserved.
    """

    if not config:
        return None

    config = dict(config)

    entry_price = float(lot["entry_price"])
    opening_quantity = float(lot["opening_quantity"])
    initial_stop = float(config["initial_stop"])

    risk_per_share = entry_price - initial_stop

    # A configuration whose stop is at or above entry
    # is no longer a valid long-position risk baseline.
    if risk_per_share <= EPSILON:
        config["entry_price"] = entry_price
        config["initial_risk_per_share"] = 0.0
        config["opening_risk_amount"] = 0.0
        config["total_initial_risk_amount"] = 0.0
        config["risk_configuration_valid"] = False
        return config

    risk_amount = risk_per_share * opening_quantity

    config["entry_price"] = entry_price
    config["initial_risk_per_share"] = risk_per_share
    config["opening_risk_amount"] = risk_amount
    config["total_initial_risk_amount"] = risk_amount
    config["risk_configuration_valid"] = True

    return config

def archive_closed_trade_lot_r_progress(
    db,
    portfolio_id,
    symbol=None
):
    """
    Archive R-level progress for fully closed BUY lots.

    Permanent lot configurations are never deleted.

    This function must be called inside the transaction
    that updates/rebuilds FIFO allocations.

    Partially sold lots retain their active progress.

    The operation is idempotent.
    """

    lots = build_trade_lots(
        db,
        portfolio_id,
        symbol
    )

    archived_buy_ids = []

    for lot in lots:

        if float(lot["remaining_quantity"]) > EPSILON:
            continue

        buy_trade_id = int(lot["buy_trade_id"])

        # Copy active progress into the historical table.
        db.execute("""
            INSERT OR IGNORE INTO
                trade_lot_r_level_history (
                    portfolio_id,
                    buy_trade_id,
                    r_level,
                    reached,
                    progress_updated_at
                )
            SELECT
                portfolio_id,
                buy_trade_id,
                r_level,
                reached,
                updated_at
            FROM trade_lot_r_level_progress
            WHERE portfolio_id = ?
              AND buy_trade_id = ?
        """, (
            portfolio_id,
            buy_trade_id
        ))

        copied = db.execute(
            "SELECT changes()"
        ).fetchone()[0]

        # Delete active progress only after the archive
        # insertion has completed successfully.
        db.execute("""
            DELETE FROM trade_lot_r_level_progress
            WHERE portfolio_id = ?
              AND buy_trade_id = ?
        """, (
            portfolio_id,
            buy_trade_id
        ))

        if copied > 0:
            archived_buy_ids.append(buy_trade_id)

    return archived_buy_ids

def get_trade_lot_configs(db, portfolio_id, symbol=None):
    params = [portfolio_id]
    symbol_filter = ""

    if symbol:
        symbol_filter = " AND symbol = ?"
        params.append(symbol)

    rows = db.execute("""
        SELECT
            c.*,
            t.symbol,
            t.trade_date,
            t.quantity AS original_quantity,
            t.price AS original_entry_price
        FROM trade_r_lot_configs c
        JOIN trades t
            ON t.id = c.buy_trade_id
        WHERE t.portfolio_id = ?
        """ + symbol_filter + """
        ORDER BY t.trade_date, t.id
    """, params).fetchall()

    return [dict(row) for row in rows]


def save_trade_lot_config(
    db,
    buy_trade_id,
    initial_stop,
    current_stop=None
):
    """
    Create an independent R configuration for one BUY.

    Entry price and opening quantity are reconstructed from
    transaction history, including stock splits.
    """

    buy_trade_id = int(buy_trade_id)
    initial_stop = float(initial_stop)

    trade = db.execute("""
        SELECT id, type, quantity, portfolio_id
        FROM trades
        WHERE id = ?
    """, (buy_trade_id,)).fetchone()

    if not trade or trade["type"] != "BUY":
        raise ValueError("Invalid BUY transaction.")

    if get_trade_lot_config(db, buy_trade_id):
        raise ValueError(
            "Initial R configuration already exists."
        )

    lots = build_trade_lots(
        db,
        trade["portfolio_id"]
    )

    lot = next(
        (
            item for item in lots
            if item["buy_trade_id"] == buy_trade_id
        ),
        None
    )

    if not lot:
        raise ValueError("BUY lot could not be reconstructed.")

    if lot["remaining_quantity"] <= EPSILON:
        raise ValueError("Cannot configure a fully sold lot.")

    entry_price = float(lot["entry_price"])

    # Original quantity adjusted for all subsequent splits.
    opening_quantity = (
        float(trade["quantity"]) *
        float(lot["split_multiplier"])
    )

    if entry_price <= 0 or initial_stop <= 0:
        raise ValueError("Prices must be positive.")

    if initial_stop >= entry_price:
        raise ValueError(
            "Initial stop must be below entry price."
        )

    if current_stop is None:
        current_stop = initial_stop

    current_stop = float(current_stop)

    if current_stop <= 0:
        raise ValueError("Current stop must be positive.")

    risk_per_share = entry_price - initial_stop
    risk_amount = risk_per_share * opening_quantity

    db.execute("""
        INSERT INTO trade_r_lot_configs (
            buy_trade_id,
            entry_price,
            initial_stop,
            current_stop,
            initial_risk_per_share,
            opening_risk_amount,
            total_initial_risk_amount
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (
        buy_trade_id,
        entry_price,
        initial_stop,
        current_stop,
        risk_per_share,
        risk_amount,
        risk_amount
    ))

    return get_trade_lot_config(
        db,
        buy_trade_id
    )


def update_trade_lot_current_stop(
    db,
    buy_trade_id,
    current_stop
):
    """
    Update only the current stop of one BUY lot.
    Initial stop and initial risk remain unchanged.
    """

    buy_trade_id = int(buy_trade_id)
    current_stop = float(current_stop)

    if current_stop <= 0:
        raise ValueError("Current stop must be positive.")

    existing = get_trade_lot_config(
        db,
        buy_trade_id
    )

    if not existing:
        raise ValueError(
            "Configure the initial stop before updating "
            "the current stop."
        )

    db.execute("""
        UPDATE trade_r_lot_configs
        SET
            current_stop = ?,
            updated_at = CURRENT_TIMESTAMP
        WHERE buy_trade_id = ?
    """, (
        current_stop,
        buy_trade_id
    ))

    return get_trade_lot_config(
        db,
        buy_trade_id
    )

def adjust_trade_lot_stops_for_split(
    db,
    portfolio_id,
    symbol,
    multiplier,
    split_trade_id
):
    multiplier = float(multiplier)
    split_trade_id = int(split_trade_id)

    if multiplier <= 0:
        raise ValueError("Invalid split multiplier.")

    lots = build_trade_lots(
        db,
        portfolio_id,
        symbol
    )

    for lot in lots:

        # Only adjust lots that were open when this
        # particular split occurred.
        if split_trade_id not in lot["applied_split_ids"]:
            continue

        config = get_trade_lot_config(
            db,
            lot["buy_trade_id"]
        )

        if not config:
            continue

        db.execute("""
            UPDATE trade_r_lot_configs
            SET
                entry_price = entry_price / ?,
                initial_stop = initial_stop / ?,
                current_stop = current_stop / ?,
                initial_risk_per_share =
                    initial_risk_per_share / ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE buy_trade_id = ?
        """, (
            multiplier,
            multiplier,
            multiplier,
            multiplier,
            lot["buy_trade_id"]
        ))


def get_trade_lot_performance_metrics(
    db,
    portfolio_id
):
    """
    Calculate performance metrics using individual BUY lots.

    Fully closed lots count as completed trades.
    Partially sold lots remain open.
    R statistics include only lots with valid R configurations.
    """

    lots = get_trade_lot_performance(
        db,
        portfolio_id
    )

    closed = [
        lot for lot in lots
        if lot["status"] == "CLOSED"
    ]

    open_lots = [
        lot for lot in lots
        if lot["status"] == "OPEN"
    ]

    wins = [
        lot for lot in closed
        if lot["realized_pl"] > EPSILON
    ]

    losses = [
        lot for lot in closed
        if lot["realized_pl"] < -EPSILON
    ]

    breakeven = (
        len(closed) - len(wins) - len(losses)
    )

    total_pl = sum(
        lot["realized_pl"] for lot in lots
    )

    closed_lots_realized_pl = sum(
        lot["realized_pl"] for lot in closed
    )

    gross_profit = sum(
        lot["realized_pl"] for lot in wins
    )

    gross_loss = abs(sum(
        lot["realized_pl"] for lot in losses
    ))

    profit_factor = (
        gross_profit / gross_loss
        if gross_loss > EPSILON
        else None
    )

    win_rate = (
        len(wins) / len(closed) * 100.0
        if closed else None
    )

    # Percentage returns for completed BUY lots.
    # If any completed lot has no meaningful acquisition
    # cost, percentage averages cannot be reported reliably.

    if any(
        lot["return_percent"] is None
        for lot in closed
    ):
        average_win_percent = None
        average_loss_percent = None

    else:
        winning_returns = [
            lot["return_percent"]
            for lot in wins
        ]

        losing_returns = [
            lot["return_percent"]
            for lot in losses
        ]

        average_win_percent = (
            sum(winning_returns) / len(winning_returns)
            if winning_returns else None
        )

        average_loss_percent = (
            sum(losing_returns) / len(losing_returns)
            if losing_returns else None
        )

    # R statistics only use completed lots with a valid
    # original risk baseline.
    configured = [
        lot for lot in closed
        if lot["realized_r"] is not None
    ]

    winning_r = [
        lot["realized_r"] for lot in configured
        if lot["realized_r"] > EPSILON
    ]

    losing_r = [
        lot["realized_r"] for lot in configured
        if lot["realized_r"] < -EPSILON
    ]

    all_r = [
        lot["realized_r"] for lot in configured
    ]

    gross_r_profit = sum(winning_r)

    gross_r_loss = abs(sum(losing_r))

    profit_factor_r = (
        gross_r_profit / gross_r_loss
        if gross_r_loss > EPSILON
        else None
    )

    open_realized_pl = sum(
        lot["realized_pl"] for lot in open_lots
    )

    open_configured = [
        lot for lot in open_lots
        if lot["realized_r"] is not None
    ]

    return {
        "basis": "individual_buy_lots",

        "total_buy_lots": len(lots),

        "completed_trades": len(closed),
        "open_trades": len(open_lots),

        "winning_trades": len(wins),
        "losing_trades": len(losses),
        "breakeven_trades": breakeven,

        "win_rate": win_rate,

        "net_realized_pl": total_pl,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "profit_factor": profit_factor,
        "average_win_percent": average_win_percent,
        "average_loss_percent": average_loss_percent,

        "configured_completed_trades": len(configured),
        "unconfigured_completed_trades": (
            len(closed) - len(configured)
        ),

        "r_metrics": {
            "total_trades": len(configured),

            "average_r": (
                sum(all_r) / len(all_r)
                if all_r else None
            ),

            "average_win_r": (
                sum(winning_r) / len(winning_r)
                if winning_r else None
            ),

            "average_loss_r": (
                sum(losing_r) / len(losing_r)
                if losing_r else None
            ),

            "profit_factor_r": profit_factor_r
        },

        "open_lots_realized_pl": open_realized_pl,

        "closed_lots_realized_pl": closed_lots_realized_pl,

        "open_lots_with_r_config": len(open_configured)
    }

