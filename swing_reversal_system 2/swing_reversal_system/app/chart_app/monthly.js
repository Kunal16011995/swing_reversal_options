(function () {
  const selectEl = document.getElementById("backtestSelect");
  const statusEl = document.getElementById("status");
  const canvas = document.getElementById("monthlyChart");
  if (!selectEl || !canvas) return;

  let chart = null;

  const gridColor = "rgba(55, 65, 81, 0.6)";
  const tickColor = "#9ca3af";

  function setStatus(msg) {
    if (statusEl) statusEl.textContent = msg || "";
  }

  function backtestLabel(filename) {
    const m = filename.match(
      /banknifty_swing_reversal_(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})(_v\d+)?\.csv$/i
    );
    if (m) return m[1] + " to " + m[2] + (m[3] || "");
    return filename.length > 48 ? filename.slice(0, 45) + "…" : filename;
  }

  async function loadMonthly(fileId) {
    if (!fileId) {
      setStatus("");
      if (chart) {
        chart.destroy();
        chart = null;
      }
      return;
    }
    setStatus("Loading monthly stats…");
    try {
      const url = `/api/backtests/${encodeURIComponent(fileId)}/monthly?dedupe_entry_time=true`;
      const resp = await fetch(url);
      if (!resp.ok) {
        const t = await resp.text();
        throw new Error(`${resp.status} ${t.slice(0, 120)}`);
      }
      const rows = await resp.json();
      if (!rows.length) {
        setStatus("No completed trades with exit times in this file.");
        if (chart) {
          chart.destroy();
          chart = null;
        }
        return;
      }
      const labels = rows.map((r) => r.month);
      const gains = rows.map((r) => r.total_gain_points);
      const winRates = rows.map((r) => r.win_rate_pct);
      const colors = gains.map((g) =>
        g >= 0 ? "rgba(34, 197, 94, 0.75)" : "rgba(239, 68, 68, 0.75)"
      );
      const totalGain = gains.reduce((a, b) => a + b, 0);
      const totalTrades = rows.reduce((a, r) => a + r.trades, 0);

      if (chart) chart.destroy();

      chart = new Chart(canvas, {
        type: "bar",
        data: {
          labels,
          datasets: [
            {
              type: "bar",
              label: "Total gain (points)",
              data: gains,
              backgroundColor: colors,
              borderColor: colors.map((c) => c.replace("0.75", "1")),
              borderWidth: 1,
              yAxisID: "y",
            },
            {
              type: "line",
              label: "Win rate %",
              data: winRates,
              borderColor: "rgba(96, 165, 250, 0.95)",
              backgroundColor: "rgba(96, 165, 250, 0.2)",
              borderWidth: 2,
              tension: 0.2,
              pointRadius: 3,
              yAxisID: "y1",
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          interaction: { mode: "index", intersect: false },
          plugins: {
            legend: {
              labels: { color: tickColor },
            },
            tooltip: {
              callbacks: {
                afterLabel(ctx) {
                  const i = ctx.dataIndex;
                  const r = rows[i];
                  if (!r) return "";
                  return `Trades: ${r.trades} (W ${r.wins} / L ${r.losses})`;
                },
              },
            },
          },
          scales: {
            x: {
              ticks: { color: tickColor, maxRotation: 45, minRotation: 0 },
              grid: { color: gridColor },
            },
            y: {
              position: "left",
              title: { display: true, text: "Points", color: tickColor },
              ticks: { color: tickColor },
              grid: { color: gridColor },
            },
            y1: {
              position: "right",
              min: 0,
              max: 100,
              title: { display: true, text: "Win %", color: tickColor },
              ticks: { color: tickColor },
              grid: { drawOnChartArea: false },
            },
          },
        },
      });

      setStatus(
        `${rows.length} month(s), ${totalTrades} trade(s), cumulative ${totalGain >= 0 ? "+" : ""}${totalGain.toFixed(2)} pts`
      );
    } catch (e) {
      console.error(e);
      setStatus(e.message || "Failed to load monthly data.");
      if (chart) {
        chart.destroy();
        chart = null;
      }
    }
  }

  selectEl.addEventListener("change", () => loadMonthly(selectEl.value));

  (async () => {
    try {
      const resp = await fetch("/api/backtests");
      if (!resp.ok) throw new Error("backtests list failed");
      const files = await resp.json();
      selectEl.innerHTML = "";
      const opt0 = document.createElement("option");
      opt0.value = "";
      opt0.textContent = "Select backtest file";
      selectEl.appendChild(opt0);
      files.forEach((f) => {
        const opt = document.createElement("option");
        opt.value = f.id;
        opt.textContent = backtestLabel(f.filename);
        opt.title = f.filename;
        selectEl.appendChild(opt);
      });
      setStatus("Select a backtest to chart.");
    } catch (err) {
      console.error(err);
      selectEl.innerHTML = "";
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "Could not load backtest list";
      selectEl.appendChild(opt);
      setStatus("Error loading /api/backtests");
    }
  })();
})();
