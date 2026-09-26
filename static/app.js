const state = { scenarios: [], customScenarios: [], selected: null, messagesComposed: 0, previewConversation: null, replyEndpoint: "/ui/reply", lastActions: [], previewTurns: [], replyPending: false, replyRole: "merchant", pushedSampleId: null, actionedTriggerIds: new Set(), openConversationId: null };
const PROFILE_STORAGE_KEY = "vera-solo-challenger-profile";
const CUSTOM_SCENARIOS_KEY = "vera-custom-business-examples-v1";
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const setText = (selector, value) => { const element = $(selector); if (element) element.textContent = value; };

function escapeHtml(value = "") {
  return String(value).replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);
}

function toast(message, error = false) {
  const element = $("#toast");
  element.textContent = message;
  element.classList.toggle("error", error);
  element.classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => element.classList.remove("show"), 3200);
}

function readProfile() {
  try {
    const value = JSON.parse(localStorage.getItem(PROFILE_STORAGE_KEY) || "{}");
    const savedName = String(value.name || "");
    return { name: savedName && savedName !== "Solo challenger" ? savedName : "Challenge participant", email: String(value.email || "") };
  } catch { return { name: "Challenge participant", email: "" }; }
}

function renderProfile() {
  const profile = readProfile();
  const initial = profile.name.trim().charAt(0).toUpperCase() || "S";
  ["#profile-button", "#sidebar-avatar"].forEach((selector) => { if ($(selector)) $(selector).textContent = initial; });
  if ($("#sidebar-profile-name")) $("#sidebar-profile-name").textContent = profile.name;
  if ($("#sidebar-profile-email")) $("#sidebar-profile-email").textContent = profile.email || "This browser profile";
  if ($("#profile-menu-name")) $("#profile-menu-name").textContent = profile.name;
  if ($("#profile-menu-email")) $("#profile-menu-email").textContent = profile.email || "No email saved";
  if ($("#profile-name-input")) $("#profile-name-input").value = profile.name === "Challenge participant" ? "" : profile.name;
  if ($("#profile-email-input")) $("#profile-email-input").value = profile.email;
}

function closeActionMenus() {
  [["#workspace-menu", "#workspace-switcher"], ["#profile-menu", "#profile-button"], ["#more-menu", "#more-button"]].forEach(([menu, trigger]) => {
    $(menu)?.classList.add("hidden");
    $(trigger)?.setAttribute("aria-expanded", "false");
  });
}

function toggleActionMenu(menuSelector, triggerSelector) {
  const menu = $(menuSelector);
  const willOpen = menu.classList.contains("hidden");
  closeActionMenus();
  menu.classList.toggle("hidden", !willOpen);
  $(triggerSelector).setAttribute("aria-expanded", String(willOpen));
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { ...(options.body ? { "Content-Type": "application/json" } : {}), ...(options.headers || {}) },
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.detail || `Request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return data;
}

function setView(name) {
  const view = $(`#view-${name}`);
  if (!view) return;
  closeActionMenus();
  $$(".view").forEach((panel) => panel.classList.toggle("active", panel === view));
  $$(".nav-item[data-view]").forEach((button) => button.classList.toggle("active", button.dataset.view === name));
  const activeNav = $(`.nav-item[data-view="${name}"]`);
  $("#breadcrumb-current").textContent = activeNav?.querySelector("span")?.textContent || name;
  $("#sidebar").classList.remove("open");
  window.scrollTo({ top: 0, behavior: "smooth" });
  if (name === "traffic" || name === "overview") refreshStatus();
  if (name === "conversations") refreshConversations();
  if (name === "settings") loadMetadata();
}

function scenarioLabel(scenario) {
  const owner = scenario.merchant.identity?.owner_first_name || scenario.merchant.identity?.name || "Merchant";
  const category = scenario.category.display_name || scenario.category.slug;
  return `${scenario.label} · ${owner} / ${category}`;
}

function fillScenarioSelect(select) {
  if (!select) return;
  const previous = select.value;
  select.innerHTML = state.scenarios.map((scenario) =>
    `<option value="${escapeHtml(scenario.id)}">${escapeHtml(scenarioLabel(scenario))}</option>`
  ).join("");
  if (previous && state.scenarios.some((item) => item.id === previous)) select.value = previous;
}

function getSelectedScenario(selectId = "#scenario-picker") {
  const id = $(selectId)?.value;
  return state.scenarios.find((item) => item.id === id) || state.scenarios[0];
}

function readCustomScenarios() {
  try {
    const saved = JSON.parse(localStorage.getItem(CUSTOM_SCENARIOS_KEY) || "[]");
    return Array.isArray(saved) ? saved.filter((item) => item && item.id && item.merchant && item.category && item.trigger) : [];
  } catch { return []; }
}

function createCustomScenario(form) {
  const values = new FormData(form);
  const name = String(values.get("business") || "").trim();
  const categorySlug = String(values.get("category") || "dentists");
  const owner = String(values.get("owner") || "").trim();
  const city = String(values.get("city") || "").trim();
  const kind = String(values.get("kind") || "business_update");
  const details = String(values.get("details") || "").trim();
  const categoryNames = { dentists: "Dentists", salons: "Salons & Beauty", restaurants: "Restaurants", gyms: "Gyms & Fitness", pharmacies: "Pharmacies" };
  const id = `custom_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
  const merchantId = `m_${id}`;
  const categoryId = `custom_${categorySlug}_${id}`;
  const category = { slug: categoryId, display_name: categoryNames[categorySlug] || categorySlug, voice: { tone: "friendly_professional" }, digest: [], offer_catalog: [] };
  const merchant = { merchant_id: merchantId, category_slug: categoryId, identity: { name, owner_first_name: owner, city, locality: city, verified: false, languages: ["en"] }, performance: {}, offers: [], signals: [details] };
  const trigger = { id: `trg_${id}`, scope: "merchant", kind, source: "user_provided", merchant_id: merchantId, customer_id: null, payload: { details, category: categorySlug }, urgency: 2, suppression_key: `custom:${id}`, expires_at: new Date(Date.now() + 7 * 86400000).toISOString() };
  return { id, label: `My example · ${name}`, category, merchant, trigger, customer: null, custom: true };
}

function addCustomScenario(scenario) {
  state.customScenarios.unshift(scenario);
  state.scenarios = [...state.scenarios.filter((item) => !item.custom), ...state.customScenarios];
  localStorage.setItem(CUSTOM_SCENARIOS_KEY, JSON.stringify(state.customScenarios));
  ["#traffic-scenario-picker", "#scenario-picker", "#quick-scenario"].forEach((selector) => {
    fillScenarioSelect($(selector));
    if ($(selector)) $(selector).value = scenario.id;
  });
  state.pushedSampleId = null;
  renderScenarioFacts();
}

function factRows(scenario) {
  const merchant = scenario.merchant;
  const trigger = scenario.trigger;
  const identity = merchant.identity || {};
  const performance = merchant.performance || {};
  const data = trigger.payload || {};
  const rows = [
    ["BUSINESS", `${identity.name || "Merchant"} · ${identity.locality || identity.city || "Location not supplied"}`],
    ["CATEGORY", scenario.category.display_name || scenario.category.slug],
    ["TRIGGER", String(trigger.kind || "update").replaceAll("_", " ")],
  ];
  if (data.top_item_id) {
    const digest = scenario.category.digest?.find((item) => item.id === data.top_item_id);
    if (digest) rows.push(["SOURCE FACT", `${digest.title}${digest.source ? ` · ${digest.source}` : ""}`]);
  }
  if (data.metric) rows.push(["SIGNAL", `${data.metric}: ${data.delta_pct != null ? `${Math.abs(data.delta_pct * 100)}% ${data.delta_pct < 0 ? "down" : "up"}` : "updated"}`]);
  if (data.match || data.festival) rows.push(["EVENT", data.match || data.festival]);
  if (scenario.customer) rows.push(["CUSTOMER", `${scenario.customer.identity?.name || "Customer"} · consent is checked before composing`]);
  if (performance.views != null) rows.push(["30-DAY VIEWS", performance.views.toLocaleString()]);
  return rows;
}

function replySuggestions(scenario, lastMessage, action = "send") {
  if (action === "end") return [];
  const customerFacing = scenario?.trigger?.scope === "customer";
  const kind = String(scenario?.trigger?.kind || "").toLowerCase();
  const text = String(lastMessage || "").toLowerCase();
  if (action === "wait") return ["I’ll get back to you later.", "Please remind me tomorrow.", "Please stop messaging me."];
  if (customerFacing && kind.includes("refill")) {
    return text.includes("don’t have stock") || text.includes("don't have stock")
      ? ["Thanks, I’ll check with the pharmacy.", "Can you repeat when my supply may run out?", "Please stop messaging me."]
      : ["Yes, please help me with the refill.", "Do you know if it is available?", "Not now, I’ll check later."];
  }
  if (customerFacing) return ["Yes, please share the details.", "Can you explain that a little more?", "Not now, I’ll check later."];
  if (kind.includes("curious_ask_due")) {
    const offers = (scenario?.merchant?.offers || []).filter((offer) => offer.status === "active").map((offer) => offer.title).slice(0, 2);
    if (/active offers are|listed as an active offer|which should i use|choose one of the active offers/.test(text)) {
      return [...offers.map((offer) => `Draft a post for ${offer}.`), "I’ll check this week’s enquiries first."].slice(0, 3);
    }
    if (/doesn’t include service-by-service|doesn't include service-by-service|doesn’t show which service|doesn't show which service/.test(text)) {
      return ["Explain the business update.", "Suggest a next step.", "I’ll check this week’s enquiries."];
    }
    if (/draft idea:/.test(text)) return ["Looks good; keep this as a draft.", "Change the wording.", "I’ll choose another service."];
    return ["Which service got the most enquiries this week?", "Suggest a next step.", "Explain the business update."];
  }
  if (/research|digest|regulation|compliance/.test(kind)) return ["Yes, please share a short summary.", "What is the main takeaway?", "Not now, I’ll read it later."];
  if (/perf|views|calls/.test(kind)) {
    if (/here’s a practical checklist|here's a practical checklist/.test(text)) {
      return ["Which metric should I track first?", "Help me draft a profile update.", "How do I compare next week’s results?"];
    }
    if (/would you like a short checklist/.test(text)) return ["Yes, show me the checklist.", "What does the supplied data show?", "Not now, I’ll review it later."];
    return ["Yes, suggest one next step.", "What does the supplied data show?", "Not now, I’ll review it later."];
  }
  if (text.includes("what would you like help with")) return ["Help me write a short update.", "Explain the business update.", "Not now, I’ll come back later."];
  return ["Yes, please help me with that.", "Can you explain a little more?", "Not now, I’ll come back later."];
}

function renderReplySuggestions(scenario, lastMessage, action = "send", aiSuggestions = null) {
  const holder = $("#reply-suggestions");
  if (!holder) return;
  const choices = action === "send" && Array.isArray(aiSuggestions) && aiSuggestions.length
    ? aiSuggestions.slice(0, 3)
    : replySuggestions(scenario, lastMessage, action);
  holder.innerHTML = choices.map((choice) => `<button type="button" data-suggestion="${escapeHtml(choice)}">${escapeHtml(choice)}</button>`).join("");
  holder.classList.toggle("hidden", choices.length === 0);
}

function appendConversationTurn(role, body) {
  const holder = $("#conversation-transcript");
  if (!holder || !body) return;
  state.previewTurns.push({ role, body });
  holder.innerHTML = state.previewTurns.map((turn) => `<div class="chat-turn ${turn.role === "you" ? "chat-turn-user" : "chat-turn-assistant"}"><span>${turn.role === "you" ? "You" : "Vera"}</span><p>${escapeHtml(turn.body)}</p></div>`).join("");
  holder.scrollTop = holder.scrollHeight;
}

function renderScenarioFacts() {
  const scenario = getSelectedScenario();
  state.selected = scenario;
  if (!scenario) return;
  $("#scenario-facts").innerHTML = factRows(scenario).slice(0, 6).map(([label, value]) =>
    `<div class="fact-row"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong></div>`
  ).join("");
}

async function composeScenario(scenario, { quick = false } = {}) {
  if (!scenario) return;
  state.replyEndpoint = "/ui/reply";
  const button = quick ? $("#quick-compose-button") : $("#compose-button");
  const original = button.innerHTML;
  button.disabled = true;
  button.innerHTML = "<span class='loading-dots'>Composing<span>.</span><span>.</span><span>.</span></span>";
  try {
    const result = await api("/ui/preview", {
      method: "POST",
      body: JSON.stringify({ category: scenario.category, merchant: scenario.merchant, trigger: scenario.trigger, customer: scenario.customer, language: "en" }),
    });
    if (!result.accepted) {
      if (quick) $("#quick-output").innerHTML = `<span class="empty-mark">!</span><span>Preview held: ${escapeHtml(result.reason || "consent is missing or out of scope")}</span>`;
      else toast("Preview held because customer consent is missing or out of scope.", true);
      return;
    }
    if (!quick && !result.conversation_id) {
      throw new Error("The local server is still on the older version. Restart the bot server, then refresh this page.");
    }
    state.messagesComposed += 1;
    state.previewConversation = result.conversation_id;
    state.previewTurns = [];
    if (quick) {
      $("#quick-output").innerHTML = `<span class="empty-mark">✳</span><span>${escapeHtml(result.body)}</span>`;
      $("#metric-messages").textContent = state.messagesComposed;
      toast("Sample message composed. No judge context was changed.");
      return;
    }
    $("#result-empty").classList.add("hidden");
    $("#result-message").classList.remove("hidden");
    $("#result-status").textContent = "COMPOSED · READY TO REVIEW";
    $("#result-status").classList.add("ready");
    const customerFacing = result.send_as === "merchant_on_behalf";
    state.replyRole = customerFacing ? "customer" : "merchant";
    $("#message-avatar").textContent = customerFacing ? (scenario.merchant.identity?.name || "M").charAt(0) : "V";
    $("#message-sender").textContent = customerFacing ? `${scenario.merchant.identity?.name || "Merchant"} · via Vera` : "Vera assistant";
    $("#message-subtitle").textContent = customerFacing ? "Customer-facing · consent checked" : "Merchant-facing · challenge preview";
    setText("#reply-heading", customerFacing ? "Reply as the customer" : "Reply as the merchant");
    $("#message-body").textContent = result.body;
    $("#message-cta").textContent = (result.cta || "none").replaceAll("_", " ").toUpperCase();
    $("#message-template").textContent = result.template_name.toUpperCase();
    $("#message-rationale").textContent = result.rationale;
    $("#reply-result").classList.add("hidden");
    $("#reply-result").textContent = "";
    $("#conversation-transcript").innerHTML = "";
    $("#reply-input").value = "";
    renderReplySuggestions(scenario, result.body);
    $("#metric-messages").textContent = state.messagesComposed;
    $("#metric-message-note").textContent = "Sample preview · not sent";
    await refreshStatus();
    toast("Message composed from supplied context. It was not sent to anyone.");
  } catch (error) {
    toast(error.message || "Could not compose the preview.", true);
  } finally {
    button.disabled = false;
    button.innerHTML = original;
  }
}

async function refreshStatus() {
  const dot = $("#runtime-dot");
  const started = performance.now();
  try {
    const [health, summary] = await Promise.all([api("/v1/healthz"), api("/ui/summary")]);
    (summary.recent_conversations || []).forEach((conversation) => {
      if (conversation.trigger_id) state.actionedTriggerIds.add(conversation.trigger_id);
    });
    const ai = await api("/ui/ai-status").catch(() => ({ enabled: false, model: "" }));
    const elapsed = Math.round(performance.now() - started);
    dot?.parentElement?.classList.remove("offline");
    setText("#runtime-label", "API online · local");
    setText("#ai-provider-setting", ai.enabled ? `Gemini · ${ai.model}` : "Not configured · local backup");
    setText("#connection-copy", "The local API is responding. Sample previews do not change the judge's stored context.");
    setText("#api-latency", `${elapsed} ms`);
    const total = Object.values(health.contexts_loaded || {}).reduce((sum, number) => sum + number, 0);
    setText("#metric-contexts", total);
    setText("#connection-contexts", total);
    setText("#nav-live-count", total);
    setText("#metric-context-note", total ? "Live judge context stored" : "Waiting for judge data");
    setText("#metric-conversations", summary.conversation_count || 0);
    setText("#nav-conversation-count", summary.conversation_count || 0);
    setText("#metric-conversation-note", summary.conversation_count ? "This service session" : "No active conversations yet");
    const liveFeed = $("#traffic-summary");
    if (liveFeed) {
      const values = [
        ["CATEGORY", health.contexts_loaded.category], ["MERCHANT", health.contexts_loaded.merchant],
        ["CUSTOMER", health.contexts_loaded.customer], ["TRIGGER", health.contexts_loaded.trigger],
        ["CONVERSATIONS", summary.conversation_count],
      ];
      liveFeed.innerHTML = values.map(([name, value]) => `<div class="traffic-stat"><span>${name}</span><strong>${value}</strong></div>`).join("");
    }
    return { health, summary };
  } catch (error) {
    dot?.parentElement?.classList.add("offline");
    setText("#runtime-label", "API offline");
    setText("#connection-copy", "The dashboard cannot reach the local API. Start the server and refresh this page.");
    if ($("#traffic-summary")) $("#traffic-summary").innerHTML = `<div class="api-feedback error">${escapeHtml(error.message)}</div>`;
    return null;
  }
}

function renderContexts() {
  const scenario = state.scenarios[0];
  const cards = [
    { key: "category", title: "Category", symbol: "◒", desc: "Defines the voice, offer catalog, peer benchmarks and domain knowledge for this business type.", chips: ["Voice", "Offer catalog", "Digest", "Peer stats"] },
    { key: "merchant", title: "Merchant", symbol: "⌂", desc: "Personalizes a message with the merchant’s identity, offers, performance and conversation history.", chips: ["Identity", "Performance", "Offers", "Signals"] },
    { key: "trigger", title: "Trigger", symbol: "✳", desc: "Explains why now: the event, metric, reminder or intent that could make a message useful.", chips: ["Kind", "Payload", "Urgency", "Suppression"] },
    { key: "customer", title: "Customer · optional", symbol: "♡", desc: "Used only for customer-facing messages, with compatible consent and customer-specific context.", chips: ["Identity", "Relationship", "Preferences", "Consent"] },
  ];
  const counts = { category: 0, merchant: 0, trigger: 0, customer: 0 };
  cards.forEach(({ key, title, symbol, desc, chips }) => {
    const count = Number($("#metric-contexts").textContent) ? "LIVE" : "SAMPLE";
    $("#context-cards-grid").insertAdjacentHTML("beforeend", `<article class="context-type-card context-${key}"><div class="context-card-head"><span class="context-card-symbol">${symbol}</span><span class="context-card-count">${count} INPUT</span></div><h3>${title}</h3><p>${desc}</p><div class="context-card-chips">${chips.map((chip) => `<span>${chip}</span>`).join("")}</div></article>`);
  });
  if (scenario) {
    const blocks = [
      ["CATEGORY CONTEXT", scenario.category.display_name, `${scenario.category.voice?.tone || "Voice-led"} · ${scenario.category.offer_catalog?.length || 0} sample offers`],
      ["MERCHANT CONTEXT", scenario.merchant.identity?.name, `${scenario.merchant.identity?.locality || scenario.merchant.identity?.city || "Location context"} · ${scenario.merchant.performance?.views || "—"} views / 30 days`],
      ["TRIGGER CONTEXT", scenario.trigger.kind?.replaceAll("_", " "), `Urgency ${scenario.trigger.urgency || "—"} · ${scenario.trigger.source || "challenge"}`],
    ];
    $("#context-sample-detail").innerHTML = blocks.map(([label, title, desc]) => `<div class="sample-context-block"><span>${escapeHtml(label)}</span><strong>${escapeHtml(title || "—")}</strong><small>${escapeHtml(desc || "")}</small></div>`).join("");
  }
}

async function loadMetadata() {
  try {
    const data = await api("/v1/metadata");
    const entries = [["Participant name", data.team_name], ["Participant listed", (data.team_members || []).join(", ") || "Set your name before submission"], ["Composer", data.model], ["Version", data.version], ["Contact email", data.contact_email || "Set before submission"]];
    $("#metadata-card").innerHTML = entries.map(([label, value]) => `<div class="metadata-entry"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value || "—")}</strong></div>`).join("");
  } catch (error) { $("#metadata-card").textContent = error.message; }
}

async function refreshConversations() {
  try {
    const summary = await api("/ui/summary");
    const total = $("#conversation-total");
    const list = $("#conversation-list");
    if (!total || !list) return;
    total.textContent = `${summary.conversation_count} total`;
    if (!summary.recent_conversations.length) {
      list.innerHTML = `<div class="stream-empty"><span>♡</span><p>No conversations yet. Compose a sample and try a reply.</p></div>`;
      return;
    }
    list.innerHTML = summary.recent_conversations.map((item, index) => {
      const scenario = state.scenarios.find((entry) => entry.trigger.id === item.trigger_id);
      const merchant = scenario?.merchant.identity?.name || item.merchant_id || "Conversation";
      const open = state.openConversationId === item.conversation_id;
      return `<div class="conversation-entry"><button type="button" class="conversation-row" data-open-conversation="${escapeHtml(item.conversation_id)}" aria-expanded="${open}"><span class="conversation-avatar">${escapeHtml(merchant.charAt(0))}</span><span class="conversation-summary"><strong>${escapeHtml(merchant)}</strong><small>${escapeHtml(item.trigger_id || "Reply simulation")} · ${item.turn_count} turn${item.turn_count === 1 ? "" : "s"}${item.ended ? " · ended" : ""}</small></span><span class="conversation-time">${index === 0 ? "RECENT" : "THIS SESSION"} · ${open ? "HIDE CHAT ↑" : "VIEW CHAT ↓"}</span></button><div class="conversation-detail ${open ? "" : "hidden"}" id="conversation-detail-${escapeHtml(item.conversation_id)}"></div></div>`;
    }).join("");
    if (state.openConversationId && summary.recent_conversations.some((item) => item.conversation_id === state.openConversationId)) {
      await loadConversationDetail(state.openConversationId);
    }
  } catch (error) { toast(error.message, true); }
}

async function loadConversationDetail(conversationId) {
  const holder = $(`#conversation-detail-${CSS.escape(conversationId)}`);
  if (!holder) return;
  holder.classList.remove("hidden");
  holder.innerHTML = `<p class="conversation-loading">Loading the chat…</p>`;
  try {
    const detail = await api(`/ui/conversations/${encodeURIComponent(conversationId)}`);
    if (state.openConversationId !== conversationId || !holder.isConnected) return;
    const turns = detail.turns || [];
    holder.innerHTML = `${turns.length ? `<div class="conversation-transcript-view">${turns.map((turn) => {
      const isVera = turn.role === "bot" || turn.role === "vera";
      const speaker = isVera ? "Vera" : turn.role === "customer" ? "Customer" : turn.role === "merchant" ? "Merchant" : "You";
      return `<div class="conversation-message ${isVera ? "from-vera" : "from-user"}"><span>${speaker}</span><p>${escapeHtml(turn.body || "")}</p></div>`;
    }).join("")}</div>` : `<p class="conversation-loading">No message turns are recorded for this conversation.</p>`}<p class="conversation-state">${detail.ended ? "Conversation ended" : "Conversation open"} · ${turns.length} message${turns.length === 1 ? "" : "s"}</p>`;
  } catch (error) {
    if (holder.isConnected) holder.innerHTML = `<p class="conversation-loading">${escapeHtml(error.message)}</p>`;
  }
}

async function pushSelectedSample() {
  const scenario = getSelectedScenario("#traffic-scenario-picker");
  if (!scenario) throw new Error("Choose a challenge sample first.");
  const payloads = [
    { scope: "category", context_id: scenario.category.slug, payload: scenario.category },
    { scope: "merchant", context_id: scenario.merchant.merchant_id, payload: scenario.merchant },
  ];
  if (scenario.customer?.customer_id) payloads.push({ scope: "customer", context_id: scenario.customer.customer_id, payload: scenario.customer });
  payloads.push({ scope: "trigger", context_id: scenario.trigger.id, payload: scenario.trigger });
  for (const item of payloads) {
    const result = await api("/v1/context", {
      method: "POST",
      body: JSON.stringify({ ...item, version: 1, delivered_at: new Date().toISOString() }),
    });
    if (!result.accepted) throw new Error(`Could not load ${item.scope} sample: ${result.reason || "API rejected it"}.`);
  }
  state.pushedSampleId = scenario.id;
  return { scenario, count: payloads.length };
}

async function submitReply(message) {
  const scenario = state.selected || getSelectedScenario();
  if (!message) return;
  const replyInput = $("#reply-input");
  const sendButton = $("#reply-form button[type='submit']");
  if (!state.previewConversation) {
    if (replyInput) replyInput.value = "";
    toast("The local server is still on the older version. Restart it, then compose the message again.", true);
    return;
  }
  const outgoingMessage = $("#message-body")?.textContent.trim();
  if (state.replyPending) return;
  if (message.trim() === outgoingMessage) {
    if (replyInput) replyInput.value = "";
    toast("That is the message Vera composed. Type the merchant’s reply here first.", true);
    return;
  }
  state.replyPending = true;
  if (replyInput) replyInput.value = "";
  if (sendButton) sendButton.disabled = true;
  try {
    const result = await api(state.replyEndpoint || "/ui/reply", {
      method: "POST",
      body: JSON.stringify({ conversation_id: state.previewConversation, merchant_id: scenario?.merchant.merchant_id, customer_id: scenario?.customer?.customer_id || null, from_role: state.replyRole, message, received_at: new Date().toISOString(), turn_number: state.previewTurns.length + 2 }),
    });
    const holder = $("#reply-result");
    holder.classList.remove("hidden");
    appendConversationTurn("you", message);
    if (result.action === "send" && result.body) appendConversationTurn("vera", result.body);
    holder.innerHTML = `<strong>${escapeHtml(result.action.toUpperCase())}${result.wait_seconds ? ` · ${Math.round(result.wait_seconds / 60)} min` : ""}${result.provider === "fallback" ? " · GEMINI FALLBACK" : ""}</strong>${escapeHtml(result.fallback_reason || result.rationale || "")}`;
    setText("#suggestion-caption", result.provider === "gemini" ? "Gemini suggestions · click one to fill the reply box" : "Reply ideas · based on this scenario · click to fill");
    renderReplySuggestions(scenario, result.body || result.rationale, result.action, result.suggestions);
    await refreshStatus();
    await refreshConversations();
  } catch (error) {
    if (error.status === 404 && String(error.message).toLowerCase().includes("conversation expired")) {
      toast("The server restarted, so I’m opening a fresh preview and retrying your reply.");
      await composeScenario(scenario);
      if (state.previewConversation) {
        state.replyPending = false;
        await submitReply(message);
      }
    } else {
      toast(error.message, true);
    }
  } finally {
    state.replyPending = false;
    if (sendButton) sendButton.disabled = false;
  }
}

function renderActions(actions, emptyMessage = "No action returned. Check that category, merchant and trigger contexts are stored and eligible.") {
  state.lastActions = actions;
  $("#action-count").textContent = `${actions.length} action${actions.length === 1 ? "" : "s"}`;
  if (!actions.length) {
    $("#action-stream").innerHTML = `<div class="stream-empty"><span>↘</span><p>${escapeHtml(emptyMessage)}</p></div>`;
    return;
  }
  $("#action-stream").innerHTML = actions.map((action, index) => `<div class="action-item"><span class="action-index">${String(index + 1).padStart(2, "0")}</span><div><h4>${escapeHtml(action.send_as === "merchant_on_behalf" ? "Customer-facing message" : "Merchant message")}</h4><p>${escapeHtml(action.body)}</p><code>${escapeHtml(action.trigger_id)} · ${escapeHtml(action.cta || "no CTA")}</code></div><div class="action-actions"><button class="copy-button" data-copy-action="${index}">Copy</button><button class="continue-action-button" data-continue-action="${index}">Continue conversation →</button></div></div>`).join("");
}

async function boot() {
  renderProfile();
  const replyInput = $("#reply-input");
  if (replyInput) replyInput.value = "";
  try {
    const result = await api("/ui/demo-scenarios");
    state.customScenarios = readCustomScenarios();
    state.scenarios = [...(result.scenarios || []), ...state.customScenarios];
    fillScenarioSelect($("#quick-scenario"));
    fillScenarioSelect($("#scenario-picker"));
    fillScenarioSelect($("#traffic-scenario-picker"));
    renderScenarioFacts();
    renderContexts();
  } catch (error) {
    toast(`Demo scenarios could not load: ${error.message}`, true);
  }
  await refreshStatus();

  $$(".nav-item[data-view]").forEach((button) => button.addEventListener("click", () => setView(button.dataset.view)));
  $$('[data-go]').forEach((button) => button.addEventListener("click", () => setView(button.dataset.go)));
  $("#mobile-menu").addEventListener("click", () => $("#sidebar").classList.toggle("open"));
  $("#workspace-switcher").addEventListener("click", () => toggleActionMenu("#workspace-menu", "#workspace-switcher"));
  $("#profile-button").addEventListener("click", () => toggleActionMenu("#profile-menu", "#profile-button"));
  $("#more-button").addEventListener("click", () => toggleActionMenu("#more-menu", "#more-button"));
  $("#sidebar-profile-button").addEventListener("click", () => setView("settings"));
  $("#more-refresh").addEventListener("click", () => { closeActionMenus(); refreshStatus(); toast("Service status refreshed."); });
  $$('[data-menu-view]').forEach((button) => button.addEventListener("click", () => setView(button.dataset.menuView)));
  document.addEventListener("click", (event) => {
    if (!event.target.closest(".menu-anchor")) closeActionMenus();
  });
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") closeActionMenus(); });
  $("#profile-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const name = $("#profile-name-input").value.trim();
    const email = $("#profile-email-input").value.trim();
    if (!name) { toast("Please add your display name.", true); return; }
    localStorage.setItem(PROFILE_STORAGE_KEY, JSON.stringify({ name, email }));
    renderProfile();
    toast("Your profile was saved in this browser.");
  });
  $("#refresh-button").addEventListener("click", refreshStatus);
  $("#refresh-overview").addEventListener("click", refreshStatus);
  $("#traffic-refresh").addEventListener("click", refreshStatus);
  $("#conversation-refresh").addEventListener("click", refreshConversations);
  $("#quick-scenario").addEventListener("change", () => {});
  $("#scenario-picker").addEventListener("change", renderScenarioFacts);
  $("#quick-compose-button").addEventListener("click", () => composeScenario(getSelectedScenario("#quick-scenario"), { quick: true }));
  $("#compose-button").addEventListener("click", () => composeScenario(getSelectedScenario()));
  $("#copy-message").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText($("#message-body").textContent); toast("Message copied to clipboard."); }
    catch { toast("Clipboard access is unavailable in this browser.", true); }
  });
  $("#reply-suggestions").addEventListener("click", (event) => {
    const button = event.target.closest("[data-suggestion]");
    if (!button) return;
    const input = $("#reply-input");
    input.value = button.dataset.suggestion;
    input.focus();
  });
  $("#reply-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const value = $("#reply-input").value.trim();
    if (value) submitReply(value);
  });

  $("#context-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const feedback = $("#context-feedback");
    try {
      const payload = JSON.parse($("#push-payload").value);
      const response = await api("/v1/context", { method: "POST", body: JSON.stringify({ scope: $("#push-scope").value, context_id: $("#push-id").value.trim(), version: Number($("#push-version").value), payload, delivered_at: new Date().toISOString() }) });
      feedback.classList.remove("hidden", "error");
      feedback.textContent = response.accepted ? `Accepted · ${response.ack_id}` : `${response.reason} · current version ${response.current_version ?? "unknown"}`;
      await refreshStatus();
      toast(response.accepted ? "Context accepted by the live API." : "Context version was not applied.", !response.accepted);
    } catch (error) {
      feedback.classList.remove("hidden");
      feedback.classList.add("error");
      feedback.textContent = error instanceof SyntaxError ? "Payload is not valid JSON." : error.message;
    }
  });

  $("#traffic-scenario-picker").addEventListener("change", () => {
    state.pushedSampleId = null;
    const feedback = $("#sample-context-feedback");
    feedback.classList.add("hidden");
  });

  $("#custom-business-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const scenario = createCustomScenario(form);
    addCustomScenario(scenario);
    form.reset();
    toast("Your business example is saved and selected. Push it to load it into the API.");
    $("#sample-context-feedback").classList.add("hidden");
  });

  $("#load-sample-contexts").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    const feedback = $("#sample-context-feedback");
    button.disabled = true;
    try {
      const { scenario, count } = await pushSelectedSample();
      feedback.classList.remove("hidden", "error");
      feedback.textContent = `Loaded ${count} data items for ${scenarioLabel(scenario)}. No real message was sent.`;
      await refreshStatus();
      toast("Sample business data loaded into the local API.");
    } catch (error) {
      feedback.classList.remove("hidden");
      feedback.classList.add("error");
      feedback.textContent = error.message;
    } finally { button.disabled = false; }
  });

  $("#run-tick").addEventListener("click", async () => {
    const button = $("#run-tick");
    const feedback = $("#tick-feedback");
    const scenario = getSelectedScenario("#traffic-scenario-picker");
    const manualDetails = $("#tick-triggers").closest("details");
    const manualIds = manualDetails.open ? $("#tick-triggers").value.split(/\s+/).map((id) => id.trim()).filter(Boolean) : [];
    if (!manualIds.length && (!scenario || state.pushedSampleId !== scenario.id)) {
      feedback.classList.remove("hidden");
      feedback.classList.add("error");
      feedback.textContent = "First choose a sample and click ‘Push sample data’. Then run the tick.";
      return;
    }
    button.disabled = true;
    try {
      const ids = manualIds.length ? manualIds : [scenario.trigger.id];
      const result = await api("/v1/tick", { method: "POST", body: JSON.stringify({ now: new Date().toISOString(), available_triggers: ids }) });
      const actions = result.actions || [];
      const expiry = Date.parse(scenario?.trigger?.expires_at || "");
      const expired = !manualIds.length && !actions.length && Number.isFinite(expiry) && expiry <= Date.now();
      const alreadyActioned = !manualIds.length && !actions.length && state.actionedTriggerIds.has(scenario?.trigger?.id);
      actions.forEach((action) => { if (action.trigger_id) state.actionedTriggerIds.add(action.trigger_id); });
      renderActions(actions, expired
        ? `No action: this supplied challenge event expired on ${new Date(expiry).toLocaleDateString()}. Try an active example or add your own business event.`
        : alreadyActioned
          ? "This event already created an action earlier. Duplicate protection prevents the same event from creating another one; choose or save a new event to try again."
          : undefined);
      if (expired) {
        feedback.classList.remove("hidden", "error");
        feedback.textContent = "This challenge example is past its event date, so the API correctly skipped it.";
      } else if (alreadyActioned) {
        feedback.classList.remove("hidden", "error");
        feedback.textContent = "This event was already handled. Duplicate protection is working.";
      } else feedback.classList.add("hidden");
      await refreshStatus();
      toast(expired ? "Selected challenge event has expired." : alreadyActioned ? "This event already has an action." : `Tick complete · ${actions.length} action${actions.length === 1 ? "" : "s"}`, expired);
      requestAnimationFrame(() => $(".live-actions-panel")?.scrollIntoView({ behavior: "smooth", block: "center" }));
    } catch (error) {
      renderActions([]);
      feedback.classList.remove("hidden");
      feedback.classList.add("error");
      feedback.textContent = error.message;
    } finally { button.disabled = false; }
  });

  document.addEventListener("click", async (event) => {
    const conversationButton = event.target.closest("[data-open-conversation]");
    if (conversationButton) {
      const id = conversationButton.dataset.openConversation;
      state.openConversationId = state.openConversationId === id ? null : id;
      await refreshConversations();
      return;
    }
    const continueButton = event.target.closest("[data-continue-action]");
    if (continueButton) {
      const action = state.lastActions[Number(continueButton.dataset.continueAction)];
      const scenario = state.scenarios.find((item) => item.trigger.id === action?.trigger_id);
      if (!scenario) {
        toast("This action has no matching sample to continue. Choose a saved example and compose it in Message Studio.", true);
        return;
      }
      const picker = $("#scenario-picker");
      if (picker) picker.value = scenario.id;
      state.selected = scenario;
      renderScenarioFacts();
      setView("composer");
      const customerFacing = action.send_as === "merchant_on_behalf";
      state.previewConversation = action.conversation_id;
      state.replyEndpoint = "/ui/reply";
      state.previewTurns = [];
      state.replyRole = customerFacing ? "customer" : "merchant";
      $("#result-empty").classList.add("hidden");
      $("#result-message").classList.remove("hidden");
      $("#result-status").textContent = "ACTION READY · CONTINUE HERE";
      $("#result-status").classList.add("ready");
      $("#message-avatar").textContent = customerFacing ? (scenario.customer?.identity?.name || "C").charAt(0) : "V";
      $("#message-sender").textContent = customerFacing ? `${scenario.merchant.identity?.name || "Merchant"} · via Vera` : "Vera assistant";
      $("#message-subtitle").textContent = "Live tick preview · not sent";
      setText("#reply-heading", customerFacing ? "Reply as the customer" : "Reply as the merchant");
      $("#message-body").textContent = action.body;
      $("#message-cta").textContent = (action.cta || "none").replaceAll("_", " ").toUpperCase();
      $("#message-template").textContent = (action.template_name || "preview").toUpperCase();
      $("#message-rationale").textContent = action.rationale || "Generated from the supplied business context.";
      $("#reply-result").classList.add("hidden");
      $("#reply-result").textContent = "";
      $("#conversation-transcript").innerHTML = "";
      $("#reply-input").value = "";
      renderReplySuggestions(scenario, action.body);
      toast("Opened this action in Message Studio. Continue the same preview conversation here.");
      return;
    }
    const button = event.target.closest("[data-copy-action]");
    if (!button) return;
    const action = state.lastActions[Number(button.dataset.copyAction)];
    if (!action) return;
    try { await navigator.clipboard.writeText(action.body); toast("Action message copied."); }
    catch { toast("Clipboard access is unavailable in this browser.", true); }
  });
}

document.addEventListener("DOMContentLoaded", boot);
