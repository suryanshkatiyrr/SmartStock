document.addEventListener("DOMContentLoaded", () => {
  const cfg = window.POS_CONFIG || {
    submitUrl: "/sales/new",
    barcodeUrl: "/products/api/barcode",
    currency: "$",
    taxRate: 0,
  };
  const currency = cfg.currency;

  const cart = new Map();
  let activeCategory = "all";

  const searchInput = document.getElementById("posSearchInput");
  const barcodeInput = document.getElementById("posBarcodeInput");
  const productTiles = document.querySelectorAll(".pos-product-tile");
  const cartBody = document.getElementById("posCartBody");
  const clearBtn = document.getElementById("clearCartBtn");
  const completeBtn = document.getElementById("completeSaleBtn");
  const errorAlert = document.getElementById("posErrorAlert");

  const discountTypeEl = document.getElementById("posDiscountType");
  const discountValEl = document.getElementById("posDiscountValue");
  const taxRateEl = document.getElementById("posTaxRate");
  const taxRateLabelEl = document.getElementById("posTaxRateLabel");
  const customerEl = document.getElementById("posCustomer");
  const paymentEl = document.getElementById("posPaymentMethod");
  const splitPanel = document.getElementById("posSplitPanel");
  const splitDueHint = document.getElementById("posSplitDueHint");
  const notesEl = document.getElementById("posNotes");

  const subtotalEl = document.getElementById("posSubtotal");
  const discountDispEl = document.getElementById("posDiscountDisplay");
  const taxDispEl = document.getElementById("posTaxDisplay");
  const totalEl = document.getElementById("posGrandTotal");

  let currentGrandTotal = 0;

  function showError(msg) {
    if (!errorAlert) return;
    errorAlert.textContent = msg;
    errorAlert.classList.remove("d-none");
  }

  function hideError() {
    if (!errorAlert) return;
    errorAlert.classList.add("d-none");
    errorAlert.textContent = "";
  }

  function formatMoney(num) {
    return `${currency}${Number(num).toFixed(2)}`;
  }

  function applyProductFilters() {
    const term = (searchInput?.value || "").trim().toLowerCase();
    document.querySelectorAll(".pos-item-col").forEach((col) => {
      const hay = col.getAttribute("data-search") || "";
      const cat = col.getAttribute("data-category") || "";
      const matchesSearch = hay.includes(term);
      const matchesCat = activeCategory === "all" || cat === activeCategory;
      col.style.display = matchesSearch && matchesCat ? "" : "none";
    });
  }

  function updateSplitHint() {
    if (!splitDueHint || !splitPanel || splitPanel.classList.contains("d-none")) return;
    let paid = 0;
    document.querySelectorAll(".split-amt").forEach((inp) => {
      paid += Math.max(0, parseFloat(inp.value || "0") || 0);
    });
    const due = Math.max(0, currentGrandTotal - paid);
    splitDueHint.textContent = `Paid: ${formatMoney(paid)} · Due (Udhaar): ${formatMoney(due)}`;
  }

  function updateTotals() {
    let subtotal = 0;
    cart.forEach((item) => {
      subtotal += item.price * item.quantity;
    });

    const dType = discountTypeEl.value;
    let dVal = Math.max(0, parseFloat(discountValEl.value || "0") || 0);
    let discountAmt = 0;

    if (dType === "percent") {
      if (dVal > 100) dVal = 100;
      discountAmt = subtotal * (dVal / 100);
    } else {
      discountAmt = Math.min(dVal, subtotal);
    }

    let rate = taxRateEl ? parseFloat(taxRateEl.value || "0") : Number(cfg.taxRate || 0);
    if (isNaN(rate) || rate < 0) rate = 0;
    if (rate > 100) rate = 100;
    if (taxRateLabelEl) taxRateLabelEl.textContent = rate.toFixed(2);

    const taxable = Math.max(0, subtotal - discountAmt);
    const taxAmt = taxable * (rate / 100);
    currentGrandTotal = taxable + taxAmt;

    subtotalEl.textContent = formatMoney(subtotal);
    discountDispEl.textContent = `-${formatMoney(discountAmt)}`;
    taxDispEl.textContent = formatMoney(taxAmt);
    totalEl.textContent = formatMoney(currentGrandTotal);
    updateSplitHint();
  }

  function renderCart() {
    if (cart.size === 0) {
      cartBody.innerHTML = `
        <tr id="posEmptyRow">
          <td colspan="4" class="text-center text-muted py-4 small">
            <i class="bi bi-cart3 fs-4 d-block mb-1 opacity-50"></i>
            No items selected yet. Click a product on the left or scan a barcode.
          </td>
        </tr>`;
      updateTotals();
      return;
    }

    let html = "";
    cart.forEach((item) => {
      const lineTotal = item.price * item.quantity;
      html += `
        <tr data-cart-id="${item.id}">
          <td>
            <div class="fw-semibold small">${item.name}</div>
            <div class="text-muted tabular-nums" style="font-size: 0.72rem;">${item.sku} &middot; ${formatMoney(item.price)} / ${item.unit || "pc"}</div>
          </td>
          <td>
            <div class="input-group input-group-sm">
              <button type="button" class="btn btn-outline-secondary qty-dec" data-id="${item.id}">-</button>
              <input type="number" class="form-control text-center qty-input px-1 tabular-nums"
                     value="${item.quantity}" min="1" max="${item.stock}" data-id="${item.id}">
              <button type="button" class="btn btn-outline-secondary qty-inc" data-id="${item.id}">+</button>
            </div>
          </td>
          <td class="text-end fw-semibold small tabular-nums">${formatMoney(lineTotal)}</td>
          <td class="text-end">
            <button type="button" class="btn btn-sm text-danger p-0 remove-item" data-id="${item.id}" title="Remove">
              <i class="bi bi-x-lg"></i>
            </button>
          </td>
        </tr>`;
    });
    cartBody.innerHTML = html;
    updateTotals();
  }

  function addProductToCart(prod) {
    if (!prod || Number(prod.quantity || prod.stock) <= 0) {
      showError(`Product '${prod?.name || "Item"}' is out of stock.`);
      return;
    }
    const id = Number(prod.id);
    const stock = Number(prod.stock !== undefined ? prod.stock : prod.quantity);
    const existing = cart.get(id);

    if (existing) {
      if (existing.quantity >= stock) {
        showError(`Cannot exceed available stock (${stock}) for ${existing.name}.`);
        return;
      }
      existing.quantity += 1;
    } else {
      cart.set(id, {
        id,
        sku: prod.sku,
        name: prod.name,
        unit: prod.unit || "piece",
        price: Number(prod.price),
        stock,
        quantity: 1,
      });
    }
    hideError();
    renderCart();
  }

  document.querySelectorAll("[data-cat-filter]").forEach((pill) => {
    pill.addEventListener("click", () => {
      document.querySelectorAll("[data-cat-filter]").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      activeCategory = pill.getAttribute("data-cat-filter") || "all";
      applyProductFilters();
    });
  });

  document.querySelectorAll("[data-payment]").forEach((chip) => {
    chip.addEventListener("click", () => {
      document.querySelectorAll("[data-payment]").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      const val = chip.getAttribute("data-payment");
      if (paymentEl) paymentEl.value = val;
      if (splitPanel) {
        if (val === "Split Payment") {
          splitPanel.classList.remove("d-none");
          updateSplitHint();
        } else {
          splitPanel.classList.add("d-none");
        }
      }
    });
  });

  document.querySelectorAll(".split-amt").forEach((inp) => {
    inp.addEventListener("input", updateSplitHint);
  });

  if (searchInput) {
    searchInput.addEventListener("input", applyProductFilters);
  }

  if (barcodeInput) {
    barcodeInput.addEventListener("keydown", async (e) => {
      if (e.key !== "Enter") return;
      e.preventDefault();
      const code = barcodeInput.value.trim();
      if (!code) return;
      try {
        const resp = await fetch(`${cfg.barcodeUrl}?code=${encodeURIComponent(code)}`);
        const data = await resp.json();
        if (!resp.ok || !data.found) {
          showError(data.error || `No active product matches '${code}'.`);
          return;
        }
        addProductToCart(data.product);
        barcodeInput.value = "";
      } catch (err) {
        showError("Unable to look up barcode.");
      }
    });
  }

  document.addEventListener("keydown", (e) => {
    if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) return;
    if (e.key === "/" && searchInput) {
      e.preventDefault();
      searchInput.focus();
    } else if ((e.key === "b" || e.key === "B") && barcodeInput) {
      e.preventDefault();
      barcodeInput.focus();
    }
  });

  productTiles.forEach((tile) => {
    tile.addEventListener("click", () => {
      if (tile.classList.contains("disabled")) return;
      addProductToCart({
        id: Number(tile.dataset.id),
        sku: tile.dataset.sku,
        name: tile.dataset.name,
        unit: tile.dataset.unit || "piece",
        price: Number(tile.dataset.price),
        stock: Number(tile.dataset.stock),
      });
    });
  });

  cartBody.addEventListener("click", (e) => {
    const decBtn = e.target.closest(".qty-dec");
    const incBtn = e.target.closest(".qty-inc");
    const remBtn = e.target.closest(".remove-item");

    if (decBtn) {
      const item = cart.get(Number(decBtn.dataset.id));
      if (item) {
        if (item.quantity > 1) item.quantity -= 1;
        else cart.delete(item.id);
        renderCart();
      }
    } else if (incBtn) {
      const item = cart.get(Number(incBtn.dataset.id));
      if (item) {
        if (item.quantity < item.stock) {
          item.quantity += 1;
          hideError();
        } else {
          showError(`Maximum available stock reached for ${item.name} (${item.stock}).`);
        }
        renderCart();
      }
    } else if (remBtn) {
      cart.delete(Number(remBtn.dataset.id));
      renderCart();
    }
  });

  cartBody.addEventListener("change", (e) => {
    const input = e.target.closest(".qty-input");
    if (!input) return;
    const id = Number(input.dataset.id);
    const item = cart.get(id);
    if (!item) return;

    let val = parseInt(input.value, 10);
    if (isNaN(val) || val < 1) val = 1;
    if (val > item.stock) {
      val = item.stock;
      showError(`Adjusted ${item.name} quantity to available stock (${item.stock}).`);
    } else {
      hideError();
    }
    item.quantity = val;
    renderCart();
  });

  discountTypeEl.addEventListener("change", updateTotals);
  discountValEl.addEventListener("input", updateTotals);
  if (taxRateEl) taxRateEl.addEventListener("input", updateTotals);

  clearBtn.addEventListener("click", () => {
    cart.clear();
    discountValEl.value = "0";
    document.querySelectorAll(".split-amt").forEach((inp) => {
      inp.value = "0";
    });
    hideError();
    renderCart();
  });

  completeBtn.addEventListener("click", async () => {
    hideError();
    if (cart.size === 0) {
      showError("Please add at least one product before completing the sale.");
      return;
    }

    const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "";
    const chosenMethod = paymentEl.value;
    let payments = null;
    if (chosenMethod === "Split Payment") {
      payments = [];
      document.querySelectorAll(".split-amt").forEach((inp) => {
        const amt = parseFloat(inp.value || "0") || 0;
        if (amt > 0) {
          payments.push({ method: inp.dataset.method, amount: amt.toFixed(2) });
        }
      });
    }

    const payload = {
      items: Array.from(cart.values()).map((i) => ({ product_id: i.id, quantity: i.quantity })),
      customer_id: customerEl.value || null,
      discount_type: discountTypeEl.value,
      discount_value: discountValEl.value || "0",
      tax_rate: taxRateEl ? taxRateEl.value : cfg.taxRate,
      payment_method: chosenMethod,
      payments,
      notes: notesEl.value.trim(),
    };

    completeBtn.disabled = true;
    completeBtn.innerHTML = `<span class="spinner-border spinner-border-sm me-2"></span>Processing...`;

    try {
      const resp = await fetch(cfg.submitUrl, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrfToken,
        },
        body: JSON.stringify(payload),
      });
      const data = await resp.json();
      if (!resp.ok || !data.success) {
        showError(data.error || "Unable to complete sale.");
        completeBtn.disabled = false;
        completeBtn.innerHTML = `<i class="bi bi-check2-circle me-1"></i>Complete Sale &amp; Generate Invoice`;
        return;
      }
      window.location.href = data.redirect_url;
    } catch (err) {
      showError("Network error while saving sale. Please try again.");
      completeBtn.disabled = false;
      completeBtn.innerHTML = `<i class="bi bi-check2-circle me-1"></i>Complete Sale &amp; Generate Invoice`;
    }
  });
});
