(() => {
  const watchlistSearch = document.getElementById("watchlistSearch");
  const resultsEl = document.getElementById("results");
  const chartContainer = document.getElementById("chartContainer");
  const chartEl = document.getElementById("chart");
  const statusEl = document.getElementById("status");
  const tfChips = document.getElementById("tfChips");
  const clearHLinesBtn = document.getElementById("clearHLinesBtn");
  const indicatorSelect = document.getElementById("indicatorSelect");

  let chart;
  let candleSeries;
  let activeInstrumentId = null;
  let searchDebounce = null;
  let currentTimeframe = "5m";
  let lastInstrument = null;
  let lastCandles = [];
  let priceLines = [];
  let pricePlusEl = null;
  let crosshairPrice = null;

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

    chart.subscribeCrosshairMove((param) => {
      handleCrosshairMove(param);
    });

    // Mouse move on chart element to drive the + marker position
    if (chartEl) {
      chartEl.addEventListener("mousemove", (e) => {
        if (!chart || !candleSeries) return;
        const rect = chartEl.getBoundingClientRect();
        const y = e.clientY - rect.top;
        const price = chart.priceScale("right").coordinateToPrice(y);
        if (typeof price === "number") {
          crosshairPrice = price;
          updatePricePlusPosition(price);
        } else {
          crosshairPrice = null;
          updatePricePlusPosition(null);
        }
      });
      chartEl.addEventListener("mouseleave", () => {
        crosshairPrice = null;
        updatePricePlusPosition(null);
      });
    }
  }

  function ensurePricePlusEl() {
    if (pricePlusEl || !chartContainer) return;
    const div = document.createElement("div");
    div.className = "price-plus";
    div.textContent = "+";
    div.title = "Add horizontal line at price";
    div.addEventListener("click", () => {
      if (!candleSeries) return;
      const price = crosshairPrice;
      if (price == null || typeof price !== "number") return;
      const line = candleSeries.createPriceLine({
        price,
        color: "#2563eb",
        lineWidth: 2,
        lineStyle: window.LightweightCharts.LineStyle.Solid,
        axisLabelVisible: true,
        title: price.toFixed(2),
      });
      priceLines.push(line);
    });
    chartContainer.appendChild(div);
    pricePlusEl = div;
  }

  function updatePricePlusPosition(price) {
    if (!chart || !candleSeries || !chartContainer) return;
    ensurePricePlusEl();
    if (!pricePlusEl) return;
    if (price == null || typeof price !== "number") {
      pricePlusEl.style.display = "none";
      return;
    }
    const coord = candleSeries.priceToCoordinate(price);
    if (coord == null) {
      pricePlusEl.style.display = "none";
      return;
    }
    const h = pricePlusEl.offsetHeight || 18;
    pricePlusEl.style.top = `${coord - h / 2}px`;
    pricePlusEl.style.display = "flex";
  }

  function handleCrosshairMove(param) {
    if (!param || !param.point || !candleSeries || !chart) {
      crosshairPrice = null;
      updatePricePlusPosition(null);
      return;
    }

    // Derive price from the right price scale using the crosshair Y coordinate.
    const priceScale = chart.priceScale("right");
    const derivedPrice = priceScale.coordinateToPrice(param.point.y);
    if (derivedPrice == null || typeof derivedPrice !== "number") {
      // keep using last mousemove-driven price for + marker
    } else {
      crosshairPrice = derivedPrice;
      updatePricePlusPosition(crosshairPrice);
    }
  }

  function setStatus(text) {
    if (!statusEl) return;
    statusEl.textContent = text;
  }

  async function searchInstruments(qOverride) {
    const q =
      typeof qOverride === "string"
        ? qOverride.trim()
        : watchlistSearch.value.trim();
    if (!q) {
      // When query is empty, show default list instead of clearing everything.
      try {
        const resp = await fetch("/api/instruments");
        if (!resp.ok) return;
        const data = await resp.json();
        renderResults(data);
        if (data.length) {
          setStatus("Pick an instrument from the left or start typing to refine.");
        } else {
          setStatus("No instruments discovered yet.");
        }
      } catch (err) {
        console.error(err);
        setStatus("Error loading instruments. Check console.");
      }
      return;
    }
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

      const desc = document.createElement("div");
      desc.className = "instrument-desc";
      desc.textContent = inst.description;

      div.appendChild(sym);
      div.appendChild(desc);
      div.addEventListener("click", () => loadInstrument(inst));
      resultsEl.appendChild(div);
    });
  }

  async function loadInstrument(inst) {
    ensureChart();
    activeInstrumentId = inst.id;
    lastInstrument = inst;
    Array.from(resultsEl.children).forEach((el) => {
      el.classList.toggle("active", el.dataset.id === activeInstrumentId);
    });
    setStatus(`Loading ${inst.symbol}...`);
    try {
      const url = `/api/candles?id=${encodeURIComponent(
        inst.id
      )}&tf=${encodeURIComponent(currentTimeframe)}`;
      const resp = await fetch(url);
      if (!resp.ok) {
        throw new Error(`Failed to load candles (${resp.status})`);
      }
      const candles = await resp.json();
      if (!Array.isArray(candles) || !candles.length) {
        setStatus(`No candle data for ${inst.symbol}`);
        candleSeries.setData([]);
        lastCandles = [];
        updatePricePlusPosition();
        return;
      }
      candleSeries.setData(candles);
      lastCandles = candles;
      chart.timeScale().fitContent();
      setStatus(`Showing ${inst.symbol} (${candles.length} candles)`);
      // Crosshair move handler will position the + indicator.
    } catch (err) {
      console.error(err);
      setStatus("Error loading candles. Check console.");
    }
  }

  // Live search suggestions as user types (debounced)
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

  // Timeframe switcher chips in top bar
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
        loadInstrument(lastInstrument);
      }
    });
  }

  if (clearHLinesBtn) {
    clearHLinesBtn.addEventListener("click", () => {
      if (!candleSeries || !priceLines.length) return;
      priceLines.forEach((line) => {
        candleSeries.removePriceLine(line);
      });
      priceLines = [];
    });
  }

  if (indicatorSelect) {
    indicatorSelect.addEventListener("change", (e) => {
      const value = e.target.value;
      // Placeholder: hook up real indicators later.
      if (value === "none") {
        setStatus("Indicators cleared.");
      } else {
        setStatus(`Indicator selected: ${value.toUpperCase()}`);
      }
    });
  }

  // Initial: show top few instruments in watchlist.
  (async () => {
    try {
      const resp = await fetch("/api/instruments");
      if (!resp.ok) return;
      const data = await resp.json();
      renderResults(data);
      if (data.length) {
        setStatus("Pick an instrument from the left or search above.");
      }
    } catch {
      // ignore on load
    }
  })();
})();

