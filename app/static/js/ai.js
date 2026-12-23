document.addEventListener("DOMContentLoaded", () => {
  const payload = window.AI_DASHBOARD_DATA;
  if (!payload || typeof Chart === "undefined") return;

  Chart.defaults.font.family = '"Plus Jakarta Sans", "Inter", system-ui, sans-serif';
  Chart.defaults.color = "#64748b";

  const series = payload.series;
  const fcCanvas = document.getElementById("aiForecastChart");
  if (fcCanvas && series) {
    const labels = [...series.historical_dates, ...series.forecast_dates];
    const histPad = new Array(series.forecast_dates.length).fill(null);
    const fcPad = new Array(series.historical_dates.length).fill(null);

    const histData = [...series.historical_units, ...histPad];
    const fcData = [...fcPad, ...series.forecast_units];
    const upperData = [...fcPad, ...series.upper_band];
    const lowerData = [...fcPad, ...series.lower_band];

    new Chart(fcCanvas.getContext("2d"), {
      type: "line",
      data: {
        labels,
        datasets: [
          {
            label: "Historical Demand (Units)",
            data: histData,
            borderColor: "#0f172a",
            backgroundColor: "rgba(15, 23, 42, 0.08)",
            borderWidth: 2,
            pointRadius: 2.5,
            tension: 0.25,
          },
          {
            label: "Predicted Demand (Units)",
            data: fcData,
            borderColor: "#2563eb",
            borderDash: [6, 4],
            borderWidth: 2.5,
            pointRadius: 3,
            tension: 0.25,
          },
          {
            label: "Upper Confidence (80%)",
            data: upperData,
            borderColor: "rgba(37, 99, 235, 0.22)",
            backgroundColor: "rgba(37, 99, 235, 0.08)",
            borderWidth: 1,
            pointRadius: 0,
            fill: "+1",
          },
          {
            label: "Lower Confidence (80%)",
            data: lowerData,
            borderColor: "rgba(37, 99, 235, 0.22)",
            borderWidth: 1,
            pointRadius: 0,
            fill: false,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { position: "bottom", labels: { boxWidth: 12, usePointStyle: true } },
        },
        scales: {
          y: { beginAtZero: true, grid: { color: "#f1f5f9" } },
          x: { grid: { display: false }, ticks: { maxTicksLimit: 12 } },
        },
      },
    });
  }

  const healthCanvas = document.getElementById("aiHealthChart");
  if (healthCanvas && payload.health) {
    const h = payload.health;
    new Chart(healthCanvas.getContext("2d"), {
      type: "doughnut",
      data: {
        labels: ["Fast-Moving", "Slow-Moving", "Stockout Risk", "Dead Stock"],
        datasets: [
          {
            data: [h.fast_count || 0, h.slow_count || 0, h.at_risk_count || 0, h.dead_stock_count || 0],
            backgroundColor: ["#10b981", "#f59e0b", "#ef4444", "#64748b"],
            borderWidth: 2,
            borderColor: "#ffffff",
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        cutout: "65%",
        plugins: {
          legend: { position: "bottom", labels: { boxWidth: 11, padding: 12, usePointStyle: true } },
        },
      },
    });
  }
});
