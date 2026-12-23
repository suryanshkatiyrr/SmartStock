(function () {
  "use strict";

  const root = document.getElementById("ssChatRoot");
  if (!root) return;

  const csrfToken =
    (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  const bootstrapUrl = root.dataset.bootstrapUrl;
  const chatUrl = root.dataset.chatUrl;
  const prefsUrl = root.dataset.preferencesUrl;
  const conversationsUrl = root.dataset.conversationsUrl;

  const launcherBtn = document.getElementById("ssChatLauncher");
  const launcherTextEl = document.getElementById("ssChatLauncherText");
  const widgetEl = document.getElementById("ssChatWidget");
  const headerEl = document.getElementById("ssChatHeader");
  const subtitleEl = document.getElementById("ssChatSubtitle");
  const langSelectEl = document.getElementById("ssChatLanguage");
  const globalLangSelectEl = document.getElementById("ssGlobalLangSelect");
  const clearBtn = document.getElementById("ssChatClearBtn");
  const minBtn = document.getElementById("ssChatMinimizeBtn");
  const maxBtn = document.getElementById("ssChatMaximizeBtn");
  const closeBtn = document.getElementById("ssChatCloseBtn");
  const statusBannerEl = document.getElementById("ssChatStatusBanner");
  const suggestionsLabelEl = document.getElementById("ssChatSuggestionsLabel");
  const suggestionsListEl = document.getElementById("ssChatSuggestions");
  const errorBoxEl = document.getElementById("ssChatErrorBox");
  const messagesEl = document.getElementById("ssChatMessages");
  const loadingEl = document.getElementById("ssChatLoading");
  const loadingTextEl = document.getElementById("ssChatLoadingText");
  const formEl = document.getElementById("ssChatForm");
  const inputEl = document.getElementById("ssChatInput");
  const sendBtn = document.getElementById("ssChatSendBtn");
  const sendTextEl = document.getElementById("ssChatSendText");

  const UI_COPY = {
    en: {
      launcher: "AI Assistant",
      subtitle: "Live business insights",
      clearTitle: "Clear conversation",
      minimizeTitle: "Minimize",
      restoreTitle: "Restore",
      maximizeTitle: "Maximize",
      restoreSizeTitle: "Restore size",
      closeTitle: "Close",
      tryAsking: "Try asking:",
      placeholder: "Ask about sales, stock, or profit...",
      send: "Send",
      loading: "Analyzing your business records...",
      emptyTitle: "Ask SmartStock AI Assistant",
      emptyDesc:
        "Check monthly sales, low stock, top-selling products, or gross profit directly from your live data.",
      confirmClear: "Clear all messages in this conversation?",
      youLabel: "You",
      botLabel: "SmartStock AI",
      emptyPromptError: "Please enter a question.",
      networkError: "Unable to reach SmartStock AI Assistant. Please try again.",
      suggestions: [
        "What are my total sales this month?",
        "Which products need restocking?",
        "Show my best-selling products.",
        "What is my estimated gross profit?",
      ],
    },
    hi: {
      launcher: "AI सहायक",
      subtitle: "लाइव व्यवसाय विश्लेषण",
      clearTitle: "चैट साफ़ करें",
      minimizeTitle: "छोटा करें",
      restoreTitle: "वापस खोलें",
      maximizeTitle: "बड़ा करें",
      restoreSizeTitle: "सामान्य आकार",
      closeTitle: "बंद करें",
      tryAsking: "ये सवाल पूछें:",
      placeholder: "बिक्री, स्टॉक या लाभ के बारे में पूछें...",
      send: "भेजें",
      loading: "आपके व्यवसाय डेटा का विश्लेषण हो रहा है...",
      emptyTitle: "SmartStock AI Assistant से पूछें",
      emptyDesc:
        "अपने लाइव डेटा से मासिक बिक्री, कम स्टॉक, शीर्ष उत्पाद और सकल लाभ की जानकारी तुरंत प्राप्त करें।",
      confirmClear: "क्या आप इस बातचीत के सभी संदेश साफ़ करना चाहते हैं?",
      youLabel: "आप",
      botLabel: "SmartStock AI",
      emptyPromptError: "कृपया कोई प्रश्न लिखें।",
      networkError: "SmartStock AI Assistant से संपर्क नहीं हो सका। कृपया पुनः प्रयास करें।",
      suggestions: [
        "इस महीने मेरी कुल बिक्री कितनी है?",
        "किन उत्पादों का स्टॉक कम है?",
        "सबसे ज्यादा बिकने वाले उत्पाद कौन से हैं?",
        "मेरा अनुमानित सकल लाभ कितना है?",
      ],
    },
  };

  let activeLang = root.dataset.defaultLang || "en";
  let conversationId = null;
  let bootstrapped = false;
  let busy = false;
  let isOpen = false;
  let isMinimized = false;
  let isMaximized = false;
  let cachedMessages = [];
  let widgetCopyByLang = Object.assign({}, UI_COPY);
  let suggestionsByLang = {
    en: UI_COPY.en.suggestions,
    hi: UI_COPY.hi.suggestions,
  };

  function getCopy() {
    return widgetCopyByLang[activeLang] || widgetCopyByLang.en || UI_COPY.en;
  }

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
    if (clearBtn) clearBtn.disabled = state;
    if (langSelectEl) langSelectEl.disabled = state;
  }

  function scrollToBottom() {
    if (messagesEl) {
      messagesEl.scrollTop = messagesEl.scrollHeight;
    }
  }

  function renderSuggestions() {
    if (!suggestionsListEl) return;
    suggestionsListEl.innerHTML = "";
    const prompts = suggestionsByLang[activeLang] || getCopy().suggestions;
    prompts.forEach((q) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "ss-chat-chip";
      btn.dataset.prompt = q;
      btn.textContent = q;
      btn.addEventListener("click", function () {
        if (busy) return;
        if (inputEl) inputEl.value = q;
        sendQuestion(q);
      });
      suggestionsListEl.appendChild(btn);
    });
  }

  function renderEmptyState() {
    if (!messagesEl) return;
    messagesEl.innerHTML = "";
    const copy = getCopy();
    const wrap = document.createElement("div");
    wrap.className = "ss-chat-empty";
    wrap.id = "ssChatEmptyState";

    const icon = document.createElement("div");
    icon.className = "ss-chat-empty-icon";
    icon.innerHTML = '<i class="bi bi-chat-square-dots"></i>';

    const title = document.createElement("div");
    title.className = "fw-bold text-dark small mb-1";
    title.textContent = copy.emptyTitle;

    const desc = document.createElement("div");
    desc.className = "text-muted";
    desc.style.fontSize = "0.78rem";
    desc.textContent = copy.emptyDesc;

    wrap.appendChild(icon);
    wrap.appendChild(title);
    wrap.appendChild(desc);
    messagesEl.appendChild(wrap);
  }

  function buildMessageNode(msg) {
    const copy = getCopy();
    const isUser = msg.role === "user";
    const row = document.createElement("div");
    row.className = `ss-chat-msg ${isUser ? "ss-chat-msg-user" : "ss-chat-msg-bot"}`;

    const bubble = document.createElement("div");
    bubble.className = "ss-chat-bubble";

    const textDiv = document.createElement("div");
    textDiv.className = "ss-chat-bubble-text";
    textDiv.textContent = msg.content || "";
    bubble.appendChild(textDiv);

    if (!isUser && Array.isArray(msg.basis) && msg.basis.length > 0) {
      const basisRow = document.createElement("div");
      basisRow.className = "ss-chat-basis";
      msg.basis.forEach((item) => {
        const chip = document.createElement("span");
        chip.className = "ss-chat-basis-chip";
        const strong = document.createElement("strong");
        strong.textContent = `${item.label}: `;
        chip.appendChild(strong);
        chip.appendChild(document.createTextNode(String(item.value || "")));
        basisRow.appendChild(chip);
      });
      bubble.appendChild(basisRow);
    }

    const meta = document.createElement("div");
    meta.className = "ss-chat-bubble-meta";
    const author = isUser ? copy.youLabel : copy.botLabel;
    meta.textContent = [author, msg.created_at || ""].filter(Boolean).join(" · ");
    bubble.appendChild(meta);

    row.appendChild(bubble);
    return row;
  }

  function renderMessages(messages) {
    cachedMessages = Array.isArray(messages) ? messages : [];
    if (!messagesEl) return;
    messagesEl.innerHTML = "";
    if (cachedMessages.length === 0) {
      renderEmptyState();
    } else {
      cachedMessages.forEach((m) => messagesEl.appendChild(buildMessageNode(m)));
    }
    scrollToBottom();
  }

  function applyLocalization() {
    const copy = getCopy();
    if (launcherTextEl) launcherTextEl.textContent = copy.launcher;
    if (subtitleEl) subtitleEl.textContent = copy.subtitle;
    if (suggestionsLabelEl) suggestionsLabelEl.textContent = copy.tryAsking;
    if (inputEl) inputEl.placeholder = copy.placeholder;
    if (sendTextEl) sendTextEl.textContent = copy.send;
    if (loadingTextEl) loadingTextEl.textContent = copy.loading;
    if (clearBtn) {
      clearBtn.title = copy.clearTitle;
      clearBtn.setAttribute("aria-label", copy.clearTitle);
    }
    if (minBtn) {
      const mLabel = isMinimized ? copy.restoreTitle : copy.minimizeTitle;
      minBtn.title = mLabel;
      minBtn.setAttribute("aria-label", mLabel);
      const minIcon = minBtn.querySelector("i");
      if (minIcon) {
        minIcon.className = isMinimized ? "bi bi-chevron-up" : "bi bi-dash-lg";
      }
    }
    if (maxBtn) {
      const xLabel = isMaximized ? copy.restoreSizeTitle : copy.maximizeTitle;
      maxBtn.title = xLabel;
      maxBtn.setAttribute("aria-label", xLabel);
      const maxIcon = maxBtn.querySelector("i");
      if (maxIcon) {
        maxIcon.className = isMaximized ? "bi bi-fullscreen-exit" : "bi bi-fullscreen";
      }
    }
    if (closeBtn) {
      closeBtn.title = copy.closeTitle;
      closeBtn.setAttribute("aria-label", copy.closeTitle);
    }
    if (langSelectEl) {
      langSelectEl.value = activeLang;
    }
    if (globalLangSelectEl) {
      globalLangSelectEl.value = activeLang;
    }
    renderSuggestions();
    if (cachedMessages.length === 0) {
      renderEmptyState();
    } else {
      renderMessages(cachedMessages);
    }
  }

  function updateStatusBanner(status, noticeText) {
    if (!statusBannerEl) return;
    const text = noticeText || (status && !status.configured ? status.message : "");
    if (!text) {
      statusBannerEl.textContent = "";
      statusBannerEl.classList.add("d-none");
      return;
    }
    statusBannerEl.textContent = text;
    statusBannerEl.classList.remove("d-none");
  }

  async function bootstrapWidget() {
    if (bootstrapped) return;
    try {
      const resp = await fetch(bootstrapUrl, { headers: { Accept: "application/json" } });
      const data = await resp.json();
      if (!resp.ok || !data.success) {
        showError(data.error || getCopy().networkError);
        return;
      }
      bootstrapped = true;
      conversationId = data.conversation ? data.conversation.id : null;
      if (data.language) {
        activeLang = data.language;
      }
      if (data.widget_copy) {
        widgetCopyByLang = Object.assign({}, UI_COPY, data.widget_copy);
      }
      if (data.suggested_questions) {
        suggestionsByLang = data.suggested_questions;
      }
      applyLocalization();
      updateStatusBanner(data.provider_status, "");
      renderMessages(data.messages || []);
    } catch (_err) {
      showError(getCopy().networkError);
    }
  }

  function saveUiState() {
    try {
      sessionStorage.setItem(
        "ss_chat_ui",
        JSON.stringify({ open: isOpen, minimized: isMinimized, maximized: isMaximized })
      );
    } catch (_e) {}
  }

  function openWidget(minimizedState, maximizedState) {
    isOpen = true;
    isMinimized = Boolean(minimizedState);
    isMaximized = Boolean(maximizedState) && !isMinimized;
    if (widgetEl) {
      widgetEl.classList.add("open");
      widgetEl.classList.toggle("minimized", isMinimized);
      widgetEl.classList.toggle("maximized", isMaximized);
      widgetEl.setAttribute("aria-hidden", "false");
    }
    if (launcherBtn) {
      launcherBtn.classList.add("hidden");
      launcherBtn.setAttribute("aria-expanded", "true");
    }
    applyLocalization();
    saveUiState();
    bootstrapWidget().then(() => {
      if (!isMinimized && inputEl) {
        setTimeout(() => inputEl.focus(), 140);
      }
    });
  }

  function closeWidget() {
    isOpen = false;
    isMinimized = false;
    isMaximized = false;
    if (widgetEl) {
      widgetEl.classList.remove("open", "minimized", "maximized");
      widgetEl.setAttribute("aria-hidden", "true");
    }
    if (launcherBtn) {
      launcherBtn.classList.remove("hidden");
      launcherBtn.setAttribute("aria-expanded", "false");
    }
    saveUiState();
  }

  function toggleMinimize() {
    if (!isOpen) return;
    isMinimized = !isMinimized;
    if (isMinimized) {
      isMaximized = false;
    }
    if (widgetEl) {
      widgetEl.classList.toggle("minimized", isMinimized);
      widgetEl.classList.toggle("maximized", isMaximized);
    }
    applyLocalization();
    saveUiState();
    if (!isMinimized && inputEl) {
      scrollToBottom();
      inputEl.focus();
    }
  }

  function toggleMaximize() {
    if (!isOpen) return;
    if (isMinimized) {
      isMinimized = false;
      isMaximized = true;
    } else {
      isMaximized = !isMaximized;
    }
    if (widgetEl) {
      widgetEl.classList.toggle("minimized", isMinimized);
      widgetEl.classList.toggle("maximized", isMaximized);
    }
    applyLocalization();
    saveUiState();
    if (inputEl) {
      scrollToBottom();
      inputEl.focus();
    }
  }

  async function changeLanguage(nextLang, reloadPage) {
    const clean = (nextLang || "en").trim().toLowerCase() || "en";
    activeLang = clean;
    applyLocalization();
    showError("");

    try {
      const resp = await fetch(prefsUrl, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrfToken,
          Accept: "application/json",
        },
        body: JSON.stringify({ language: clean }),
      });
      const data = await resp.json();
      if (resp.ok && data.success) {
        updateStatusBanner(data.provider_status, "");
        if (reloadPage) {
          window.location.reload();
        }
      }
    } catch (_err) {
      // Keep UI responsive; next chat request will also send language
    }
  }

  async function sendQuestion(rawText) {
    const trimmed = (rawText || "").trim();
    if (!trimmed) {
      showError(getCopy().emptyPromptError);
      return;
    }
    if (busy) return;
    if (!bootstrapped) {
      await bootstrapWidget();
    }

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
          conversation_id: conversationId,
          message: trimmed,
          language: activeLang,
        }),
      });
      const data = await resp.json();
      if (!resp.ok || !data.success) {
        showError(data.error || getCopy().networkError);
        return;
      }

      if (data.conversation && data.conversation.id) {
        conversationId = data.conversation.id;
      }
      const emptyEl = document.getElementById("ssChatEmptyState");
      if (emptyEl) emptyEl.remove();

      cachedMessages.push(data.user_message, data.assistant_message);
      messagesEl.appendChild(buildMessageNode(data.user_message));
      messagesEl.appendChild(buildMessageNode(data.assistant_message));
      scrollToBottom();
      updateStatusBanner(data.provider_status, data.provider_notice);

      if (inputEl) inputEl.value = "";
    } catch (_err) {
      showError(getCopy().networkError);
    } finally {
      setBusy(false);
      if (inputEl && !isMinimized) inputEl.focus();
    }
  }

  async function clearConversation() {
    if (busy) return;
    if (!bootstrapped) await bootstrapWidget();
    if (!conversationId) return;
    if (!window.confirm(getCopy().confirmClear)) return;

    showError("");
    setBusy(true);
    try {
      const resp = await fetch(`${conversationsUrl}/${conversationId}/clear`, {
        method: "POST",
        headers: {
          "X-CSRFToken": csrfToken,
          Accept: "application/json",
        },
      });
      const data = await resp.json();
      if (!resp.ok || !data.success) {
        showError(data.error || getCopy().networkError);
        return;
      }
      renderMessages([]);
    } catch (_err) {
      showError(getCopy().networkError);
    } finally {
      setBusy(false);
    }
  }

  if (launcherBtn) {
    launcherBtn.addEventListener("click", function () {
      openWidget(false);
    });
  }
  if (closeBtn) {
    closeBtn.addEventListener("click", closeWidget);
  }
  if (minBtn) {
    minBtn.addEventListener("click", function (e) {
      e.stopPropagation();
      toggleMinimize();
    });
  }
  if (maxBtn) {
    maxBtn.addEventListener("click", function (e) {
      e.stopPropagation();
      toggleMaximize();
    });
  }
  if (headerEl) {
    headerEl.addEventListener("click", function (e) {
      if (isMinimized && !e.target.closest("button, select")) {
        toggleMinimize();
      }
    });
  }
  if (clearBtn) {
    clearBtn.addEventListener("click", clearConversation);
  }
  if (langSelectEl) {
    langSelectEl.addEventListener("change", function (e) {
      changeLanguage(e.target.value, false);
    });
  }
  if (globalLangSelectEl) {
    globalLangSelectEl.addEventListener("change", function (e) {
      changeLanguage(e.target.value, true);
    });
  }
  if (formEl) {
    formEl.addEventListener("submit", function (e) {
      e.preventDefault();
      sendQuestion(inputEl ? inputEl.value : "");
    });
  }

  applyLocalization();

  // Restore open/minimized state smoothly across dashboard page navigations
  try {
    const saved = JSON.parse(sessionStorage.getItem("ss_chat_ui") || "null");
    if (saved && saved.open) {
      openWidget(Boolean(saved.minimized), Boolean(saved.maximized));
    }
  } catch (_e) {}
})();
