document.addEventListener("DOMContentLoaded", () => {
  const periodSelect = document.getElementById("reportPeriodSelect");
  const customGroups = document.querySelectorAll(".custom-date-group");

  if (periodSelect) {
    periodSelect.addEventListener("change", () => {
      const isCustom = periodSelect.value === "custom";
      customGroups.forEach((el) => el.classList.toggle("d-none", !isCustom));
    });
  }

  const data = window.REPORT_DATA;
  if (!data || typeof Chart === "undefined") return;
  const currency = data.currency || "$";

  Chart.defaults.font.family = '"Plus Jakarta Sans", "Inter", system-ui, sans-serif';
  Chart.defaults.color = "#64748b";

  const sharedTooltip = {
    backgroundColor: "#0f172a",
    titleColor: "#f8fafc",
    bodyColor: "#e2e8f0",
    padding: 10,
    cornerRadius: 8,
  };

  const trendCtx = document.getElementById("reportTrendChart");
  if (trendCtx) {
    new Chart(trendCtx.getContext("2d"), {
      type: "bar",
      data: {
        labels: data.trendLabels.length ? data.trendLabels : ["No Sales"],
        datasets: [
          {
            label: "Revenue",
            data: data.trendValues.length ? data.trendValues : [0],
            backgroundColor: "#2563eb",
            hoverBackgroundColor: "#1d4ed8",
            borderRadius: 6,
            borderSkipped: false,
            maxBarThickness: 36,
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
            displayColors: false,
            callbacks: {
              label: (item) => `${currency}${Number(item.raw).toFixed(2)}`,
            },
          },
        },
        scales: {
          y: {
            beginAtZero: true,
            border: { display: false },
            grid: { color: "#f1f5f9" },
            ticks: { callback: (v) => `${currency}${v}` },
          },
          x: {
            border: { display: false },
            grid: { display: false },
          },
        },
      },
    });
  }

  const catCtx = document.getElementById("categoryValuationChart");
  if (catCtx) {
    const labels = data.categories.map((c) => c.name);
    const values = data.categories.map((c) => c.cost_value);
    const colors = data.categories.map((c) => c.color || "#2563eb");

    new Chart(catCtx.getContext("2d"), {
      type: "doughnut",
      data: {
        labels: labels.length ? labels : ["No Categories"],
        datasets: [
          {
            data: values.length ? values : [1],
            backgroundColor: colors.length ? colors : ["#cbd5e1"],
            borderWidth: 2,
            borderColor: "#ffffff",
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        cutout: "64%",
        plugins: {
          legend: { position: "bottom", labels: { boxWidth: 11, padding: 14, usePointStyle: true } },
          tooltip: {
            ...sharedTooltip,
            callbacks: {
              label: (item) => `${item.label}: ${currency}${Number(item.raw).toFixed(2)}`,
            },
          },
        },
      },
    });
  }
});
