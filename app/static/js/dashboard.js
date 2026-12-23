document.addEventListener("DOMContentLoaded", () => {
  const data = window.DASHBOARD_CHART_DATA;
  const currency = window.CURRENCY_SYMBOL || "$";
  if (!data || typeof Chart === "undefined") return;

  Chart.defaults.font.family = '"Plus Jakarta Sans", "Inter", system-ui, sans-serif';
  Chart.defaults.color = "#64748b";

  const sharedTooltip = {
    backgroundColor: "#0f172a",
    titleColor: "#f8fafc",
    bodyColor: "#e2e8f0",
    padding: 10,
    cornerRadius: 8,
    displayColors: false,
  };

  const salesCanvas = document.getElementById("salesAnalyticsChart");
  if (salesCanvas) {
    const ctx = salesCanvas.getContext("2d");
    const gradient = ctx.createLinearGradient(0, 0, 0, 280);
    gradient.addColorStop(0, "rgba(37, 99, 235, 0.24)");
    gradient.addColorStop(1, "rgba(37, 99, 235, 0.0)");

    new Chart(ctx, {
      type: "line",
      data: {
        labels: data.daily_labels,
        datasets: [
          {
            label: "Daily Revenue",
            data: data.daily_revenue,
            borderColor: "#2563eb",
            backgroundColor: gradient,
            borderWidth: 2.5,
            pointRadius: 3.5,
            pointHoverRadius: 6,
            pointBackgroundColor: "#ffffff",
            pointBorderColor: "#2563eb",
            pointBorderWidth: 2,
            fill: true,
            tension: 0.35,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { display: false },
          tooltip: {
            ...sharedTooltip,
            callbacks: {
              label: (ctxItem) => `Revenue: ${currency}${Number(ctxItem.raw).toFixed(2)}`,
            },
          },
        },
        scales: {
          y: {
            beginAtZero: true,
            border: { display: false },
            grid: { color: "#f1f5f9" },
            ticks: {
              callback: (val) => `${currency}${val}`,
            },
          },
          x: {
            border: { display: false },
            grid: { display: false },
          },
        },
      },
    });
  }

  const monthlyCanvas = document.getElementById("monthlyRevenueChart");
  if (monthlyCanvas) {
    new Chart(monthlyCanvas.getContext("2d"), {
      type: "bar",
      data: {
        labels: data.monthly_labels,
        datasets: [
          {
            label: "Monthly Revenue",
            data: data.monthly_revenue,
            backgroundColor: "#2563eb",
            hoverBackgroundColor: "#1d4ed8",
            borderRadius: 8,
            borderSkipped: false,
            maxBarThickness: 38,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: { display: false },
          tooltip: {
            ...sharedTooltip,
            callbacks: {
              label: (ctxItem) => `Revenue: ${currency}${Number(ctxItem.raw).toFixed(2)}`,
            },
          },
        },
        scales: {
          y: {
            beginAtZero: true,
            border: { display: false },
            grid: { color: "#f1f5f9" },
            ticks: {
              callback: (val) => `${currency}${val}`,
            },
          },
          x: {
            border: { display: false },
            grid: { display: false },
          },
        },
      },
    });
  }
});
