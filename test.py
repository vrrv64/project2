import sys
import math
import pandas as pd

from pathlib import Path

from PyQt5.QtCore import Qt, QDate
from PyQt5.QtGui import QColor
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
    QTabWidget,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QDoubleSpinBox,
    QLineEdit,
    QFileDialog,
)

from util import calculate_trade_return

from portfolio import (
    DEFAULT_CAPITAL,
    STATE_FILE,
    build_portfolio,
    calculate_quantity,
    calculate_roe,
    save_state,
    load_state,
)

# --------------------------------------------------
# Configuration
# --------------------------------------------------

CANDIDATES_CSV = "candidates.csv"
BASE_DIRECTORY = "data/"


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


class PositionDialog(QDialog):

    def __init__(
        self,
        stock,
        entry_price,
        initial_stop,
        trading_capital,
        parent=None
    ):
        super().__init__(parent)

        self.setWindowTitle(f"Position Size - {stock}")
        self.setMinimumWidth(350)

        self.entry_price = float(entry_price)
        self.initial_stop = float(initial_stop)
        self.trading_capital = float(trading_capital)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.roe_input = QLineEdit()
        self.roe_input.setPlaceholderText(
            "Optional, e.g. 1.0"
        )

        self.quantity_input = QDoubleSpinBox()
        self.quantity_input.setDecimals(0)
        self.quantity_input.setRange(1, 100000000)
        self.quantity_input.setValue(100)
        self.quantity_input.setSingleStep(1)

        self.risk_info = QLabel()

        stop_pct = (
            (self.entry_price - self.initial_stop)
            / self.entry_price * 100
        )

        self.risk_info.setText(
            f"Entry: {self.entry_price:.4f} | "
            f"Stop: {self.initial_stop:.4f} | "
            f"Stop distance: {stop_pct:.2f}%"
        )

        form.addRow("Risk on Equity (%):", self.roe_input)
        form.addRow("Quantity:", self.quantity_input)

        layout.addWidget(self.risk_info)
        layout.addLayout(form)

        self.roe_input.textChanged.connect(
            self.on_roe_changed
        )

        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok |
            QDialogButtonBox.Cancel
        )

        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout.addWidget(buttons)

    def on_roe_changed(self, text):

        text = text.strip()

        if not text:
            return

        try:
            roe = float(text)

            if roe <= 0:
                return

            quantity = calculate_quantity(
                roe,
                self.trading_capital,
                self.entry_price,
                self.initial_stop
            )

            if quantity >= 1:
                self.quantity_input.setValue(quantity)

        except (ValueError, ZeroDivisionError):
            pass

    def get_values(self):

        quantity = int(
            self.quantity_input.value()
        )

        roe_text = self.roe_input.text().strip()

        if roe_text:
            roe = float(roe_text)

            if roe <= 0:
                raise ValueError("ROE must be positive.")

            roe_source = "manual"

        else:
            roe = calculate_roe(
                quantity,
                self.trading_capital,
                self.entry_price,
                self.initial_stop
            )

            roe_source = "calculated"

        return {
            "quantity": quantity,
            "roe": roe,
            "roe_source": roe_source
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

        
        self.added_stocks = {}
        self.all_events = []
        
        self.initial_capital = DEFAULT_CAPITAL
        self.state_file = STATE_FILE
        
        first_date = self.candidates["Entry date"].min()
        self.current_date = first_date
        
        self.load_saved_state()
        
        self.init_ui()
       
        self.capital_input.blockSignals(True) 
        self.capital_input.setValue(self.initial_capital)
        self.capital_input.blockSignals(False)
        
        self.refresh_candidates()
        self.refresh_added_stocks()
        self.refresh_events()
        self.refresh_portfolio()

    # --------------------------------------------------
    # Build UI
    # --------------------------------------------------

    def init_ui(self):
    
        central = QWidget()
        self.setCentralWidget(central)
    
        main_layout = QVBoxLayout(central)
    
        # ------------------------------------------
        # Capital and persistence controls
        # ------------------------------------------
    
        settings_layout = QHBoxLayout()
    
        settings_layout.addWidget(
            QLabel("Initial Capital:")
        )
    
        self.capital_input = QDoubleSpinBox()
        self.capital_input.setRange(1, 100000000000)
        self.capital_input.setDecimals(2)
        self.capital_input.setSingleStep(1000)
    
        self.capital_input.valueChanged.connect(
            self.on_capital_changed
        )
    
        settings_layout.addWidget(self.capital_input)
    
        save_button = QPushButton("Save State")
        save_button.clicked.connect(self.save_state_as)
    
        load_button = QPushButton("Load State")
        load_button.clicked.connect(self.load_state_from_file)
    
        settings_layout.addWidget(save_button)
        settings_layout.addWidget(load_button)
        settings_layout.addStretch()
    
        main_layout.addLayout(settings_layout)
    
        # ------------------------------------------
        # Persistent portfolio summary
        # ------------------------------------------
    
        summary_layout = QHBoxLayout()
    
        self.trading_capital_label = QLabel()
        self.cash_label = QLabel()
        self.realized_label = QLabel()
        self.unrealized_label = QLabel()
        self.heat_label = QLabel()
    
        for label in [
            self.trading_capital_label,
            self.cash_label,
            self.realized_label,
            self.unrealized_label,
            self.heat_label
        ]:
            label.setStyleSheet(
                "font-weight: bold; padding: 5px;"
            )
            summary_layout.addWidget(label)
    
        main_layout.addLayout(summary_layout)
    
        # ------------------------------------------
        # Tabs
        # ------------------------------------------
    
        self.tabs = QTabWidget()
    
        # Timeline tab
        timeline_widget = QWidget()
        timeline_layout = QVBoxLayout(timeline_widget)
    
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
    
        self.status_label = QLabel()
        date_layout.addWidget(self.status_label)
    
        date_layout.addStretch()
    
        timeline_layout.addLayout(date_layout)
    
        splitter = QSplitter(Qt.Vertical)
    
        # Candidate stocks
        candidate_widget = QWidget()
        candidate_layout = QVBoxLayout(candidate_widget)
    
        candidate_layout.addWidget(
            QLabel("Candidate Stocks")
        )
    
        self.candidate_table = QTableWidget()
        self.candidate_table.setColumnCount(5)
    
        self.candidate_table.setHorizontalHeaderLabels([
            "Stock", "Score", "Entry Date",
            "Entry Price", "Initial Stop"
        ])
    
        self.configure_table(self.candidate_table)
    
        candidate_layout.addWidget(self.candidate_table)
    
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
    
        # Added stocks
        added_widget = QWidget()
        added_layout = QVBoxLayout(added_widget)
    
        added_layout.addWidget(QLabel("Added Stocks"))
    
        self.added_table = QTableWidget()
        self.added_table.setColumnCount(7)
    
        self.added_table.setHorizontalHeaderLabels([
            "Stock", "Entry Date", "Entry Price",
            "Initial Stop", "Exit Date",
            "Exit Price", "Return %"
        ])
    
        self.configure_table(self.added_table)
        added_layout.addWidget(self.added_table)
    
        splitter.addWidget(added_widget)
    
        # Event timeline
        event_widget = QWidget()
        event_layout = QVBoxLayout(event_widget)
    
        event_layout.addWidget(
            QLabel("Consolidated Event Timeline")
        )
    
        self.event_table = QTableWidget()
        self.event_table.setColumnCount(4)
    
        self.event_table.setHorizontalHeaderLabels([
            "Date", "Stock", "Event", "Price / Stop"
        ])
    
        self.configure_table(self.event_table)
    
        self.event_table.itemSelectionChanged.connect(
            self.on_event_selected
        )
    
        event_layout.addWidget(self.event_table)
    
        splitter.addWidget(event_widget)
        splitter.setSizes([250, 180, 370])
    
        timeline_layout.addWidget(splitter)
    
        self.tabs.addTab(timeline_widget, "Timeline")
    
        # ------------------------------------------
        # Holdings tab
        # ------------------------------------------
    
        holdings_widget = QWidget()
        holdings_layout = QVBoxLayout(holdings_widget)
    
        self.holdings_table = QTableWidget()
        self.holdings_table.setColumnCount(13)
    
        self.holdings_table.setHorizontalHeaderLabels([
            "Stock",
            "Entry Date",
            "Entry Price",
            "Quantity",
            "ROE %",
            "Last Price",
            "P/L",
            "P/L %",
            "R",
            "Initial Stop",
            "Current Stop",
            "Current Risk",
            "Position Risk"
        ])
    
        self.configure_table(self.holdings_table)
    
        holdings_layout.addWidget(self.holdings_table)
    
        self.tabs.addTab(holdings_widget, "Holdings")
    
        # ------------------------------------------
        # Trade History tab
        # ------------------------------------------
    
        trades_widget = QWidget()
        trades_layout = QVBoxLayout(trades_widget)
    
        self.trade_table = QTableWidget()
        self.trade_table.setColumnCount(9)
    
        self.trade_table.setHorizontalHeaderLabels([
            "Date",
            "Type",
            "Stock",
            "Price",
            "Quantity",
            "ROE %",
            "Amount",
            "Realized P/L",
            "R"
        ])
    
        self.configure_table(self.trade_table)
    
        trades_layout.addWidget(self.trade_table)
    
        self.tabs.addTab(trades_widget, "Trade History")
    
        main_layout.addWidget(self.tabs)
    
    def load_saved_state(self):
    
        if not Path(self.state_file).exists():
            return
    
        try:
            state = load_state(self.state_file)
    
            self.initial_capital = float(
                state.get("initial_capital", DEFAULT_CAPITAL)
            )
    
            self.current_date = pd.Timestamp(
                state["current_date"]
            )
    
            self.added_stocks = state.get(
                "added_stocks", {}
            )
    
            self.all_events = state.get(
                "all_events", []
            )
    
        except Exception as e:
            QMessageBox.warning(
                self,
                "Restore Error",
                f"Could not restore saved state:\n{e}"
            )
    
    
    def save_current_state(self):
    
        try:
            save_state(
                self.state_file,
                self.initial_capital,
                self.current_date.strftime("%Y-%m-%d"),
                self.added_stocks,
                self.all_events
            )
    
        except Exception as e:
            QMessageBox.warning(
                self,
                "Save Error",
                f"Could not save state:\n{e}"
            )

    def set_table_value(self, table, row, col, value, negative_red=False):
    
        item = QTableWidgetItem(str(value))
    
        if negative_red:
            try:
                numeric_value = float(
                    str(value)
                    .replace(",", "")
                    .replace("%", "")
                    .replace("R", "")
                )
    
                if numeric_value < 0:
                    item.setForeground(QColor("red"))
    
            except (ValueError, TypeError):
                pass
    
        table.setItem(row, col, item)
    
    
    def refresh_portfolio(self):
    
        portfolio = build_portfolio(
            added_stocks=self.added_stocks,
            selected_date=self.current_date,
            initial_capital=self.initial_capital,
            base_directory=BASE_DIRECTORY
        )
    
        self.trading_capital_label.setText(
            f"Trading Capital: {portfolio['trading_capital']:,.2f}"
        )
    
        self.cash_label.setText(
            f"Cash: {portfolio['cash']:,.2f}"
        )
    
        self.realized_label.setText(
            f"Realized P/L: {portfolio['realized_pnl']:,.2f}"
        )
    
        self.unrealized_label.setText(
            f"Unrealized P/L: {portfolio['unrealized_pnl']:,.2f}"
        )
    
        self.heat_label.setText(
            f"Portfolio Heat: {portfolio['portfolio_heat']:,.2f} "
            f"({portfolio['portfolio_heat_pct']:.2f}%)"
        )
    
        # Color negative summary values.
        summary_values = [
            (self.realized_label, portfolio["realized_pnl"]),
            (self.unrealized_label, portfolio["unrealized_pnl"]),
            (self.heat_label, portfolio["portfolio_heat"])
        ]
    
        for label, value in summary_values:
    
            color = "red" if value < 0 else "black"
    
            label.setStyleSheet(
                f"font-weight: bold; padding: 5px; color: {color};"
            )
    
        # ------------------------------------------
        # Holdings
        # ------------------------------------------
    
        holdings = portfolio["holdings"]
    
        self.holdings_table.setRowCount(len(holdings))
    
        for row, h in enumerate(holdings):
    
            values = [
                h["ticker"],
                h["entry_date"],
                f'{h["entry_price"]:,.2f}',
                h["quantity"],
                f'{h["roe"]:.2f}%' if h["roe"] is not None else "-",
                f'{h["last_price"]:,.2f}',
                f'{h["pnl"]:,.2f}',
                f'{h["pnl_pct"]:.2f}%',
                f'{h["r"]:.2f}R',
                f'{h["initial_stop"]:,.2f}',
                f'{h["current_stop"]:,.2f}',
                f'{h["current_risk"]:,.2f}',
                f'{h["position_risk"]:,.2f}'
            ]
    
            for col, value in enumerate(values):
    
                self.set_table_value(
                    self.holdings_table,
                    row,
                    col,
                    value,
                    negative_red=(col in [6, 7, 11, 12])
                )
    
        # ------------------------------------------
        # Trade history
        # ------------------------------------------
    
        trades = []
    
        for trade in portfolio["buy_trades"]:
    
            trades.append({
                **trade,
                "type": "BUY",
                "realized_pnl": None,
                "r": None
            })
    
        for trade in portfolio["sell_trades"]:
    
            trades.append({
                **trade,
                "type": "SELL"
            })
    
        trades.sort(
            key=lambda t: (t["date"], 0 if t["type"] == "BUY" else 1)
        )
    
        self.trade_table.setRowCount(len(trades))
    
        for row, trade in enumerate(trades):
    
            roe = trade.get("roe")
    
            values = [
                trade["date"],
                trade["type"],
                trade["ticker"],
                f'{trade["price"]:,.2f}',
                trade["quantity"],
                f'{roe:.2f}%' if roe is not None else "-",
                f'{trade["amount"]:,.2f}',
                (
                    f'{trade["realized_pnl"]:,.2f}'
                    if trade["realized_pnl"] is not None else "-"
                ),
                (
                    f'{trade["r"]:.2f}R'
                    if trade["r"] is not None else "-"
                )
            ]
    
            for col, value in enumerate(values):
    
                self.set_table_value(
                    self.trade_table,
                    row,
                    col,
                    value,
                    negative_red=(col == 7)
                )
    
    
    def on_capital_changed(self, value):
    
        self.initial_capital = float(value)
    
        self.refresh_portfolio()
        self.save_current_state()
    
    
    def save_state_as(self):
    
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Save Backtest State",
            self.state_file,
            "JSON Files (*.json)"
        )
    
        if filename:
            self.state_file = filename
            self.save_current_state()
    
    
    def load_state_from_file(self):
    
        filename, _ = QFileDialog.getOpenFileName(
            self,
            "Load Backtest State",
            "",
            "JSON Files (*.json)"
        )
    
        if not filename:
            return
    
        try:
            state = load_state(filename)
    
            self.initial_capital = float(
                state["initial_capital"]
            )
    
            self.current_date = pd.Timestamp(
                state["current_date"]
            )
    
            self.added_stocks = state["added_stocks"]
            self.all_events = state["all_events"]
    
            self.state_file = filename
    
            self.capital_input.blockSignals(True)
            self.capital_input.setValue(self.initial_capital)
            self.capital_input.blockSignals(False)
    
            qdate = QDate(
                self.current_date.year,
                self.current_date.month,
                self.current_date.day
            )
    
            self.date_picker.blockSignals(True)
            self.date_picker.setDate(qdate)
            self.date_picker.blockSignals(False)
    
            self.sort_events()
            self.refresh_added_stocks()
            self.refresh_events()
            self.refresh_portfolio()
    
            QMessageBox.information(
                self,
                "Restore Complete",
                "Backtest state restored successfully."
            )
    
        except Exception as e:
    
            QMessageBox.critical(
                self,
                "Restore Error",
                str(e)
            )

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
                        f"Buy stop: {adjusted['buy_stop_price']}"
                    )
                )
                return
    
            entry_price = float(adjusted["entry_price"])
            initial_stop = float(adjusted["initial_stop"])
    
            # Determine trading capital as of entry date.
            entry_portfolio = build_portfolio(
                added_stocks=self.added_stocks,
                selected_date=entry_date,
                initial_capital=self.initial_capital,
                base_directory=BASE_DIRECTORY
            )
    
            sizing_capital = entry_portfolio["trading_capital"]
    
            if sizing_capital <= 0:
                raise ValueError(
                    "Trading capital must be positive."
                )
    
            # Ask for ROE and quantity.
            dialog = PositionDialog(
                stock,
                entry_price,
                initial_stop,
                sizing_capital,
                self
            )
    
            if dialog.exec_() != QDialog.Accepted:
                return
    
            position = dialog.get_values()
    
            # Run original trade simulation.
            result = calculate_trade_return(
                ticker=ticker,
                entry_date=entry_date,
                entry_price=entry_price,
                stop_loss=initial_stop,
                base_directory=BASE_DIRECTORY,
                slippage_pct=0.001,
                random_slippage=True,
                seed=42,
            )
    
            # Preserve entry and position information.
            result["quantity"] = position["quantity"]
            result["roe"] = position["roe"]
            result["roe_source"] = position["roe_source"]
            result["sizing_capital"] = sizing_capital
    
            result["csv_entry_price"] = csv_entry_price
            result["csv_initial_stop"] = csv_stop
            result["previous_close"] = adjusted["previous_close"]
            result["buy_stop_price"] = adjusted["buy_stop_price"]
            result["gap_up"] = adjusted["gap_up"]
            result["original_risk_pct"] = adjusted["original_risk_pct"]
    
            self.added_stocks[stock] = result
    
            # Add stock events.
            for event in result.get("events", []):
    
                event_with_stock = event.copy()
                event_with_stock["ticker"] = stock
    
                self.all_events.append(event_with_stock)
    
            self.sort_events()
    
            self.refresh_added_stocks()
            self.refresh_events()
            self.refresh_portfolio()
    
            self.status_label.setText(
                f"{len(self.added_stocks)} stocks added"
            )
    
            self.save_current_state()
    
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
   
        self.refresh_portfolio()
        self.save_current_state() 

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
        self.refresh_portfolio()
        self.save_current_state()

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

        self.refresh_portfolio()
        self.save_current_state()


# --------------------------------------------------
# Application entry point
# --------------------------------------------------

if __name__ == "__main__":

    app = QApplication(sys.argv)

    window = StockBacktestUI()

    window.show()

    sys.exit(app.exec_())

