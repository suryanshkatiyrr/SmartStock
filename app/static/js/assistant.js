(function () {
  "use strict";

  const root = document.getElementById("assistantApp");
  if (!root) return;

  const csrfToken =
    (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  const chatUrl = root.dataset.chatUrl;
  const conversationsUrl = root.dataset.conversationsUrl;

  let activeConversationId = Number(root.dataset.activeConversationId || 0);
  let busy = false;

  const sidebar = document.getElementById("assistantSidebar");
  const threadsToggleBtn = document.getElementById("assistantThreadsToggleBtn");
  const sidebarCloseBtn = document.getElementById("assistantSidebarClose");
  const conversationListEl = document.getElementById("conversationList");
  const activeTitleEl = document.getElementById("activeConversationTitle");
  const msgCountEl = document.getElementById("conversationMsgCount");
  const messagesEl = document.getElementById("assistantMessages");
  const loadingEl = document.getElementById("assistantLoading");
  const errorBoxEl = document.getElementById("assistantErrorBox");
  const formEl = document.getElementById("assistantForm");
  const inputEl = document.getElementById("assistantInput");
  const sendBtn = document.getElementById("assistantSendBtn");
  const newBtn = document.getElementById("newConversationBtn");
  const clearBtn = document.getElementById("clearConversationBtn");
  const providerBanner = document.getElementById("providerStatusBanner");
  const providerHeading = document.getElementById("providerStatusHeading");
  const providerText = document.getElementById("providerStatusText");

  function showError(msg) {
    if (!errorBoxEl) return;
    if (!msg) {
      errorBoxEl.textContent = "";
      errorBoxEl.classList.add("d-none");
      return;
    }
    errorBoxEl.textContent = msg;
    errorBoxEl.classList.remove("d-none");
  }

  function setBusy(state) {
    busy = state;
    if (loadingEl) loadingEl.classList.toggle("d-none", !state);
    if (sendBtn) sendBtn.disabled = state;
    if (inputEl) inputEl.disabled = state;
    if (newBtn) newBtn.disabled = state;
    if (clearBtn) clearBtn.disabled = state;
  }

  function scrollToBottom() {
    if (messagesEl) {
      messagesEl.scrollTop = messagesEl.scrollHeight;
    }
  }

  function renderEmptyState() {
    const wrap = document.createElement("div");
    wrap.className = "assistant-empty-state";
    wrap.id = "assistantEmptyState";

    const icon = document.createElement("div");
    icon.className = "assistant-empty-icon";
    icon.innerHTML = '<i class="bi bi-chat-square-quote"></i>';

    const title = document.createElement("h5");
    title.className = "fw-bold text-dark mb-1";
    title.textContent = "Ask SmartStock About Your Business";

    const desc = document.createElement("p");
    desc.className = "text-muted small mb-0";
    desc.textContent =
      "Inspect monthly sales, compare this month vs. last month, check low stock or reorder suggestions, or review gross profit, expenses, customer Udhaar, and supplier payables.";

    wrap.appendChild(icon);
    wrap.appendChild(title);
    wrap.appendChild(desc);
    return wrap;
  }

  function buildMessageNode(msg) {
    const row = document.createElement("div");
    row.className = `assistant-msg assistant-msg-${msg.role === "user" ? "user" : "assistant"}`;

    const bubble = document.createElement("div");
    bubble.className = "assistant-bubble";

    const textDiv = document.createElement("div");
    textDiv.className = "assistant-bubble-text";
    textDiv.textContent = msg.content || "";
    bubble.appendChild(textDiv);

    if (msg.role === "assistant" && Array.isArray(msg.basis) && msg.basis.length > 0) {
      const basisRow = document.createElement("div");
      basisRow.className = "assistant-basis-row";
      msg.basis.forEach((item) => {
        const chip = document.createElement("span");
        chip.className = "assistant-basis-chip";
        const strong = document.createElement("strong");
        strong.textContent = `${item.label}: `;
        chip.appendChild(strong);
        chip.appendChild(document.createTextNode(String(item.value || "")));
        basisRow.appendChild(chip);
      });
      bubble.appendChild(basisRow);
    }

    const meta = document.createElement("div");
    meta.className = "assistant-bubble-meta";
    const author = msg.role === "user" ? "You" : "SmartStock Assistant";
    const parts = [author, msg.created_at || ""];
    if (msg.role === "assistant" && msg.provider_used) {
      parts.push(msg.provider_used);
    }
    meta.textContent = parts.filter(Boolean).join(" · ");
    bubble.appendChild(meta);

    row.appendChild(bubble);
    return row;
  }

  function renderMessages(messages, meta) {
    if (!messagesEl) return;
    messagesEl.innerHTML = "";
    if (!messages || messages.length === 0) {
      messagesEl.appendChild(renderEmptyState());
    } else {
      messages.forEach((m) => messagesEl.appendChild(buildMessageNode(m)));
    }
    if (meta) {
      if (activeTitleEl && meta.title) activeTitleEl.textContent = meta.title;
      if (msgCountEl && typeof meta.total_messages === "number") {
        const n = meta.total_messages;
        msgCountEl.textContent = `${n} message${n === 1 ? "" : "s"}`;
      }
    }
    scrollToBottom();
  }

  async function refreshConversationList() {
    const resp = await fetch(conversationsUrl, { headers: { Accept: "application/json" } });
    const data = await resp.json();
    if (!resp.ok || !data.success) return;
    if (!conversationListEl) return;
    conversationListEl.innerHTML = "";
    data.conversations.forEach((c) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `assistant-thread-item${c.id === activeConversationId ? " active" : ""}`;
      btn.dataset.conversationId = String(c.id);

      const t = document.createElement("span");
      t.className = "assistant-thread-title text-truncate";
      t.textContent = c.title || "New Business Chat";

      const m = document.createElement("span");
      m.className = "assistant-thread-meta";
      m.textContent = `${c.message_count} msg${c.message_count === 1 ? "" : "s"}`;

      btn.appendChild(t);
      btn.appendChild(m);
      conversationListEl.appendChild(btn);
    });
  }

  async function loadConversation(convId) {
    showError("");
    setBusy(true);
    try {
      const resp = await fetch(`${conversationsUrl}/${convId}`, {
        headers: { Accept: "application/json" },
      });
      const data = await resp.json();
      if (!resp.ok || !data.success) {
        showError(data.error || "Unable to load conversation.");
        return;
      }
      activeConversationId = data.conversation.id;
      root.dataset.activeConversationId = String(activeConversationId);
      renderMessages(data.messages, data.conversation);
      await refreshConversationList();
      if (sidebar) sidebar.classList.remove("open");
    } catch (_err) {
      showError("Network error while loading conversation history.");
    } finally {
      setBusy(false);
    }
  }

  async function sendQuestion(questionText) {
    const trimmed = (questionText || "").trim();
    if (!trimmed) {
      showError("Please enter a business question.");
      return;
    }
    if (busy) return;

    showError("");
    setBusy(true);

    try {
      const resp = await fetch(chatUrl, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrfToken,
          Accept: "application/json",
        },
        body: JSON.stringify({
          conversation_id: activeConversationId,
          message: trimmed,
        }),
      });
      const data = await resp.json();
      if (!resp.ok || !data.success) {
        showError(data.error || "Unable to process your question.");
        return;
      }

      const emptyEl = document.getElementById("assistantEmptyState");
      if (emptyEl) emptyEl.remove();

      activeConversationId = data.conversation.id;
      root.dataset.activeConversationId = String(activeConversationId);
      if (activeTitleEl) activeTitleEl.textContent = data.conversation.title;

      messagesEl.appendChild(buildMessageNode(data.user_message));
      messagesEl.appendChild(buildMessageNode(data.assistant_message));
      scrollToBottom();

      if (msgCountEl) {
        const currentCount = messagesEl.querySelectorAll(".assistant-msg").length;
        msgCountEl.textContent = `${currentCount} message${currentCount === 1 ? "" : "s"}`;
      }

      if (data.provider_notice && providerBanner && providerHeading && providerText) {
        providerHeading.textContent =
          data.provider_status && data.provider_status.configured
            ? "Provider Fallback Notice: "
            : "Built-In Verified Analytics Mode: ";
        providerText.textContent = data.provider_notice;
      }

      if (inputEl) inputEl.value = "";
      await refreshConversationList();
    } catch (_err) {
      showError("Network error communicating with SmartStock Assistant.");
    } finally {
      setBusy(false);
      if (inputEl) inputEl.focus();
    }
  }

  if (formEl) {
    formEl.addEventListener("submit", function (e) {
      e.preventDefault();
      sendQuestion(inputEl ? inputEl.value : "");
    });
  }

  document.querySelectorAll(".assistant-suggestion-chip").forEach((chip) => {
    chip.addEventListener("click", function () {
      const prompt = chip.dataset.prompt || chip.textContent || "";
      if (inputEl) inputEl.value = prompt;
      sendQuestion(prompt);
    });
  });

  if (conversationListEl) {
    conversationListEl.addEventListener("click", function (e) {
      const btn = e.target.closest(".assistant-thread-item");
      if (!btn || busy) return;
      const cid = Number(btn.dataset.conversationId || 0);
      if (cid) loadConversation(cid);
    });
  }

  if (newBtn) {
    newBtn.addEventListener("click", async function () {
      if (busy) return;
      showError("");
      setBusy(true);
      try {
        const resp = await fetch(conversationsUrl, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": csrfToken,
            Accept: "application/json",
          },
          body: JSON.stringify({ title: "New Business Chat" }),
        });
        const data = await resp.json();
        if (!resp.ok || !data.success) {
          showError(data.error || "Failed to create a new conversation.");
          return;
        }
        activeConversationId = data.conversation.id;
        root.dataset.activeConversationId = String(activeConversationId);
        renderMessages([], { title: data.conversation.title, total_messages: 0 });
        await refreshConversationList();
      } catch (_err) {
        showError("Network error while creating a new conversation.");
      } finally {
        setBusy(false);
      }
    });
  }

  if (clearBtn) {
    clearBtn.addEventListener("click", async function () {
      if (busy || !activeConversationId) return;
      if (!window.confirm("Clear all messages in the current conversation?")) return;
      showError("");
      setBusy(true);
      try {
        const resp = await fetch(`${conversationsUrl}/${activeConversationId}/clear`, {
          method: "POST",
          headers: {
            "X-CSRFToken": csrfToken,
            Accept: "application/json",
          },
        });
        const data = await resp.json();
        if (!resp.ok || !data.success) {
          showError(data.error || "Unable to clear conversation.");
          return;
        }
        renderMessages([], data.conversation);
        await refreshConversationList();
      } catch (_err) {
        showError("Network error while clearing conversation.");
      } finally {
        setBusy(false);
      }
    });
  }

  if (threadsToggleBtn && sidebar) {
    threadsToggleBtn.addEventListener("click", function () {
      sidebar.classList.add("open");
    });
  }
  if (sidebarCloseBtn && sidebar) {
    sidebarCloseBtn.addEventListener("click", function () {
      sidebar.classList.remove("open");
    });
  }

  scrollToBottom();
})();
