const API = "cgi-bin/api.py";

const GROUPS_VERSION = 1;

let portfolios = [];
let selectedPortfolioId = null;

let currentPortfolio = null;

let currentFeeSettings = {
    fee_type: "NONE",
    fee_value: 0
};

let currentTrades = [];

let currentHoldings = [];
let currentValuation = null;

let holdingsView = "flat";

let currentTradeLots = [];
const TRADE_PERFORMANCE_BASIS_KEY =
    "tradePerformanceBasis";

let tradePerformanceBasis =
    localStorage.getItem(
        TRADE_PERFORMANCE_BASIS_KEY
    ) === "exit"
        ? "exit"
        : "entry";
let expandedHoldingSymbols = new Set();

let groupConfig = null;
let editingGroupConfig = null;

let rTrackerData = null;
let rTrackerPage = 0;
let rTrackerSaving = false;

async function api(action, options = {}) {
    let url = `${API}?action=${encodeURIComponent(action)}`;

    if (options.query) {
        for (const [key, value] of Object.entries(options.query)) {
            url += `&${encodeURIComponent(key)}=${encodeURIComponent(value)}`;
        }
    }

    const response = await fetch(url, {
        method: options.method || "GET",
        headers: {
            "Content-Type": "application/json"
        },
        body: options.body
            ? JSON.stringify(options.body)
            : undefined
    });

    const data = await response.json();

    if (!response.ok || data.error) {
        throw new Error(data.error || "Request failed");
    }

    return data;
}


/* =========================================================
   Portfolio selection persistence
   ========================================================= */

let appSettings = {
    selected_portfolio_id: null,
    theme: "light"
};


async function loadSettings() {
    const data = await api("settings");

    appSettings = data.settings || {
        selected_portfolio_id: null,
        theme: "light"
    };

    return appSettings;
}


async function saveSettings(changes) {
    const data = await api(
        "update_settings",
        {
            method: "POST",
            body: changes
        }
    );

    appSettings =
        data.settings || appSettings;

    return appSettings;
}


async function storeSelectedPortfolioId() {
    await saveSettings({
        selected_portfolio_id:
            selectedPortfolioId
    });
}


async function loadPortfolios() {
    const data = await api("portfolios");

    portfolios = data.portfolios;

    const select =
        document.getElementById("portfolioSelect");

    select.innerHTML = "";

    for (const portfolio of portfolios) {
        const option =
            document.createElement("option");

        option.value = portfolio.id;
        option.textContent =
            `${portfolio.name} (${portfolio.currency})`;

        select.appendChild(option);
    }

    if (portfolios.length === 0) {
        selectedPortfolioId = null;

        await saveSettings({
            selected_portfolio_id: null
        });

        showPortfolio();
        return;
    }

    /*
     * First preference:
     * previously selected portfolio.
     *
     * If it no longer exists, fall back to the
     * first available portfolio.
     */
    const storedPortfolioId =
        Number(
            appSettings.selected_portfolio_id
        );

    const storedPortfolioExists =
        Number.isFinite(storedPortfolioId) &&
        portfolios.some(
            p => p.id === storedPortfolioId
        );

    if (storedPortfolioExists) {
        selectedPortfolioId =
            storedPortfolioId;
    } else if (
        !selectedPortfolioId ||
        !portfolios.some(
            p => p.id === selectedPortfolioId
        )
    ) {
        selectedPortfolioId =
            portfolios[0].id;
    }

    select.value = selectedPortfolioId;

    if (
        appSettings.selected_portfolio_id !==
        selectedPortfolioId
    ) {
        await storeSelectedPortfolioId();
    }

    await loadPortfolio();
}


async function loadPortfolio() {
    if (!selectedPortfolioId) {
        showPortfolio();
        return;
    }

    const viewData =
	    await api(
	        "portfolio_view",
	        {
	            query: {
	                portfolio_id:
	                    selectedPortfolioId
	            }
	        }
	    );

    holdingsView =
        viewData.view || "flat";

    setHoldingsView(holdingsView);

    const data = await api("portfolio", {
        query: {
            portfolio_id: selectedPortfolioId
        }
    });

    currentHoldings = data.holdings || [];
    currentValuation = data.valuation || null;
    currentTrades = data.trades || [];

    currentPortfolio = data.portfolio;

    currentFeeSettings = {
        fee_type: data.portfolio.fee_type || "NONE",
        fee_value: Number(data.portfolio.fee_value || 0)
    };

    renderCapitalDashboard(
        data.metrics,
        data.portfolio
    );

    await loadCapitalTransactions();

    const lotData = await api("trade_lots", {
        query: {
            portfolio_id: selectedPortfolioId
        }
    });

    currentTradeLots = lotData.trade_lots || [];

    /*
     * Make sure every ticker known to the API has
     * a place in the grouping configuration.
     */
    await ensureGroupingTickers(currentHoldings);

    renderPortfolio(data.portfolio);
    renderHoldings(
        currentHoldings,
        currentValuation
    );
    renderValuationSummary(null);
    renderTrades(currentTrades);
}


function showPortfolio() {
    document.getElementById("portfolioInfo").textContent =
        "Create a portfolio to get started.";

    document.getElementById("holdingsBody").innerHTML = "";
    document.getElementById("tradesBody").innerHTML = "";

    document.getElementById(
        "capitalDashboard"
    ).classList.add("hidden");

    currentHoldings = [];
    currentValuation = null;

    currentTradeLots = [];
    expandedHoldingSymbols.clear();

    renderValuationSummary(null);
    renderPriceTimestamp([]);
}


function calculateDefaultFee(quantity, price) {

    const type = currentFeeSettings.fee_type;
    const value = Number(currentFeeSettings.fee_value || 0);

    if (type === "PER_TRADE") {
        return value;
    }

    if (type === "PER_SHARE") {
        return quantity * value;
    }

    if (type === "PERCENT") {
        return quantity * price * value / 100;
    }

    return 0;
}


function updateSuggestedFee() {

    const type =
        document.getElementById("tradeType").value;

    if (type === "SPLIT") {
        return;
    }

    const quantity = Number(
        document.getElementById("quantity").value
    );

    const price = Number(
        document.getElementById("price").value
    );

    const feesInput = document.getElementById("fees");

    const fee = calculateDefaultFee(
        quantity,
        price
    );

    feesInput.value = fee.toFixed(2);
}

let feesManuallyEdited = false;

document.getElementById("fees")
    .addEventListener("input", () => {
        feesManuallyEdited = true;
    });

document.getElementById("quantity")
    .addEventListener("input", () => {
        if (!feesManuallyEdited) {
            updateSuggestedFee();
        }
    });

document.getElementById("price")
    .addEventListener("input", () => {
        if (!feesManuallyEdited) {
            updateSuggestedFee();
        }
    });

/* =========================================================
   Group configuration / localStorage
   ========================================================= */

function emptyGroupConfig() {
    return {
        version: GROUPS_VERSION,
        groups: [],
        ungrouped: []
    };
}


function getAllConfiguredTickers(config) {
    const tickers = [];

    for (const group of config.groups) {
        for (const ticker of group.tickers) {
            if (!tickers.includes(ticker)) {
                tickers.push(ticker);
            }
        }
    }

    for (const ticker of config.ungrouped) {
        if (!tickers.includes(ticker)) {
            tickers.push(ticker);
        }
    }

    return tickers;
}

async function getGroupConfig(portfolioId) {
    const data = await api(
        "groups",
        {
            query: {
                portfolio_id: portfolioId
            }
        }
    );

    const config =
        data.config || emptyGroupConfig();

    if (!Array.isArray(config.groups)) {
        config.groups = [];
    }

    if (!Array.isArray(config.ungrouped)) {
        config.ungrouped = [];
    }

    return config;
}


async function saveGroupConfig(
    portfolioId,
    config
) {
    const data = await api(
        "save_groups",
        {
            method: "POST",
            body: {
                portfolio_id: portfolioId,
                config
            }
        }
    );

    return data.config;
}


function cloneGroupConfig(config) {
    return JSON.parse(
        JSON.stringify(config)
    );
}


/*
 * Add any newly encountered ticker to Ungrouped.
 *
 * IMPORTANT:
 * We deliberately do NOT remove tickers that are
 * no longer current holdings. This preserves their
 * grouping for a future repurchase.
 */
async function ensureGroupingTickers(holdings) {
    if (!selectedPortfolioId) {
        return;
    }

    const config =
        await getGroupConfig(
            selectedPortfolioId
        );

    const configuredTickers =
        new Set(
            getAllConfiguredTickers(config)
        );

    let changed = false;

    for (const holding of holdings) {
        const symbol =
            String(holding.symbol || "")
                .trim()
                .toUpperCase();

        if (!symbol) {
            continue;
        }

        if (!configuredTickers.has(symbol)) {
            config.ungrouped.push(symbol);

            configuredTickers.add(symbol);

            changed = true;
        }
    }

    if (changed) {
        await saveGroupConfig(
            selectedPortfolioId,
            config
        );
    }

    groupConfig = config;
}

/* =========================================================
   Holdings rendering
   ========================================================= */

function renderHoldings(
    holdings,
    valuation
) {
    const tbody =
        document.getElementById("holdingsBody");

    tbody.innerHTML = "";

    currentHoldings = holdings || [];
    currentValuation = valuation || null;

    if (currentHoldings.length === 0) {
        tbody.innerHTML = `
            <tr>
                <td colspan="${
				    document.getElementById("toggleRMultiple").checked
				        ? 9
				        : 8
				}">
				    No current holdings.
                </td>
            </tr>
        `;

        renderPriceTimestamp([]);
        return;
    }

    if (!groupConfig && selectedPortfolioId) {
        return;
    }

    if (holdingsView === "group") {
        renderGroupedHoldings(
            currentHoldings,
            currentValuation
        );
    } else {
        renderFlatHoldings(
            currentHoldings,
            currentValuation
        );
    }

    renderPriceTimestamp(
        currentHoldings
    );
}

const capitalHistoryModal = document.getElementById(
    "capitalHistoryModal"
);

document.getElementById(
    "capitalHistoryBtn"
).addEventListener("click", async () => {
    await loadCapitalTransactions();

    capitalHistoryModal.classList.remove("hidden");
});

document.getElementById(
    "closeCapitalHistory"
).addEventListener("click", () => {
    capitalHistoryModal.classList.add("hidden");
});

document
    .getElementById("holdingsBody")
    .addEventListener(
        "click",
        event => {

            const sellButton =
	            event.target.closest(
	                ".sell-holding-button"
	            );

	        if (sellButton) {
	            event.stopPropagation();

	            openAddTransaction({
	                type: "SELL",
	                symbol: sellButton.dataset.symbol,
	                quantity: sellButton.dataset.quantity
	            });

	            return;
	        }

            const button =
                event.target.closest(
                    ".shares-link"
                );

            if (!button) {
                return;
            }

            openHoldingTrades(
                button.dataset.symbol
            );
        }
    );

document
    .getElementById(
        "closeHoldingTradesModal"
    )
    .addEventListener(
        "click",
        closeHoldingTrades
    );

document
    .getElementById(
        "holdingTradesModal"
    )
    .addEventListener(
        "click",
        event => {
            if (
                event.target.id ===
                "holdingTradesModal"
            ) {
                closeHoldingTrades();
            }
        }
    );

document.addEventListener(
    "keydown",
    event => {
        if (event.key !== "Escape") {
            return;
        }

        const modal =
            document.getElementById(
                "holdingTradesModal"
            );

        if (
            modal &&
            !modal.classList.contains("hidden")
        ) {
            closeHoldingTrades();
        }
    }
);


function calculateConsolidatedR(holding) {

    if (holding.price_status !== "available") {
        return {
            value: null,
            configuredLots: 0,
            totalLots: 0
        };
    }

    const lots = currentTradeLots.filter(
        lot =>
            lot.symbol === holding.symbol &&
            Number(lot.remaining_quantity) > 0.000000001
    );

    let totalUnrealizedPL = 0;
    let totalRemainingRisk = 0;
    let configuredLots = 0;

    for (const lot of lots) {

        const config = lot.config;

        if (!config) {
            continue;
        }

        const quantity = Number(lot.remaining_quantity);
        const entry = Number(lot.entry_price);
        const riskPerShare = Number(
            config.initial_risk_per_share
        );

        if (
            !Number.isFinite(quantity) ||
            !Number.isFinite(entry) ||
            !Number.isFinite(riskPerShare) ||
            quantity <= 0 ||
            riskPerShare <= 0
        ) {
            continue;
        }

        totalUnrealizedPL += (
            Number(holding.last_close) - entry
        ) * quantity;

        totalRemainingRisk += (
            riskPerShare * quantity
        );

        configuredLots++;
    }

    return {
        value:
            totalRemainingRisk > 0
                ? totalUnrealizedPL / totalRemainingRisk
                : null,

        configuredLots,
        totalLots: lots.length
    };
}

function createHoldingRow(holding) {
    const row =
        document.createElement("tr");

    const plClass =
        holding.unrealized_pl == null
            ? ""
            : holding.unrealized_pl >= 0
                ? "positive"
                : "negative";

    const plPercentClass =
        holding.unrealized_pl_percent == null
            ? ""
            : holding.unrealized_pl_percent >= 0
                ? "positive"
                : "negative";

    let lastClose = "N/A";
    let marketValue = "N/A";
    let unrealizedPL = "N/A";
    let unrealizedPLPercent = "N/A";

    if (holding.price_status === "available") {
        lastClose =
            formatMoney(
                holding.last_close,
                holding.currency
            );

        marketValue =
            formatMoney(
                holding.market_value,
                holding.currency
            );

        unrealizedPL =
            formatSignedMoney(
                holding.unrealized_pl,
                holding.currency
            );

        unrealizedPLPercent =
            formatSignedPercent(
                holding.unrealized_pl_percent
            );
    }

    const consolidatedR =
        calculateConsolidatedR(holding);

    const currentR = consolidatedR.value;

    const rDisplay =
        currentR === null
            ? "N/A"
            : `${currentR >= 0 ? "+" : ""}${currentR.toFixed(2)}R`;

    const rClass =
        currentR === null
            ? ""
            : currentR >= 0
                ? "positive"
                : "negative";

    const rCoverage =
        consolidatedR.configuredLots <
        consolidatedR.totalLots;

    const rTooltip = rCoverage
        ? `Based on ${consolidatedR.configuredLots} of ${consolidatedR.totalLots} open BUY lots. Unconfigured lots excluded.`
        : "Risk-weighted average R across configured open BUY lots.";

    row.innerHTML = `
        <td>
            <strong>
                ${escapeHtml(holding.symbol)}
            </strong>
        </td>

        <td>

            <button
                type="button"
                class="lot-toggle"
                data-symbol="${escapeHtml(holding.symbol)}"
                aria-expanded="${
                    expandedHoldingSymbols.has(holding.symbol)
                }"
                title="Expand individual BUY trades"
            >
                ${
                    expandedHoldingSymbols.has(holding.symbol)
                        ? "▾"
                        : "▸"
                }
            </button>

            <button
                type="button"
                class="shares-link"
                data-symbol="${escapeHtml(holding.symbol)}"
                aria-label="View transaction history for ${escapeHtml(holding.symbol)}"
                title="View transaction history"
            >
                ${formatNumber(holding.quantity)}
            </button>

            <button
		        type="button"
		        class="sell-holding-button"
		        data-symbol="${escapeHtml(holding.symbol)}"
		        data-quantity="${Number(holding.quantity)}"
		        title="Sell"
		        aria-label="Sell ${escapeHtml(holding.symbol)}"
		    >
		        S
		    </button>
		</td>

        <td>
            ${formatMoney(
                holding.average_cost,
                holding.currency
            )}
        </td>

        <td>
            ${formatMoney(
                holding.cost_basis,
                holding.currency
            )}
        </td>

        <td>
            ${lastClose}
        </td>

        <td>
            ${marketValue}
        </td>

        <td class="${plClass}">
            ${unrealizedPL}
        </td>

        <td class="${plPercentClass}">
            ${unrealizedPLPercent}
        </td>

        <td class="r-multiple-column">
            <span
                class="r-multiple-value ${rClass}"
                title="${escapeHtml(rTooltip)}"
            >
                ${rDisplay}${rCoverage && currentR !== null ? "*" : ""}
            </span>
        </td>
    `;

    return row;
}


function appendHoldingWithLots(tbody, holding) {

    tbody.appendChild(
        createHoldingRow(holding)
    );

    if (!expandedHoldingSymbols.has(holding.symbol)) {
        return;
    }

    const lots = currentTradeLots.filter(
        lot =>
            lot.symbol === holding.symbol &&
            Number(lot.remaining_quantity) > 0.000000001
    );

    const detailRow = document.createElement("tr");
    detailRow.className = "trade-lots-detail-row";

    const columnCount =
        document.getElementById("toggleRMultiple").checked
            ? 9
            : 8;

    const currency = holding.currency;
    const currentPrice =
        holding.price_status === "available"
            ? Number(holding.last_close)
            : null;

    detailRow.innerHTML = `
        <td colspan="${columnCount}">
            <div class="trade-lots-panel">
                <div class="trade-lots-heading">
                    Individual BUY trades — ${escapeHtml(holding.symbol)}
                </div>

                ${
                    lots.length
                        ? lots.map(lot => {
                            const config = lot.config;
                            const entry = Number(lot.entry_price);
                            const quantity = Number(lot.remaining_quantity);

                            const initialStop = config
                                ? Number(config.initial_stop)
                                : null;

                            const currentStop = config
                                ? Number(config.current_stop)
                                : null;

                            const currentR =
                                config &&
                                currentPrice !== null &&
                                Number(config.initial_risk_per_share) > 0
                                    ? (
                                        currentPrice - entry
                                    ) / Number(config.initial_risk_per_share)
                                    : null;

                            const unrealizedPL =
                                currentPrice !== null
                                    ? (
                                        currentPrice - entry
                                    ) * quantity
                                    : null;

                            return `
                                <div class="trade-lot-card">
                                    <div class="trade-lot-header">
                                        <strong>
                                            BUY #${Number(lot.buy_trade_id)}
                                        </strong>
                                        <span>
                                            ${formatNumber(quantity)} shares remaining
                                        </span>
                                    </div>

                                    <div class="trade-lot-details">
                                        <div>
                                            <span>Entry price</span>
                                            <strong>${formatMoney(entry, currency)}</strong>
                                        </div>

                                        <div>
                                            <span>Initial stop</span>
                                            <strong>
                                                ${
                                                    config
                                                        ? formatMoney(initialStop, currency)
                                                        : "Not configured"
                                                }
                                            </strong>
                                        </div>

                                        <div>
                                            <span>Current stop</span>
                                            <strong>
                                                ${
                                                    config && currentStop !== null
                                                        ? formatMoney(currentStop, currency)
                                                        : "—"
                                                }
                                            </strong>
                                        </div>

                                        <div>
                                            <span>Unrealized P/L</span>
                                            <strong class="${
                                                unrealizedPL === null
                                                    ? ""
                                                    : unrealizedPL >= 0
                                                        ? "positive"
                                                        : "negative"
                                            }">
                                                ${
                                                    unrealizedPL === null
                                                        ? "N/A"
                                                        : formatSignedMoney(
                                                            unrealizedPL,
                                                            currency
                                                        )
                                                }
                                            </strong>
                                        </div>

                                        <div>
                                            <span>Current R</span>
                                            <strong>
                                                ${
                                                    currentR === null
                                                        ? "N/A"
                                                        : `${currentR >= 0 ? "+" : ""}${currentR.toFixed(2)}R`
                                                }
                                            </strong>
                                        </div>
                                    </div>

                                    ${
                                        config
                                            ? `
                                                <div class="trade-lot-stop-editor">
                                                    <label>
                                                        Update current stop
                                                        <input
                                                            type="number"
                                                            class="lot-current-stop-input"
                                                            data-buy-id="${Number(lot.buy_trade_id)}"
                                                            min="0.000001"
                                                            step="any"
                                                            value="${currentStop ?? ""}"
                                                        >
                                                    </label>

                                                    <button
                                                        type="button"
                                                        class="secondary-button save-lot-stop"
                                                        data-buy-id="${Number(lot.buy_trade_id)}"
                                                    >
                                                        Save stop
                                                    </button>
                                                </div>
                                            `
                                            : `
                                                <div class="trade-lot-stop-editor">
                                                    <label>
                                                        Initial stop
                                                        <input
                                                            type="number"
                                                            class="lot-initial-stop-input"
                                                            data-buy-id="${Number(lot.buy_trade_id)}"
                                                            min="0.000001"
                                                            step="any"
                                                            placeholder="Enter initial stop"
                                                        >
                                                    </label>

                                                    <button
                                                        type="button"
                                                        class="primary-button save-lot-config"
                                                        data-buy-id="${Number(lot.buy_trade_id)}"
                                                    >
                                                        Configure stop
                                                    </button>
                                                </div>
                                            `
                                    }
                                </div>
                            `;
                        }).join("")
                        : `
                            <p class="help">
                                No open BUY trades found.
                            </p>
                        `
                }
            </div>
        </td>
    `;

    tbody.appendChild(detailRow);
}


function renderFlatHoldings(
    holdings,
    valuation
) {
    const tbody =
        document.getElementById("holdingsBody");

    const orderedHoldings =
        getOrderedCurrentHoldings(
            holdings
        );

    for (const holding of orderedHoldings) {
        appendHoldingWithLots(tbody, holding);
    }

    appendPortfolioTotalRow(
        tbody,
        valuation
    );
}


function renderGroupedHoldings(
    holdings,
    valuation
) {
    const tbody =
        document.getElementById("holdingsBody");

    const groups =
        getCurrentHoldingGroups(
            holdings
        );

    for (const group of groups) {
        const headerRow =
            document.createElement("tr");

        headerRow.className =
            "group-header-row";

        headerRow.innerHTML = `
            <td colspan="${
			    document.getElementById("toggleRMultiple").checked
			        ? 9
			        : 8
			}">
                ${escapeHtml(group.name)}
            </td>
        `;

        tbody.appendChild(headerRow);

        for (const holding of group.holdings) {
            appendHoldingWithLots(
                tbody,
                holding
            );
        }

        appendGroupTotalRow(
            tbody,
            group.name,
            group.holdings
        );
    }

    appendPortfolioTotalRow(
        tbody,
        valuation
    );
}


/*
 * Return current holdings in the exact order
 * specified by the group configuration.
 */
function getOrderedCurrentHoldings(
    holdings
) {
    const holdingMap =
        new Map(
            holdings.map(
                holding => [
                    String(holding.symbol)
                        .toUpperCase(),
                    holding
                ]
            )
        );

    const ordered = [];

    if (!groupConfig) {
        return holdings;
    }

    for (const group of groupConfig.groups) {
        for (const ticker of group.tickers) {
            const holding =
                holdingMap.get(
                    ticker.toUpperCase()
                );

            if (holding) {
                ordered.push(holding);
            }
        }
    }

    for (const ticker of groupConfig.ungrouped) {
        const holding =
            holdingMap.get(
                ticker.toUpperCase()
            );

        if (holding) {
            ordered.push(holding);
        }
    }

    /*
     * Safety net for anything not represented in the
     * configuration.
     */
    for (const holding of holdings) {
        const alreadyIncluded =
            ordered.includes(holding);

        if (!alreadyIncluded) {
            ordered.push(holding);
        }
    }

    return ordered;
}


function getCurrentHoldingGroups(
    holdings
) {
    const holdingMap =
        new Map(
            holdings.map(
                holding => [
                    String(holding.symbol)
                        .toUpperCase(),
                    holding
                ]
            )
        );

    const result = [];

    if (!groupConfig) {
        return result;
    }

    for (const group of groupConfig.groups) {
        const groupHoldings = [];

        for (const ticker of group.tickers) {
            const holding =
                holdingMap.get(
                    ticker.toUpperCase()
                );

            if (holding) {
                groupHoldings.push(
                    holding
                );
            }
        }

        /*
         * Don't display empty historical groups
         * in the holdings table.
         */
        if (groupHoldings.length > 0) {
            result.push({
                id: group.id,
                name: group.name,
                holdings: groupHoldings
            });
        }
    }

    const ungroupedHoldings = [];

    for (const ticker of groupConfig.ungrouped) {
        const holding =
            holdingMap.get(
                ticker.toUpperCase()
            );

        if (holding) {
            ungroupedHoldings.push(
                holding
            );
        }
    }

    if (ungroupedHoldings.length > 0) {
        result.push({
            id: "ungrouped",
            name: "Ungrouped",
            holdings: ungroupedHoldings
        });
    }

    /*
     * Safety net for current holdings not present
     * in the grouping configuration.
     */
    const included =
        new Set();

    for (const group of result) {
        for (const holding of group.holdings) {
            included.add(
                String(holding.symbol)
                    .toUpperCase()
            );
        }
    }

    const missing = holdings.filter(
        holding =>
            !included.has(
                String(holding.symbol)
                    .toUpperCase()
            )
    );

    if (missing.length > 0) {
        result.push({
            id: "ungrouped-extra",
            name: "Ungrouped",
            holdings: missing
        });
    }

    return result;
}


/* =========================================================
   Group statistics
   ========================================================= */

function calculateGroupStats(
    holdings
) {
    let costBasis = 0;
    let marketValue = 0;
    let unrealizedPL = 0;

    let pricesComplete = true;

    for (const holding of holdings) {
        costBasis +=
            Number(holding.cost_basis) || 0;

        if (holding.price_status !== "available") {
            pricesComplete = false;
            continue;
        }

        marketValue +=
            Number(holding.market_value) || 0;

        unrealizedPL +=
            Number(holding.unrealized_pl) || 0;
    }

    const unrealizedPLPercent =
        costBasis !== 0 && pricesComplete
            ? (unrealizedPL / costBasis) * 100
            : null;

    return {
        costBasis,
        marketValue:
            pricesComplete
                ? marketValue
                : null,
        unrealizedPL:
            pricesComplete
                ? unrealizedPL
                : null,
        unrealizedPLPercent,
        pricesComplete
    };
}


function appendGroupTotalRow(
    tbody,
    groupName,
    holdings
) {
    const stats =
        calculateGroupStats(
            holdings
        );

    const row =
        document.createElement("tr");

    row.className =
        "group-total-row";

    const currency =
        holdings[0]?.currency || "USD";

    const plClass =
        stats.unrealizedPL == null
            ? ""
            : stats.unrealizedPL >= 0
                ? "positive"
                : "negative";

    const plPercentClass =
        stats.unrealizedPLPercent == null
            ? ""
            : stats.unrealizedPLPercent >= 0
                ? "positive"
                : "negative";

    row.innerHTML = `
        <td colspan="3" class="group-total-label">
            ${escapeHtml(groupName)} Total
        </td>

        <td class="group-total-value">
            ${formatMoney(
                stats.costBasis,
                currency
            )}
        </td>

        <td>
            —
        </td>

        <td class="group-total-value">
            ${
                stats.marketValue == null
                    ? "N/A"
                    : formatMoney(
                        stats.marketValue,
                        currency
                    )
            }
        </td>

        <td class="group-total-value ${plClass}">
            ${
                stats.unrealizedPL == null
                    ? "N/A"
                    : formatSignedMoney(
                        stats.unrealizedPL,
                        currency
                    )
            }
        </td>

        <td class="${plPercentClass}">
            ${
                stats.unrealizedPLPercent == null
                    ? "N/A"
                    : formatSignedPercent(
                        stats.unrealizedPLPercent
                    )
            }
        </td>
        <td></td>
    `;

    tbody.appendChild(row);
}


function calculatePortfolioHeat() {

    let totalRisk = 0;
    let configuredLots = 0;
    let unconfiguredLots = 0;

    for (const lot of currentTradeLots) {

        const quantity = Number(lot.remaining_quantity);

        if (!Number.isFinite(quantity) || quantity <= 0) {
            continue;
        }

        const config = lot.config;

        if (!config) {
            unconfiguredLots++;
            continue;
        }

        const entryPrice = Number(lot.entry_price);

        const currentStop =
            config.current_stop != null &&
            config.current_stop !== ""
                ? Number(config.current_stop)
                : null;

        const initialStop =
            config.initial_stop != null &&
            config.initial_stop !== ""
                ? Number(config.initial_stop)
                : null;

        const stopPrice =
            currentStop !== null &&
            Number.isFinite(currentStop)
                ? currentStop
                : initialStop;

        if (
            !Number.isFinite(entryPrice) ||
            !Number.isFinite(stopPrice) ||
            stopPrice <= 0
        ) {
            unconfiguredLots++;
            continue;
        }

        totalRisk += (
            stopPrice - entryPrice
        ) * quantity;

        configuredLots++;
    }

    const portfolio = portfolios.find(
        p => p.id === selectedPortfolioId
    );

    const capital =
        portfolio?.initial_capital != null
            ? Number(portfolio.initial_capital)
            : null;

    const heatPercent =
        capital !== null &&
        Number.isFinite(capital) &&
        capital > 0
            ? (totalRisk / capital) * 100
            : null;

    return {
        totalRisk,
        heatPercent,
        configuredLots,
        unconfiguredLots,
        capital
    };
}

function appendPortfolioTotalRow(
    tbody,
    valuation
) {
    if (!valuation) {
        return;
    }

    const row =
        document.createElement("tr");

    row.className =
        "portfolio-total-row";

    const currency =
        portfolios.find(
            p => p.id === selectedPortfolioId
        )?.currency || "USD";

    const plClass =
        valuation.unrealized_pl == null
            ? ""
            : valuation.unrealized_pl >= 0
                ? "positive"
                : "negative";

    const plPercentClass =
        valuation.unrealized_pl_percent == null
            ? ""
            : valuation.unrealized_pl_percent >= 0
                ? "positive"
                : "negative";

    row.innerHTML = `
        <td colspan="3" class="portfolio-total-label">
            Portfolio Total
        </td>

        <td>
            ${formatMoney(
                valuation.cost_basis,
                currency
            )}
        </td>

        <td>
            —
        </td>

        <td>
            ${
                valuation.market_value == null
                    ? "N/A"
                    : formatMoney(
                        valuation.market_value,
                        currency
                    )
            }
        </td>

        <td class="${plClass}">
            ${
                valuation.unrealized_pl == null
                    ? "N/A"
                    : formatSignedMoney(
                        valuation.unrealized_pl,
                        currency
                    )
            }
        </td>

        <td class="${plPercentClass}">
            ${
                valuation.unrealized_pl_percent == null
                    ? "N/A"
                    : formatSignedPercent(
                        valuation.unrealized_pl_percent
                    )
            }
        </td>
        <td></td>
    `;

    tbody.appendChild(row);

    const heat = calculatePortfolioHeat();

    const heatRow = document.createElement("tr");
    heatRow.className = "portfolio-heat-row";

    const heatClass =
        heat.totalRisk < 0
            ? "negative"
            : heat.totalRisk > 0
                ? "positive"
                : "";

    const heatPercentDisplay =
        heat.heatPercent === null
            ? ""
            : ` (${formatSignedPercent(heat.heatPercent)})`;

    const warning =
        heat.unconfiguredLots > 0
            ? `
                <span class="portfolio-heat-warning">
                    ${heat.unconfiguredLots} open lot(s) without
                    a configured stop excluded
                </span>
            `
            : "";

    heatRow.innerHTML = `
        <td colspan="9">
            <div class="portfolio-heat-content">
                <strong>Portfolio Heat</strong>

                <span class="portfolio-heat-value ${heatClass}">
                    ${formatSignedMoney(
                        heat.totalRisk,
                        currency
                    )}${heatPercentDisplay}
                </span>

                ${warning}
            </div>
        </td>
    `;

    tbody.appendChild(heatRow);

}


/* =========================================================
   View switching
   ========================================================= */

function setHoldingsView(view) {
    holdingsView =
        view === "group"
            ? "group"
            : "flat";

    document
        .getElementById("flatViewBtn")
        .classList.toggle(
            "active",
            holdingsView === "flat"
        );

    document
        .getElementById("groupViewBtn")
        .classList.toggle(
            "active",
            holdingsView === "group"
        );

    renderHoldings(
        currentHoldings,
        currentValuation
    );
}


/* =========================================================
   Group manager
   ========================================================= */

async function openGroupManager() {
    if (!selectedPortfolioId) {
        return;
    }

    groupConfig =
        await getGroupConfig(
            selectedPortfolioId
        );

    editingGroupConfig =
        cloneGroupConfig(
            groupConfig
        );

    renderGroupManager();

    document
        .getElementById("newGroupName")
        .value = "";

    document
        .getElementById("groupManagerModal")
        .classList.remove("hidden");
}


function closeGroupManager() {
    document
        .getElementById("groupManagerModal")
        .classList.add("hidden");

    editingGroupConfig = null;
}


function renderGroupManager() {
    const container =
        document.getElementById(
            "groupManagerList"
        );

    container.innerHTML = "";

    if (!editingGroupConfig) {
        return;
    }

    editingGroupConfig.groups.forEach(
        (group, groupIndex) => {
            const groupElement =
                document.createElement("div");

            groupElement.className =
                "group-manager-item";

            const header =
                document.createElement("div");

            header.className =
                "group-manager-header";

            const name =
                document.createElement("div");

            name.className =
                "group-manager-name";

            name.textContent =
                group.name;

            const actions =
                document.createElement("div");

            actions.className =
                "group-manager-actions";

            const upButton =
                createManagerButton(
                    "↑",
                    "group-move-button",
                    () => {
                        moveGroup(
                            groupIndex,
                            -1
                        );
                    }
                );

            const downButton =
                createManagerButton(
                    "↓",
                    "group-move-button",
                    () => {
                        moveGroup(
                            groupIndex,
                            1
                        );
                    }
                );

            const renameButton =
                createManagerButton(
                    "Rename",
                    "group-move-button",
                    () => {
                        renameGroup(
                            groupIndex
                        );
                    }
                );

            const deleteButton =
                createManagerButton(
                    "Delete",
                    "group-delete-button",
                    () => {
                        deleteGroup(
                            groupIndex
                        );
                    }
                );

            upButton.disabled =
                groupIndex === 0;

            downButton.disabled =
                groupIndex ===
                editingGroupConfig.groups.length - 1;

            actions.appendChild(upButton);
            actions.appendChild(downButton);
            actions.appendChild(renameButton);
            actions.appendChild(deleteButton);

            header.appendChild(name);
            header.appendChild(actions);

            groupElement.appendChild(header);

            const tickerList =
                document.createElement("div");

            tickerList.className =
                "group-ticker-list";

            if (group.tickers.length === 0) {
                const empty =
                    document.createElement("div");

                empty.className =
                    "group-empty-message";

                empty.textContent =
                    "No tickers in this group.";

                tickerList.appendChild(empty);
            }

            group.tickers.forEach(
                (ticker, tickerIndex) => {
                    tickerList.appendChild(
                        createTickerManagerItem(
                            groupIndex,
                            tickerIndex,
                            ticker
                        )
                    );
                }
            );

            groupElement.appendChild(
                tickerList
            );

            container.appendChild(
                groupElement
            );
        }
    );

    renderUngroupedManager();
}


function createManagerButton(
    text,
    className,
    handler
) {
    const button =
        document.createElement("button");

    button.type = "button";
    button.textContent = text;
    button.className = className;

    button.addEventListener(
        "click",
        handler
    );

    return button;
}


function createTickerManagerItem(
    groupIndex,
    tickerIndex,
    ticker
) {
    const item =
        document.createElement("div");

    item.className =
        "group-ticker-item";

    const symbol =
        document.createElement("span");

    symbol.className =
        "group-ticker-symbol";

    symbol.textContent =
        ticker;

    const actions =
        document.createElement("div");

    actions.className =
        "group-ticker-actions";

    const upButton =
        createManagerButton(
            "↑",
            "",
            () => {
                moveTicker(
                    groupIndex,
                    tickerIndex,
                    -1
                );
            }
        );

    const downButton =
        createManagerButton(
            "↓",
            "",
            () => {
                moveTicker(
                    groupIndex,
                    tickerIndex,
                    1
                );
            }
        );

    const moveButton =
        createManagerButton(
            "Move",
            "",
            () => {
                moveTickerToGroup(
                    groupIndex,
                    tickerIndex
                );
            }
        );

    upButton.disabled =
        tickerIndex === 0;

    downButton.disabled =
        tickerIndex ===
        editingGroupConfig
            .groups[groupIndex]
            .tickers.length - 1;

    actions.appendChild(upButton);
    actions.appendChild(downButton);
    actions.appendChild(moveButton);

    item.appendChild(symbol);
    item.appendChild(actions);

    return item;
}


function renderUngroupedManager() {
    const container =
        document.getElementById(
            "groupManagerList"
        );

    const section =
        document.createElement("div");

    section.className =
        "ungrouped-section";

    const heading =
        document.createElement("h3");

    heading.textContent =
        "Ungrouped";

    section.appendChild(heading);

    const list =
        document.createElement("div");

    list.className =
        "ungrouped-list";

    if (
        editingGroupConfig.ungrouped.length === 0
    ) {
        const empty =
            document.createElement("div");

        empty.className =
            "group-empty-message";

        empty.textContent =
            "No ungrouped tickers.";

        list.appendChild(empty);
    }

    editingGroupConfig.ungrouped.forEach(
        (ticker, index) => {
            const item =
                document.createElement("div");

            item.className =
                "ungrouped-ticker";

            const symbol =
                document.createElement("span");

            symbol.className =
                "ungrouped-ticker-symbol";

            symbol.textContent =
                ticker;

            const assignment =
                document.createElement("div");

            assignment.className =
                "group-assignment";

            const select =
                document.createElement("select");

            const placeholder =
                document.createElement("option");

            placeholder.value = "";
            placeholder.textContent =
                "Move to group";

            select.appendChild(
                placeholder
            );

            editingGroupConfig.groups.forEach(
                group => {
                    const option =
                        document.createElement("option");

                    option.value =
                        group.id;

                    option.textContent =
                        group.name;

                    select.appendChild(
                        option
                    );
                }
            );

            select.addEventListener(
                "change",
                () => {
                    if (select.value) {
                        moveUngroupedToGroup(
                            index,
                            select.value
                        );
                    }
                }
            );

            assignment.appendChild(select);

            item.appendChild(symbol);
            item.appendChild(assignment);

            list.appendChild(item);
        }
    );

    section.appendChild(list);
    container.appendChild(section);
}


function moveGroup(
    index,
    direction
) {
    const newIndex =
        index + direction;

    if (
        newIndex < 0 ||
        newIndex >=
            editingGroupConfig.groups.length
    ) {
        return;
    }

    const groups =
        editingGroupConfig.groups;

    [
        groups[index],
        groups[newIndex]
    ] = [
        groups[newIndex],
        groups[index]
    ];

    renderGroupManager();
}


function renameGroup(index) {
    const group =
        editingGroupConfig.groups[index];

    const newName =
        prompt(
            "Enter the new group name:",
            group.name
        );

    if (newName === null) {
        return;
    }

    const trimmed =
        newName.trim();

    if (!trimmed) {
        alert(
            "Group name cannot be empty."
        );
        return;
    }

    const duplicate =
        editingGroupConfig.groups.some(
            (item, itemIndex) =>
                itemIndex !== index &&
                item.name.toLowerCase() ===
                    trimmed.toLowerCase()
        );

    if (duplicate) {
        alert(
            "A group with that name already exists."
        );
        return;
    }

    group.name = trimmed;

    renderGroupManager();
}


function deleteGroup(index) {
    const group =
        editingGroupConfig.groups[index];

    const confirmed =
        confirm(
            `Delete the group "${group.name}"?\n\n` +
            "Its tickers will be moved to Ungrouped."
        );

    if (!confirmed) {
        return;
    }

    editingGroupConfig.ungrouped.push(
        ...group.tickers
    );

    editingGroupConfig.groups.splice(
        index,
        1
    );

    renderGroupManager();
}


function moveTicker(
    groupIndex,
    tickerIndex,
    direction
) {
    const tickers =
        editingGroupConfig
            .groups[groupIndex]
            .tickers;

    const newIndex =
        tickerIndex + direction;

    if (
        newIndex < 0 ||
        newIndex >= tickers.length
    ) {
        return;
    }

    [
        tickers[tickerIndex],
        tickers[newIndex]
    ] = [
        tickers[newIndex],
        tickers[tickerIndex]
    ];

    renderGroupManager();
}


function moveTickerToGroup(
    groupIndex,
    tickerIndex
) {
    const group =
        editingGroupConfig.groups[groupIndex];

    const ticker =
        group.tickers[tickerIndex];

    if (
        editingGroupConfig.groups.length <= 1
    ) {
        alert(
            "Create another group before moving this ticker."
        );
        return;
    }

    const choices =
        editingGroupConfig.groups
            .filter(
                (_, index) =>
                    index !== groupIndex
            );

    const choiceText =
        choices
            .map(
                (item, index) =>
                    `${index + 1}. ${item.name}`
            )
            .join("\n");

    const answer =
        prompt(
            `Move ${ticker} to which group?\n\n` +
            choiceText +
            "\n\nEnter the group number:"
        );

    if (answer === null) {
        return;
    }

    const choice =
        Number(answer);

    if (
        !Number.isInteger(choice) ||
        choice < 1 ||
        choice > choices.length
    ) {
        alert("Invalid group number.");
        return;
    }

    const target =
        choices[choice - 1];

    group.tickers.splice(
        tickerIndex,
        1
    );

    target.tickers.push(ticker);

    renderGroupManager();
}


function moveUngroupedToGroup(
    ungroupedIndex,
    groupId
) {
    const ticker =
        editingGroupConfig
            .ungrouped[
                ungroupedIndex
            ];

    const target =
        editingGroupConfig.groups.find(
            group =>
                group.id === groupId
        );

    if (!target) {
        return;
    }

    editingGroupConfig
        .ungrouped
        .splice(
            ungroupedIndex,
            1
        );

    target.tickers.push(
        ticker
    );

    renderGroupManager();
}


function addGroup() {
    const input =
        document.getElementById(
            "newGroupName"
        );

    const name =
        input.value.trim();

    if (!name) {
        alert(
            "Please enter a group name."
        );
        return;
    }

    const duplicate =
        editingGroupConfig.groups.some(
            group =>
                group.name.toLowerCase() ===
                    name.toLowerCase()
        );

    if (duplicate) {
        alert(
            "A group with that name already exists."
        );
        return;
    }

    const id =
        createGroupId();

    editingGroupConfig.groups.push({
        id,
        name,
        tickers: []
    });

    input.value = "";

    renderGroupManager();
}


function createGroupId() {
    return (
        "group-" +
        Date.now() +
        "-" +
        Math.random()
            .toString(36)
            .substring(2, 8)
    );
}

async function saveGroupsFromManager() {
    if (!selectedPortfolioId) {
        return;
    }

    try {
        groupConfig =
            await saveGroupConfig(
                selectedPortfolioId,
                editingGroupConfig
            );

        closeGroupManager();

        renderHoldings(
            currentHoldings,
            currentValuation
        );

    } catch (error) {
        alert(error.message);
    }
}

/* =========================================================
   Portfolio valuation summary
   ========================================================= */

function renderValuationSummary(
    valuation
) {
    const element =
        document.getElementById(
            "valuationSummary"
        );

    if (!valuation) {
        element.innerHTML = "";
        return;
    }

    const currency =
        portfolios.find(
            p => p.id === selectedPortfolioId
        )?.currency || "USD";

    const plClass =
        valuation.unrealized_pl == null
            ? ""
            : valuation.unrealized_pl >= 0
                ? "positive"
                : "negative";

    const plPercentClass =
        valuation.unrealized_pl_percent == null
            ? ""
            : valuation.unrealized_pl_percent >= 0
                ? "positive"
                : "negative";

    const marketValue =
        valuation.market_value == null
            ? "N/A"
            : formatMoney(
                valuation.market_value,
                currency
            );

    const unrealizedPL =
        valuation.unrealized_pl == null
            ? "N/A"
            : formatSignedMoney(
                valuation.unrealized_pl,
                currency
            );

    const unrealizedPLPercent =
        valuation.unrealized_pl_percent == null
            ? "N/A"
            : formatSignedPercent(
                valuation.unrealized_pl_percent
            );

    element.innerHTML = `
        <div class="valuation-item">
            <span>Cost Basis</span>
            <strong>
                ${formatMoney(
                    valuation.cost_basis,
                    currency
                )}
            </strong>
        </div>

        <div class="valuation-item">
            <span>Market Value</span>
            <strong>${marketValue}</strong>
        </div>

        <div class="valuation-item">
            <span>Unrealized P/L</span>
            <strong class="${plClass}">
                ${unrealizedPL}
            </strong>
        </div>

        <div class="valuation-item">
            <span>P/L %</span>
            <strong class="${plPercentClass}">
                ${unrealizedPLPercent}
            </strong>
        </div>

        ${
            valuation.prices_complete
                ? ""
                : `
                    <div class="valuation-warning">
                        Some prices are unavailable.
                        Portfolio totals are therefore
                        incomplete.
                    </div>
                `
        }
    `;
}

function renderCapitalDashboard(
    metrics,
    portfolio
) {
    const dashboard =
        document.getElementById(
            "capitalDashboard"
        );

    const container =
        document.getElementById(
            "capitalMetrics"
        );

    if (!metrics || !metrics.enabled) {
        dashboard.classList.add("hidden");
        return;
    }

    dashboard.classList.remove("hidden");

    const currency =
        portfolio.currency || "USD";

    function money(value) {
        return value == null
            ? "N/A"
            : formatMoney(value, currency);
    }

    function metric(
        label,
        value,
        className = ""
    ) {
        return `
            <div class="capital-metric">
                <span>${label}</span>
                <strong class="${className}">
                    ${value}
                </strong>
            </div>
        `;
    }

    const realizedClass =
        metrics.realized_pl >= 0
            ? "positive"
            : "negative";

    const drawdownClass =
        metrics.drawdown_percent < 0
            ? "negative"
            : "positive";

    container.innerHTML = [
        metric(
            "Initial Capital",
            money(portfolio.initial_capital)
        ),

        metric(
            "Trading Capital",
            money(metrics.trading_capital)
        ),

        metric(
            "Realized P/L",
            formatSignedMoney(
                metrics.realized_pl,
                currency
            ),
            realizedClass
        ),
/*
        metric(
            "Dividend & Interest Income",
            money(metrics.total_income || 0),
            "positive"
        ),
*/

        metric(
            "Available Cash",
            money(metrics.available_cash)
        ),

        metric(
            "Current Equity",
            money(metrics.current_equity)
        ),


        metric(
            "Current NAV",
            metrics.nav == null
                ? "N/A"
                : Number(metrics.nav).toFixed(2)
        ),

        metric(
            "Peak NAV",
            metrics.peak_nav == null
                ? "N/A"
                : Number(metrics.peak_nav).toFixed(2)
        ),

        metric(
            "Drawdown",
            metrics.drawdown_percent == null
                ? "N/A"
                : formatSignedPercent(
                    metrics.drawdown_percent
                ),
            drawdownClass
        ),

        metric(
            "Outstanding Units",
            metrics.units == null
                ? "N/A"
                : Number(metrics.units).toFixed(4)
        ),
/*
        metric(
            "Net Contributions",
            money(metrics.net_contributions)
        )
*/

    ].join("");
}


async function loadCapitalTransactions() {
    const tbody = document.getElementById(
        "capitalTransactionsBody"
    );

    if (!selectedPortfolioId) {
        tbody.innerHTML = "";
        return;
    }

    try {
        const data = await api(
            "capital_transactions",
            {
                query: {
                    portfolio_id: selectedPortfolioId
                }
            }
        );

        renderCapitalTransactions(
            data.transactions || []
        );

    } catch (error) {
        console.error(
            "Unable to load capital transactions:",
            error
        );
    }
}


function renderCapitalTransactions(transactions) {
    const tbody = document.getElementById(
        "capitalTransactionsBody"
    );

    const portfolio = portfolios.find(
        p => p.id === selectedPortfolioId
    );

    const currency = portfolio?.currency || "USD";

    const netContributions = (transactions || [])
        .reduce((total, tx) => {
            return total + (
                tx.type === "DEPOSIT"
                    ? Number(tx.amount)
                    : -Number(tx.amount)
            );
        }, 0);

    document.getElementById(
        "capitalNetContributions"
    ).textContent = formatMoney(
        netContributions,
        currency
    );

    if (!transactions.length) {
        tbody.innerHTML = `
            <tr>
                <td colspan="7">
                    No capital transactions yet.
                </td>
            </tr>
        `;
        return;
    }

    tbody.innerHTML = transactions.map(tx => `
        <tr>
            <td>${escapeHtml(tx.transaction_date)}</td>

            <td class="${
                tx.type === "DEPOSIT"
                    ? "positive"
                    : "negative"
            }">
                ${escapeHtml(tx.type)}
            </td>

            <td>${formatMoney(tx.amount, currency)}</td>

            <td>${Number(tx.nav).toFixed(2)}</td>

            <td>${Number(tx.units).toFixed(4)}</td>

            <td>${escapeHtml(tx.notes || "")}</td>

            <td>
                <button
                    type="button"
                    class="secondary-button"
                    data-delete-capital-id="${Number(tx.id)}"
                >
                    Delete
                </button>
            </td>
        </tr>
    `).join("");
}

document
    .getElementById("capitalTransactionsBody")
    .addEventListener("click", async event => {

        const button = event.target.closest(
            "[data-delete-capital-id]"
        );

        if (!button) {
            return;
        }

        const transactionId = Number(
            button.dataset.deleteCapitalId
        );

        if (
            !Number.isInteger(transactionId) ||
            transactionId <= 0
        ) {
            return;
        }

        const confirmed = confirm(
            "Delete this capital transaction?\n\n" +
            "Historical equity and NAV will be " +
            "recalculated from its transaction date."
        );

        if (!confirmed) {
            return;
        }

        button.disabled = true;

        try {

            await api(
                "delete_capital_transaction",
                {
                    method: "POST",
                    body: {
                        portfolio_id: selectedPortfolioId,
                        transaction_id: transactionId
                    }
                }
            );

            // Reload dashboard and capital history.
            await loadPortfolio();

        } catch (error) {

            alert(
                "Unable to delete capital transaction: " +
                error.message
            );

            button.disabled = false;
        }
    });

/* =========================================================
   Portfolio Income Management
   ========================================================= */

function incomeLocalDateString() {
    const now = new Date();

    return [
        now.getFullYear(),
        String(now.getMonth() + 1).padStart(2, "0"),
        String(now.getDate()).padStart(2, "0")
    ].join("-");
}


async function loadIncomeHistory() {

    if (!selectedPortfolioId) {
        return;
    }

    try {

        const [history, summary] = await Promise.all([

            api("income_transactions", {
                query: {
                    portfolio_id: selectedPortfolioId
                }
            }),

            api("income_summary", {
                query: {
                    portfolio_id: selectedPortfolioId
                }
            })

        ]);

        renderIncomeHistory(
            history.transactions || [],
            summary
        );

    } catch (error) {

        console.error(
            "Unable to load portfolio income:",
            error
        );

        alert(
            "Unable to load income history: " +
            error.message
        );
    }
}


function renderIncomeHistory(
    transactions,
    summary
) {

    const portfolio = portfolios.find(
        p => Number(p.id) === Number(selectedPortfolioId)
    );

    const currency = portfolio?.currency || "USD";

    document.getElementById(
        "incomeTotalDividends"
    ).textContent = formatMoney(
        summary.total_dividends || 0,
        currency
    );

    document.getElementById(
        "incomeTotalInterest"
    ).textContent = formatMoney(
        summary.total_interest || 0,
        currency
    );

    document.getElementById(
        "incomeTotal"
    ).textContent = formatMoney(
        summary.total_income || 0,
        currency
    );

    // -----------------------------------------
    // Dividend totals by stock
    // -----------------------------------------

    const stockBody = document.getElementById(
        "incomeByStockBody"
    );

    const stockRows =
        summary.dividends_by_symbol || [];

    if (!stockRows.length) {

        stockBody.innerHTML = `
            <tr>
                <td colspan="3">
                    No dividend transactions yet.
                </td>
            </tr>
        `;

    } else {

        stockBody.innerHTML = stockRows.map(row => `
            <tr>
                <td><strong>${escapeHtml(row.symbol)}</strong></td>

                <td>
                    ${formatMoney(
                        row.total_amount,
                        currency
                    )}
                </td>

                <td>${Number(row.transaction_count)}</td>
            </tr>
        `).join("");
    }

    // -----------------------------------------
    // Income transaction history
    // -----------------------------------------

    const tbody = document.getElementById(
        "incomeTransactionsBody"
    );

    if (!transactions.length) {

        tbody.innerHTML = `
            <tr>
                <td colspan="6">
                    No income transactions yet.
                </td>
            </tr>
        `;

        return;
    }

    tbody.innerHTML = transactions.map(tx => `
        <tr>

            <td>${escapeHtml(tx.transaction_date)}</td>

            <td class="${
                tx.type === "DIVIDEND"
                    ? "positive"
                    : ""
            }">
                ${escapeHtml(tx.type)}
            </td>

            <td>${escapeHtml(tx.symbol || "—")}</td>

            <td>
                ${formatMoney(tx.amount, currency)}
            </td>

            <td>${escapeHtml(tx.notes || "")}</td>

            <td>
                <button
                    type="button"
                    class="income-delete-button"
                    data-income-id="${Number(tx.id)}"
                >
                    Delete
                </button>
            </td>

        </tr>
    `).join("");
}


// -----------------------------------------
// Open / close income history
// -----------------------------------------

document.getElementById("incomeBtn")
    .addEventListener("click", async () => {

        await loadIncomeHistory();

        document.getElementById("incomeHistoryModal")
            .classList.remove("hidden");
    });


document.getElementById("closeIncomeHistory")
    .addEventListener("click", () => {

        document.getElementById("incomeHistoryModal")
            .classList.add("hidden");
    });


// -----------------------------------------
// Open / close income entry
// -----------------------------------------

function openIncomeEntry() {

    if (!selectedPortfolioId) {
        alert("Please select a portfolio.");
        return;
    }

    document.getElementById("incomeForm").reset();

    document.getElementById("incomeDate").value =
        incomeLocalDateString();

    document.getElementById("incomeSymbolGroup")
        .classList.remove("hidden");

    document.getElementById("incomeEntryModal")
        .classList.remove("hidden");
}


function closeIncomeEntry() {

    document.getElementById("incomeEntryModal")
        .classList.add("hidden");
}


document.getElementById("recordIncomeBtn")
    .addEventListener("click", openIncomeEntry);


document.getElementById("closeIncomeEntry")
    .addEventListener("click", closeIncomeEntry);


document.getElementById("cancelIncomeEntry")
    .addEventListener("click", closeIncomeEntry);


// -----------------------------------------
// Toggle stock symbol for income type
// -----------------------------------------

document.getElementById("incomeType")
    .addEventListener("change", event => {

        const isDividend =
            event.target.value === "DIVIDEND";

        const symbolGroup = document.getElementById(
            "incomeSymbolGroup"
        );

        symbolGroup.classList.toggle(
            "hidden",
            !isDividend
        );

        if (!isDividend) {
            document.getElementById(
                "incomeSymbol"
            ).value = "";
        }
    });


// -----------------------------------------
// Save income transaction
// -----------------------------------------

document.getElementById("incomeForm")
    .addEventListener("submit", async event => {

        event.preventDefault();

        const type = document.getElementById(
            "incomeType"
        ).value;

        const amount = Number(
            document.getElementById("incomeAmount").value
        );

        if (!Number.isFinite(amount) || amount <= 0) {
            alert("Enter a valid income amount.");
            return;
        }

        const symbol = document.getElementById(
            "incomeSymbol"
        ).value.trim().toUpperCase();

        const transactionDate = document.getElementById(
            "incomeDate"
        ).value;

        if (!transactionDate) {
            alert("Please select a payment date.");
            return;
        }

        try {

            await api("add_income_transaction", {
                method: "POST",

                body: {
                    portfolio_id: selectedPortfolioId,
                    transaction_date: transactionDate,
                    type,
                    symbol: type === "DIVIDEND"
                        ? (symbol || null)
                        : null,
                    amount,
                    notes: document.getElementById(
                        "incomeNotes"
                    ).value.trim()
                }
            });

            closeIncomeEntry();

            // Refresh portfolio metrics and NAV.
            await loadPortfolio();

            // Refresh income history.
            await loadIncomeHistory();

            alert("Income recorded successfully.");

        } catch (error) {

            alert(
                "Unable to record income: " +
                error.message
            );
        }
    });


// -----------------------------------------
// Delete income transaction
// -----------------------------------------

document.getElementById("incomeTransactionsBody")
    .addEventListener("click", async event => {

        const button = event.target.closest(
            ".income-delete-button"
        );

        if (!button) {
            return;
        }

        const incomeId = Number(
            button.dataset.incomeId
        );

        if (!confirm(
            "Delete this income transaction? " +
            "Portfolio performance and NAV will be recalculated."
        )) {
            return;
        }

        try {

            await api("delete_income_transaction", {
                method: "POST",

                body: {
                    portfolio_id: selectedPortfolioId,
                    income_id: incomeId
                }
            });

            await loadPortfolio();

            await loadIncomeHistory();

        } catch (error) {

            alert(
                "Unable to delete income: " +
                error.message
            );
        }
    });


function renderPriceTimestamp(
    holdings
) {
    const timestamps =
        holdings
            .map(
                h => h.last_close_timestamp
            )
            .filter(Boolean);

    const element =
        document.getElementById(
            "priceTimestamp"
        );

    if (!element) {
        return;
    }

    if (timestamps.length === 0) {
        element.textContent = "";
        return;
    }

    const uniqueTimestamps = [
        ...new Set(timestamps)
    ];

    if (uniqueTimestamps.length === 1) {
        element.textContent =
            `Prices as of ${uniqueTimestamps[0]}`;
    } else {
        element.textContent =
            "Prices have different timestamps.";
    }
}


/* =========================================================
   Portfolio rendering
   ========================================================= */

function renderPortfolio(
    portfolio
) {
    document.getElementById(
        "portfolioInfo"
    ).innerHTML = `
        Portfolio
        <strong>
            ${escapeHtml(portfolio.name)}
        </strong>
        &nbsp; | &nbsp;
        Currency:
        ${escapeHtml(portfolio.currency)}
    `;
}


/* =========================================================
   Trades
   ========================================================= */


function getTradePerformanceDisplay(trade) {

    if (tradePerformanceBasis === "entry") {

        // Entry-level performance belongs to the BUY row.
        if (trade.type !== "BUY") {
            return null;
        }

        const lot = currentTradeLots.find(
            item =>
                Number(item.buy_trade_id) ===
                Number(trade.id)
        );

        if (!lot) {
            return null;
        }

        return {
            realized_pl: lot.realized_pl,
            realized_pl_percent: lot.return_percent,
            realized_r: lot.realized_r,
            status: lot.status
        };
    }

    // Exit-level performance belongs to the SELL row.
    if (trade.type !== "SELL") {
        return null;
    }

    return {
        realized_pl: trade.realized_pl,
        realized_pl_percent: trade.realized_pl_percent,
        realized_r: trade.realized_r,
        status: null
    };
}

function renderTrades(
    trades
) {
    const tbody =
        document.getElementById(
            "tradesBody"
        );

    tbody.innerHTML = "";

    if (trades.length === 0) {
        tbody.innerHTML = `
            <tr>
                <td colspan="12">
                    No transactions.
                </td>
            </tr>
        `;

        return;
    }

    for (const trade of trades) {

        const performance =
            getTradePerformanceDisplay(trade);

        const performancePL =
            performance?.realized_pl ?? null;

        const performancePercent =
            performance?.realized_pl_percent ?? null;

        const performanceR =
            performance?.realized_r ?? null;

        const performanceClass =
            performancePL == null
                ? ""
                : performancePL > 0
                    ? "positive"
                    : performancePL < 0
                        ? "negative"
                        : "";

        const lotStatus =
            tradePerformanceBasis === "entry" &&
            trade.type === "BUY" &&
            performance?.status
                ? `
                    <span class="trade-lot-status ${
                        performance.status.toLowerCase()
                    }">
                        ${escapeHtml(performance.status)}
                    </span>
                  `
                : "";
        const row =
            document.createElement("tr");

        let split = "";

        if (trade.type === "SPLIT") {
            split =
                `${trade.split_numerator}:` +
                `${trade.split_denominator}`;
        }

        row.innerHTML = `
            <td>
                ${escapeHtml(trade.trade_date)}
            </td>

            <td>
                ${escapeHtml(trade.type)}
                ${lotStatus}
            </td>

            <td>
                ${escapeHtml(trade.symbol)}
            </td>

            <td>
                ${
                    trade.quantity == null
                        ? ""
                        : formatNumber(trade.quantity)
                }
            </td>

            <td>
                ${
                    trade.price == null
                        ? ""
                        : formatMoney(
                            trade.price,
                            trade.currency
                        )
                }
            </td>

            <td>
                ${formatMoney(
                    trade.fees || 0,
                    trade.currency
                )}
            </td>

            <td class="${performanceClass}">
                ${
                    performancePL != null
                        ? formatSignedMoney(
                            performancePL,
                            trade.currency
                        )
                        : ""
                }
            </td>
            
            <td class="${performanceClass}">
                ${
                    performancePercent != null
                        ? formatSignedPercent(
                            performancePercent
                        )
                        : ""
                }
            </td>
            
            <td class="${performanceClass}">
                ${
                    performanceR != null
                        ? (
                            `${performanceR > 0 ? "+" : ""}` +
                            `${performanceR.toFixed(2)}R`
                        )
                        : ""
                }
            </td>

            <td>${split}</td>

            <td>
                ${escapeHtml(trade.notes || "")}
            </td>

            <td class="actions">
                <button
                    type="button"
                    class="edit-button"
                    data-trade-id="${trade.id}"
                    title="Edit"
                >
                    ✏️
                </button>

                <button
                    type="button"
                    class="delete-button"
                    data-trade-id="${trade.id}"
                    title="Delete"
                >
                    ❌
                </button>
            </td>
        `;

        tbody.appendChild(row);
    }

    document
        .querySelectorAll(".edit-button")
        .forEach(button => {
            button.addEventListener(
                "click",
                () => {
                    const id =
                        Number(
                            button.dataset.tradeId
                        );

                    const trade =
                        trades.find(
                            item =>
                                item.id === id
                        );

                    if (trade) {
                        openEditTrade(
                            trade
                        );
                    }
                }
            );
        });

    document
        .querySelectorAll(".delete-button")
        .forEach(button => {
            button.addEventListener(
                "click",
                async () => {
                    const id =
                        Number(
                            button.dataset.tradeId
                        );

                    await deleteTrade(id);
                }
            );
        });
}

/* =========================================================
   Holding trades popup
   ========================================================= */

async function openHoldingTrades(symbol) {

	currentTrades = await api(
	    "holding_trades",
	    {
	        query: {
	            portfolio_id:
	                selectedPortfolioId,
                symbol:
                    symbol
	        }
	    }
	);

    currentTrades = currentTrades.trades;

    const normalizedSymbol =
        String(symbol || "")
            .trim()
            .toUpperCase();

    const trades =
        currentTrades.filter(
            trade =>
                String(trade.symbol || "")
                    .trim()
                    .toUpperCase() ===
                normalizedSymbol
        );

    const holding =
        currentHoldings.find(
            item =>
                String(item.symbol || "")
                    .trim()
                    .toUpperCase() ===
                normalizedSymbol
        );

    const modal =
        document.getElementById(
            "holdingTradesModal"
        );

    const title =
        document.getElementById(
            "holdingTradesTitle"
        );

    const summary =
        document.getElementById(
            "holdingTradesSummary"
        );

    const tbody =
        document.getElementById(
            "holdingTradesBody"
        );

    title.textContent =
        `${normalizedSymbol} Trades`;

    if (holding) {
        summary.textContent =
            `${formatNumber(holding.quantity)} shares currently held`;
    } else {
        summary.textContent =
            `${trades.length} transaction${
                trades.length === 1 ? "" : "s"
            }`;
    }

    tbody.innerHTML = "";

    if (trades.length === 0) {
        tbody.innerHTML = `
            <tr>
                <td colspan="6">
                    No transactions found for ${escapeHtml(normalizedSymbol)}.
                </td>
            </tr>
        `;

        modal.classList.remove("hidden");
        return;
    }

    /*
     * Keep the same ordering as the main Transactions table.
     */
    const sortedTrades =
        [...trades].sort(
            (a, b) =>
                String(a.trade_date)
                    .localeCompare(
                        String(b.trade_date)
                    ) ||
                Number(a.id) - Number(b.id)
        );

    for (const trade of sortedTrades) {
        const row =
            document.createElement("tr");

        let split = "";

        if (trade.type === "SPLIT") {
            split =
                `${trade.split_numerator}:` +
                `${trade.split_denominator}`;
        }

        let typeClass = "";

        if (trade.type === "BUY") {
            typeClass =
                "holding-trade-type-buy";
        } else if (trade.type === "SELL") {
            typeClass =
                "holding-trade-type-sell";
        } else if (trade.type === "SPLIT") {
            typeClass =
                "holding-trade-type-split";
        }

        row.innerHTML = `
            <td>
                ${escapeHtml(
                    trade.trade_date
                )}
            </td>

            <td class="${typeClass}">
                ${escapeHtml(
                    trade.type
                )}
            </td>

            <td>
                ${
                    trade.quantity == null
                        ? ""
                        : formatNumber(
                            trade.quantity
                        )
                }
            </td>

            <td>
                ${
                    trade.original_quantity == null
                        ? ""
                        : formatNumber(
                            trade.original_quantity
                        )
                }
            </td>

            <td>
                ${
                    trade.price == null
                        ? ""
                        : formatMoney(
                            trade.price,
                            trade.currency
                        )
                }
            </td>

            <td>
                ${escapeHtml(split)}
            </td>

            <td>
                ${escapeHtml(
                    trade.notes || ""
                )}
            </td>
        `;

        tbody.appendChild(row);
    }

    modal.classList.remove("hidden");
}


function closeHoldingTrades() {
    document
        .getElementById(
            "holdingTradesModal"
        )
        .classList.add("hidden");
}


function openEditTrade(
    trade
) {
    document.getElementById(
        "editTradeId"
    ).value = trade.id;

    document.getElementById(
        "editTradeDate"
    ).value = trade.trade_date;

    document.getElementById(
        "editTradeType"
    ).value = trade.type;

    document.getElementById(
        "editSymbol"
    ).value = trade.symbol;

    document.getElementById(
        "editQuantity"
    ).value = trade.quantity ?? "";

    document.getElementById(
        "editPrice"
    ).value = trade.price ?? "";

    document.getElementById("editFees").value =
        Number(trade.fees || 0);

    document.getElementById(
        "editSplitNumerator"
    ).value =
        trade.split_numerator ?? "";

    document.getElementById(
        "editSplitDenominator"
    ).value =
        trade.split_denominator ?? "";

    document.getElementById(
        "editNotes"
    ).value =
        trade.notes || "";

    document.getElementById(
        "editTags"
    ).value =
        trade.tags || "";

    updateEditTradeFields();

    document
        .getElementById("editModal")
        .classList.remove("hidden");
}


function closeEditModal() {
    document
        .getElementById("editModal")
        .classList.add("hidden");
}


function updateEditTradeFields() {
    const type =
        document.getElementById(
            "editTradeType"
        ).value;

    const normal =
        document.getElementById(
            "editNormalTradeFields"
        );

    const split =
        document.getElementById(
            "editSplitFields"
        );

    if (type === "SPLIT") {
        normal.classList.add("hidden");
        split.classList.remove("hidden");

        document.getElementById(
            "editQuantity"
        ).required = false;

        document.getElementById(
            "editPrice"
        ).required = false;

        document.getElementById(
            "editSplitNumerator"
        ).required = true;

        document.getElementById(
            "editSplitDenominator"
        ).required = true;

    } else {
        normal.classList.remove("hidden");
        split.classList.add("hidden");

        document.getElementById(
            "editQuantity"
        ).required = true;

        document.getElementById(
            "editPrice"
        ).required = true;

        document.getElementById(
            "editSplitNumerator"
        ).required = false;

        document.getElementById(
            "editSplitDenominator"
        ).required = false;
    }
}

function openAddTransaction(holding = null) {

    const form =
        document.getElementById("tradeForm");

    form.reset();

    document.getElementById("tradeDate").value =
        new Date().toISOString().slice(0, 10);

    document.getElementById("tradeType").value =
        holding ? holding.type : "BUY";

    document.getElementById("symbol").value =
        holding ? holding.symbol : "";

    document.getElementById("quantity").value =
        holding ? holding.quantity : "";

    updateTradeFields();

    addTransactionModal
        .classList
        .remove("hidden");

    feesManuallyEdited = false;
    updateSuggestedFee();

    document.getElementById("symbol").focus();
}

function closeAddTransaction() {
    addTransactionModal
        .classList
        .add("hidden");
}


const addTransactionModal =
    document.getElementById(
        "addTransactionModal"
    );


document
    .getElementById(
        "openAddTransaction"
    )
    .addEventListener(
        "click",
        event => { openAddTransaction(); }
    );


document
    .getElementById(
        "closeAddTransaction"
    )
    .addEventListener(
        "click",
        closeAddTransaction
    );


document
    .getElementById(
        "cancelAddTransaction"
    )
    .addEventListener(
        "click",
        closeAddTransaction
    );


document
    .getElementById(
        "closeEditModal"
    )
    .addEventListener(
        "click",
        closeEditModal
    );


document
    .getElementById(
        "editTradeType"
    )
    .addEventListener(
        "change",
        updateEditTradeFields
    );


document
    .getElementById(
        "editTradeForm"
    )
    .addEventListener(
        "submit",
        async event => {
            event.preventDefault();

            const type =
                document.getElementById(
                    "editTradeType"
                ).value;

            const body = {
                trade_id:
                    Number(
                        document.getElementById(
                            "editTradeId"
                        ).value
                    ),

                trade_date:
                    document.getElementById(
                        "editTradeDate"
                    ).value,

                type,

                symbol:
                    document.getElementById(
                        "editSymbol"
                    )
                    .value
                    .toUpperCase(),

                fees: type === "SPLIT"
                    ? 0
                    : Number(
                        document.getElementById("editFees").value || 0
                    ),

                notes:
                    document.getElementById(
                        "editNotes"
                    ).value,

                tags:
                    document.getElementById(
                        "editTags"
                    ).value
            };

            if (type === "SPLIT") {
                body.split_numerator =
                    Number(
                        document.getElementById(
                            "editSplitNumerator"
                        ).value
                    );

                body.split_denominator =
                    Number(
                        document.getElementById(
                            "editSplitDenominator"
                        ).value
                    );

            } else {
                body.quantity =
                    Number(
                        document.getElementById(
                            "editQuantity"
                        ).value
                    );

                body.price =
                    Number(
                        document.getElementById(
                            "editPrice"
                        ).value
                    );
            }

            try {
                await api(
                    "update_trade",
                    {
                        method: "POST",
                        body
                    }
                );

                closeEditModal();

                await loadPortfolio();

            } catch (error) {
                alert(
                    error.message
                );
            }
        }
    );


async function deleteTrade(
    tradeId
) {
    const confirmed =
        confirm(
            "Are you sure you want to delete this transaction?\n\n" +
            "This may change FIFO allocations for later sells."
        );

    if (!confirmed) {
        return;
    }

    try {
        await api(
            "delete_trade",
            {
                method: "POST",
                body: {
                    trade_id: tradeId
                }
            }
        );

        await loadPortfolio();

    } catch (error) {
        alert(
            error.message
        );
    }
}


/* =========================================================
   Portfolio selector
   ========================================================= */

document
    .getElementById(
        "portfolioSelect"
    )
    .addEventListener(
        "change",
        async event => {
            selectedPortfolioId =
                Number(
                    event.target.value
                );

            await storeSelectedPortfolioId();

            groupConfig = null;

            await loadPortfolio();
        }
    );


/* =========================================================
   Portfolio creation
   ========================================================= */

document
    .getElementById(
        "newPortfolioBtn"
    )
    .addEventListener(
        "click",
        () => {
            document
                .getElementById(
                    "modal"
                )
                .classList
                .remove("hidden");
        }
    );


document
    .getElementById(
        "closeModal"
    )
    .addEventListener(
        "click",
        closeModal
    );

document.getElementById(
    "manageCapitalBtn"
).addEventListener(
    "click",
    () => {
        const portfolio =
            portfolios.find(
                p => p.id === selectedPortfolioId
            );

        if (!portfolio) return;

        document.getElementById(
            "initialCapital"
        ).value =
            portfolio.initial_capital ?? "";

        document.getElementById(
            "capitalModal"
        ).classList.remove("hidden");
    }
);


function closeCapitalModal() {
    document.getElementById(
        "capitalModal"
    ).classList.add("hidden");
}


document.getElementById(
    "closeCapitalModal"
).addEventListener(
    "click",
    closeCapitalModal
);


document.getElementById(
    "cancelCapital"
).addEventListener(
    "click",
    closeCapitalModal
);


document.getElementById(
    "capitalForm"
).addEventListener(
    "submit",
    async event => {
        event.preventDefault();

        const value =
            document.getElementById(
                "initialCapital"
            ).value;

        const portfolio =
            portfolios.find(
                p => p.id === selectedPortfolioId
            );

        if (!portfolio) return;

        const newCapital =
            value === ""
                ? null
                : Number(value);

        if (
            newCapital !== null &&
            (!Number.isFinite(newCapital) ||
             newCapital <= 0)
        ) {
            alert(
                "Initial capital must be greater than zero."
            );
            return;
        }

        if (
            portfolio.initial_capital != null &&
            newCapital !== null &&
            Number(portfolio.initial_capital) !== newCapital
        ) {
            if (!confirm(
                "Changing initial capital will reset the equity peak history. Continue?"
            )) {
                return;
            }
        }

        try {
            await api(
                "set_initial_capital",
                {
                    method: "POST",
                    body: {
                        portfolio_id:
                            selectedPortfolioId,

                        initial_capital:
                            newCapital
                    }
                }
            );

            closeCapitalModal();

            await loadPortfolios();

        } catch (error) {
            alert(
                "Unable to update capital: " +
                error.message
            );
        }
    }
);


function openCapitalTransaction(type) {
    if (!selectedPortfolioId) {
        alert("Please select a portfolio.");
        return;
    }

    const portfolio = portfolios.find(
        p => p.id === selectedPortfolioId
    );

    if (!portfolio || portfolio.initial_capital == null) {
        alert(
            "Please configure initial capital before " +
            "recording deposits or withdrawals."
        );
        return;
    }

    document.getElementById(
        "capitalTransactionType"
    ).value = type;

    document.getElementById(
        "capitalTransactionTitle"
    ).textContent =
        type === "DEPOSIT" ? "Deposit Capital" : "Withdraw Capital";

    document.getElementById(
        "capitalTransactionDate"
    ).value = [
        new Date().getFullYear(),
        String(new Date().getMonth() + 1).padStart(2, "0"),
        String(new Date().getDate()).padStart(2, "0")
    ].join("-");

    document.getElementById(
        "capitalTransactionAmount"
    ).value = "";

    document.getElementById(
        "capitalTransactionNotes"
    ).value = "";

    document.getElementById(
        "capitalTransactionModal"
    ).classList.remove("hidden");
}


function closeCapitalTransactionModal() {
    document.getElementById(
        "capitalTransactionModal"
    ).classList.add("hidden");
}


document.getElementById("depositBtn").addEventListener(
    "click",
    () => openCapitalTransaction("DEPOSIT")
);

document.getElementById("withdrawBtn").addEventListener(
    "click",
    () => openCapitalTransaction("WITHDRAWAL")
);

document.getElementById(
    "closeCapitalTransaction"
).addEventListener(
    "click",
    closeCapitalTransactionModal
);

document.getElementById(
    "cancelCapitalTransaction"
).addEventListener(
    "click",
    closeCapitalTransactionModal
);


document.getElementById(
    "capitalTransactionForm"
).addEventListener(
    "submit",
    async event => {
        event.preventDefault();

        const type = document.getElementById(
            "capitalTransactionType"
        ).value;

        const amount = Number(
            document.getElementById(
                "capitalTransactionAmount"
            ).value
        );

        if (!Number.isFinite(amount) || amount <= 0) {
            alert("Enter a valid amount.");
            return;
        }

        const transactionDate = document.getElementById(
            "capitalTransactionDate"
        ).value;

        const notes = document.getElementById(
            "capitalTransactionNotes"
        ).value.trim();

        try {
            await api(
                "add_capital_transaction",
                {
                    method: "POST",
                    body: {
                        portfolio_id: selectedPortfolioId,
                        type,
                        amount,
                        transaction_date: transactionDate,
                        notes
                    }
                }
            );

            closeCapitalTransactionModal();

            await loadPortfolio();

        } catch (error) {
            alert(
                "Unable to record capital transaction: " +
                error.message
            );
        }
    }
);

function closeModal() {
    document
        .getElementById("modal")
        .classList
        .add("hidden");
}

async function setPortfolioViewPreference(
    portfolioId,
    view
) {
    await api(
        "set_portfolio_view",
        {
            method: "POST",
            body: {
                portfolio_id: portfolioId,
                view
            }
        }
    );
}

/* =========================================================
   Add transaction
   ========================================================= */

document
    .getElementById(
        "tradeType"
    )
    .addEventListener(
        "change",
        updateTradeFields
    );


function updateTradeFields() {
    const type =
        document.getElementById(
            "tradeType"
        ).value;

    const normal =
        document.getElementById(
            "normalTradeFields"
        );

    const split =
        document.getElementById(
            "splitFields"
        );

    if (type === "SPLIT") {
        normal.classList.add("hidden");
        split.classList.remove("hidden");

        document.getElementById(
            "quantity"
        ).required = false;

        document.getElementById(
            "price"
        ).required = false;

        document.getElementById(
            "splitNumerator"
        ).required = true;

        document.getElementById(
            "splitDenominator"
        ).required = true;

    } else {
        normal.classList.remove("hidden");
        split.classList.add("hidden");

        document.getElementById(
            "quantity"
        ).required = true;

        document.getElementById(
            "price"
        ).required = true;

        document.getElementById(
            "splitNumerator"
        ).required = false;

        document.getElementById(
            "splitDenominator"
        ).required = false;

        updateSuggestedFee();
    }

    const buyInitialStopFields =
        document.getElementById(
            "buyInitialStopFields"
        );

    const buyInitialStop =
        document.getElementById(
            "buyInitialStop"
        );

    if (type === "BUY") {
        buyInitialStopFields.classList.remove("hidden");
    } else {
        buyInitialStopFields.classList.add("hidden");
        buyInitialStop.value = "";
    }
}


/* =========================================================
   Create portfolio
   ========================================================= */

document
    .getElementById(
        "portfolioForm"
    )
    .addEventListener(
        "submit",
        async event => {
            event.preventDefault();

            try {
                const data =
                    await api(
                        "create_portfolio",
                        {
                            method: "POST",
                            body: {
                                name:
                                    document.getElementById(
                                        "portfolioName"
                                    ).value,

                                currency:
                                    document.getElementById(
                                        "portfolioCurrency"
                                    ).value,

                                initial_capital:
                                    document.getElementById(
                                        "portfolioInitialCapital"
                                    ).value || null
                            }
                        }
                    );

                selectedPortfolioId =
                    data.portfolio.id;

                await storeSelectedPortfolioId();

                document
                    .getElementById(
                        "portfolioForm"
                    )
                    .reset();

                closeModal();

                await loadPortfolios();

            } catch (error) {
                alert(
                    error.message
                );
            }
        }
    );


/* =========================================================
   Create transaction
   ========================================================= */

document
    .getElementById(
        "tradeForm"
    )
    .addEventListener(
        "submit",
        async event => {
            event.preventDefault();

            if (!selectedPortfolioId) {
                alert(
                    "Please create/select a portfolio first."
                );
                return;
            }

            const type =
                document.getElementById(
                    "tradeType"
                ).value;

            const initialStopInput =
                document.getElementById(
                    "buyInitialStop"
                );

            const initialStopValue =
                initialStopInput.value.trim();

            let initialStop = null;

            if (type === "BUY" && initialStopValue !== "") {

                initialStop = Number(initialStopValue);

                const entryPrice = Number(
                    document.getElementById("price").value
                );

                if (
                    !Number.isFinite(initialStop) ||
                    initialStop <= 0 ||
                    initialStop >= entryPrice
                ) {
                    alert(
                        "Initial stop must be positive and below the BUY price."
                    );
                    return;
                }
            }

            const body = {
                portfolio_id:
                    selectedPortfolioId,

                trade_date:
                    document.getElementById(
                        "tradeDate"
                    ).value,

                type,

                symbol:
                    document.getElementById(
                        "symbol"
                    )
                    .value
                    .toUpperCase(),

                fees: type === "SPLIT"
                    ? 0
                    : Number(
                        document.getElementById("fees").value || 0
                    ),

                notes:
                    document.getElementById(
                        "notes"
                    ).value,

                tags:
                    document.getElementById(
                        "tags"
                    ).value
            };

            if (type === "SPLIT") {
                body.split_numerator =
                    Number(
                        document.getElementById(
                            "splitNumerator"
                        ).value
                    );

                body.split_denominator =
                    Number(
                        document.getElementById(
                            "splitDenominator"
                        ).value
                    );

            } else {
                body.quantity =
                    Number(
                        document.getElementById(
                            "quantity"
                        ).value
                    );

                body.price =
                    Number(
                        document.getElementById(
                            "price"
                        ).value
                    );
            }

            try {

                const created = await api(
                    "create_trade",
                    {
                        method: "POST",
                        body
                    }
                );

                feesManuallyEdited = false;

                // Configure the initial stop against this
                // specific BUY transaction.
                if (
                    type === "BUY" &&
                    initialStop !== null
                ) {

                    try {

                        await api(
                            "save_trade_lot_r_config",
                            {
                                method: "POST",
                                body: {
                                    portfolio_id:
                                        selectedPortfolioId,

                                    buy_trade_id:
                                        created.trade.id,

                                    initial_stop:
                                        initialStop
                                }
                            }
                        );

                    } catch (stopError) {

                        // The BUY itself has already been saved.
                        // Refresh so it is not accidentally
                        // entered a second time by the user.

                        await loadPortfolio();

                        alert(
                            "BUY transaction was saved successfully, " +
                            "but its initial stop could not be configured.\n\n" +
                            stopError.message +
                            "\n\nPlease expand the holding and configure " +
                            "the stop manually."
                        );

                        document
                            .getElementById("tradeForm")
                            .reset();

                        setDefaultDate();
                        updateTradeFields();
                        closeAddTransaction();

                        return;
                    }
                }

                document
                    .getElementById("tradeForm")
                    .reset();

                setDefaultDate();
                updateTradeFields();

                closeAddTransaction();

                await loadPortfolio();

            } catch (error) {

                alert(error.message);

            }

        }
    );


/* =========================================================
   Holdings controls
   ========================================================= */

document
    .getElementById("flatViewBtn")
    .addEventListener(
        "click",
        async () => {
            setHoldingsView("flat");

            try {
                await setPortfolioViewPreference(
                    selectedPortfolioId,
                    "flat"
                );
            } catch (error) {
                alert(error.message);
            }
        }
    );


document
    .getElementById("groupViewBtn")
    .addEventListener(
        "click",
        async () => {
            setHoldingsView("group");

            try {
                await setPortfolioViewPreference(
                    selectedPortfolioId,
                    "group"
                );
            } catch (error) {
                alert(error.message);
            }
        }
    );


document
    .getElementById(
        "manageGroupsBtn"
    )
    .addEventListener(
        "click",
        openGroupManager
    );


document
    .getElementById(
        "closeGroupManager"
    )
    .addEventListener(
        "click",
        closeGroupManager
    );


document
    .getElementById(
        "cancelGroupManager"
    )
    .addEventListener(
        "click",
        closeGroupManager
    );


document
    .getElementById(
        "addGroupBtn"
    )
    .addEventListener(
        "click",
        addGroup
    );


document
    .getElementById(
        "saveGroupsBtn"
    )
    .addEventListener(
        "click",
        saveGroupsFromManager
    );


/* =========================================================
   Formatting
   ========================================================= */

function formatNumber(
    value
) {
    return Number(value)
        .toLocaleString(
            undefined,
            {
                maximumFractionDigits: 6
            }
        );
}


function formatMoney(
    value,
    currency
) {
    return new Intl.NumberFormat(
        undefined,
        {
            style: "currency",
            currency,
            maximumFractionDigits: 2
        }
    ).format(
        Number(value)
    );
}


function formatSignedMoney(
    value,
    currency
) {
    const number =
        Number(value);

    const formatted =
        new Intl.NumberFormat(
            undefined,
            {
                style: "currency",
                currency,
                maximumFractionDigits: 2
            }
        ).format(
            Math.abs(number)
        );

    if (number > 0) {
        return `+${formatted}`;
    }

    if (number < 0) {
        return `-${formatted}`;
    }

    return formatted;
}


function formatSignedPercent(
    value
) {
    const number =
        Number(value);

    const formatted =
        Math.abs(number)
            .toLocaleString(
                undefined,
                {
                    minimumFractionDigits: 2,
                    maximumFractionDigits: 2
                }
            ) + "%";

    if (number > 0) {
        return `+${formatted}`;
    }

    if (number < 0) {
        return `-${formatted}`;
    }

    return formatted;
}


function escapeHtml(
    value
) {
    return String(
        value ?? ""
    )
        .replaceAll(
            "&",
            "&amp;"
        )
        .replaceAll(
            "<",
            "&lt;"
        )
        .replaceAll(
            ">",
            "&gt;"
        )
        .replaceAll(
            '"',
            "&quot;"
        )
        .replaceAll(
            "'",
            "&#039;"
        );
}


function setDefaultDate() {
    const input =
        document.getElementById(
            "tradeDate"
        );

    if (!input.value) {
        input.value =
            new Date()
                .toISOString()
                .substring(0, 10);
    }
}

/* =========================================================
   Portfolio-wide R Level Tracker
   ========================================================= */

async function openRTracker() {

    if (!selectedPortfolioId) {
        return;
    }

    const modal = document.getElementById(
        "rTrackerModal"
    );

    modal.classList.remove("hidden");

    document.getElementById(
        "rTrackerStatus"
    ).textContent = "Loading R levels...";

    try {

        const data = await api(
            "r_tracker",
            {
                query: {
                    portfolio_id: selectedPortfolioId
                }
            }
        );

        rTrackerData = data;
        rTrackerPage = 0;

        renderRTracker();

    } catch (error) {

        document.getElementById(
            "rTrackerStatus"
        ).textContent =
            "Unable to load tracker: " + error.message;
    }
}


function closeRTracker() {

    document.getElementById(
        "rTrackerModal"
    ).classList.add("hidden");

    rTrackerData = null;
}


function renderRTracker() {

    if (!rTrackerData) return;

    const tbody = document.getElementById(
        "rTrackerBody"
    );

    const lots = rTrackerData.trade_lots || [];
    const reached = rTrackerData.reached || {};

    tbody.innerHTML = "";

    document.getElementById(
        "rTrackerEmpty"
    ).classList.toggle(
        "hidden",
        lots.length > 0
    );

    const firstR = rTrackerPage * 5 + 1;

    document.querySelectorAll(
        ".r-tracker-r-header"
    ).forEach((header, index) => {

        header.textContent =
            `${firstR + index}R`;
    });

    document.getElementById(
        "rTrackerPageLabel"
    ).textContent =
        `${firstR}R – ${firstR + 4}R`;

    document.getElementById(
        "rTrackerPrevious"
    ).disabled = rTrackerPage === 0;

    for (const lot of lots) {

        const buyTradeId = Number(
            lot.buy_trade_id
        );

        const symbol = lot.symbol;

        const holding = currentHoldings.find(
            item => item.symbol === symbol
        );

        const currency = holding?.currency || "USD";

        const config = lot.config;

        const entry = Number(lot.entry_price);

        const stop = config
            ? Number(config.initial_stop)
            : null;

        const configured =
            Number.isFinite(entry) &&
            entry > 0 &&
            stop !== null &&
            Number.isFinite(stop) &&
            stop > 0 &&
            stop < entry;

        const lastPrice =
            holding &&
            holding.price_status === "available"
                ? Number(holding.last_close)
                : null;

        const lastPriceDisplay =
            lastPrice !== null &&
            Number.isFinite(lastPrice)
                ? formatMoney(lastPrice, currency)
                : "N/A";

        const entryDate =
            lot.trade_date || "Unknown";

        const originalQuantity =
            Number(lot.original_quantity);

        const remainingQuantity =
            Number(lot.remaining_quantity);

        const tooltip = [
            `BUY #${buyTradeId}`,
            `Entry date: ${entryDate}`,
            `Original quantity: ${formatNumber(originalQuantity)}`,
            `Remaining quantity: ${formatNumber(remainingQuantity)}`
        ].join("\n");

        const row = document.createElement("tr");

        if (!configured) {
            row.classList.add(
                "r-tracker-unconfigured"
            );
        }

        const entryCell = formatMoney(
            entry,
            currency
        );

        const stopLossPercent = configured
            ? ((stop - entry) / entry) * 100
            : null;

        const stopCell = configured
            ? `${formatMoney(stop, currency)}
                <span class="r-tracker-stop-percent">
                    (${stopLossPercent.toFixed(2)}%)
                </span>`
            : "—";

        let cells = `
            <td>
                <strong
                    title="${escapeHtml(tooltip)}"
                >
                    ${escapeHtml(symbol)}
                </strong>
            </td>

            <td>
                <span title="${escapeHtml(tooltip)}">
                    ${entryCell}
                </span>
            </td>

            <td>${stopCell}</td>

            <td>${lastPriceDisplay}</td>
        `;

        for (let i = 0; i < 5; i++) {

            const r = firstR + i;

            if (!configured) {

                cells += `
                    <td class="r-tracker-disabled">
                        —
                    </td>
                `;

                continue;
            }

            const risk = entry - stop;
            const target = entry + risk * r;

            const lotReached =
                Array.isArray(reached[String(buyTradeId)])
                    ? reached[String(buyTradeId)]
                    : [];

            const isReached =
                lotReached.includes(r);

            cells += `
                <td>
                    <button
                        type="button"
                        class="r-tracker-value
                            ${isReached ? "reached" : ""}"
                        data-buy-id="${buyTradeId}"
                        data-r="${r}"
                        aria-pressed="${isReached}"
                        title="${isReached
                            ? "Mark as not reached"
                            : "Mark as reached"}"
                    >
                        ${formatMoney(
                            target,
                            currency
                        )}
                    </button>
                </td>
            `;
        }

        row.innerHTML = cells;

        tbody.appendChild(row);
    }

    document.getElementById(
        "rTrackerStatus"
    ).textContent =
        `${lots.length} active BUY lots`;
}


async function toggleRTrackerLevel(buyTradeId, r) {

    if (!rTrackerData || rTrackerSaving) {
        return;
    }

    const reached = rTrackerData.reached || {};

    const key = String(buyTradeId);

    if (!Array.isArray(reached[key])) {
        reached[key] = [];
    }

    const currentlyReached =
        reached[key].includes(r);

    const newStatus = !currentlyReached;

    // Optimistic UI update.
    if (newStatus) {
        reached[key].push(r);
    } else {
        reached[key] =
            reached[key].filter(
                level => level !== r
            );
    }

    renderRTracker();

    rTrackerSaving = true;

    try {

        await api(
            "toggle_r_reached",
            {
                method: "POST",
                body: {
                    portfolio_id: selectedPortfolioId,
                    buy_trade_id: buyTradeId,
                    r_level: r,
                    reached: newStatus
                }
            }
        );

        document.getElementById(
            "rTrackerStatus"
        ).textContent = "Progress saved.";

    } catch (error) {

        // Restore previous state if saving fails.
        if (currentlyReached) {
            reached[key].push(r);
        } else {
            reached[key] =
                reached[key].filter(
                    level => level !== r
                );
        }

        renderRTracker();

        alert(
            "Unable to save R-level progress: " +
            error.message
        );

    } finally {

        rTrackerSaving = false;
    }
}


/* R Tracker event handlers */

document.getElementById(
    "openRTrackerBtn"
).addEventListener(
    "click",
    openRTracker
);


document.getElementById(
    "closeRTrackerModal"
).addEventListener(
    "click",
    closeRTracker
);


document.getElementById(
    "rTrackerModal"
).addEventListener(
    "click",
    event => {

        if (event.target.id === "rTrackerModal") {
            closeRTracker();
        }

    }
);

document.getElementById(
    "rTrackerBody"
).addEventListener(
    "click",
    event => {

        const button = event.target.closest(
            ".r-tracker-value"
        );

        if (!button) return;

        toggleRTrackerLevel(
            Number(button.dataset.buyId),
            Number(button.dataset.r)
        );
    }
);

document.getElementById(
    "rTrackerPrevious"
).addEventListener(
    "click",
    () => {

        if (rTrackerPage > 0) {
            rTrackerPage--;
            renderRTracker();
        }

    }
);


document.getElementById(
    "rTrackerNext"
).addEventListener(
    "click",
    () => {

        rTrackerPage++;
        renderRTracker();

    }
);

async function refreshTradeLots() {

    const data = await api("trade_lots", {
        query: {
            portfolio_id: selectedPortfolioId
        }
    });

    currentTradeLots = data.trade_lots || [];

    renderHoldings(
        currentHoldings,
        currentValuation
    );
}


document.getElementById("holdingsBody").addEventListener(
    "click",
    async event => {

        const toggle = event.target.closest(".lot-toggle");

        if (toggle) {

            const symbol = toggle.dataset.symbol;

            if (expandedHoldingSymbols.has(symbol)) {
                expandedHoldingSymbols.delete(symbol);
            } else {
                expandedHoldingSymbols.add(symbol);
            }

            renderHoldings(
                currentHoldings,
                currentValuation
            );

            return;
        }

        const configureButton =
            event.target.closest(".save-lot-config");

        if (configureButton) {

            const buyTradeId =
                Number(configureButton.dataset.buyId);

            const row = configureButton.closest(
                ".trade-lot-card"
            );

            const initialStop = Number(
                row.querySelector(
                    ".lot-initial-stop-input"
                ).value
            );

            if (!Number.isFinite(initialStop) || initialStop <= 0) {
                alert("Enter a valid initial stop.");
                return;
            }

            configureButton.disabled = true;

            try {

                await api("save_trade_lot_r_config", {
                    method: "POST",
                    body: {
                        portfolio_id: selectedPortfolioId,
                        buy_trade_id: buyTradeId,
                        initial_stop: initialStop
                    }
                });

                await refreshTradeLots();

            } catch (error) {

                alert(
                    "Unable to configure trade stop: " +
                    error.message
                );

                configureButton.disabled = false;
            }

            return;
        }

        const stopButton =
            event.target.closest(".save-lot-stop");

        if (stopButton) {

            const buyTradeId =
                Number(stopButton.dataset.buyId);

            const row = stopButton.closest(
                ".trade-lot-card"
            );

            const currentStop = Number(
                row.querySelector(
                    ".lot-current-stop-input"
                ).value
            );

            if (!Number.isFinite(currentStop) || currentStop <= 0) {
                alert("Enter a valid current stop.");
                return;
            }

            stopButton.disabled = true;

            try {

                await api("update_trade_lot_stop", {
                    method: "POST",
                    body: {
                        portfolio_id: selectedPortfolioId,
                        buy_trade_id: buyTradeId,
                        current_stop: currentStop
                    }
                });

                await refreshTradeLots();

            } catch (error) {

                alert(
                    "Unable to update current stop: " +
                    error.message
                );

                stopButton.disabled = false;
            }
        }
    }
);

/* =========================================================
   Initialization
   ========================================================= */

(async function init() {
    setDefaultDate();
    updateTradeFields();

    try {
        await migrateLocalStorage();
        await loadSettings();
        await loadPortfolios();
    } catch (error) {
        alert(
            error.message
        );
    }
})();

async function migrateLocalStorage() {
    const migrationKey =
        "portfolioTracker.sqliteMigrationComplete";

    if (
        localStorage.getItem(migrationKey) === "1"
    ) {
        return;
    }

    let migrated = false;

    /*
     * --------------------------------------------------------
     * Selected portfolio
     * --------------------------------------------------------
     */

    const selected =
        localStorage.getItem(
            "portfolioTracker.selectedPortfolioId"
        );

    if (selected) {
        const portfolioId =
            Number(selected);

        if (Number.isFinite(portfolioId)) {
            try {
                await saveSettings({
                    selected_portfolio_id:
                        portfolioId
                });

                migrated = true;

            } catch (error) {
                console.warn(
                    "Unable to migrate selected portfolio.",
                    error
                );
            }
        }
    }


    /*
     * --------------------------------------------------------
     * Theme
     * --------------------------------------------------------
     */

    const theme =
        localStorage.getItem(
            "portfolio-theme"
        );

    if (
        theme === "light" ||
        theme === "dark"
    ) {
        try {
            await saveSettings({
                theme
            });

            migrated = true;

        } catch (error) {
            console.warn(
                "Unable to migrate theme.",
                error
            );
        }
    }


    /*
     * --------------------------------------------------------
     * Portfolio view preferences
     * --------------------------------------------------------
     */

    for (
        let i = 0;
        i < localStorage.length;
        i++
    ) {
        const key =
            localStorage.key(i);

        if (
            !key ||
            !key.startsWith("portfolioView_")
        ) {
            continue;
        }

        const portfolioId =
            Number(
                key.substring(
                    "portfolioView_".length
                )
            );

        const view =
            localStorage.getItem(key);

        if (
            !Number.isFinite(portfolioId) ||
            (view !== "flat" &&
             view !== "group")
        ) {
            continue;
        }

        try {
            await setPortfolioViewPreference(
                portfolioId,
                view
            );

            migrated = true;

        } catch (error) {
            console.warn(
                "Unable to migrate portfolio view.",
                error
            );
        }
    }


    /*
     * --------------------------------------------------------
     * Group configuration
     * --------------------------------------------------------
     */

    const rawGroups =
        localStorage.getItem(
            "portfolioTracker.groups"
        );

    if (rawGroups) {
        try {
            const configs =
                JSON.parse(rawGroups);

            if (
                configs &&
                typeof configs === "object"
            ) {
                for (const [
                    portfolioId,
                    config
                ] of Object.entries(configs)) {

                    const id =
                        Number(portfolioId);

                    if (
                        !Number.isFinite(id) ||
                        !config ||
                        typeof config !== "object"
                    ) {
                        continue;
                    }

                    try {
                        await saveGroupConfig(
                            id,
                            config
                        );

                        migrated = true;

                    } catch (error) {
                        console.warn(
                            `Unable to migrate groups for portfolio ${id}.`,
                            error
                        );
                    }
                }
            }

        } catch (error) {
            console.warn(
                "Unable to parse old group configuration.",
                error
            );
        }
    }


    /*
     * Only mark migration complete after attempting
     * the migration.
     */
    if (migrated) {
        localStorage.setItem(
            migrationKey,
            "1"
        );
    }
}

function updateFeeHelp() {

    const type = document.getElementById("feeType").value;

    const descriptions = {
        NONE: "No transaction fees.",
        PER_TRADE: "A fixed fee for each transaction.",
        PER_SHARE: "Fee multiplied by the number of shares.",
        PERCENT: "Percentage of the total transaction value."
    };

    document.getElementById("feeHelp").textContent =
        descriptions[type];

    document.getElementById("feeValue").disabled =
        type === "NONE";
}

document.getElementById("feeType")
    .addEventListener("change", updateFeeHelp);


document.getElementById("closePortfolioFees")
    .addEventListener("click", () => {
        document.getElementById("portfolioFeesModal")
            .classList.add("hidden");
    });


document.getElementById("cancelPortfolioFees")
    .addEventListener("click", () => {
        document.getElementById("portfolioFeesModal")
            .classList.add("hidden");
    });

document.getElementById("portfolioFeesForm")
    .addEventListener("submit", async event => {

        event.preventDefault();

        try {

            const fee_type =
                document.getElementById("feeType").value;

            const fee_value =
                Number(document.getElementById("feeValue").value || 0);

            await api("save_portfolio_fees", {
                method: "POST",
                body: {
                    portfolio_id: selectedPortfolioId,
                    fee_type,
                    fee_value
                }
            });

            currentFeeSettings = {
                fee_type,
                fee_value
            };

            document.getElementById("portfolioFeesModal")
                .classList.add("hidden");

            alert("Transaction fee settings saved.");

        } catch (error) {
            alert(error.message);
        }
    });

const tradePerformanceBasisSelect =
    document.getElementById(
        "tradePerformanceBasis"
    );

// Restore saved preference.
tradePerformanceBasisSelect.value =
    tradePerformanceBasis;

// Save and redraw when changed.
tradePerformanceBasisSelect.addEventListener(
    "change",
    () => {

        tradePerformanceBasis =
            tradePerformanceBasisSelect.value === "exit"
                ? "exit"
                : "entry";

        localStorage.setItem(
            TRADE_PERFORMANCE_BASIS_KEY,
            tradePerformanceBasis
        );

        renderTrades(currentTrades);
    }
);

document.addEventListener(
    "DOMContentLoaded",
    async function () {


        // =========================================
        // Settings dropdown
        // =========================================

        const settingsMenuBtn =
            document.getElementById("settingsMenuBtn");

        const settingsDropdown =
            document.getElementById("settingsDropdown");

        const settingsMenuItems =
            settingsDropdown.querySelector(".settings-menu-items");

        // Move existing buttons into the settings menu.
        // Moving DOM elements preserves their IDs and listeners.

        const settingsButtons = [
            "newPortfolioBtn",
            "manageCapitalBtn",
            "depositBtn",
            "withdrawBtn",
            "incomeBtn",
            "capitalHistoryBtn"
        ];

        settingsButtons.forEach(id => {
            const button = document.getElementById(id);

            if (button) {
                button.classList.add("settings-action");
                settingsMenuItems.appendChild(button);
            }
        });


        // =========================================
        // Delete Portfolio menu item
        // =========================================

        const deleteDivider = document.createElement("div");
        deleteDivider.className = "settings-divider";
        settingsMenuItems.appendChild(deleteDivider);

        const deletePortfolioBtn = document.createElement("button");

        deletePortfolioBtn.type = "button";
        deletePortfolioBtn.id = "deletePortfolioBtn";
        deletePortfolioBtn.className = "settings-action danger-menu-item";
        deletePortfolioBtn.textContent = "🗑 Delete Portfolio";

        settingsMenuItems.appendChild(deletePortfolioBtn);

        let deleteTargetPortfolio = null;

        function localDateString() {

            const now = new Date();

            const year = now.getFullYear();
            const month = String(now.getMonth() + 1).padStart(2, "0");
            const day = String(now.getDate()).padStart(2, "0");

            return `${year}-${month}-${day}`;
        }


        function closeDeletePortfolioModal() {

            document.getElementById("deletePortfolioModal")
                .classList.add("hidden");

            document.getElementById("deletePortfolioStep1")
                .classList.remove("hidden");

            document.getElementById("deletePortfolioStep2")
                .classList.add("hidden");

            document.getElementById("deletePortfolioForm")
                .reset();

            deleteTargetPortfolio = null;
        }


        // Open deletion flow

        deletePortfolioBtn.addEventListener("click", () => {

            if (!selectedPortfolioId) {
                alert("Please select a portfolio first.");
                return;
            }

            deleteTargetPortfolio = portfolios.find(
                p => Number(p.id) === Number(selectedPortfolioId)
            );

            if (!deleteTargetPortfolio) {
                alert("Selected portfolio could not be found.");
                return;
            }

            // Close Settings dropdown
            settingsDropdown.classList.add("hidden");

            settingsMenuBtn.setAttribute(
                "aria-expanded",
                "false"
            );

            document.getElementById("deletePortfolioName")
                .textContent = deleteTargetPortfolio.name;

            document.getElementById("deletePortfolioStep1")
                .classList.remove("hidden");

            document.getElementById("deletePortfolioStep2")
                .classList.add("hidden");

            document.getElementById("deletePortfolioForm")
                .reset();

            document.getElementById("deletePortfolioModal")
                .classList.remove("hidden");

        });


        // First confirmation

        document.getElementById("continueDeletePortfolio")
            .addEventListener("click", () => {

                if (!deleteTargetPortfolio) {
                    return;
                }

                document.getElementById("deletePortfolioStep1")
                    .classList.add("hidden");

                document.getElementById("deletePortfolioStep2")
                    .classList.remove("hidden");

                document.getElementById("confirmPortfolioName")
                    .focus();
            });


        // Go back to first confirmation

        document.getElementById("backDeletePortfolio")
            .addEventListener("click", () => {

                document.getElementById("deletePortfolioStep2")
                    .classList.add("hidden");

                document.getElementById("deletePortfolioStep1")
                    .classList.remove("hidden");

            });


        // Cancel / close

        document.getElementById("cancelDeletePortfolio")
            .addEventListener(
                "click",
                closeDeletePortfolioModal
            );

        document.getElementById("closeDeletePortfolio")
            .addEventListener(
                "click",
                closeDeletePortfolioModal
            );


        // Final confirmation

        document.getElementById("deletePortfolioForm")
            .addEventListener("submit", async event => {

                event.preventDefault();

                if (!deleteTargetPortfolio) {
                    return;
                }

                const enteredName =
                    document.getElementById("confirmPortfolioName").value;

                const enteredDate =
                    document.getElementById("confirmPortfolioDate").value;

                const today = localDateString();

                if (enteredName !== deleteTargetPortfolio.name) {

                    alert("Portfolio name does not match.");

                    return;
                }

                if (enteredDate !== today) {

                    alert(
                        "Please enter today's date correctly: " + today
                    );

                    return;
                }

                const confirmButton =
                    document.getElementById("confirmDeletePortfolio");

                confirmButton.disabled = true;
                confirmButton.textContent = "Deleting...";

                try {

                    await api("delete_portfolio", {
                        method: "POST",
                        body: {
                            portfolio_id: deleteTargetPortfolio.id,
                            portfolio_name: enteredName,
                            confirmation_date: enteredDate
                        }
                    });

                    const deletedName =
                        deleteTargetPortfolio.name;

                    closeDeletePortfolioModal();

                    // Refresh application settings and portfolio list.
                    await loadSettings();
                    await loadPortfolios();

                    alert(
                        `Portfolio "${deletedName}" was permanently deleted.`
                    );

                } catch (error) {

                    alert(
                        "Unable to delete portfolio: " +
                        error.message
                    );

                } finally {

                    confirmButton.disabled = false;

                    confirmButton.textContent =
                        "Delete Portfolio Permanently";
                }

            });

        const feesSettingsBtn = document.createElement("button");

        feesSettingsBtn.type = "button";
        feesSettingsBtn.className = "settings-action";
        feesSettingsBtn.textContent = "Transaction Fees";

        feesSettingsBtn.addEventListener("click", () => {

            if (!selectedPortfolioId) {
                alert("Please select a portfolio first.");
                return;
            }

            document.getElementById("feeType").value =
                currentFeeSettings.fee_type;

            document.getElementById("feeValue").value =
                currentFeeSettings.fee_value;

            updateFeeHelp();

            document.getElementById("portfolioFeesModal")
                .classList.remove("hidden");
        });

        settingsMenuItems.appendChild(feesSettingsBtn);

        // Open / close dropdown
        settingsMenuBtn.addEventListener("click", event => {
            event.stopPropagation();

            const isOpen =
                !settingsDropdown.classList.contains("hidden");

            settingsDropdown.classList.toggle("hidden", isOpen);

            settingsMenuBtn.setAttribute(
                "aria-expanded",
                String(!isOpen)
            );
        });

        // Close when clicking outside
        document.addEventListener("click", event => {
            if (
                !event.target.closest(".settings-container")
            ) {
                settingsDropdown.classList.add("hidden");
                settingsMenuBtn.setAttribute(
                    "aria-expanded",
                    "false"
                );
            }
        });

        // Close with Escape
        document.addEventListener("keydown", event => {
            if (event.key === "Escape") {
                settingsDropdown.classList.add("hidden");
                settingsMenuBtn.setAttribute(
                    "aria-expanded",
                    "false"
                );
            }
        });

        const rMultipleToggle =
		    document.getElementById("toggleRMultiple");

		const holdingsTable =
		    document.getElementById("holdingsTable");

		// Hidden by default
		//holdingsTable.classList.remove("show-r-multiple");

		rMultipleToggle.addEventListener(
		    "change",
		    function () {
		        holdingsTable.classList.toggle(
		            "show-r-multiple",
		            this.checked
		        );
		    }
		);

        const themeToggle =
            document.getElementById(
                "themeToggle"
            );

        const themeIcon =
            themeToggle.querySelector(
                ".theme-icon"
            );

        const themeLabel =
            themeToggle.querySelector(
                ".theme-label"
            );

        await loadSettings();

        const savedTheme =
            appSettings.theme || "light";

        if (savedTheme === "dark") {
            document.documentElement
                .setAttribute(
                    "data-theme",
                    "dark"
                );
        }

        function updateThemeButton(isDark) {
            themeIcon.textContent =
                isDark ? "☀️" : "🌙";

            themeLabel.textContent =
                isDark
                    ? "Light Mode"
                    : "Dark Mode";

            themeToggle.setAttribute(
                "aria-label",
                isDark
                    ? "Switch to light mode"
                    : "Switch to dark mode"
            );

            themeToggle.setAttribute(
                "title",
                isDark
                    ? "Switch to light mode"
                    : "Switch to dark mode"
            );
        }

        const isDark =
            document.documentElement
                .getAttribute("data-theme") ===
            "dark";

        updateThemeButton(isDark);

        themeToggle.addEventListener(
            "click",
            async function () {
                const currentlyDark =
                    document.documentElement
                        .getAttribute("data-theme") ===
                    "dark";

                const newTheme =
                    currentlyDark
                        ? "light"
                        : "dark";

                if (newTheme === "dark") {
                    document.documentElement
                        .setAttribute(
                            "data-theme",
                            "dark"
                        );
                } else {
                    document.documentElement
                        .removeAttribute(
                            "data-theme"
                        );
                }

                updateThemeButton(
                    newTheme === "dark"
                );

                try {
                    await saveSettings({
                        theme: newTheme
                    });
                } catch (error) {
                    alert(error.message);
                }
            }
        );
    }
);


