
import sys
import pandas as pd

from pathlib import Path
from PyQt5.QtCore import Qt, QDate
from PyQt5.QtWidgets import (
    QApplication,
    QMainWindow,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QSplitter,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QDateEdit,
    QMessageBox,
    QHeaderView,
    QAbstractItemView,
)

from util import calculate_trade_return

# --------------------------------------------------
# Configuration
# --------------------------------------------------

CANDIDATES_CSV = "candidates.csv"
BASE_DIRECTORY = "data"


# --------------------------------------------------
# Main application
# --------------------------------------------------


def calculate_adjusted_entry(
    ticker: str,
    entry_date: str,
    csv_entry_price: float,
    csv_stop_price: float,
    base_directory: str,
    entry_buffer: float = 0.02,
):
    """
    Calculate simulated entry and stop using the historical
    stock data rather than the CSV prices.

    Rules:
    1. Find previous trading day's close.
    2. Set buy stop at previous close + entry_buffer.
    3. If opening price is above buy stop, fill at opening price.
    4. Otherwise, if day's high reaches buy stop, fill at buy stop.
    5. If day's high never reaches buy stop, no trade.
    6. Preserve original CSV percentage risk.
    """

    filename = f"{ticker.lower()}.us.txt"

    matches = list(Path(base_directory).rglob(filename))

    if not matches:
        raise FileNotFoundError(
            f"Could not find {filename} under {base_directory}"
        )

    if len(matches) > 1:
        raise ValueError(
            f"Multiple files found for {filename}: {matches}"
        )

    columns = [
        "ticker", "period", "date", "time",
        "open", "high", "low", "close",
        "volume", "openint"
    ]

    df = pd.read_csv(
        matches[0],
        header=0,
        names=columns
    )

    df["date"] = pd.to_datetime(
        df["date"].astype(str),
        format="%Y%m%d"
    )

    numeric_columns = ["open", "high", "low", "close"]

    df[numeric_columns] = df[numeric_columns].apply(
        pd.to_numeric,
        errors="coerce"
    )

    df = (
        df.dropna(subset=["date"] + numeric_columns)
        .sort_values("date")
        .drop_duplicates(subset=["date"])
        .reset_index(drop=True)
    )

    entry_date = pd.Timestamp(entry_date)

    # Find previous trading day
    previous_days = df[df["date"] < entry_date]

    if previous_days.empty:
        raise ValueError(
            f"No previous trading data available for {entry_date.date()}"
        )

    previous_row = previous_days.iloc[-1]

    previous_close = float(previous_row["close"])

    # Find entry date OHLC
    entry_rows = df[df["date"] == entry_date]

    if entry_rows.empty:
        raise ValueError(
            f"No trading data available for {entry_date.date()}"
        )

    entry_row = entry_rows.iloc[0]

    daily_open = float(entry_row["open"])
    daily_high = float(entry_row["high"])

    # Original percentage risk
    original_risk_pct = (
        csv_stop_price / csv_entry_price
    )

    # Simulated buy stop
    buy_stop_price = previous_close + entry_buffer

    # Check whether buy stop was triggered
    if daily_high < buy_stop_price:

        return {
            "entered": False,
            "reason": "BUY_STOP_NOT_TRIGGERED",
            "previous_close": previous_close,
            "buy_stop_price": round(buy_stop_price, 4),
            "entry_price": None,
            "initial_stop": None,
        }

    # Handle opening gap above buy stop
    if daily_open >= buy_stop_price:
        actual_entry_price = daily_open
        gap_up = True
    else:
        actual_entry_price = buy_stop_price
        gap_up = False

    # Preserve original percentage risk
    adjusted_stop = (
        actual_entry_price * original_risk_pct
    )

    return {
        "entered": True,
        "previous_close": round(previous_close, 4),
        "buy_stop_price": round(buy_stop_price, 4),
        "entry_price": round(actual_entry_price, 4),
        "initial_stop": round(adjusted_stop, 4),
        "original_risk_pct": round(
            (original_risk_pct - 1) * 100, 4
        ),
        "gap_up": gap_up,
    }

class StockBacktestUI(QMainWindow):

    def __init__(self):

        super().__init__()

        self.setWindowTitle("Stock Backtest Timeline")
        self.resize(1250, 800)

        # Load candidate stocks
        self.candidates = pd.read_csv(CANDIDATES_CSV)

        required_columns = [
            "Stock",
            "Score",
            "Entry date",
            "Entry price",
            "Initial stop"
        ]

        missing = [
            col for col in required_columns
            if col not in self.candidates.columns
        ]

        if missing:
            raise ValueError(
                f"Missing CSV columns: {missing}"
            )

        self.candidates["Entry date"] = pd.to_datetime(
            self.candidates["Entry date"]
        )

        self.candidates = (
            self.candidates
            .sort_values(["Entry date", "Score"],
                         ascending=[True, False])
            .reset_index(drop=True)
        )

        # Added stocks and their backtest results
        self.added_stocks = {}

        # Consolidated event history
        self.all_events = []

        # Initial current date = first date in CSV
        first_date = self.candidates["Entry date"].min()

        self.current_date = first_date

        self.init_ui()

        self.refresh_candidates()
        self.refresh_added_stocks()
        self.refresh_events()

    # --------------------------------------------------
    # Build UI
    # --------------------------------------------------

    def init_ui(self):

        central = QWidget()
        self.setCentralWidget(central)

        main_layout = QVBoxLayout(central)

        # ----------------------------------------------
        # Current date controls
        # ----------------------------------------------

        date_layout = QHBoxLayout()

        date_layout.addWidget(
            QLabel("Current Date:")
        )

        self.date_picker = QDateEdit()

        self.date_picker.setCalendarPopup(True)
        self.date_picker.setDisplayFormat("yyyy-MM-dd")

        self.date_picker.setDate(
            QDate(
                self.current_date.year,
                self.current_date.month,
                self.current_date.day
            )
        )

        self.date_picker.dateChanged.connect(
            self.on_date_changed
        )

        date_layout.addWidget(self.date_picker)

        date_layout.addStretch()

        self.status_label = QLabel()

        date_layout.addWidget(self.status_label)

        main_layout.addLayout(date_layout)

        # ----------------------------------------------
        # Main splitter
        # ----------------------------------------------

        splitter = QSplitter(Qt.Vertical)

        # ----------------------------------------------
        # Candidate stocks
        # ----------------------------------------------

        candidate_widget = QWidget()
        candidate_layout = QVBoxLayout(candidate_widget)

        candidate_layout.addWidget(
            QLabel("Candidate Stocks")
        )

        self.candidate_table = QTableWidget()

        self.candidate_table.setColumnCount(5)

        self.candidate_table.setHorizontalHeaderLabels([
            "Stock",
            "Score",
            "Entry Date",
            "Entry Price",
            "Initial Stop"
        ])

        self.configure_table(self.candidate_table)

        candidate_layout.addWidget(
            self.candidate_table
        )

        button_layout = QHBoxLayout()

        self.add_button = QPushButton("Add Selected Stock")

        self.add_button.clicked.connect(
            self.add_selected_stock
        )

        self.remove_button = QPushButton("Remove Selected Stock")
        self.remove_button.clicked.connect(
            self.remove_selected_stock
        )

        button_layout.addStretch()
        button_layout.addWidget(self.add_button)
        button_layout.addWidget(self.remove_button)

        candidate_layout.addLayout(button_layout)

        splitter.addWidget(candidate_widget)

        # ----------------------------------------------
        # Added stocks
        # ----------------------------------------------

        added_widget = QWidget()
        added_layout = QVBoxLayout(added_widget)

        added_layout.addWidget(
            QLabel("Added Stocks")
        )

        self.added_table = QTableWidget()

        self.added_table.setColumnCount(7)

        self.added_table.setHorizontalHeaderLabels([
            "Stock",
            "Entry Date",
            "Entry Price",
            "Initial Stop",
            "Exit Date",
            "Exit Price",
            "Return %"
        ])

        self.configure_table(self.added_table)

        added_layout.addWidget(
            self.added_table
        )

        splitter.addWidget(added_widget)

        # ----------------------------------------------
        # Consolidated event timeline
        # ----------------------------------------------

        event_widget = QWidget()
        event_layout = QVBoxLayout(event_widget)

        event_layout.addWidget(
            QLabel("Consolidated Event Timeline")
        )

        self.event_table = QTableWidget()

        self.event_table.setColumnCount(4)

        self.event_table.setHorizontalHeaderLabels([
            "Date",
            "Stock",
            "Event",
            "Price / Stop"
        ])

        self.configure_table(self.event_table)

        self.event_table.itemSelectionChanged.connect(
            self.on_event_selected
        )

        event_layout.addWidget(
            self.event_table
        )

        splitter.addWidget(event_widget)

        splitter.setSizes([250, 180, 370])

        main_layout.addWidget(splitter)

    # --------------------------------------------------
    # Table configuration
    # --------------------------------------------------

    def configure_table(self, table):

        table.setSelectionBehavior(
            QAbstractItemView.SelectRows
        )

        table.setSelectionMode(
            QAbstractItemView.SingleSelection
        )

        table.setEditTriggers(
            QAbstractItemView.NoEditTriggers
        )

        table.horizontalHeader().setSectionResizeMode(
            QHeaderView.Stretch
        )

        table.setAlternatingRowColors(True)

    # --------------------------------------------------
    # Populate candidate table
    # --------------------------------------------------

    def refresh_candidates(self):

        self.candidate_table.setRowCount(
            len(self.candidates)
        )

        for row_index, row in self.candidates.iterrows():

            values = [
                row["Stock"],
                row["Score"],
                row["Entry date"].strftime("%Y-%m-%d"),
                row["Entry price"],
                row["Initial stop"]
            ]

            for col_index, value in enumerate(values):

                item = QTableWidgetItem(str(value))

                item.setData(
                    Qt.UserRole,
                    row_index
                )

                self.candidate_table.setItem(
                    row_index,
                    col_index,
                    item
                )

    # --------------------------------------------------
    # Add selected stock
    # --------------------------------------------------

    def add_selected_stock(self):
    
        selected = self.candidate_table.selectionModel().selectedRows()
    
        if not selected:
            QMessageBox.warning(
                self,
                "No Selection",
                "Please select a candidate stock."
            )
            return
    
        row_index = selected[0].row()
    
        stock = str(
            self.candidates.iloc[row_index]["Stock"]
        ).strip()
    
        if stock in self.added_stocks:
            QMessageBox.information(
                self,
                "Already Added",
                f"{stock} has already been added."
            )
            return
    
        candidate = self.candidates.iloc[row_index]
    
        entry_date = candidate["Entry date"].strftime("%Y-%m-%d")
    
        csv_entry_price = float(candidate["Entry price"])
        csv_stop = float(candidate["Initial stop"])
    
        ticker = stock
    
        if ticker.upper().endswith(".US"):
            ticker = ticker[:-3]
    
        try:
    
            # ------------------------------------------
            # Calculate adjusted entry and stop
            # ------------------------------------------
    
            adjusted = calculate_adjusted_entry(
                ticker=ticker,
                entry_date=entry_date,
                csv_entry_price=csv_entry_price,
                csv_stop_price=csv_stop,
                base_directory=BASE_DIRECTORY,
                entry_buffer=0.02,
            )
    
            if not adjusted["entered"]:
    
                QMessageBox.information(
                    self,
                    "Buy Stop Not Triggered",
                    (
                        f"{stock} was not entered.\n\n"
                        f"Previous close: {adjusted['previous_close']}\n"
                        f"Buy stop: {adjusted['buy_stop_price']}\n\n"
                        "The day's high did not reach the buy stop."
                    )
                )
    
                return
    
            # ------------------------------------------
            # Run backtest with adjusted prices
            # ------------------------------------------
    
            result = calculate_trade_return(
                ticker=ticker,
                entry_date=entry_date,
                entry_price=adjusted["entry_price"],
                stop_loss=adjusted["initial_stop"],
                base_directory=BASE_DIRECTORY,
                slippage_pct=0.001,
                random_slippage=True,
                seed=42,
            )
    
            # Preserve original and adjusted entry details
            result["csv_entry_price"] = csv_entry_price
            result["csv_initial_stop"] = csv_stop
            result["previous_close"] = adjusted["previous_close"]
            result["buy_stop_price"] = adjusted["buy_stop_price"]
            result["gap_up"] = adjusted["gap_up"]
            result["original_risk_pct"] = adjusted["original_risk_pct"]
    
            # Store result
            self.added_stocks[stock] = result
    
            # Add events
            for event in result.get("events", []):
    
                event_with_stock = event.copy()
                event_with_stock["ticker"] = stock
    
                self.all_events.append(event_with_stock)
    
            self.sort_events()
    
            self.refresh_added_stocks()
            self.refresh_events()
    
            self.status_label.setText(
                f"{len(self.added_stocks)} stocks added"
            )
    
        except Exception as e:
    
            QMessageBox.critical(
                self,
                "Backtest Error",
                f"Could not backtest {stock}:\n\n{e}"
            )
   
    
    def remove_selected_stock(self):
    
        selected = self.added_table.selectionModel().selectedRows()
    
        if not selected:
            QMessageBox.warning(
                self,
                "No Selection",
                "Please select a stock from Added Stocks."
            )
            return
    
        row_index = selected[0].row()
    
        stock_item = self.added_table.item(row_index, 0)
    
        stock = stock_item.text()
    
        reply = QMessageBox.question(
            self,
            "Remove Stock",
            f"Remove {stock} and all its events?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No
        )
    
        if reply != QMessageBox.Yes:
            return
    
        # Remove stored backtest result
        self.added_stocks.pop(stock, None)
    
        # Remove all events belonging to this stock
        self.all_events = [
            event
            for event in self.all_events
            if event["ticker"] != stock
        ]
    
        self.sort_events()
    
        self.refresh_added_stocks()
        self.refresh_events()
    
        self.status_label.setText(
            f"{len(self.added_stocks)} stocks added"
        )
 
    # --------------------------------------------------
    # Sort consolidated events
    # --------------------------------------------------

    def sort_events(self):

        event_priority = {
            "ENTRY": 0,
            "STOP_RAISED": 1,
            "EXIT": 2
        }

        self.all_events.sort(
            key=lambda e: (
                e["date"],
                event_priority.get(e["type"], 99),
                e["ticker"]
            )
        )

    # --------------------------------------------------
    # Refresh added stocks table
    # --------------------------------------------------

    def refresh_added_stocks(self):

        self.added_table.setRowCount(
            len(self.added_stocks)
        )

        for row_index, (stock, result) in enumerate(
            self.added_stocks.items()
        ):

            values = [
                stock,
                result["entry_date"],
                result["entry_price"],
                f'{result["initial_stop_loss"]:.4f}',
                result["exit_date"] or "-",
                result["exit_price"] or "-",
                (
                    f'{result["return_pct"]:.2f}%'
                    if result["return_pct"] is not None
                    else "-"
                )
            ]

            for col_index, value in enumerate(values):

                self.added_table.setItem(
                    row_index,
                    col_index,
                    QTableWidgetItem(str(value))
                )

    # --------------------------------------------------
    # Refresh event timeline
    # --------------------------------------------------

    def refresh_events(self):

        current_date = self.current_date.strftime(
            "%Y-%m-%d"
        )

        # Only show events on or after current date
        visible_events = [
            event
            for event in self.all_events
            if event["date"] >= current_date
        ]

        self.event_table.setRowCount(
            len(visible_events)
        )

        for row_index, event in enumerate(visible_events):

            event_type = event["type"]

            if event_type == "ENTRY":

                description = "Entry"
                price = event["price"]

            elif event_type == "STOP_RAISED":

                description = "Stop Raised"
                price = event["stop"]

            elif event_type == "EXIT":

                description = "Exit"
                price = event["price"]

            else:

                description = event_type
                price = ""

            values = [
                event["date"],
                event["ticker"],
                description,
                f"{price:,.4f}" if price != "" else ""
            ]

            for col_index, value in enumerate(values):

                item = QTableWidgetItem(str(value))

                item.setData(
                    Qt.UserRole,
                    event["date"]
                )

                self.event_table.setItem(
                    row_index,
                    col_index,
                    item
                )

    # --------------------------------------------------
    # Current date changed manually
    # --------------------------------------------------

    def on_date_changed(self, qdate):

        self.current_date = pd.Timestamp(
            qdate.toString("yyyy-MM-dd")
        )

        self.refresh_events()

    # --------------------------------------------------
    # Select event to change current date
    # --------------------------------------------------

    def on_event_selected(self):

        selected = self.event_table.selectionModel().selectedRows()

        if not selected:
            return

        row = selected[0].row()

        date_item = self.event_table.item(row, 0)

        if date_item is None:
            return

        selected_date = pd.Timestamp(
            date_item.text()
        )

        self.current_date = selected_date

        qdate = QDate(
            selected_date.year,
            selected_date.month,
            selected_date.day
        )

        self.date_picker.blockSignals(True)

        self.date_picker.setDate(qdate)

        self.date_picker.blockSignals(False)

        self.refresh_events()


# --------------------------------------------------
# Application entry point
# --------------------------------------------------

if __name__ == "__main__":

    app = QApplication(sys.argv)

    window = StockBacktestUI()

    window.show()

    sys.exit(app.exec_())

