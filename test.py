import sys
import math
import pandas as pd

from pathlib import Path

import uuid

from PyQt5.QtCore import QSettings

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
    QComboBox,
    QInputDialog,
)

from util import calculate_trade_return

from portfolio import (
    DEFAULT_CAPITAL,
    STATE_FILE,
    build_portfolio,
    calculate_quantity,
    calculate_quantity_from_position_size,
    calculate_roe,
    calculate_position_size,
    save_state,
    load_state,
    save_backtest_index,
    load_backtest_index,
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
    Calculate simulated entry using Monday's buy stop
    throughout the entire Monday-Friday week.

    The buy stop is calculated using the previous
    trading day's close before Monday.

    If not triggered on the CSV entry date, keep checking
    subsequent trading days through Friday using the
    SAME buy stop.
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

    entry_date = pd.Timestamp(entry_date).normalize()

    # Monday of the CSV entry date's week.
    monday = (
        entry_date - pd.Timedelta(days=entry_date.weekday())
    )

    friday = monday + pd.Timedelta(days=4)

    # Find previous trading day's close before Monday.
    previous_days = df[df["date"] < monday]

    if previous_days.empty:
        raise ValueError(
            f"No previous trading data available before {monday.date()}"
        )

    previous_close = float(
        previous_days.iloc[-1]["close"]
    )

    # Calculate Monday's buy stop ONCE.
    buy_stop_price = previous_close + entry_buffer

    # Preserve original CSV percentage risk.
    original_risk_pct = (
        csv_stop_price / csv_entry_price
    )

    # Trading days from CSV entry date through Friday.
    week_rows = df[
        (df["date"] >= entry_date)
        & (df["date"] <= friday)
    ]

    # Check the same buy stop on every trading day.
    for _, row in week_rows.iterrows():

        daily_open = float(row["open"])
        daily_high = float(row["high"])

        if daily_high < buy_stop_price:
            continue

        actual_entry_date = row["date"]

        # Opening gap above buy stop.
        if daily_open >= buy_stop_price:
            actual_entry_price = daily_open
            gap_up = True
        else:
            actual_entry_price = buy_stop_price
            gap_up = False

        adjusted_stop = (
            actual_entry_price * original_risk_pct
        )

        return {
            "entered": True,
            "entry_date": actual_entry_date.strftime("%Y-%m-%d"),
            "previous_close": round(previous_close, 4),
            "buy_stop_price": round(buy_stop_price, 4),
            "entry_price": round(actual_entry_price, 4),
            "initial_stop": round(adjusted_stop, 4),
            "original_risk_pct": round(
                (original_risk_pct - 1) * 100, 4
            ),
            "gap_up": gap_up,
        }

    # Buy stop never triggered during the week.
    return {
        "entered": False,
        "reason": "BUY_STOP_NOT_TRIGGERED",
        "previous_close": round(previous_close, 4),
        "buy_stop_price": round(buy_stop_price, 4),
        "entry_price": None,
        "initial_stop": None,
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
        self.setMinimumWidth(440)

        self.entry_price = float(entry_price)
        self.initial_stop = float(initial_stop)
        self.trading_capital = float(trading_capital)

        self._updating = False
        self.last_source = "quantity"

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.roe_input = QLineEdit()
        self.roe_input.setPlaceholderText("e.g. 1.0")

        self.position_size_input = QLineEdit()
        self.position_size_input.setPlaceholderText("e.g. 10.0")

        self.position_units_input = QLineEdit()
        self.position_units_input.setText("1.0")
        self.position_units_input.setPlaceholderText(
            "e.g. 1, 0.5, 0.25"
        )

        self.quantity_input = QDoubleSpinBox()
        self.quantity_input.setDecimals(0)
        self.quantity_input.setRange(0, 100000000)
        self.quantity_input.setValue(100)
        self.quantity_input.setSingleStep(1)

        self.info_label = QLabel()
        self.info_label.setWordWrap(True)

        form.addRow("Risk on Equity (%):", self.roe_input)
        form.addRow("Position Size (%):", self.position_size_input)
        form.addRow("Position Units:", self.position_units_input)
        form.addRow("Quantity:", self.quantity_input)

        layout.addLayout(form)
        layout.addWidget(self.info_label)

        self.roe_input.textChanged.connect(self.on_roe_changed)
        self.position_size_input.textChanged.connect(
            self.on_position_size_changed
        )
        self.quantity_input.valueChanged.connect(
            self.on_quantity_changed
        )

        self.update_info()

        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok |
            QDialogButtonBox.Cancel
        )

        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout.addWidget(buttons)

    def valid_number(self, text):

        text = text.strip()

        if not text:
            return None

        try:
            value = float(text)
            return value if value > 0 else None
        except ValueError:
            return None

    def set_quantity(self, quantity):

        if quantity < 1:
            raise Exception("Quantity is < 1")

        self._updating = True

        self.quantity_input.setValue(quantity)

        self._updating = False

        self.update_info()

    def on_roe_changed(self, text):

        if self._updating:
            return

        roe = self.valid_number(text)

        if roe is None:
            self.last_source = "quantity"
            self.update_info()
            return

        self.last_source = "roe"

        try:
            quantity = calculate_quantity(
                roe,
                self.trading_capital,
                self.entry_price,
                self.initial_stop
            )

            self.set_quantity(quantity)

            self._updating = True
            self.position_size_input.setText(
                f'{calculate_position_size(quantity,self.trading_capital,self.entry_price):.4f}'
            )
            self._updating = False

        except ValueError:
            pass

    def on_position_size_changed(self, text):

        if self._updating:
            return

        position_size = self.valid_number(text)

        if position_size is None:
            self.last_source = "quantity"
            self.update_info()
            return

        self.last_source = "position_size"

        try:
            quantity = calculate_quantity_from_position_size(
                position_size,
                self.trading_capital,
                self.entry_price
            )
            self.set_quantity(quantity)

            self._updating = True
            self.roe_input.setText(
                f'{calculate_roe(quantity,self.trading_capital,self.entry_price,self.initial_stop):.4f}'
            )
            self._updating = False

        except ValueError:
            pass
        except Exception as e:
            QMessageBox.warning(
                self,
                "Position sizing Error",
                f"Error allocating shares:\n{e}"
            )

    def on_quantity_changed(self, value):

        if self._updating:
            return

        self.last_source = "quantity"

        self._updating = True

        quantity = int(value)

        roe = calculate_roe(
            quantity,
            self.trading_capital,
            self.entry_price,
            self.initial_stop
        )

        position_size = calculate_position_size(
            quantity,
            self.trading_capital,
            self.entry_price
        )

        self.roe_input.setText(f"{roe:.4f}")
        self.position_size_input.setText(
            f"{position_size:.4f}"
        )

        self._updating = False

        self.update_info()

    def update_info(self):

        quantity = int(self.quantity_input.value())

        stop_distance = (
            (self.entry_price - self.initial_stop)
            / self.entry_price * 100
        )

        position_value = quantity * self.entry_price

        total_risk = quantity * (
            self.entry_price - self.initial_stop
        )

        actual_roe = calculate_roe(
            quantity,
            self.trading_capital,
            self.entry_price,
            self.initial_stop
        )

        actual_size = calculate_position_size(
            quantity,
            self.trading_capital,
            self.entry_price
        )

        self.info_label.setText(
            f"Entry: {self.entry_price:.4f}\n"
            f"Initial Stop: {self.initial_stop:.4f}\n"
            f"Stop Distance: {stop_distance:.2f}%\n"
            f"Total Position Value: {position_value:,.2f}\n"
            f"Total Position Risk: {total_risk:,.2f}\n"
            f"Actual Risk on Equity: {actual_roe:.2f}%\n"
            f"Position Size: {actual_size:.2f}%"
        )

    def get_values(self):

        quantity = int(self.quantity_input.value())

        if quantity <= 0:
            raise ValueError("Quantity must be positive.")

        try:
            position_units = float(
                self.position_units_input.text().strip()
            )
        except ValueError:
            raise ValueError(
                "Position Units must be a valid number."
            )

        if position_units <= 0:
            raise ValueError(
                "Position Units must be greater than zero."
            )

        roe = calculate_roe(
            quantity,
            self.trading_capital,
            self.entry_price,
            self.initial_stop
        )

        position_size = calculate_position_size(
            quantity,
            self.trading_capital,
            self.entry_price
        )

        return {
            "quantity": quantity,
            "roe": roe,
            "roe_source": self.last_source,
            "position_size_pct": position_size,
            "position_units": position_units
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
        self.current_date = self.candidates["Entry date"].min()

        self.backtest_directory = Path("backtests")
        self.backtest_directory.mkdir(
            parents=True,
            exist_ok=True
        )

        self.index_file = self.backtest_directory / "index.json"

        self.backtest_index = load_backtest_index(
            self.index_file
        )

        self.active_backtest_id = (
            self.backtest_index.get("active_id")
        )

        self.backtest_description = ""

        self.state_file = STATE_FILE

        # Migrate existing default state into a managed project.
        if not self.backtest_index["backtests"]:

            legacy_file = Path(STATE_FILE)

            if legacy_file.exists():

                self.active_backtest_id = str(uuid.uuid4())

                self.backtest_index["backtests"].append({
                    "id": self.active_backtest_id,
                    "name": "Existing Backtest",
                    "description": "Migrated from Version 2",
                    "file": str(
                        self.backtest_directory /
                        f"{self.active_backtest_id}.json"
                    )
                })

                state = load_state(legacy_file)

                self.state_file = (
                    self.backtest_directory /
                    f"{self.active_backtest_id}.json"
                )
                save_state(
                    self.state_file,
                    state["initial_capital"],
                    state.get("current_date", str(
                        self.current_date.date()
                    )),
                    state["added_stocks"],
                    state["all_events"],
                    state.get("description", "")
                )

            else:
                self.create_initial_backtest()

        else:

            if not self.active_backtest_id:
                self.active_backtest_id = (
                    self.backtest_index["backtests"][0]["id"]
                )

            self.switch_backtest(
                self.active_backtest_id,
                save_current=False
            )

        self.save_backtest_registry()
        self.init_ui()

        self.capital_input.blockSignals(True) 
        self.capital_input.setValue(self.initial_capital)
        self.capital_input.blockSignals(False)

        self.refresh_candidates()
        self.scroll_to_nearest_candidate()
        self.refresh_added_stocks()
        self.refresh_events()
        self.refresh_portfolio()

        self.settings = QSettings(
            "StockBacktest",
            "PortfolioManager"
        )

        geometry = self.settings.value("geometry")

        if geometry:
            self.restoreGeometry(geometry)

        window_state = self.settings.value("window_state")

        if window_state:
            self.restoreState(window_state)

        splitter_state = self.settings.value("splitter_state")

        if splitter_state:
            self.splitter.restoreState(splitter_state)

        selected_tab = self.settings.value("selected_tab", 0)

        self.tabs.setCurrentIndex(int(selected_tab))

    def closeEvent(self, event):

        self.save_current_state()

        self.settings.setValue(
            "geometry",
            self.saveGeometry()
        )

        self.settings.setValue(
            "window_state",
            self.saveState()
        )

        self.settings.setValue(
            "splitter_state",
            self.splitter.saveState()
        )

        self.settings.setValue(
            "selected_tab",
            self.tabs.currentIndex()
        )

        event.accept()

    def save_backtest_registry(self):

        self.backtest_index["active_id"] = (
            self.active_backtest_id
        )

        save_backtest_index(
            self.index_file,
            self.backtest_index["backtests"],
            self.active_backtest_id
        )

    def create_initial_backtest(self):

        backtest_id = str(uuid.uuid4())

        filename = (
            self.backtest_directory /
            f"{backtest_id}.json"
        )

        self.active_backtest_id = backtest_id
        self.state_file = filename

        self.backtest_index["backtests"].append({
            "id": backtest_id,
            "name": "My First Backtest",
            "description": "",
            "file": str(filename)
        })

        self.save_current_state()


    def create_backtest(self):

        name, ok = QInputDialog.getText(
            self,
            "New Backtest",
            "Backtest name:"
        )

        if not ok or not name.strip():
            return

        description, ok = QInputDialog.getMultiLineText(
            self,
            "Backtest Description",
            "Description:"
        )

        if not ok:
            return

        self.save_current_state()

        backtest_id = str(uuid.uuid4())

        filename = (
            self.backtest_directory /
            f"{backtest_id}.json"
        )

        self.backtest_index["backtests"].append({
            "id": backtest_id,
            "name": name.strip(),
            "description": description,
            "file": str(filename)
        })

        self.switch_backtest(
            backtest_id,
            save_current=False
        )


    def switch_backtest(self, backtest_id, save_current=True):

        if save_current and self.active_backtest_id:
            self.save_current_state()

        record = next(
            (
                item for item in self.backtest_index["backtests"]
                if item["id"] == backtest_id
            ),
            None
        )

        if record is None:
            return

        self.active_backtest_id = backtest_id
        self.state_file = record["file"]

        self.added_stocks = {}
        self.all_events = []

        self.initial_capital = DEFAULT_CAPITAL
        self.backtest_description = record.get(
            "description", ""
        )

        self.current_date = self.candidates[
            "Entry date"
        ].min()

        if Path(self.state_file).exists():

            state = load_state(self.state_file)

            self.initial_capital = float(
                state["initial_capital"]
            )

            self.current_date = pd.Timestamp(
                state["current_date"]
            )

            self.added_stocks = state["added_stocks"]
            self.all_events = state["all_events"]

            self.backtest_description = state.get(
                "description",
                self.backtest_description
            )

        self.sort_events()

        if hasattr(self, "capital_input"):

            self.capital_input.blockSignals(True)
            self.capital_input.setValue(
                self.initial_capital
            )
            self.capital_input.blockSignals(False)

            qdate = QDate(
                self.current_date.year,
                self.current_date.month,
                self.current_date.day
            )

            self.date_picker.blockSignals(True)
            self.date_picker.setDate(qdate)
            self.date_picker.blockSignals(False)

            self.refresh_added_stocks()
            self.refresh_events()
            self.refresh_portfolio()

        self.save_backtest_registry()
        self.refresh_backtest_selector()


    def refresh_backtest_selector(self):

        if not hasattr(self, "backtest_combo"):
            return

        self.backtest_combo.blockSignals(True)

        self.backtest_combo.clear()

        for record in self.backtest_index["backtests"]:

            self.backtest_combo.addItem(
                record["name"],
                record["id"]
            )

        index = self.backtest_combo.findData(
            self.active_backtest_id
        )

        if index >= 0:
            self.backtest_combo.setCurrentIndex(index)

        self.backtest_combo.blockSignals(False)


    def on_backtest_changed(self, index):

        if index < 0:
            return

        backtest_id = self.backtest_combo.itemData(index)

        if backtest_id == self.active_backtest_id:
            return

        self.switch_backtest(backtest_id)


    def rename_backtest(self):

        record = next(
            item for item in self.backtest_index["backtests"]
            if item["id"] == self.active_backtest_id
        )

        name, ok = QInputDialog.getText(
            self,
            "Rename Backtest",
            "Name:",
            text=record["name"]
        )

        if not ok or not name.strip():
            return

        description, ok = QInputDialog.getMultiLineText(
            self,
            "Backtest Description",
            "Description:",
            record.get("description", "")
        )

        if not ok:
            return

        record["name"] = name.strip()
        record["description"] = description

        self.backtest_description = description

        self.save_current_state()
        self.save_backtest_registry()
        self.refresh_backtest_selector()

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
            QLabel("Backtest:")
        )

        self.backtest_combo = QComboBox()

        self.backtest_combo.currentIndexChanged.connect(
            self.on_backtest_changed
        )

        settings_layout.addWidget(self.backtest_combo)

        new_backtest_button = QPushButton("New")
        new_backtest_button.clicked.connect(
            self.create_backtest
        )

        rename_backtest_button = QPushButton("Rename / Description")
        rename_backtest_button.clicked.connect(
            self.rename_backtest
        )

        settings_layout.addWidget(new_backtest_button)
        settings_layout.addWidget(rename_backtest_button)

        self.refresh_backtest_selector() 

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
        self.risky_positions_label = QLabel()
        self.exposure_label = QLabel()

        for label in [
            self.trading_capital_label,
            self.cash_label,
            self.realized_label,
            self.unrealized_label,
            self.heat_label,
            self.risky_positions_label,
            self.exposure_label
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

        self.splitter = QSplitter(Qt.Vertical)
        splitter = self.splitter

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
        self.added_table.setColumnCount(8)

        self.added_table.setHorizontalHeaderLabels([
            "Stock", "Entry Date", "Entry Price",
            "Initial Stop", "Position Units", "Exit Date",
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
        self.holdings_table.setColumnCount(15)

        self.holdings_table.setHorizontalHeaderLabels([
            "Stock",
            "Entry Date",
            "Entry Price",
            "Quantity",
            "ROE %",
            "Position Size %",
            "Position Units",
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
        self.trade_table.setColumnCount(13)

        self.trade_table.setHorizontalHeaderLabels([
            "Date",
            "Type",
            "Stock",
            "Price",
            "Quantity",
            "ROE %",
            "Position Size %",
            "Amount",
            "Realized P/L",
            "Realized P/L %",
            "R",
            "Portfolio Heat",
            "Exposure %"
        ])

        self.configure_table(self.trade_table)

        trades_layout.addWidget(self.trade_table)

        self.tabs.addTab(trades_widget, "Trade History")

        # ------------------------------------------
        # Analytics tab
        # ------------------------------------------

        analytics_widget = QWidget()
        analytics_layout = QVBoxLayout(analytics_widget)

        self.analytics_table = QTableWidget()
        self.analytics_table.setColumnCount(12)

        self.analytics_table.setHorizontalHeaderLabels([
            "Year",
            "Completed Trades",
            "Winning",
            "Losing",
            "Breakeven",
            "Win Rate",
            "Average Win (%)",
            "Average Loss (%)",
            "Average Win (R)",
            "Average Loss (R)",
            "P&L",
            "P&L (%)"
        ])

        self.configure_table(self.analytics_table)

        analytics_layout.addWidget(self.analytics_table)

        self.tabs.addTab(
            analytics_widget,
            "Analytics"
        )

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
                self.all_events,
                self.backtest_description
            )

            if hasattr(self, "backtest_index"):

                for record in self.backtest_index["backtests"]:

                    if record["id"] == self.active_backtest_id:
                        record["description"] = (
                            self.backtest_description
                        )

                self.save_backtest_registry()

        except Exception as e:

            QMessageBox.warning(
                self,
                "Save Error",
                f"Could not save state:\n{e}"
            )

    def set_table_value(self, table, row, col, value, negative_red=False):

        item = QTableWidgetItem(str(value))
        item.setTextAlignment(Qt.AlignCenter) 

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
                else:
                    item.setForeground(QColor("green"))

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

        self.risky_positions_label.setText(
            f"Risky Positions: "
            f"{portfolio['risky_positions']:.2f} "
            f"({portfolio['total_position_units']:.2f} total)"
        )
        
        self.exposure_label.setText(
            f"Exposure: {portfolio['exposure_pct']:.2f}%"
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
                (
                    f'{h["position_size_pct"]:.2f}%'
                    if h.get("position_size_pct") is not None
                    else "-"
                ),
                f'{h["position_units"]:.2f}',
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
                    negative_red=(col in [7, 8, 12, 13])
                )

        self.tabs.setTabText(1, "Holdings ({})".format(len(holdings)))

        # ------------------------------------------
        # Trade History
        # ------------------------------------------

        trades = []

        for trade in portfolio["buy_trades"]:

            trades.append({
                **trade,
                "type": "BUY",
                "realized_pnl": None,
                "pnl_pct": None,
                "r": None
            })

        for trade in portfolio["sell_trades"]:

            trades.append({
                **trade,
                "type": "SELL"
            })

        # Latest trades first.
        trades.sort(
            key=lambda t: (
                t["date"],
                t.get("execution_sequence", 0)
            ),
            reverse=True
        )

        self.trade_table.setRowCount(len(trades))

        for row, trade in enumerate(trades):

            roe = trade.get("roe")
            position_size = trade.get("position_size_pct")

            values = [
                trade["date"],
                trade["type"],
                trade["ticker"],
                f'{trade["price"]:,.2f}',
                trade["quantity"],
                f'{roe:.2f}%' if roe is not None else "-",
                (
                    f'{position_size:.2f}%'
                    if position_size is not None else "-"
                ),
                f'{trade["amount"]:,.2f}',
                (
                    f'{trade["realized_pnl"]:,.2f}'
                    if trade["realized_pnl"] is not None else "-"
                ),
                (
                    f'{trade["pnl_pct"]:,.2f}'
                    if trade["pnl_pct"] is not None else "-"
                ),
                (
                    f'{trade["r"]:.2f}R'
                    if trade["r"] is not None else "-"
                ),
                (
                    f'{trade.get("portfolio_heat", 0):,.2f} '
                    f'({trade.get("portfolio_heat_pct", 0):.2f}%)'
                ),
                f'{trade.get("exposure_pct", 0):.2f}%'
            ]

            for col, value in enumerate(values):

                self.set_table_value(
                    self.trade_table,
                    row,
                    col,
                    value,
                    negative_red=(col in [8, 9, 10])
                )

        # ------------------------------------------
        # Analytics - Yearly and Overall
        # ------------------------------------------

        sell_trades = portfolio["sell_trades"]

        # Group completed trades by exit year.
        yearly_trades = {}

        for trade in sell_trades:
            year = pd.Timestamp(trade["date"]).year

            yearly_trades.setdefault(
                year, []
            ).append(trade)

        def calculate_metrics(trades, starting_capital):

            winning = [
                t for t in trades
                if t["realized_pnl"] > 0
            ]

            losing = [
                t for t in trades
                if t["realized_pnl"] < 0
            ]

            breakeven = [
                t for t in trades
                if t["realized_pnl"] == 0
            ]

            def average(values):
                return (
                    sum(values) / len(values)
                    if values else 0.0
                )

            pnl = sum(
                t["realized_pnl"]
                for t in trades
            )

            pnl_pct = (
                pnl / starting_capital * 100.0
                if starting_capital > 0 else 0.0
            )

            return {
                "total_trades": len(trades),
                "winning_trades": len(winning),
                "losing_trades": len(losing),
                "breakeven_trades": len(breakeven),

                "win_rate": (
                    len(winning) / len(trades) * 100.0
                    if trades else 0.0
                ),

                "average_win_pct": average([
                    t["pnl_pct"] for t in winning
                ]),

                "average_loss_pct": average([
                    t["pnl_pct"] for t in losing
                ]),

                "average_win_r": average([
                    t["r"] for t in winning
                ]),

                "average_loss_r": average([
                    t["r"] for t in losing
                ]),

                "pnl": pnl,
                "pnl_pct": pnl_pct
            }

        analytics_rows = []

        # Calculate yearly metrics in chronological order.
        # Annual starting capital includes prior realized P&L.

        annual_starting_capital = self.initial_capital

        for year in sorted(yearly_trades):

            trades = yearly_trades[year]

            metrics = calculate_metrics(
                trades,
                annual_starting_capital
            )

            analytics_rows.append((
                str(year),
                metrics
            ))

            annual_starting_capital += metrics["pnl"]

        # Overall metrics use original initial capital.
        overall_metrics = calculate_metrics(
            sell_trades,
            self.initial_capital
        )

        analytics_rows.append((
            "OVERALL",
            overall_metrics
        ))

        # Populate analytics table.
        self.analytics_table.setRowCount(
            len(analytics_rows)
        )

        for row, (year, metrics) in enumerate(
            analytics_rows
        ):

            values = [
                year,
                metrics["total_trades"],
                metrics["winning_trades"],
                metrics["losing_trades"],
                metrics["breakeven_trades"],
                f'{metrics["win_rate"]:.2f}%',
                f'{metrics["average_win_pct"]:.2f}%',
                f'{metrics["average_loss_pct"]:.2f}%',
                f'{metrics["average_win_r"]:.2f}R',
                f'{metrics["average_loss_r"]:.2f}R',
                f'{metrics["pnl"]:,.2f}',
                f'{metrics["pnl_pct"]:.2f}%'
            ]

            for col, value in enumerate(values):

                self.set_table_value(
                    self.analytics_table,
                    row,
                    col,
                    value,
                    negative_red=(
                        col in [7, 9, 10, 11]
                    )
                )

        # Make the overall row visually distinct.
        overall_row = len(analytics_rows) - 1

        for col in range(
            self.analytics_table.columnCount()
        ):

            item = self.analytics_table.item(
                overall_row,
                col
            )

            if item:
                font = item.font()
                font.setBold(True)
                item.setFont(font)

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
    # Scroll to candidate nearest to current date
    # --------------------------------------------------

    def scroll_to_nearest_candidate(self):

        if self.candidates.empty:
            return

        # Find candidate with the smallest date difference.
        date_differences = (
            self.candidates["Entry date"] - self.current_date
        ).abs()

        nearest_row = date_differences.idxmin()

        # Select the matching row.
        self.candidate_table.selectRow(nearest_row)

        # Scroll the matching Entry Date cell into view.
        entry_date_item = self.candidate_table.item(
            nearest_row,
            2
        )

        if entry_date_item is not None:
            self.candidate_table.scrollToItem(
                entry_date_item,
                QAbstractItemView.PositionAtCenter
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

            # Use the actual execution date.
            actual_entry_date = adjusted["entry_date"]

            # Inform the user if entry was delayed.
            if actual_entry_date != entry_date:

                QMessageBox.information(
                    self,
                    "Delayed Entry",
                    (
                        f"{stock} was entered on "
                        f"{actual_entry_date} instead of "
                        f"{entry_date}.\n\n"
                        f"Monday's buy stop was triggered "
                        f"on {actual_entry_date}."
                    )
                )

            entry_date = actual_entry_date 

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
            position_id = str(uuid.uuid4())

            result["position_id"] = position_id
            result["ticker"] = stock

            result["quantity"] = position["quantity"]
            result["roe"] = position["roe"]
            result["roe_source"] = position["roe_source"]

            result["position_size_pct"] = (
                position["position_size_pct"]
            )

            result["position_units"] = position["position_units"]

            result["sizing_capital"] = sizing_capital 

            result["csv_entry_price"] = csv_entry_price
            result["csv_initial_stop"] = csv_stop
            result["previous_close"] = adjusted["previous_close"]
            result["buy_stop_price"] = adjusted["buy_stop_price"]
            result["gap_up"] = adjusted["gap_up"]
            result["original_risk_pct"] = adjusted["original_risk_pct"]

            self.added_stocks[position_id] = result

            # Add stock events.
            for event in result.get("events", []):

                event_with_stock = event.copy()
                event_with_stock["ticker"] = stock
                event_with_stock["position_id"] = position_id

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
                "Please select a position from Added Stocks."
            )
            return

        row_index = selected[0].row()

        stock_item = self.added_table.item(row_index, 0)

        position_id = stock_item.data(Qt.UserRole)

        result = self.added_stocks.get(position_id)

        if result is None:
            return

        stock = result["ticker"]

        reply = QMessageBox.question(
            self,
            "Remove Position",
            f"Remove position {stock} ({result['entry_date']}) and its events?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No
        )

        if reply != QMessageBox.Yes:
            return

        self.added_stocks.pop(position_id, None)

        self.all_events = [
            event
            for event in self.all_events
            if event.get("position_id") != position_id
        ]

        self.sort_events()

        self.refresh_added_stocks()
        self.refresh_events()
        self.refresh_portfolio()

        self.save_current_state()

        self.status_label.setText(
            f"{len(self.added_stocks)} positions added"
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
                e.get("position_id", e["ticker"])
            )
        )

    # --------------------------------------------------
    # Refresh added stocks table
    # --------------------------------------------------

    def refresh_added_stocks(self):

        self.added_table.setRowCount(
            len(self.added_stocks)
        )

        for row_index, (position_id, result) in enumerate(
            reversed(list(self.added_stocks.items()))
        ):

            values = [
                result["ticker"],
                result["entry_date"],
                f'{result["entry_price"]:,.2f}',
                f'{result["initial_stop_loss"]:,.4f}',
                f'{result.get("position_units", 1.0):.2f}',
                result["exit_date"] or "-",
                result["exit_price"] or "-",
                (
                    f'{result["return_pct"]:.2f}%'
                    if result["return_pct"] is not None
                    else "-"
                )
            ]

            for col_index, value in enumerate(values):

                item = QTableWidgetItem(str(value))

                if col_index == 0:
                    item.setData(
                        Qt.UserRole,
                        position_id
                    )

                self.added_table.setItem(
                    row_index,
                    col_index,
                    item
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

        self.scroll_to_nearest_candidate()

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

        self.scroll_to_nearest_candidate()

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

