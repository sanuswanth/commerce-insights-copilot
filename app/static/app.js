const state = {
  tenantId: null,
  categoryId: "ALL",
  timeframe: "month",
  includeForecast: true,
  horizonDays: 30,
  startDate: "",
  endDate: "",
  chatHistory: [],
  chatContextKey: "",
};

const tenantSelect = document.getElementById("tenantSelect");
const categorySelect = document.getElementById("categorySelect");
const timeframeTabs = document.getElementById("timeframeTabs");
const customDateRow = document.getElementById("customDateRow");
const startDateInput = document.getElementById("startDateInput");
const endDateInput = document.getElementById("endDateInput");
const forecastToggle = document.getElementById("forecastToggle");
const horizonSelect = document.getElementById("horizonSelect");
const refreshBtn = document.getElementById("refreshBtn");
const statusEl = document.getElementById("status");
const datePillEl = document.getElementById("datePill");

const primaryTitleEl = document.getElementById("primaryTitle");
const primaryVizEl = document.getElementById("primaryViz");
const currentTopProductEl = document.getElementById("currentTopProduct");
const topProductsTableEl = document.getElementById("topProductsTable");

const forecastPanelEl = document.getElementById("forecastPanel");
const forecastTitleEl = document.getElementById("forecastTitle");
const forecastVizEl = document.getElementById("forecastViz");

const summaryTextEl = document.getElementById("summaryText");
const actionsListEl = document.getElementById("actionsList");

const chatForm = document.getElementById("chatForm");
const chatInput = document.getElementById("chatInput");
const chatSendBtn = document.getElementById("chatSendBtn");
const chatStopBtn = document.getElementById("chatStopBtn");
const chatLog = document.getElementById("chatLog");

let dashboardAbortController = null;
let explainAbortController = null;
let chatAbortController = null;
let chatThinkingEl = null;
let dashboardLoadSeq = 0;

function currentChatContextKey() {
  const customRange =
    state.timeframe === "custom" ? `${state.startDate || ""}:${state.endDate || ""}` : "";
  return [
    state.tenantId,
    state.categoryId,
    state.timeframe,
    customRange,
    state.includeForecast ? "1" : "0",
    state.horizonDays,
  ].join("|");
}

function resetChatForCurrentContext() {
  state.chatHistory = [];
  state.chatContextKey = currentChatContextKey();
  chatLog.innerHTML = "";
  appendChatMessage(
    "assistant",
    "Ask me about top products, category performance, or forecast for your selected filters.",
  );
}

function fmtCurrency(value) {
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 2,
  }).format(Number(value || 0));
}

function fmtNum(value) {
  return new Intl.NumberFormat("en-US").format(Number(value || 0));
}

function setStatus(text) {
  statusEl.textContent = text;
}

function setDatePill(text) {
  datePillEl.textContent = text;
}

function markFiltersDirty() {
  setStatus("Filters updated. Click Apply Filters.");
}

async function fetchJson(url, options = {}) {
  const response = await fetch(url, options);
  if (!response.ok) {
    const err = await response.json().catch(() => ({}));
    throw new Error(err.detail || response.statusText);
  }
  return response.json();
}

function updateTimeframeButtons() {
  const buttons = timeframeTabs.querySelectorAll("button[data-timeframe]");
  buttons.forEach((btn) => {
    btn.classList.toggle("is-active", btn.dataset.timeframe === state.timeframe);
  });
}

function updateFilterVisibility() {
  const isCustom = state.timeframe === "custom";
  customDateRow.classList.toggle("hidden", !isCustom);
  horizonSelect.disabled = !state.includeForecast;
  forecastPanelEl.classList.toggle("hidden", !state.includeForecast);
}

function defaultCustomDates() {
  const end = new Date();
  const start = new Date(end.getTime() - 29 * 24 * 60 * 60 * 1000);
  const toIso = (d) => d.toISOString().slice(0, 10);
  state.startDate = toIso(start);
  state.endDate = toIso(end);
  startDateInput.value = state.startDate;
  endDateInput.value = state.endDate;
}

function makeTopParams() {
  const params = new URLSearchParams({
    tenant_id: String(state.tenantId),
    timeframe: state.timeframe,
    top_n: "8",
    category_id: state.categoryId,
  });
  if (state.timeframe === "custom") {
    params.set("start_date", state.startDate);
    params.set("end_date", state.endDate);
  }
  return params;
}

function makeForecastParams() {
  const params = new URLSearchParams({
    tenant_id: String(state.tenantId),
    horizon_days: String(state.horizonDays),
    top_n: "6",
    category_id: state.categoryId,
  });
  if (state.timeframe === "custom" && state.endDate) {
    params.set("as_of", state.endDate);
  }
  return params;
}

function makeExplainBody() {
  const body = {
    tenant_id: state.tenantId,
    category_id: state.categoryId,
    timeframe: state.timeframe,
    horizon_days: state.horizonDays,
    include_forecast: state.includeForecast,
  };
  if (state.timeframe === "custom") {
    body.start_date = state.startDate;
    body.end_date = state.endDate;
    body.as_of = state.endDate;
  }
  return body;
}

function createBars(container, items, labelKey, valueKey, valueFormatter = fmtCurrency) {
  container.innerHTML = "";
  if (!items.length) {
    const p = document.createElement("p");
    p.className = "empty";
    p.textContent = "No data found for this filter.";
    container.appendChild(p);
    return;
  }

  const max = Math.max(...items.map((x) => Number(x[valueKey] || 0)), 1);
  items.forEach((item) => {
    const row = document.createElement("div");
    row.className = "bar-row";

    const fill = document.createElement("div");
    fill.className = "bar-fill";
    const width = Math.max(14, Math.round((Number(item[valueKey] || 0) / max) * 100));
    fill.style.width = `${width}%`;
    fill.style.setProperty("--w", `${width}%`);

    const content = document.createElement("div");
    content.className = "bar-content";

    const label = document.createElement("span");
    label.className = "bar-label";
    label.textContent = item[labelKey];

    const value = document.createElement("span");
    value.className = "bar-value";
    value.textContent = valueFormatter(item[valueKey]);

    content.appendChild(label);
    content.appendChild(value);
    row.appendChild(fill);
    row.appendChild(content);
    container.appendChild(row);
  });
}

function renderPrimary(topData) {
  if (state.categoryId === "ALL") {
    primaryTitleEl.textContent = "Top Categories (Current Window)";
    createBars(primaryVizEl, topData.category_breakdown || [], "category_id", "net_sales_amt");
    return;
  }

  const category = (topData.categories || [])[0];
  primaryTitleEl.textContent = `Top Products in ${state.categoryId}`;
  const items = (category?.top_products || []).map((p) => ({
    product_id: p.product_id,
    net_sales_amt: p.net_sales_amt,
  }));
  createBars(primaryVizEl, items, "product_id", "net_sales_amt");
}

function renderCurrentTop(topData) {
  const top = topData.current_top_product;
  currentTopProductEl.innerHTML = "";
  if (!top) {
    const p = document.createElement("p");
    p.className = "empty";
    p.textContent = "No top product found for this filter.";
    currentTopProductEl.appendChild(p);
    return;
  }

  const line = document.createElement("div");
  line.className = "top-line";
  line.innerHTML = `
    <span class="top-name">${top.product_id}</span>
    <span class="top-amount">${fmtCurrency(top.net_sales_amt)}</span>
  `;

  const chips = document.createElement("div");
  chips.className = "chip-grid";
  chips.innerHTML = `
    <span class="chip">Category: ${top.category_id}</span>
    <span class="chip">Units: ${fmtNum(top.units_sold)}</span>
    <span class="chip">Margin: ${fmtCurrency(top.gross_margin_amt)}</span>
    <span class="chip">Refunds: ${fmtCurrency(top.refund_amt)}</span>
  `;

  currentTopProductEl.appendChild(line);
  currentTopProductEl.appendChild(chips);
}

function renderTopTable(topData) {
  const rows = [];
  (topData.categories || []).forEach((cat) => {
    (cat.top_products || []).forEach((p) => {
      rows.push({
        category_id: cat.category_id,
        product_id: p.product_id,
        net_sales_amt: p.net_sales_amt,
        units_sold: p.units_sold,
        gross_margin_amt: p.gross_margin_amt,
      });
    });
  });
  rows.sort((a, b) => b.net_sales_amt - a.net_sales_amt);

  topProductsTableEl.innerHTML = "";
  if (!rows.length) {
    const p = document.createElement("p");
    p.className = "empty";
    p.textContent = "No product rows found.";
    topProductsTableEl.appendChild(p);
    return;
  }

  const table = document.createElement("table");
  table.innerHTML = `
    <thead>
      <tr>
        <th>Category</th>
        <th>Product</th>
        <th>Net Sales</th>
        <th>Units</th>
        <th>Gross Margin</th>
      </tr>
    </thead>
  `;
  const tbody = document.createElement("tbody");
  rows.forEach((r) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td>${r.category_id}</td>
      <td>${r.product_id}</td>
      <td>${fmtCurrency(r.net_sales_amt)}</td>
      <td>${fmtNum(r.units_sold)}</td>
      <td>${fmtCurrency(r.gross_margin_amt)}</td>
    `;
    tbody.appendChild(tr);
  });
  table.appendChild(tbody);
  topProductsTableEl.appendChild(table);
}

function renderForecast(forecastData) {
  const horizon = forecastData.horizon_days || state.horizonDays;

  if (state.categoryId === "ALL") {
    forecastTitleEl.textContent = `Forecasted Category Totals (Next ${horizon} Days)`;
    createBars(forecastVizEl, forecastData.categories || [], "category_id", "forecast_net_sales_amt");
    return;
  }

  forecastTitleEl.textContent = `Forecasted Products in ${state.categoryId} (Next ${horizon} Days)`;
  const category = (forecastData.categories || [])[0];
  const items = (category?.top_products || []).map((p) => ({
    product_id: p.product_id,
    forecast_net_sales_amt: p.forecast_net_sales_amt,
  }));
  createBars(forecastVizEl, items, "product_id", "forecast_net_sales_amt");
}

function renderExplainability(explainData) {
  const exp = explainData.explanation || {};
  summaryTextEl.textContent = exp.summary || "No explanation available.";
  actionsListEl.innerHTML = "";
  (exp.actions || []).forEach((action) => {
    const li = document.createElement("li");
    li.textContent = action;
    actionsListEl.appendChild(li);
  });
}

function renderQuickInsights(topData, forecastData) {
  const top = topData.current_top_product;
  const fcCategory = forecastData?.categories?.[0];
  const fcTop = fcCategory?.top_products?.[0];
  const scope = state.categoryId === "ALL" ? "all categories" : state.categoryId;

  const summaryParts = [
    `Quick view for ${scope}:`,
    top
      ? `${top.product_id} is the current top product at ${fmtCurrency(top.net_sales_amt)} net sales.`
      : "No top-product signal found for this window.",
  ];
  if (state.includeForecast && fcTop) {
    summaryParts.push(
      `Forecast lead is ${fcTop.product_id} at ${fmtCurrency(fcTop.forecast_net_sales_amt)} over the next ${state.horizonDays} days.`,
    );
  }

  summaryTextEl.textContent = `${summaryParts.join(" ")} Enhancing with AI recommendations...`;
  actionsListEl.innerHTML = "";

  const quickActions = [];
  if (top) {
    quickActions.push(
      `Run a short promotion for ${top.product_id} to lift conversion while protecting margin with a capped discount.`,
    );
  }
  if (state.includeForecast && fcTop) {
    quickActions.push(
      `Increase safety stock for ${fcTop.product_id} based on forecasted demand for the next ${state.horizonDays} days.`,
    );
  }
  quickActions.push("Focus paid campaigns on your top category and monitor daily sell-through.");

  quickActions.slice(0, 3).forEach((action) => {
    const li = document.createElement("li");
    li.textContent = action;
    actionsListEl.appendChild(li);
  });
}

function setDateRangeBadge(topData) {
  const range = topData.date_range || {};
  setDatePill(`${range.start || "-"} to ${range.end || "-"}`);
}

function appendChatMessage(role, text) {
  const div = document.createElement("div");
  div.className = `msg ${role}`;
  div.textContent = text;
  chatLog.appendChild(div);
  chatLog.scrollTop = chatLog.scrollHeight;
}

function setChatPending(isPending) {
  chatSendBtn.disabled = isPending;
  chatStopBtn.classList.toggle("hidden", !isPending);
  chatStopBtn.disabled = !isPending;
}

function showChatThinking() {
  hideChatThinking();
  const div = document.createElement("div");
  div.className = "msg assistant typing";
  div.innerHTML = `
    <span class="typing-label">Analyzing your sales data</span>
    <span class="typing-dots"><span></span><span></span><span></span></span>
  `;
  chatLog.appendChild(div);
  chatLog.scrollTop = chatLog.scrollHeight;
  chatThinkingEl = div;
}

function hideChatThinking() {
  if (chatThinkingEl && chatThinkingEl.parentNode) {
    chatThinkingEl.parentNode.removeChild(chatThinkingEl);
  }
  chatThinkingEl = null;
}

async function loadCategoriesForTenant() {
  const data = await fetchJson(`/api/categories?tenant_id=${state.tenantId}`);
  const categories = data.categories || [];
  categorySelect.innerHTML = "";

  const allOpt = document.createElement("option");
  allOpt.value = "ALL";
  allOpt.textContent = "All Categories";
  categorySelect.appendChild(allOpt);

  categories.forEach((cat) => {
    const opt = document.createElement("option");
    opt.value = cat;
    opt.textContent = cat;
    categorySelect.appendChild(opt);
  });

  if (!categories.includes(state.categoryId)) {
    state.categoryId = "ALL";
  }
  categorySelect.value = state.categoryId;
}

function validateFilters() {
  if (!state.tenantId) {
    throw new Error("Please choose a tenant.");
  }
  if (state.timeframe === "custom") {
    if (!state.startDate || !state.endDate) {
      throw new Error("Please select start and end dates for custom range.");
    }
    if (state.startDate > state.endDate) {
      throw new Error("Custom range start date must be before end date.");
    }
  }
}

async function loadDashboard() {
  try {
    validateFilters();
  } catch (err) {
    setStatus(err.message);
    return;
  }

  dashboardLoadSeq += 1;
  const seq = dashboardLoadSeq;

  if (dashboardAbortController) {
    dashboardAbortController.abort();
  }
  dashboardAbortController = new AbortController();

  refreshBtn.disabled = true;
  setStatus("Loading sales analytics...");
  updateFilterVisibility();

  const topParams = makeTopParams();
  const topPromise = fetchJson(`/api/top-products?${topParams.toString()}`, {
    signal: dashboardAbortController.signal,
  });

  const forecastPromise = state.includeForecast
    ? fetchJson(`/api/forecast?${makeForecastParams().toString()}`, {
        signal: dashboardAbortController.signal,
      })
    : Promise.resolve(null);

  try {
    const [topData, forecastData] = await Promise.all([topPromise, forecastPromise]);
    if (seq !== dashboardLoadSeq) {
      return;
    }

    setDateRangeBadge(topData);
    renderPrimary(topData);
    renderCurrentTop(topData);
    renderTopTable(topData);

    if (state.includeForecast && forecastData) {
      renderForecast(forecastData);
    } else {
      forecastVizEl.innerHTML = "";
    }
    renderQuickInsights(topData, forecastData);

    const contextKey = currentChatContextKey();
    if (state.chatContextKey !== contextKey) {
      resetChatForCurrentContext();
    }

    setStatus(
      `Tenant ${state.tenantId} • Category ${state.categoryId} • ${state.timeframe.toUpperCase()}`,
    );

    await loadExplainability(seq);
  } catch (err) {
    if (err && err.name === "AbortError") {
      return;
    }
    setStatus(`Error: ${err.message}`);
  } finally {
    if (seq === dashboardLoadSeq) {
      refreshBtn.disabled = false;
    }
  }
}

async function loadExplainability(seq) {
  if (explainAbortController) {
    explainAbortController.abort();
  }
  explainAbortController = new AbortController();

  try {
    const explainData = await fetchJson("/api/explainability", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(makeExplainBody()),
      signal: explainAbortController.signal,
    });
    if (seq !== dashboardLoadSeq) {
      return;
    }
    renderExplainability(explainData);
  } catch (err) {
    if (err && err.name === "AbortError") {
      return;
    }
    if (seq !== dashboardLoadSeq) {
      return;
    }
    summaryTextEl.textContent =
      "Insights are temporarily unavailable. You can still explore top products and forecast.";
    actionsListEl.innerHTML = "";
  }
}

async function sendChat(question) {
  if (state.chatContextKey !== currentChatContextKey()) {
    resetChatForCurrentContext();
  }

  const historyForRequest = state.chatHistory.slice(-10);
  appendChatMessage("user", question);
  state.chatHistory.push({ role: "user", content: question });
  state.chatHistory = state.chatHistory.slice(-12);

  chatAbortController = new AbortController();
  setChatPending(true);
  showChatThinking();
  try {
    const body = {
      ...makeExplainBody(),
      question,
      chat_history: historyForRequest,
    };
    const data = await fetchJson("/api/llm-chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: chatAbortController.signal,
    });
    hideChatThinking();

    const resp = data.response || {};
    const answer = resp.answer || "No response available.";
    appendChatMessage("assistant", answer);
    const assistantParts = [answer];

    const suggestions = Array.isArray(resp.suggestions) ? resp.suggestions : [];
    if (suggestions.length) {
      const suggestionMessage =
        "Suggested next actions:\n" +
        suggestions
          .map((s, idx) => `${idx + 1}. ${String(s).trim()}`)
          .filter(Boolean)
          .join("\n");
      appendChatMessage("assistant", suggestionMessage);
      assistantParts.push(suggestionMessage);
    }

    if (resp.follow_up_question && String(resp.follow_up_question).trim()) {
      const followUp = String(resp.follow_up_question).trim();
      appendChatMessage("assistant", followUp);
      assistantParts.push(followUp);
    }

    state.chatHistory.push({ role: "assistant", content: assistantParts.join("\n\n") });
    state.chatHistory = state.chatHistory.slice(-12);
  } catch (err) {
    hideChatThinking();
    if (err && err.name === "AbortError") {
      const stoppedText = "Stopped. You can send a new question anytime.";
      appendChatMessage("assistant", stoppedText);
      state.chatHistory.push({ role: "assistant", content: stoppedText });
      state.chatHistory = state.chatHistory.slice(-12);
    } else {
      const errorText = `Error: ${err.message}`;
      appendChatMessage("assistant", errorText);
      state.chatHistory.push({ role: "assistant", content: errorText });
      state.chatHistory = state.chatHistory.slice(-12);
    }
  } finally {
    chatAbortController = null;
    setChatPending(false);
  }
}

function bindEvents() {
  tenantSelect.addEventListener("change", async () => {
    state.tenantId = Number(tenantSelect.value);
    await loadCategoriesForTenant();
    await loadDashboard();
  });

  categorySelect.addEventListener("change", () => {
    state.categoryId = categorySelect.value;
    markFiltersDirty();
  });

  timeframeTabs.addEventListener("click", (event) => {
    const target = event.target.closest("button[data-timeframe]");
    if (!target) return;
    state.timeframe = target.dataset.timeframe;
    updateTimeframeButtons();
    updateFilterVisibility();
    markFiltersDirty();
  });

  startDateInput.addEventListener("change", () => {
    state.startDate = startDateInput.value;
    markFiltersDirty();
  });

  endDateInput.addEventListener("change", () => {
    state.endDate = endDateInput.value;
    markFiltersDirty();
  });

  forecastToggle.addEventListener("change", () => {
    state.includeForecast = forecastToggle.checked;
    updateFilterVisibility();
    markFiltersDirty();
  });

  horizonSelect.addEventListener("change", () => {
    state.horizonDays = Number(horizonSelect.value);
    markFiltersDirty();
  });

  refreshBtn.addEventListener("click", async () => {
    state.startDate = startDateInput.value;
    state.endDate = endDateInput.value;
    await loadDashboard();
  });

  chatForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const q = chatInput.value.trim();
    if (!q || chatSendBtn.disabled) return;
    chatInput.value = "";
    await sendChat(q);
  });

  chatInput.addEventListener("keydown", async (event) => {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing) {
      return;
    }
    event.preventDefault();
    const q = chatInput.value.trim();
    if (!q || chatSendBtn.disabled) return;
    chatInput.value = "";
    await sendChat(q);
  });

  chatStopBtn.addEventListener("click", () => {
    if (chatAbortController) {
      chatAbortController.abort();
    }
  });
}

async function init() {
  defaultCustomDates();
  updateTimeframeButtons();
  updateFilterVisibility();
  bindEvents();

  setStatus("Loading tenants...");
  try {
    const tenantData = await fetchJson("/api/tenants");
    const tenants = tenantData.tenants || [];
    tenantSelect.innerHTML = "";

    tenants.forEach((tenant) => {
      const opt = document.createElement("option");
      opt.value = String(tenant.tenant_id);
      opt.textContent = `${tenant.tenant_name} (${tenant.tenant_id})`;
      tenantSelect.appendChild(opt);
    });

    if (!tenants.length) {
      setStatus("No tenants available.");
      return;
    }

    state.tenantId = Number(tenants[0].tenant_id);
    tenantSelect.value = String(state.tenantId);
    state.horizonDays = Number(horizonSelect.value);
    state.includeForecast = forecastToggle.checked;

    await loadCategoriesForTenant();
    await loadDashboard();
  } catch (err) {
    setStatus(`Initialization failed: ${err.message}`);
  }
}

init();
