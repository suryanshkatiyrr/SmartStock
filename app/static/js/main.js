document.addEventListener("DOMContentLoaded", () => {
  // Mobile sidebar toggle
  const sidebar = document.getElementById("appSidebar");
  const backdrop = document.getElementById("sidebarBackdrop");
  const toggleBtn = document.getElementById("sidebarToggleBtn");

  function closeSidebar() {
    if (sidebar) sidebar.classList.remove("open");
    if (backdrop) backdrop.classList.remove("show");
  }

  if (toggleBtn && sidebar) {
    toggleBtn.addEventListener("click", () => {
      sidebar.classList.toggle("open");
      if (backdrop) backdrop.classList.toggle("show");
    });
  }

  if (backdrop) {
    backdrop.addEventListener("click", closeSidebar);
  }

  // Register PWA Service Worker
  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {
        // Ignore registration errors in unsupported contexts
      });
    });
  }

  // PWA Install Prompt Handling
  let deferredInstallPrompt = null;
  const installBtn = document.getElementById("pwaInstallBtn");
  const isStandalone =
    window.matchMedia("(display-mode: standalone)").matches ||
    window.navigator.standalone === true;

  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();
    deferredInstallPrompt = e;
    if (installBtn && !isStandalone) {
      installBtn.classList.remove("d-none");
      installBtn.classList.add("d-inline-flex");
    }
  });

  if (installBtn) {
    installBtn.addEventListener("click", async () => {
      if (!deferredInstallPrompt) return;
      deferredInstallPrompt.prompt();
      await deferredInstallPrompt.userChoice;
      deferredInstallPrompt = null;
      installBtn.classList.add("d-none");
      installBtn.classList.remove("d-inline-flex");
    });
  }

  window.addEventListener("appinstalled", () => {
    deferredInstallPrompt = null;
    if (installBtn) {
      installBtn.classList.add("d-none");
      installBtn.classList.remove("d-inline-flex");
    }
  });

  // Initialize Bootstrap Tooltips
  if (typeof bootstrap !== "undefined") {
    document.querySelectorAll('[data-bs-toggle="tooltip"]').forEach((el) => {
      new bootstrap.Tooltip(el);
    });
  }

  // Reusable Delete Confirmation Modal
  const deleteModalEl = document.getElementById("confirmDeleteModal");
  if (deleteModalEl && typeof bootstrap !== "undefined") {
    const deleteModal = new bootstrap.Modal(deleteModalEl);
    const deleteForm = document.getElementById("confirmDeleteForm");
    const deleteMessage = document.getElementById("confirmDeleteMessage");

    document.querySelectorAll("[data-delete-url]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const url = btn.getAttribute("data-delete-url");
        const itemName = btn.getAttribute("data-delete-name") || "this record";
        if (deleteForm) deleteForm.setAttribute("action", url);
        if (deleteMessage) {
          deleteMessage.innerHTML = `Are you sure you want to permanently delete <strong>${escapeHtml(itemName)}</strong>? This action cannot be undone.`;
        }
        deleteModal.show();
      });
    });
  }

  // Password visibility toggles (for auth & settings pages)
  document.querySelectorAll("[data-toggle-password]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const targetId = btn.getAttribute("data-toggle-password");
      const input = document.getElementById(targetId);
      const icon = btn.querySelector("i");
      if (!input) return;
      const isHidden = input.type === "password";
      input.type = isHidden ? "text" : "password";
      if (icon) {
        icon.classList.toggle("bi-eye", !isHidden);
        icon.classList.toggle("bi-eye-slash", isHidden);
      }
    });
  });

  // Auto-dismiss non-danger flash alerts after 5.5 seconds
  setTimeout(() => {
    document.querySelectorAll(".alert.alert-dismissible:not(.alert-danger)").forEach((el) => {
      if (typeof bootstrap !== "undefined") {
        bootstrap.Alert.getOrCreateInstance(el).close();
      }
    });
  }, 5500);

  function escapeHtml(str) {
    const div = document.createElement("div");
    div.textContent = str;
    return div.innerHTML;
  }
});
