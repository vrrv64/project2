import os
import sys

SCRIPT_DIR = os.path.dirname(
    os.path.abspath(__file__)
)

sys.path.insert(0, SCRIPT_DIR)

import api


db = api.get_db()

try:
    api.init_db(db)

    portfolios = db.execute("""
        SELECT id, name
        FROM portfolios
        WHERE initial_capital IS NOT NULL
        ORDER BY id
    """).fetchall()

    for portfolio in portfolios:

        portfolio_id = portfolio["id"]

        try:
            db.execute("BEGIN IMMEDIATE")

            # Reconstruct authoritative FIFO allocations.
            api.rebuild_fifo(
                db,
                portfolio_id
            )

            # Full rebuild: no from_date argument.
            api.rebuild_portfolio_performance(
                db,
                portfolio_id
            )

            db.commit()

            print(
                "SUCCESS:",
                portfolio["name"],
                portfolio_id
            )

        except Exception as exc:

            db.rollback()

            print(
                "FAILED:",
                portfolio["name"],
                portfolio_id,
                str(exc)
            )

finally:
    db.close()
