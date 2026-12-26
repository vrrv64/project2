
const API = "cgi-bin/api.py";

let analyticsPortfolios = [];
let analyticsPortfolioId = null;

let equityCurveGraph = null;
let equityCurveData = null;

// Analytics trade history state
let analyticsTradesPage = 1;
let analyticsTradesPageSize = 25;
let analyticsTradesSymbol = "";
let analyticsTradesTotalPages = 0;
let analyticsTradesRequestId = 0;
let analyticsTradesSearchTimer = null;
const TRADE_PERFORMANCE_BASIS_KEY =
    "tradePerformanceBasis";

let analyticsTradePerformanceBasis =
    localStorage.getItem(
        TRADE_PERFORMANCE_BASIS_KEY
    ) === "exit"
        ? "exit"
        : "entry";

let analyticsTradeLots = [];
let analyticsTradeLotsPortfolioId = null;
let analyticsCurrentTradesData = null;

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


function formatNumber(value, decimals = 2) {

    if (value == null || !Number.isFinite(Number(value))) {
        return "N/A";
    }

    return Number(value).toFixed(decimals);
}


function formatPercent(value) {

    if (value == null || !Number.isFinite(Number(value))) {
        return "N/A";
    }

    return `${Number(value).toFixed(2)}%`;
}


function metricCard(label, value, description = "") {

    return `
        <div class="analytics-metric">
            <span>${label}</span>
            <strong>${value}</strong>
            ${
                description
                    ? `<small>${description}</small>`
                    : ""
            }
        </div>
    `;
}


function renderAnalytics(metrics) {

    const container =
        document.getElementById("analyticsMetrics");

    const modeBadge =
        document.getElementById("analyticsMode");

    const message =
        document.getElementById("analyticsMessage");

    container.innerHTML = "";
    message.classList.add("hidden");

    if (!metrics || metrics.mode === "none") {

        modeBadge.classList.add("hidden");

        message.textContent =
            metrics?.message || "No completed trades yet.";

        message.classList.remove("hidden");

        return;
    }

    const isRMode = metrics.mode === "r";

    modeBadge.textContent = isRMode
        ? "Entry-level R Performance"
        : "Entry-level Percentage Performance";

    modeBadge.classList.remove("hidden");

    const cards = [

        metricCard(
            "Win Rate",
            formatPercent(metrics.win_rate)
        ),

        metricCard(
            "Completed Trades",
            formatNumber(metrics.total_trades, 0)
        ),

        metricCard(
            "Winning Trades",
            formatNumber(metrics.winning_trades, 0)
        ),

        metricCard(
            "Losing Trades",
            formatNumber(metrics.losing_trades, 0)
        ),

        metricCard(
            "Breakeven Trades",
            formatNumber(metrics.breakeven_trades, 0)
        )

    ];

    if (isRMode) {

        const rSampleDescription =
            `Based on ${metrics.r_configured_trades} of ` +
            `${metrics.total_trades} completed BUY lots`;
    
        cards.push(
            metricCard(
                "Average R",
                formatNumber(metrics.average_r) + "R",
                rSampleDescription
            )
        );
    
        cards.push(
            metricCard(
                "Average Winning R",
                metrics.average_win_r == null
                    ? "N/A"
                    : formatNumber(metrics.average_win_r) + "R",
                rSampleDescription
            )
        );
    
        cards.push(
            metricCard(
                "Average Losing R",
                metrics.average_loss_r == null
                    ? "N/A"
                    : formatNumber(metrics.average_loss_r) + "R",
                rSampleDescription
            )
        );
    
    } else {

        cards.splice(1, 0,
            metricCard(
                "Profit Factor",
                formatNumber(metrics.profit_factor)
            )
        );

        cards.splice(2, 0,
            metricCard(
                "Average Winning Return",
                formatPercent(metrics.average_win_percent)
            )
        );

        cards.splice(3, 0,
            metricCard(
                "Average Losing Return",
                formatPercent(metrics.average_loss_percent)
            )
        );
    }

    container.innerHTML = cards.join("");
}


// ============================================================
// Equity / NAV Curve
// ============================================================

function equityCurveMessage(text) {

    const message =
        document.getElementById("equityCurveMessage");

    message.textContent = text;
    message.classList.remove("hidden");

    document.getElementById("equityCurveContainer")
        .classList.add("hidden");

    document.getElementById("equityCurveLegend")
        .classList.add("hidden");

    if (equityCurveGraph) {
        equityCurveGraph.destroy();
        equityCurveGraph = null;
    }
}


function formatCurveValue(value, metric) {

    if (!Number.isFinite(Number(value))) {
        return "N/A";
    }

    const number = Number(value);

    if (metric === "nav") {
        return number.toFixed(4);
    }

    const portfolio = analyticsPortfolios.find(
        p => Number(p.id) === Number(analyticsPortfolioId)
    );

    const currency = portfolio?.currency;

    try {
        return new Intl.NumberFormat(undefined, {
            style: "currency",
            currency: currency || "INR",
            maximumFractionDigits: 2
        }).format(number);

    } catch (error) {
        return number.toFixed(2);
    }
}


function parseCurveDate(dateString) {

    const parts = String(dateString).split("-").map(Number);

    if (parts.length !== 3 || parts.some(
        part => !Number.isFinite(part)
    )) {
        return null;
    }

    const date = new Date(
        parts[0],
        parts[1] - 1,
        parts[2]
    );

    return Number.isNaN(date.getTime())
        ? null
        : date;
}

function legendFormatter(data) {
    if (data.x == null) {
        // This happens when there's no selection and {legend: 'always'} is set.
        return "";
    }

    var html = data.xHTML;
    data.series.forEach(function(series) {
        if (!series.isVisible) return;
        var labeledData = parseFloat(series.yHTML).toFixed(2);
        html += "<br>" + labeledData;
    });
    return html;
}

function renderEquityCurve(data) {

    equityCurveData = data;

    const metric =
        document.getElementById("equityCurveMetric").value;

    const container =
        document.getElementById("equityCurveContainer");

    const message =
        document.getElementById("equityCurveMessage");

    const legend =
        document.getElementById("equityCurveLegend");

    // --------------------------------------------------------
    // Insufficient historical data
    // --------------------------------------------------------

    if (
        !data ||
        !data.enabled ||
        !data.has_data ||
        !Array.isArray(data.history) ||
        data.history.length === 0
    ) {

        equityCurveMessage(
            "Not enough realized performance data to plot the equity curve yet."
        );

        return;
    }

    // --------------------------------------------------------
    // Build historical realized series.
    // Deduplicate dates and use the current realized value
    // for the latest date where available.
    // --------------------------------------------------------

    const valueKey = metric === "nav"
        ? "nav"
        : "equity";

    const pointsByDate = new Map();

    for (const item of data.history) {

        const rawValue = item[valueKey];

        if (
            !item.date ||
            rawValue == null ||
            !Number.isFinite(Number(rawValue))
        ) {
            continue;
        }

        const value = Number(rawValue);

        pointsByDate.set(item.date, {
            date: item.date,
            value
        });
    }

    // Append the latest realized endpoint if it is newer,
    // or replace the historical value for the same date.

    if (data.current && data.current.date) {

        const rawCurrentValue = data.current[valueKey];

        const currentValue =
            rawCurrentValue == null
                ? NaN
                : Number(rawCurrentValue);

        const latestDate = [
            ...pointsByDate.keys()
        ].sort().pop();

        if (
            Number.isFinite(currentValue) &&
            (
                !latestDate ||
                data.current.date >= latestDate
            )
        ) {

            pointsByDate.set(data.current.date, {
                date: data.current.date,
                value: currentValue
            });
        }
    }

    const points = [
        ...pointsByDate.values()
    ].sort((a, b) =>
        a.date.localeCompare(b.date)
    );

    if (!points.length) {

        equityCurveMessage(
            "No valid historical equity/NAV data is available."
        );

        return;
    }

    // --------------------------------------------------------
    // Prepare Dygraphs data.
    //
    // Column 1: Historical realized performance.
    // Column 2: Hypothetical liquidation extension.
    //
    // The extension starts at the latest realized value.
    // Its final point is a temporary endpoint on the same
    // calendar date.
    // --------------------------------------------------------

    const rows = points.map(point => {

        const date = parseCurveDate(point.date);

        return date
            ? [date, point.value, null]
            : null;

    }).filter(Boolean);

    if (!rows.length) {

        equityCurveMessage(
            "Unable to interpret historical performance dates."
        );

        return;
    }

    const lastRow = rows[rows.length - 1];

    const realizedEndpoint = lastRow[1];

    const pricesComplete =
        data.prices_complete === true;

    const rawHypotheticalValue =
        metric === "nav"
            ? data.hypothetical_nav
            : data.hypothetical_equity;

    const hypotheticalValue =
        rawHypotheticalValue == null
            ? NaN
            : Number(rawHypotheticalValue);

    const hasHypotheticalEndpoint = (
        pricesComplete &&
        Number.isFinite(hypotheticalValue)
    );

    // --------------------------------------------------------
    // Add dotted hypothetical extension.
    // --------------------------------------------------------

    if (hasHypotheticalEndpoint) {

        // The extension begins at the latest realized value.
        lastRow[2] = realizedEndpoint;

        // Add a small horizontal separation while retaining
        // the same displayed calendar date.
        const hypotheticalDate = new Date(
            lastRow[0].getTime() + 60 * 60 * 24 * 14 * 1000
        );

        rows.push([
            hypotheticalDate,
            null,
            hypotheticalValue
        ]);
    }

    // --------------------------------------------------------
    // Determine extension colour.
    // Negative total realized P&L = orange.
    // Zero or positive total realized P&L = green.
    // --------------------------------------------------------

    const totalRealizedProfit = Number(
        data.total_realized_profit ??
        data.current?.total_realized_profit ??
        0
    );

    const extensionColor =
        totalRealizedProfit < 0
            ? "#f59e0b"
            : "#16a078";

    // Update the custom legend.

    const legendLine =
        legend.querySelector(".legend-positive");

    if (legendLine) {

        legendLine.classList.toggle(
            "legend-negative",
            totalRealizedProfit < 0
        );

        legendLine.classList.toggle(
            "legend-positive",
            totalRealizedProfit >= 0
        );
    }

    // --------------------------------------------------------
    // Show chart.
    // --------------------------------------------------------

    message.classList.add("hidden");
    container.classList.remove("hidden");

    legend.classList.toggle(
        "hidden",
        !hasHypotheticalEndpoint
    );

    if (equityCurveGraph) {
        equityCurveGraph.destroy();
        equityCurveGraph = null;
    }

    const isDark =
        document.documentElement.getAttribute(
            "data-theme"
        ) === "dark";

    const currency = analyticsPortfolios.find(
        p => Number(p.id) === Number(analyticsPortfolioId)
    )?.currency || "INR";

    // --------------------------------------------------------
    // Create Dygraphs chart.
    // --------------------------------------------------------

    equityCurveGraph = new Dygraph(
        container,
        rows,
        {

            labels: [
                "Date",
                "Realized",
                "Hypothetical"
            ],

            axisLineColor: "white",
            axisLabelColor: "rgba(255, 255, 255, 1.0)",

            color: "white",

            labelsSeparateLines: true,

            connectSeparatedPoints: false,

            drawPoints: false,

            strokeWidth: 2,

            xRangePad: 8,
            yRangePad: 8,

            rightGap: 15,

            axisLabelFontSize: 11,

            highlightCircleSize: 6,

            animatedZooms: true,

            xAxisHeight: 30,

            title: metric === "nav"
                ? "NAV"
                : `Equity (${currency})`,

            axes: {

                y: {

                    axisLabelFormatter: value =>
                        formatCurveValue(value, metric),

                    valueFormatter: value =>
                        formatCurveValue(value, metric)
                }

            },

            series: {

                Hypothetical: {

                    strokePattern: [6, 4],

                    strokeWidth: 2.5,

                    drawPoints: true,

                    pointSize: 4

                }

            },

            plugins: [
                new Dygraph.Plugins.Crosshair({
                    direction: "both",
                    strokeStyle: "rgba(255, 255, 255, 0.6)",
                    lineWidth: 0.1,
                })
            ],

            labelsUTC: false
        }
    );

    // --------------------------------------------------------
    // Market price warning.
    // Historical curve remains available even when current
    // market valuation cannot be completed.
    // --------------------------------------------------------

    if (!pricesComplete) {

        const missing = (
            data.missing_symbols || []
        ).join(", ");

        message.textContent =
            "Historical performance is shown, but the hypothetical endpoint is unavailable because market prices could not be retrieved." +
            (missing ? ` Missing prices: ${missing}` : "");

        message.classList.remove("hidden");
    }
}

async function loadEquityCurve() {

    try {

        const data = await api("equity_curve_data", {
            query: {
                portfolio_id: analyticsPortfolioId
            }
        });

        renderEquityCurve(data);

    } catch (error) {

        console.error(
            "Unable to load equity curve:",
            error
        );

        equityCurveMessage(
            "Unable to load equity curve: " + error.message
        );
    }
}


/* ============================================================
   Complete Analytics Trade History
   ============================================================ */

function escapeAnalyticsHtml(value) {
    return String(value ?? "")
        .replaceAll("&", "&amp;")
        .replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;")
        .replaceAll('"', "&quot;")
        .replaceAll("'", "&#039;");
}

function formatAnalyticsTradeMoney(value, currency) {

    if (
        value == null ||
        !Number.isFinite(Number(value))
    ) {
        return "—";
    }

    try {
        return new Intl.NumberFormat(
            undefined,
            {
                style: "currency",
                currency: currency || "INR",
                maximumFractionDigits: 2
            }
        ).format(Number(value));

    } catch (error) {
        return Number(value).toFixed(2);
    }
}

function formatAnalyticsSignedMoney(value, currency) {

    if (value == null || !Number.isFinite(Number(value))) {
        return "—";
    }

    const number = Number(value);

    const formatted = formatAnalyticsTradeMoney(
        Math.abs(number),
        currency
    );

    if (number > 0) {
        return "+" + formatted;
    }

    if (number < 0) {
        return "-" + formatted;
    }

    return formatted;
}


function formatAnalyticsSignedPercent(value) {

    if (value == null || !Number.isFinite(Number(value))) {
        return "—";
    }

    const number = Number(value);
    const formatted = Math.abs(number).toFixed(2) + "%";

    if (number > 0) {
        return "+" + formatted;
    }

    if (number < 0) {
        return "-" + formatted;
    }

    return formatted;
}


async function ensureAnalyticsTradeLots() {

    if (
        analyticsTradeLotsPortfolioId ===
        analyticsPortfolioId
    ) {
        return;
    }

    const portfolioId = analyticsPortfolioId;

    const data = await api("trade_lots", {
        query: {
            portfolio_id: portfolioId
        }
    });

    // Avoid associating stale results with another portfolio.
    if (
        Number(portfolioId) !==
        Number(analyticsPortfolioId)
    ) {
        return;
    }

    analyticsTradeLots = data.trade_lots || [];

    analyticsTradeLotsPortfolioId = portfolioId;
}


function getAnalyticsTradePerformance(trade) {

    if (analyticsTradePerformanceBasis === "entry") {

        if (trade.type !== "BUY") {
            return null;
        }

        const lot = analyticsTradeLots.find(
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

function renderAnalyticsTrades(data) {

    const tbody = document.getElementById(
        "analyticsTradesBody"
    );

    const status = document.getElementById(
        "analyticsTradesStatus"
    );

    const pageLabel = document.getElementById(
        "analyticsTradesPageLabel"
    );

    const previous = document.getElementById(
        "analyticsTradesPrevious"
    );

    const next = document.getElementById(
        "analyticsTradesNext"
    );

    const trades = data.trades || [];

    const total = Number(data.total || 0);
    const page = Number(data.page || 1);
    const pageSize = Number(data.page_size || 25);

    analyticsTradesPage = page;
    analyticsTradesTotalPages =
        Number(data.total_pages || 0);

    tbody.innerHTML = "";

    if (trades.length === 0) {

        tbody.innerHTML = `
            <tr>
                <td colspan="11">
                    No transactions found.
                </td>
            </tr>
        `;

    } else {

        for (const trade of trades) {

            const performance =
                getAnalyticsTradePerformance(trade);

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
                analyticsTradePerformanceBasis === "entry" &&
                trade.type === "BUY" &&
                performance?.status
                    ? `
                        <span class="trade-lot-status ${
                            performance.status.toLowerCase()
                        }">
                            ${escapeAnalyticsHtml(
                                performance.status
                            )}
                        </span>
                      `
                    : "";
            const split = trade.type === "SPLIT"
                ? `${trade.split_numerator}:${trade.split_denominator}`
                : "—";

            const type = String(trade.type || "").toUpperCase();

            const typeClass = [
                "BUY",
                "SELL",
                "SPLIT"
            ].includes(type)
                ? `trade-type-${type.toLowerCase()}`
                : "";

            const row = document.createElement("tr");

            row.innerHTML = `
                <td>
                    ${escapeAnalyticsHtml(trade.trade_date)}
                </td>

                <td>
                    <strong>
                        ${escapeAnalyticsHtml(trade.symbol)}
                    </strong>
                </td>

                <td>
                    <span class="trade-type ${typeClass}">
                        ${escapeAnalyticsHtml(type)}
                        ${lotStatus}
                    </span>
                </td>

                <td class="numeric">
                    ${
                        trade.quantity == null
                            ? "—"
                            : escapeAnalyticsHtml(
                                formatNumber(trade.quantity)
                            )
                    }
                </td>

                <td class="numeric">
                    ${escapeAnalyticsHtml(
                        formatAnalyticsTradeMoney(
                            trade.price,
                            data.currency
                        )
                    )}
                </td>

                
                <td class="numeric">
                    ${escapeAnalyticsHtml(
                        formatAnalyticsTradeMoney(
                            trade.fees || 0,
                            data.currency
                        )
                    )}
                </td>

                <td class="numeric ${performanceClass}">
                    ${escapeAnalyticsHtml(
                        formatAnalyticsSignedMoney(
                            performancePL,
                            data.currency
                        )
                    )}
                </td>

                <td class="numeric ${performanceClass}">
                    ${escapeAnalyticsHtml(
                        formatAnalyticsSignedPercent(
                            performancePercent
                        )
                    )}
                </td>

                <td class="numeric ${performanceClass}">
                    ${
                        performanceR == null
                            ? "—"
                            : escapeAnalyticsHtml(
                                `${performanceR > 0 ? "+" : ""}${Number(performanceR).toFixed(2)}R`
                            )
                    }
                </td>

                <td>
                    ${escapeAnalyticsHtml(split)}
                </td>

                <td title="${escapeAnalyticsHtml(trade.notes || "")}">
                    ${escapeAnalyticsHtml(trade.notes || "—")}
                </td>
            `;

            tbody.appendChild(row);
        }
    }

    const start = total === 0
        ? 0
        : (page - 1) * pageSize + 1;

    const end = Math.min(
        page * pageSize,
        total
    );

    status.textContent = total === 0
        ? "No transactions found."
        : `Showing ${start}–${end} of ${total} transactions`;

    pageLabel.textContent =
        `Page ${page} of ${analyticsTradesTotalPages}`;

    previous.disabled =
        page <= 1 || total === 0;

    next.disabled =
        page >= analyticsTradesTotalPages ||
        total === 0;
}


async function loadAnalyticsTrades() {

    if (!analyticsPortfolioId) {
        return;
    }

    const requestId = ++analyticsTradesRequestId;

    const tbody = document.getElementById(
        "analyticsTradesBody"
    );

    const status = document.getElementById(
        "analyticsTradesStatus"
    );

    const message = document.getElementById(
        "analyticsTradesMessage"
    );

    message.classList.add("hidden");

    status.textContent = "Loading transactions...";

    try {

        await ensureAnalyticsTradeLots();

        if (requestId !== analyticsTradesRequestId) {
            return;
        }

        const data = await api("analytics_trades", {
            query: {
                portfolio_id: analyticsPortfolioId,
                page: analyticsTradesPage,
                page_size: analyticsTradesPageSize,
                symbol: analyticsTradesSymbol
            }
        });

        // Ignore outdated responses when the user changes
        // the search term or navigates between pages quickly.
        if (requestId !== analyticsTradesRequestId) {
            return;
        }

        analyticsCurrentTradesData = data;

        renderAnalyticsTrades(data);

    } catch (error) {

        if (requestId !== analyticsTradesRequestId) {
            return;
        }

        console.error(
            "Unable to load trade history:",
            error
        );

        tbody.innerHTML = `
            <tr>
                <td colspan="11">
                    Unable to load transactions.
                </td>
            </tr>
        `;

        status.textContent = "Trade history unavailable.";

        message.textContent =
            "Unable to load trade history: " + error.message;

        message.classList.remove("hidden");
    }
}

async function loadAnalytics() {

    const container =
        document.getElementById("analyticsMetrics");

    const message =
        document.getElementById("analyticsMessage");

    container.innerHTML = "";

    message.textContent = "Loading performance metrics...";
    message.classList.remove("hidden");

    try {

        const data = await api("performance_metrics", {
            query: {
                portfolio_id: analyticsPortfolioId
            }
        });

        renderAnalytics(data.performance_metrics);

        const portfolio = analyticsPortfolios.find(
            p => Number(p.id) === Number(analyticsPortfolioId)
        );

        document.getElementById("analyticsSubtitle").textContent =
            `${portfolio?.name || "Portfolio"} · Completed trade performance`;

        await Promise.all([
            loadEquityCurve(),
            loadAnalyticsTrades()
        ]);

    } catch (error) {

        message.textContent =
            "Unable to load analytics: " + error.message;

        message.classList.remove("hidden");
    }
}


async function initializeAnalytics() {

    const select =
        document.getElementById("analyticsPortfolio");

    try {

        const [settingsData, portfoliosData] =
            await Promise.all([
                api("settings"),
                api("portfolios")
            ]);

        analyticsPortfolios =
            portfoliosData.portfolios || [];

        if (!analyticsPortfolios.length) {

            select.innerHTML = "";
            document.getElementById("analyticsMessage").textContent =
                "No portfolios available. Create a portfolio first.";

            document.getElementById("analyticsMessage")
                .classList.remove("hidden");

            return;
        }

        const settings =
            settingsData.settings || {};

        const savedTheme =
            settings.theme || "light";

        if (savedTheme === "dark") {
            document.documentElement
                .setAttribute(
                    "data-theme",
                    "dark"
                );
        }

        const storedId =
            Number(settings.selected_portfolio_id);

        const selectedExists =
            analyticsPortfolios.some(
                p => Number(p.id) === storedId
            );

        analyticsPortfolioId = selectedExists
            ? storedId
            : Number(analyticsPortfolios[0].id);

        select.innerHTML = analyticsPortfolios.map(portfolio => `
            <option
                value="${portfolio.id}"
                ${Number(portfolio.id) === analyticsPortfolioId
                    ? "selected"
                    : ""}
            >
                ${portfolio.name} (${portfolio.currency})
            </option>
        `).join("");

        await loadAnalytics();

    } catch (error) {

        document.getElementById("analyticsMessage").textContent =
            "Unable to initialize analytics: " + error.message;

        document.getElementById("analyticsMessage")
            .classList.remove("hidden");
    }
}


document.getElementById("analyticsPortfolio")
    .addEventListener("change", async event => {

        analyticsPortfolioId = Number(event.target.value);
       
        analyticsTradeLots = [];
        analyticsTradeLotsPortfolioId = null;
        analyticsCurrentTradesData = null; 
        analyticsTradesPage = 1;

        try {
            await api("update_settings", {
                method: "POST",
                body: {
                    selected_portfolio_id: analyticsPortfolioId
                }
            });
        } catch (error) {
            console.warn("Unable to save selected portfolio:", error);
        }

        await loadAnalytics();
    });


document.getElementById("refreshAnalytics")
    .addEventListener("click", loadAnalytics);


// Trade history symbol search (debounced).
document.getElementById("analyticsTradeSearch")
    .addEventListener("input", event => {

        clearTimeout(analyticsTradesSearchTimer);

        analyticsTradesSearchTimer = setTimeout(
            () => {

                analyticsTradesSymbol =
                    event.target.value.trim().toUpperCase();

                analyticsTradesPage = 1;

                loadAnalyticsTrades();

            },
            300
        );
    });


// Trade history page size.
document.getElementById("analyticsTradePageSize")
    .addEventListener("change", event => {

        analyticsTradesPageSize =
            Number(event.target.value);

        analyticsTradesPage = 1;

        loadAnalyticsTrades();
    });


// Previous page.
document.getElementById("analyticsTradesPrevious")
    .addEventListener("click", () => {

        if (analyticsTradesPage > 1) {

            analyticsTradesPage--;

            loadAnalyticsTrades();
        }
    });


// Next page.
document.getElementById("analyticsTradesNext")
    .addEventListener("click", () => {

        if (
            analyticsTradesPage <
            analyticsTradesTotalPages
        ) {

            analyticsTradesPage++;

            loadAnalyticsTrades();
        }
    });

document.getElementById("equityCurveMetric")
    .addEventListener("change", () => {

        if (equityCurveData) {
            renderEquityCurve(equityCurveData);
        }

    });

const analyticsTradeBasisSelect =
    document.getElementById(
        "analyticsTradePerformanceBasis"
    );

// Restore the shared preference.
analyticsTradeBasisSelect.value =
    analyticsTradePerformanceBasis;


// Update preference and redraw without another API request.
analyticsTradeBasisSelect.addEventListener(
    "change",
    () => {

        analyticsTradePerformanceBasis =
            analyticsTradeBasisSelect.value === "exit"
                ? "exit"
                : "entry";

        localStorage.setItem(
            TRADE_PERFORMANCE_BASIS_KEY,
            analyticsTradePerformanceBasis
        );

        if (analyticsCurrentTradesData) {
            renderAnalyticsTrades(
                analyticsCurrentTradesData
            );
        }
    }
);

initializeAnalytics();
