(() => {
  const watchlistSearch = document.getElementById("watchlistSearch");
  const resultsEl = document.getElementById("results");
  const chartContainer = document.getElementById("chartContainer");
  const chartEl = document.getElementById("chart");
  const statusEl = document.getElementById("status");
  const tfChips = document.getElementById("tfChips");
  const clearHLinesBtn = document.getElementById("clearHLinesBtn");
  const indicatorSelect = document.getElementById("indicatorSelect");
  const timeTooltip = document.getElementById("timeTooltip");
  const ohlcInfoEl = document.getElementById("ohlcInfo");
  const themeToggleBtn = document.getElementById("themeToggleBtn");
  const backtestSelect = document.getElementById("backtestSelect");
  const backtestSignalsEl = document.getElementById("backtestSignals");
  const phase1HeldFilterEl = document.getElementById("phase1HeldFilter");
  const phase1BreachedFilterEl = document.getElementById("phase1BreachedFilter");
  const showAllActivationsEl = document.getElementById("showAllActivations");
  const showAllActivationsWrap = document.getElementById("showAllActivationsWrap");

  const COMPLETED_TRADES_SUFFIX = "_completed_trades.csv";

  function effectiveBacktestFileId() {
    const id = backtestSelect && backtestSelect.value ? backtestSelect.value : "";
    if (!id) return "";
    const expand =
      showAllActivationsEl &&
      showAllActivationsEl.checked &&
      id.endsWith(COMPLETED_TRADES_SUFFIX);
    if (expand) {
      return `${id.slice(0, -COMPLETED_TRADES_SUFFIX.length)}.csv`;
    }
    return id;
  }

  function updateShowAllActivationsVisibility() {
    if (!showAllActivationsWrap || !backtestSelect) return;
    const id = backtestSelect.value;
    const isCompleted = id.endsWith(COMPLETED_TRADES_SUFFIX);
    showAllActivationsWrap.style.display = isCompleted ? "block" : "none";
    if (!isCompleted && showAllActivationsEl) {
      showAllActivationsEl.checked = false;
    }
  }

  let chart;
  let candleSeries;
  let activeInstrumentId = null;
  let searchDebounce = null;
  let currentTimeframe = "5m";
  let lastInstrument = null;
  let lastWindow = null;
  // Track created lines with prices to avoid duplicates.
  let priceLines = [];
  let pricePlusEl = null;
  let freeLineEl = null;
  let freePriceLabelEl = null;
  let crosshairPrice = null;
  let currentTheme = "dark";
  let backtestRows = [];

  /** NSE session wall time for chart labels and CSV rows (no DST). */
  const CHART_DISPLAY_TZ = "Asia/Kolkata";

  /**
   * Parse backtest / API datetime strings to UTC epoch milliseconds.
   * Naive strings (no Z / offset) are treated as IST wall time to match CSVs.
   * Strings with Z or ±offset use standard JS parsing.
   */
  function parseBacktestTimeToMs(timeStr) {
    if (!timeStr) return NaN;
    const raw = String(timeStr).trim();
    const hasExplicitTz =
      /[Zz]$/.test(raw) || /[+-]\d{2}:?\d{2}$/.test(raw);
    if (hasExplicitTz) {
      const normalized = raw.replace(" ", "T");
      return Date.parse(normalized);
    }
    const s = raw.replace(" ", "T");
    const m = s.match(
      /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?/
    );
    if (!m) return NaN;
    const y = +m[1];
    const mo = +m[2];
    const d = +m[3];
    const h = +m[4];
    const mi = +m[5];
    const sec = m[6] != null ? +m[6] : 0;
    const IST_OFFSET_MS = (5 * 60 + 30) * 60 * 1000;
    return Date.UTC(y, mo - 1, d, h, mi, sec) - IST_OFFSET_MS;
  }

  const istCrosshairFormatter = new Intl.DateTimeFormat("en-IN", {
    weekday: "short",
    day: "2-digit",
    month: "short",
    year: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
    timeZone: CHART_DISPLAY_TZ,
  });

  const istAxisTimeFormatter = new Intl.DateTimeFormat("en-IN", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
    timeZone: CHART_DISPLAY_TZ,
  });

  function formatChartAxisTime(time) {
    if (typeof time === "number") {
      return istAxisTimeFormatter.format(new Date(time * 1000));
    }
    if (
      time &&
      typeof time === "object" &&
      "year" in time &&
      "month" in time &&
      "day" in time
    ) {
      const d = new Date(time.year, time.month - 1, time.day);
      return new Intl.DateTimeFormat("en-IN", {
        day: "2-digit",
        month: "short",
        timeZone: CHART_DISPLAY_TZ,
      }).format(d);
    }
    return "";
  }

  function setStatus(text) {
    if (!statusEl) return;
    statusEl.textContent = text;
  }

  function ensureChart() {
    if (chart) return;
    const { createChart } = window.LightweightCharts;

    chart = createChart(chartEl, {
      layout: {
        background: { color: "#020617" },
        textColor: "#e5e7eb",
      },
      grid: {
        vertLines: { color: "#111827" },
        horzLines: { color: "#111827" },
      },
      localization: {
        locale: "en-IN",
        timeFormatter: formatChartAxisTime,
      },
      timeScale: {
        borderColor: "#1f2933",
        timeVisible: true,
        secondsVisible: false,
      },
      rightPriceScale: {
        borderColor: "#1f2933",
      },
      crosshair: {
        mode: 1,
        horzLine: {
          visible: false,
          labelVisible: false,
        },
      },
    });

    candleSeries = chart.addCandlestickSeries({
      upColor: "#22c55e",
      downColor: "#ef4444",
      wickUpColor: "#22c55e",
      wickDownColor: "#ef4444",
      borderUpColor: "#22c55e",
      borderDownColor: "#ef4444",
    });

    const resize = () => {
      const rect = chartEl.getBoundingClientRect();
      chart.applyOptions({ width: rect.width, height: rect.height });
    };
    window.addEventListener("resize", resize);
    resize();

    chart.subscribeCrosshairMove(handleCrosshairMove);

    // Alt/Option + click anywhere on the chart to delete the nearest horizontal line.
    if (chartEl) {
      chartEl.addEventListener("click", (e) => {
        if (!e.altKey) return;
        if (!candleSeries || !priceLines.length) return;
        const rect = chartEl.getBoundingClientRect();
        const y = e.clientY - rect.top;
        const priceAtClick = candleSeries.coordinateToPrice(y);
        if (priceAtClick == null || typeof priceAtClick !== "number") return;
        let bestIdx = -1;
        let bestDiff = Number.POSITIVE_INFINITY;
        priceLines.forEach((pl, idx) => {
          const diff = Math.abs(pl.price - priceAtClick);
          if (diff < bestDiff) {
            bestDiff = diff;
            bestIdx = idx;
          }
        });
        // Require click to be reasonably close to an existing line to avoid accidents.
        const tolerance = Math.max(0.05, Math.abs(priceAtClick) * 1e-4);
        if (bestIdx >= 0 && bestDiff <= tolerance) {
          const { line } = priceLines[bestIdx];
          candleSeries.removePriceLine(line);
          priceLines.splice(bestIdx, 1);
        }
      });
    }

    applyTheme(currentTheme);
  }

  function applyTheme(theme) {
    currentTheme = theme;
    const dark = theme === "dark";
    const body = document.body;
    if (dark) {
      body.classList.remove("theme-light");
    } else {
      body.classList.add("theme-light");
    }
    if (themeToggleBtn) {
      themeToggleBtn.textContent = dark ? "Light" : "Dark";
    }
    if (!chart) return;
    if (dark) {
      chart.applyOptions({
        layout: {
          background: { color: "#020617" },
          textColor: "#e5e7eb",
        },
        grid: {
          vertLines: { color: "#111827" },
          horzLines: { color: "#111827" },
        },
        timeScale: {
          borderColor: "#1f2933",
        },
        rightPriceScale: {
          borderColor: "#1f2933",
        },
      });
    } else {
      chart.applyOptions({
        layout: {
          background: { color: "#ffffff" },
          textColor: "#111827",
        },
        grid: {
          vertLines: { color: "#e5e7eb" },
          horzLines: { color: "#e5e7eb" },
        },
        timeScale: {
          borderColor: "#d1d5db",
        },
        rightPriceScale: {
          borderColor: "#d1d5db",
        },
      });
    }
  }

  function ensurePricePlusEl() {
    if (!chartContainer) return;
    if (!pricePlusEl) {
      const div = document.createElement("div");
      div.className = "price-plus";
      div.textContent = "+";
      div.title = "Add horizontal line at price";
      div.addEventListener("click", (e) => {
        e.stopPropagation();
        if (!candleSeries) return;
        const price = crosshairPrice;
        if (price == null || typeof price !== "number") return;
        // Alt/Option + click on + → delete nearest line
        if (e.altKey) {
          if (!priceLines.length) return;
          let bestIdx = -1;
          let bestDiff = Number.POSITIVE_INFINITY;
          priceLines.forEach((pl, idx) => {
            const diff = Math.abs(pl.price - price);
            if (diff < bestDiff) {
              bestDiff = diff;
              bestIdx = idx;
            }
          });
          const tolerance = Math.max(0.05, price * 1e-4);
          if (bestIdx >= 0 && bestDiff <= tolerance) {
            const { line } = priceLines[bestIdx];
            candleSeries.removePriceLine(line);
            priceLines.splice(bestIdx, 1);
          }
          return;
        }
        // Plain click on + → add line if not already present
        const existing = priceLines.find(
          (pl) => Math.abs(pl.price - price) < 1e-6
        );
        if (existing) return;
        const line = candleSeries.createPriceLine({
          price,
          color: "#2563eb",
          lineWidth: 2,
          axisLabelVisible: true,
          title: price.toFixed(2),
        });
        priceLines.push({ line, price });
      });
      chartContainer.appendChild(div);
      pricePlusEl = div;
    }
    if (!freeLineEl) {
      const line = document.createElement("div");
      line.className = "free-line";
      chartContainer.appendChild(line);
      freeLineEl = line;
    }
    if (!freePriceLabelEl) {
      const label = document.createElement("div");
      label.className = "free-price-label";
      chartContainer.appendChild(label);
      freePriceLabelEl = label;
    }
  }

  function updatePricePlusPosition(price) {
    if (!chart || !candleSeries || !chartContainer) return;
    ensurePricePlusEl();
    if (!pricePlusEl || !freePriceLabelEl || !freeLineEl) return;
    if (price == null || typeof price !== "number") {
      pricePlusEl.style.display = "none";
      freePriceLabelEl.style.display = "none";
      freeLineEl.style.display = "none";
      return;
    }
    const coord = candleSeries.priceToCoordinate(price);
    if (coord == null) {
      pricePlusEl.style.display = "none";
      freePriceLabelEl.style.display = "none";
      freeLineEl.style.display = "none";
      return;
    }
    const h = pricePlusEl.offsetHeight || 18;
    pricePlusEl.style.top = `${coord - h / 2}px`;
    pricePlusEl.style.display = "flex";
    freePriceLabelEl.style.top = `${coord - h / 2}px`;
    freePriceLabelEl.textContent = price.toFixed(2);
    freePriceLabelEl.style.display = "block";
    freeLineEl.style.top = `${coord}px`;
    freeLineEl.style.display = "block";
  }

  function updateTimeTooltip(x, ts, price) {
    if (!timeTooltip) return;
    if (x == null || typeof ts !== "number") {
      timeTooltip.style.display = "none";
      return;
    }
    const date = new Date(ts * 1000);
    const timeText = istCrosshairFormatter.format(date);
    const priceText =
      typeof price === "number" ? `  •  ${price.toFixed(2)}` : "";
    timeTooltip.textContent = timeText + priceText;
    timeTooltip.style.left = `${x}px`;
    timeTooltip.style.display = "block";
  }

  function updateOhlcInfo(bar) {
    if (!ohlcInfoEl) return;
    if (!bar || typeof bar.open !== "number") {
      ohlcInfoEl.style.display = "none";
      return;
    }
    const o = bar.open.toFixed(2);
    const h = bar.high.toFixed(2);
    const l = bar.low.toFixed(2);
    const c = bar.close.toFixed(2);
    ohlcInfoEl.textContent = `O ${o}   H ${h}   L ${l}   C ${c}`;
    ohlcInfoEl.style.display = "block";
  }

  function handleCrosshairMove(param) {
    // If chart/point missing, keep last known position so the + and line don't disappear
    if (!param || !param.point || !chart) {
      return;
    }

    // Price from series at crosshair Y (independent of candle OHLC)
    const p = candleSeries
      ? candleSeries.coordinateToPrice(param.point.y)
      : null;
    if (typeof p === "number") {
      crosshairPrice = p;
      updatePricePlusPosition(crosshairPrice);
    }

    // Time from axis at crosshair X
    let ts = null;
    const logicalTime = chart.timeScale().coordinateToTime(param.point.x);
    if (typeof logicalTime === "number") {
      ts = logicalTime;
    } else if (logicalTime && typeof logicalTime === "object") {
      if ("timestamp" in logicalTime && typeof logicalTime.timestamp === "number") {
        ts = logicalTime.timestamp;
      } else if (
        "year" in logicalTime &&
        "month" in logicalTime &&
        "day" in logicalTime
      ) {
        const d = new Date(
          logicalTime.year,
          logicalTime.month - 1,
          logicalTime.day,
          0,
          0,
          0
        );
        ts = Math.floor(d.getTime() / 1000);
      }
    }
    if (ts != null && typeof crosshairPrice === "number") {
      updateTimeTooltip(param.point.x, ts, crosshairPrice);
    }

    // OHLC for hovered candle (top-left)
    let bar = null;
    if (param && param.seriesData && candleSeries) {
      try {
        if (typeof param.seriesData.get === "function") {
          bar = param.seriesData.get(candleSeries);
        } else if (param.seriesData instanceof Map) {
          bar = param.seriesData.get(candleSeries);
        }
      } catch (_e) {
        // ignore and fall back to hiding
      }
    }
    updateOhlcInfo(bar);
  }

  async function searchInstruments(qOverride) {
    const q =
      typeof qOverride === "string"
        ? qOverride.trim()
        : watchlistSearch.value.trim();
    if (!q) {
      const backtestId = backtestSelect && backtestSelect.value ? backtestSelect.value : "";
      const url = backtestId
        ? `/api/instruments?backtest=${encodeURIComponent(backtestId)}`
        : "/api/instruments";
      try {
        const resp = await fetch(url);
        if (!resp.ok) return;
        const data = await resp.json();
        renderResults(data);
        if (data.length) {
          setStatus(backtestId ? "Watchlist filtered to backtest expiry. Pick an instrument or search." : "Pick an instrument from the right or search.");
        } else {
          setStatus("No instruments discovered yet.");
        }
      } catch (err) {
        console.error(err);
        setStatus("Error loading instruments. Check console.");
      }
      return;
    }
    // When doing a manual search, clear any backtest-specific windowing.
    currentBacktestWindow = null;
    setStatus("Searching...");
    try {
      const resp = await fetch(`/api/instruments?q=${encodeURIComponent(q)}`);
      if (!resp.ok) {
        throw new Error(`Search failed (${resp.status})`);
      }
      const data = await resp.json();
      renderResults(data);
      if (!data.length) {
        setStatus("No instruments found for this query");
      } else {
        setStatus(`Found ${data.length} instrument(s). Click to load chart.`);
      }
    } catch (err) {
      console.error(err);
      setStatus("Error searching instruments. Check console.");
    }
  }

  let currentBacktestWindow = null;
  let selectedBacktestRow = null;

  function renderResults(items) {
    resultsEl.innerHTML = "";
    items.forEach((inst) => {
      const div = document.createElement("div");
      div.className = "instrument-item";
      div.dataset.id = inst.id;
      if (inst.id === activeInstrumentId) {
        div.classList.add("active");
      }

      const sym = document.createElement("div");
      sym.className = "instrument-symbol";
      sym.textContent = inst.symbol;

      div.appendChild(sym);
      div.addEventListener("click", () => loadInstrument(inst, currentBacktestWindow));
      resultsEl.appendChild(div);
    });
  }

  function phase1FilterPredicate(row) {
    if (row.backtest_schema === "rolling") return true;
    const status = String(row.phase1_status || "").toLowerCase();
    const includeHeld =
      !phase1HeldFilterEl || phase1HeldFilterEl.checked === undefined
        ? true
        : !!phase1HeldFilterEl.checked;
    const includeBreached =
      !phase1BreachedFilterEl || phase1BreachedFilterEl.checked === undefined
        ? true
        : !!phase1BreachedFilterEl.checked;
    if (!includeHeld && !includeBreached) {
      // If both filters are off, show nothing.
      return false;
    }
    if (status === "held") return includeHeld;
    if (status === "breached") return includeBreached;
    // Any other status (e.g. n/a) is always shown.
    return true;
  }

  function renderBacktestSignals(rows) {
    if (!backtestSignalsEl) return;
    backtestSignalsEl.innerHTML = "";
    backtestRows = rows || [];
    if (!rows || !rows.length) {
      const empty = document.createElement("div");
      empty.style.padding = "4px 6px";
      empty.style.color = "#6b7280";
      empty.textContent = "No signals in this backtest.";
      backtestSignalsEl.appendChild(empty);
      return;
    }

    const isRolling = rows[0] && rows[0].backtest_schema === "rolling";

    const table = document.createElement("table");
    table.className = "backtest-table";

    const thead = document.createElement("thead");
    const headerRow = document.createElement("tr");
    // Rolling extremes: compact columns. Full engine backtest: wide phase table.
    const headersRolling = [
      "idx",
      "day",
      "side",
      "strike",
      "ref_time",
      "ldp",
      "udp",
      "sl_opt",
      "entry_t",
      "exit_t",
      "entry_px",
      "exit_px",
      "gain",
      "exit_reason",
    ];
    // Table structure matches BacktestRow / CSV (expiry kept on row objects for correct option resolution).
    const headers = [
      "index",
      "swing_time",
      "activation_time",
      "entry_time",
      "exit_time",
      "strike",
      "option_type",
      "entry_price",
      "exit_price",
      "gain_points",
      "gain_pct",
      // Phase 1
      "phase1_protected",
      "phase1_protected_low",
      "phase1_protected_high",
      "phase1_status",
      // Phase 2
      "phase2_protected",
      "phase2_close",
      "pattern_type",
      "pattern_label",
      "udp",
      "ldp",
      "phase2_status",
      "phase2_pattern_chart",
      // Phase 3
      "phase3_used",
      "phase3_parameter_level",
      "phase3_signal_type",
      "phase3_hh_is_15min",
      "phase3_protection_level",
      "phase3_protection_held",
      "phase3_target_level",
      // Behaviour / exit
      "behaviour_candle_time",
      "behaviour_candle_close",
      "phase3_exit_stage",
      "phase3_exit_reason",
      "event_exit_reason",
      "event_exit_time",
    ];
    (isRolling ? headersRolling : headers).forEach((h) => {
      const th = document.createElement("th");
      th.textContent = h;
      headerRow.appendChild(th);
    });
    thead.appendChild(headerRow);
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    const filtered = rows.filter(phase1FilterPredicate);
    filtered.forEach((row) => {
      const tr = document.createElement("tr");
      tr.dataset.index = String(row.index);
      tr.style.cursor = "pointer";

      function addCell(value) {
        const td = document.createElement("td");
        td.textContent =
          value === null || value === undefined || value === "" ? "" : String(value);
        tr.appendChild(td);
      }

      if (isRolling) {
        addCell(row.index);
        addCell(row.session_day);
        addCell(row.option_type);
        addCell(row.strike);
        addCell(row.activation_time);
        addCell(row.ldp);
        addCell(row.udp);
        addCell(row.sl_option_level);
        addCell(row.entry_time);
        addCell(row.exit_time);
        addCell(row.entry_price);
        addCell(row.exit_price);
        addCell(row.gain_points);
        addCell(row.event_exit_reason);
      } else {
        addCell(row.index);
        addCell(row.swing_time);
        addCell(row.activation_time);
        addCell(row.entry_time);
        addCell(row.exit_time);
        addCell(row.strike);
        addCell(row.option_type);
        addCell(row.entry_price);
        addCell(row.exit_price);
        addCell(row.gain_points);
        addCell(row.gain_pct);
        addCell(row.phase1_protected);
        addCell(row.phase1_protected_low);
        addCell(row.phase1_protected_high);
        addCell(row.phase1_status);
        addCell(row.phase2_protected);
        addCell(row.phase2_close);
        addCell(row.pattern_type);
        addCell(row.pattern_label);
        addCell(row.udp);
        addCell(row.ldp);
        addCell(row.phase2_status);
        addCell(row.phase2_pattern_chart);
        addCell(row.phase3_used);
        addCell(row.phase3_parameter_level);
        addCell(row.phase3_signal_type);
        addCell(row.phase3_hh_is_15min);
        addCell(row.phase3_protection_level);
        addCell(row.phase3_protection_held);
        addCell(row.phase3_target_level);
        addCell(row.behaviour_candle_time);
        addCell(row.behaviour_candle_close);
        addCell(row.phase3_exit_stage);
        addCell(row.phase3_exit_reason);
        addCell(row.event_exit_reason);
        addCell(row.event_exit_time);
      }

      tr.addEventListener("click", () => {
        // Highlight selected row
        Array.from(tbody.querySelectorAll("tr")).forEach((r) =>
          r.classList.toggle(
            "backtest-row-selected",
            r === tr
          )
        );
        handleBacktestRowClick(row);
      });

      tbody.appendChild(tr);
    });

    table.appendChild(tbody);
    backtestSignalsEl.appendChild(table);
  }

  // Re-render backtest table when Phase 1 filters change
  if (phase1HeldFilterEl) {
    phase1HeldFilterEl.addEventListener("change", () => {
      if (backtestRows && backtestRows.length) {
        renderBacktestSignals(backtestRows);
      }
    });
  }
  if (phase1BreachedFilterEl) {
    phase1BreachedFilterEl.addEventListener("change", () => {
      if (backtestRows && backtestRows.length) {
        renderBacktestSignals(backtestRows);
      }
    });
  }

  async function loadInstrument(inst, windowRange = null) {
    ensureChart();
    activeInstrumentId = inst.id;
    lastInstrument = inst;
    lastWindow = windowRange;
    Array.from(resultsEl.children).forEach((el) => {
      el.classList.toggle("active", el.dataset.id === activeInstrumentId);
    });
    setStatus(`Loading ${inst.symbol}...`);
    try {
      let url = `/api/candles?id=${encodeURIComponent(
        inst.id
      )}&tf=${encodeURIComponent(currentTimeframe)}`;
      if (windowRange && windowRange.start && windowRange.end) {
        url += `&start=${encodeURIComponent(
          windowRange.start
        )}&end=${encodeURIComponent(windowRange.end)}`;
      }
      const resp = await fetch(url);
      if (!resp.ok) {
        throw new Error(`Failed to load candles (${resp.status})`);
      }
      const candles = await resp.json();
      if (!Array.isArray(candles) || !candles.length) {
        setStatus(`No candle data for ${inst.symbol}`);
        candleSeries.setData([]);
        return;
      }
      candleSeries.setData(candles);
      // Clear any existing markers when instrument/window changes.
      if (typeof candleSeries.setMarkers === "function") {
        candleSeries.setMarkers([]);
      }
      chart.timeScale().fitContent();
      // Re-apply annotations if a backtest row is selected.
      if (selectedBacktestRow) {
        applyBacktestAnnotations(selectedBacktestRow);
      }
      setStatus(`Showing ${inst.symbol} (${candles.length} candles)`);
    } catch (err) {
      console.error(err);
      setStatus("Error loading candles. Check console.");
    }
  }

  async function ensureFuturesInstrument() {
    // Try to find a futures instrument in current watchlist results.
    const all = Array.from(resultsEl.children);
    let futInst = null;
    for (const el of all) {
      const id = el.dataset.id;
      if (id && id.startsWith("futures:")) {
        futInst = {
          id,
          symbol:
            el.querySelector(".instrument-symbol")?.textContent || "Futures",
        };
        break;
      }
    }
    if (!futInst) {
      // Fallback: query instruments API explicitly.
      try {
        const resp = await fetch("/api/instruments?q=futures");
        if (resp.ok) {
          const data = await resp.json();
          const fut = data.find((i) => i.id && i.id.startsWith("futures:"));
          if (fut) {
            futInst = fut;
          }
        }
      } catch {
        // ignore
      }
    }
    return futInst;
  }

  function clearAllPriceLines() {
    if (!candleSeries || !priceLines.length) return;
    priceLines.forEach((pl) => {
      candleSeries.removePriceLine(pl.line);
    });
    priceLines = [];
  }

  function applyBacktestAnnotations(row) {
    if (!row || !candleSeries) return;

    clearAllPriceLines();

    function addLine(price, color, title) {
      if (typeof price !== "number" || Number.isNaN(price)) return;
      const line = candleSeries.createPriceLine({
        price,
        color,
        lineWidth: 1,
        axisLabelVisible: true,
        title,
      });
      priceLines.push({ line, price });
    }

    if (typeof row.phase1_protected_low === "number") {
      addLine(row.phase1_protected_low, "#f97316", "P1L");
    }
    if (typeof row.phase1_protected_high === "number") {
      addLine(row.phase1_protected_high, "#c2410c", "P1H");
    }
    if (
      typeof row.phase1_protected_low !== "number" &&
      typeof row.phase1_protected_high !== "number" &&
      typeof row.phase1_protected === "number"
    ) {
      addLine(row.phase1_protected, "#f97316", "P1");
    }
    if (typeof row.phase2_protected === "number") {
      addLine(row.phase2_protected, "#eab308", "P2");
    }
    if (typeof row.phase2_close === "number") {
      addLine(row.phase2_close, "#22c55e", "P2_CLOSE");
    }
    if (typeof row.udp === "number") {
      const udpTitle =
        row.backtest_schema === "rolling" ? "UDP (target)" : "UDP";
      addLine(row.udp, "#3b82f6", udpTitle);
    }
    if (typeof row.ldp === "number") {
      addLine(row.ldp, "#6366f1", "LDP");
    }
    if (typeof row.sl_option_level === "number") {
      addLine(row.sl_option_level, "#f43f5e", "SL (opt)");
    }

    if (row.phase3_used) {
      if (typeof row.phase3_parameter_level === "number") {
        addLine(row.phase3_parameter_level, "#0ea5e9", "P3_PARAM");
      }
      if (typeof row.phase3_protection_level === "number") {
        const protColor = row.phase3_protection_held ? "#22c55e" : "#ef4444";
        addLine(row.phase3_protection_level, protColor, "P3_SL");
      }
      if (typeof row.phase3_target_level === "number") {
        addLine(row.phase3_target_level, "#a855f7", "P3_TARGET");
      }
    }

    if (typeof row.entry_price === "number") {
      addLine(row.entry_price, "#22d3ee", "ENTRY");
    }
    // Exit line omitted — P3_TARGET / P3_SL already mark the exit levels.

    // Markers: entry, exit, behaviour candle
    if (typeof candleSeries.setMarkers === "function") {
      const markers = [];

      // Behaviour / activation ref (amber circle)
      if (row.behaviour_candle_time) {
        const bcTs = parseBacktestTimeToMs(row.behaviour_candle_time);
        if (!Number.isNaN(bcTs)) {
          markers.push({
            time: Math.floor(bcTs / 1000),
            position: "aboveBar",
            color: "#f59e0b",
            shape: "circle",
            text:
              row.backtest_schema === "rolling"
                ? "REF (i-1)"
                : "BEHAVIOUR",
          });
        }
      }

      // Entry marker (cyan arrow up)
      if (row.entry_time && typeof row.entry_price === "number") {
        const entryTs = parseBacktestTimeToMs(row.entry_time);
        if (!Number.isNaN(entryTs)) {
          markers.push({
            time: Math.floor(entryTs / 1000),
            position: "belowBar",
            color: "#22d3ee",
            shape: "arrowUp",
            text: `ENTRY @ ${row.entry_price}`,
          });
        }
      }

      // Exit marker (green/red arrow down)
      if (row.exit_time && typeof row.exit_price === "number") {
        const exitTs = parseBacktestTimeToMs(row.exit_time);
        if (!Number.isNaN(exitTs)) {
          const xColor =
            row.gain_points != null && row.gain_points >= 0
              ? "#22c55e"
              : "#ef4444";
          markers.push({
            time: Math.floor(exitTs / 1000),
            position: "aboveBar",
            color: xColor,
            shape: "arrowDown",
            text: `EXIT @ ${row.exit_price}`,
          });
        }
      }

      // Sort markers by time (required by Lightweight Charts)
      markers.sort((a, b) => a.time - b.time);
      candleSeries.setMarkers(markers);
    }
  }

  async function handleBacktestRowClick(row) {
    selectedBacktestRow = row;

    // Compute a +/- 2 day window around swing_time.
    let windowRange = null;
    if (row.swing_time) {
      const swingMs = parseBacktestTimeToMs(row.swing_time);
      if (!Number.isNaN(swingMs)) {
        const oneDayMs = 24 * 60 * 60 * 1000;
        const start = new Date(swingMs - 2 * oneDayMs).toISOString();
        const end = new Date(swingMs + 2 * oneDayMs).toISOString();
        windowRange = { start, end };
      }
    }

    // 1) Resolve futures and option instruments. Use row.expiry so we load the correct contract (e.g. MAR2026 not FEB2026).
    const futInst = await ensureFuturesInstrument();
    let optInst = null;
    try {
      let url = `/api/instruments?q=${encodeURIComponent(`${row.strike} ${row.option_type}`)}`;
      if (row.expiry) {
        url += `&expiry=${encodeURIComponent(row.expiry)}`;
      }
      const resp = await fetch(url);
      if (resp.ok) {
        const data = await resp.json();
        const strikeSide = `${row.strike} ${row.option_type}`.toUpperCase();
        const expU = row.expiry ? String(row.expiry).toUpperCase().replace(/\s+/g, "") : "";
        // Prefer exact expiry in instrument id (avoids picking an old contract when q= matches many).
        if (expU) {
          optInst = data.find(
            (i) =>
              i.id &&
              i.id.toUpperCase().includes(strikeSide.replace(" ", "_")) &&
              i.id.toUpperCase().includes(expU)
          );
          if (!optInst) {
            optInst = data.find(
              (i) =>
                i.id &&
                i.id.toUpperCase().includes(expU) &&
                i.symbol &&
                i.symbol.toUpperCase().includes(`${row.strike} ${row.option_type}`)
            );
          }
        }
        if (!optInst) {
          optInst = data.find(
            (i) =>
              i.symbol &&
              i.symbol.toUpperCase().includes(`${row.strike} ${row.option_type}`)
          );
        }
        if (!optInst && row.expiry && data.length > 0) {
          const exp = String(row.expiry).toUpperCase();
          optInst =
            data.find(
              (i) =>
                (i.id && i.id.toUpperCase().includes(exp)) ||
                (i.symbol &&
                  i.symbol.toUpperCase().includes(exp.replace(/(\d{4})$/, " $1")))
            ) || data[0];
        }
      }
    } catch {
      // ignore
    }

    // 2) Show both in watchlist; option first so it's prominent.
    const related = [];
    if (optInst) related.push(optInst);
    if (futInst) related.push(futInst);
    if (related.length) {
      currentBacktestWindow = windowRange;
      renderResults(related);
    }

    // 3) Load the OPTIONS chart (entry/exit/P1/P2 prices are option prices).
    //    Fall back to futures if no option found.
    if (optInst) {
      await loadInstrument(optInst, windowRange);
    } else if (futInst) {
      await loadInstrument(futInst, windowRange);
    }

    // 4) Apply price lines and markers.
    applyBacktestAnnotations(row);

    const pattern =
      row.pattern_label ||
      (row.pattern_type === 1
        ? "SLODR"
        : row.pattern_type === 2
        ? "SLSTR"
        : "");
    const gainStr =
      row.gain_points != null
        ? ` • ${row.gain_points >= 0 ? "+" : ""}${Number(row.gain_points).toFixed(2)} (${Number(row.gain_pct).toFixed(2)}%)`
        : "";
    if (row.backtest_schema === "rolling") {
      setStatus(
        `Rolling #${row.index} • ${row.option_type} ${row.strike} • ${row.event_exit_reason || ""}` +
          (row.session_day ? ` • ${row.session_day}` : "") +
          gainStr
      );
    } else {
      setStatus(
        `Signal #${row.index} • ${row.option_type} ${row.strike} • P1=${row.phase1_status} P2=${row.phase2_status}` +
          (pattern ? ` • ${pattern}` : "") +
          (row.phase3_used && row.phase3_signal_type
            ? ` • P3=${row.phase3_signal_type} ${
                row.phase3_hh_is_15min ? "(15m)" : "(5m)"
              }`
            : "") +
          gainStr
      );
    }
  }

  // Watchlist search debounce
  if (watchlistSearch) {
    watchlistSearch.addEventListener("input", (e) => {
      const value = e.target.value;
      if (searchDebounce) {
        clearTimeout(searchDebounce);
      }
      searchDebounce = setTimeout(() => {
        searchInstruments(value);
      }, 200);
    });
    watchlistSearch.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        searchInstruments();
      }
    });
  }

  async function loadSelectedBacktest() {
    updateShowAllActivationsVisibility();
    const fileId = effectiveBacktestFileId();
    if (!fileId) {
      renderBacktestSignals([]);
      searchInstruments();
      return;
    }
    setStatus(`Loading backtest…`);
    try {
      const url = `/api/backtests/${encodeURIComponent(fileId)}?dedupe_entry_time=true`;
      const resp = await fetch(url);
      if (!resp.ok) {
        const body = await resp.text();
        throw new Error(`Backtest load failed: ${resp.status} ${resp.statusText}${body ? " — " + body.slice(0, 80) : ""}`);
      }
      const rows = await resp.json();
      renderBacktestSignals(rows);
      const srcNote =
        showAllActivationsEl &&
        showAllActivationsEl.checked &&
        backtestSelect.value.endsWith(COMPLETED_TRADES_SUFFIX)
          ? " (full run, not fills-only file)"
          : "";
      setStatus(`Loaded ${rows.length} row(s)${srcNote}. Click a row to annotate charts.`);
      searchInstruments();
    } catch (err) {
      console.error(err);
      setStatus(err.message || "Error loading backtest. Check console.");
      renderBacktestSignals([]);
    }
  }

  // Backtest selection
  if (backtestSelect) {
    backtestSelect.addEventListener("change", () => loadSelectedBacktest());
  }
  if (showAllActivationsEl) {
    showAllActivationsEl.addEventListener("change", () => loadSelectedBacktest());
  }

  // Timeframe chips
  if (tfChips) {
    tfChips.addEventListener("click", (e) => {
      const chip = e.target.closest(".tv-tf-chip");
      if (!chip) return;
      const tf = chip.dataset.tf;
      if (!tf || tf === currentTimeframe) return;
      currentTimeframe = tf;
      Array.from(tfChips.querySelectorAll(".tv-tf-chip")).forEach((c) => {
        c.classList.toggle("active", c === chip);
      });
      if (lastInstrument) {
        loadInstrument(lastInstrument, lastWindow);
      }
    });
  }

  // Clear all horizontal lines
  if (clearHLinesBtn) {
    clearHLinesBtn.addEventListener("click", () => {
      if (!candleSeries || !priceLines.length) return;
      priceLines.forEach((pl) => {
        candleSeries.removePriceLine(pl.line);
      });
      priceLines = [];
    });
  }

  // Indicator dropdown (placeholder)
  if (indicatorSelect) {
    indicatorSelect.addEventListener("change", (e) => {
      const value = e.target.value;
      if (value === "none") {
        setStatus("Indicators cleared.");
      } else {
        setStatus(`Indicator selected: ${value.toUpperCase()}`);
      }
    });
  }

  // Light/Dark theme toggle
  if (themeToggleBtn) {
    themeToggleBtn.addEventListener("click", () => {
      const next = currentTheme === "dark" ? "light" : "dark";
      applyTheme(next);
    });
  }

  // Initial population of watchlist
  (async () => {
    try {
      const resp = await fetch("/api/instruments");
      if (!resp.ok) return;
      const data = await resp.json();
      renderResults(data);
      if (data.length) {
        setStatus("Pick a symbol in the watchlist.");
      }
    } catch {
      // ignore
    }
  })();

  // Short label for backtest dropdown (full filename can truncate in narrow select)
  function backtestLabel(filename) {
    const fillsOnly = filename.includes("_completed_trades");
    const baseName = filename.replace(/_completed_trades\.csv$/i, ".csv");
    const m = baseName.match(/banknifty_swing_reversal_(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})(_v\d+)?\.csv$/i);
    let short;
    if (m) short = m[1] + " → " + m[2] + (m[3] || "");
    else {
      const m2 = baseName.match(/(banknifty_[^.]+\.csv)/i);
      short = m2 ? m2[1] : baseName;
      if (short.length > 48) short = short.slice(0, 45) + "…";
    }
    return fillsOnly ? `${short} — target/SL fills only` : `${short} — all activations`;
  }

  // Initial population of backtest files
  (async () => {
    if (!backtestSelect) return;
    try {
      const resp = await fetch("/api/backtests");
      if (!resp.ok) return;
      const files = await resp.json();
      files.forEach((f) => {
        const opt = document.createElement("option");
        opt.value = f.id;
        opt.textContent = backtestLabel(f.filename);
        opt.title = f.filename;
        backtestSelect.appendChild(opt);
      });
    } catch {
      // ignore
    }
  })();
})();

