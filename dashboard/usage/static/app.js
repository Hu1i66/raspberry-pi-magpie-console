const consoleRoot = document.querySelector("#magpie-app");
const scope = consoleRoot || document;
const apiBase = consoleRoot ? "/magpie" : "";
const nativeRoute = consoleRoot?.hasAttribute("data-writable") ? {
  origin: new URL(location.href),
  frame: document.querySelector("#native-route-frame"),
  selected: true,
  ready: false,
} : null;
if (nativeRoute) nativeRoute.origin.port = "18469";
const routeBrands = new Map(Object.entries({
  magpie: ["magpie", "Magpie"],
  codex: ["codex-color", "Codex"],
  openai: ["openai", "OpenAI"],
  dsh: ["deepseek-color", "DeepSeek Harness"],
  deepseek: ["deepseek-color", "DeepSeek"],
  "deepseek-harness": ["deepseek-color", "DeepSeek Harness"],
  workbuddy: ["workbuddy-color", "WorkBuddy"],
  "workbuddy-ai": ["workbuddy-color", "WorkBuddy AI"],
  claude: ["claude-color", "Claude"],
  "claude-code": ["claudecode-color", "Claude Code"],
  gemini: ["gemini-color", "Gemini"],
  "gemini-cli": ["geminicli-color", "Gemini CLI"],
  opencode: ["opencode", "OpenCode"],
  cursor: ["cursor", "Cursor"],
  openrouter: ["openrouter", "OpenRouter"],
  siliconflow: ["siliconcloud-color", "SiliconFlow"],
}));
const state = {
  tab: "overview",
  range: "24h",
  person: "",
  usagePerson: "",
  usageGateway: "",
  source: "",
  result: "",
  includeDisabled: false,
  page: 1,
  status: null,
  usageNames: new Map(),
  requests: null,
  liveSignature: "",
  routeGraphSignature: "",
  previousActive: new Map(),
  returningRoutes: new Map(),
  routeFlights: new Map(),
  routeLanes: new Map(),
  lastLivePayload: null,
  liveRevision: null,
  livePollController: null,
  livePollGeneration: 0,
  statusTimer: null,
  overviewTimer: null,
  statusRequest: null,
  summaryRequest: null,
  requestsRequest: null,
  refreshing: false,
  toastTimer: null,
};

const shutdownChannel = consoleRoot ? null : new BroadcastChannel("magpie-dashboard-close");
if (shutdownChannel) {
  shutdownChannel.onmessage = (event) => {
    if (event.data === "close") showDashboardClosed();
  };
}

const dateTimeFormatter = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

const fullDateTimeFormatter = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

const integerFormatter = new Intl.NumberFormat("zh-CN", {
  maximumFractionDigits: 0,
});

function byId(id) {
  return scope.querySelector(`#${id}`);
}

function make(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function svgIcon(name) {
  const namespace = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(namespace, "svg");
  const use = document.createElementNS(namespace, "use");
  use.setAttribute("href", `#icon-${name}`);
  svg.setAttribute("aria-hidden", "true");
  svg.appendChild(use);
  return svg;
}

function routeBrand(value) {
  return routeBrands.get(value?.trim().toLowerCase().replaceAll(" ", "-"));
}

function routeLogo(className, brand, fallback) {
  const badge = make("span", className);
  badge.setAttribute("aria-hidden", "true");
  if (!brand) {
    badge.append(svgIcon(fallback));
    return badge;
  }
  badge.classList.add("has-brand");
  const image = make("img");
  image.alt = "";
  image.src = apiBase + "/route-logos/" + brand[0] + ".svg";
  image.addEventListener("error", () => badge.replaceChildren(svgIcon(fallback)), { once: true });
  badge.append(image);
  return badge;
}

async function fetchJSON(url, options = {}) {
  const response = await fetch(apiBase + url, {
    cache: "no-store",
    ...options,
    headers: {
      Accept: "application/json",
      ...(options.headers || {}),
    },
  });
  if (!response.ok) {
    let message = `请求失败 (${response.status})`;
    try {
      const payload = await response.json();
      if (payload.error) message = payload.error;
    } catch {
      // Keep the HTTP status message.
    }
    throw new Error(message);
  }
  return response.json();
}

function formatInteger(value) {
  return integerFormatter.format(Number(value || 0));
}

function formatCompact(value) {
  const number = Number(value || 0);
  if (Math.abs(number) >= 10000) {
    const wan = number / 10000;
    if (Math.abs(wan) >= 9999.95) {
      return `${(number / 100000000).toFixed(1).replace(/\.0$/, "")}亿`;
    }
    return `${wan.toFixed(1).replace(/\.0$/, "")}万`;
  }
  return formatInteger(number);
}

function tokenCount(input, output, cacheRead, cacheWrite) {
  return Number(input || 0) + Number(output || 0)
    + Number(cacheRead || 0) + Number(cacheWrite || 0);
}

function formatTokenTotal(input, output, cacheRead, cacheWrite) {
  return formatCompact(tokenCount(input, output, cacheRead, cacheWrite));
}

function formatDateTime(value) {
  if (!value) return "还没用过";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return dateTimeFormatter.format(date);
}

function formatFullDateTime(value) {
  if (!value) return "不可用";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return fullDateTimeFormatter.format(date);
}

function formatRelative(value) {
  if (!value) return "还没同步成功";
  const date = new Date(value);
  if (Number.isNaN(date.getTime()) || date.getFullYear() < 2000) return "不可用";
  const seconds = Math.max(0, Math.round((Date.now() - date.getTime()) / 1000));
  if (seconds < 10) return "刚刚";
  if (seconds < 60) return `${seconds} 秒前`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟前`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时前`;
  return `${Math.floor(seconds / 86400)} 天前`;
}

function formatDuration(milliseconds) {
  if (milliseconds === null || milliseconds === undefined || milliseconds < 0) return "—";
  const value = Number(milliseconds);
  if (value < 1000) return `${formatInteger(value)} ms`;
  if (value < 60000) return `${(value / 1000).toFixed(value < 10000 ? 1 : 0)} s`;
  return `${Math.floor(value / 60000)}m ${Math.round((value % 60000) / 1000)}s`;
}

function formatCost(costs) {
  const labels = { USD: "$", CNY: "¥" };
  const entries = Object.entries(costs || {});
  if (!entries.length) return "不计价";
  return entries
    .map(([currency, amount]) => {
      const value = Number(amount || 0);
      const digits = value > 0 && value < 0.01 ? 6 : value < 1 ? 4 : 2;
      return `${labels[currency] || `${currency} `}${value.toFixed(digits)}`;
    })
    .join(" + ");
}

function formatPriceRange(bucket) {
  const low = formatCost(bucket.costs);
  return bucket.uncertain_price_requests
    ? `${low}–${formatCost(bucket.costs_max)}` : low;
}

function resultLabel(result) {
  return {
    success: "成功",
    failed: "失败",
    canceled: "取消",
    unknown: "未知",
    processing: "处理中",
  }[result] || "未知";
}

function resultChip(result) {
  return make(
    "span",
    `result-chip result-${result || "unknown"}`,
    resultLabel(result),
  );
}

function osLabel(value) {
  return {
    windows: "Windows",
    ubuntu: "Ubuntu",
    macos: "macOS",
    linux: "Linux",
  }[value] || value || "系统未知";
}

function sourceShort(sourceId) {
  return {
    sp970: "SP970",
    ubuntu: "Ubuntu",
    windows: "Windows",
  }[sourceId] || sourceId || "未知系统";
}

function showToast(message) {
  const toast = byId("magpie-toast");
  toast.textContent = message;
  toast.classList.add("is-visible");
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => toast.classList.remove("is-visible"), 2600);
}

function statusDot(className) {
  return make("span", `status-dot ${className || ""}`);
}

function sourceNode(iconName, name, detail, statusClass) {
  const item = make("div", "source-item");
  const icon = make("div", "source-icon");
  icon.appendChild(svgIcon(iconName));
  const copy = make("div", "source-copy");
  const title = make("div", "source-name");
  title.append(statusDot(statusClass), make("span", "", name));
  const meta = make("div", "source-detail", detail);
  copy.append(title);
  if (detail) copy.append(meta);
  item.append(icon, copy);
  return item;
}

function renderGatewayFilter(sources) {
  for (const [id, selected] of [["usage-gateway", state.usageGateway], ["source-filter", state.source]]) {
    const select = byId(id);
    const options = [new Option(id === "usage-gateway" ? "全部网关" : "全部来源", "")];
    for (const [key, source] of Object.entries(sources)) {
      options.push(new Option(source.label, key));
    }
    select.replaceChildren(...options);
    select.value = selected;
  }
  renderGatewayHistory();
}

function renderGatewayHistory() {
  const source = state.status?.sources?.[state.usageGateway];
  const detail = byId("usage-gateway-history");
  const historical = source?.availability === "offline" || source?.stale;
  detail.hidden = !historical;
  detail.textContent = historical && source.snapshot_end
    ? "历史记录截至 " + formatDateTime(source.snapshot_end)
    : historical ? "暂无可用快照" : "";
}

function renderStatus(payload) {
  state.status = payload;
  renderCodexPool(payload.codex_pool, payload.sources);
  const unified = payload.unified_gateway || {};
  const sources = payload.sources || {};
  const fragment = document.createDocumentFragment();
  const gatewayLabel = unified.reachable === true ? "可连接"
    : unified.reachable == null ? "正在探测" : consoleRoot ? "棒子探测未通" : "暂不可用";
  const gateway = sourceNode(
    "wifi", "共享网关", gatewayLabel,
    unified.reachable === true ? "online" : unified.reachable == null ? "unknown" : "error",
  );
  if (unified.error) gateway.title = unified.error;
  fragment.append(gateway);
  Object.values(sources).forEach((source) => {
    const offline = source.availability === "offline";
    const detail = offline ? (source.last_success ? `离线 · ${formatInteger(source.row_count)} 条历史` : "离线")
      : source.stale ? "同步失败"
      : source.last_success ? "" : "等待同步";
    const item = sourceNode(
      "server",
      source.label,
      detail,
      offline ? "offline" : source.stale ? "stale" : source.availability,
    );
    if (source.error) item.title = source.error;
    fragment.append(item);
  });
  byId("source-strip").replaceChildren(fragment);

  const collection = payload.collection || {};
  const syncTime = collection.last_refresh_finished;
  const sync = byId("last-sync");
  sync.textContent = collection.refreshing ? "正在同步"
    : collection.remote_refreshing ? "工位机同步中"
    : syncTime ? `同步于 ${formatRelative(syncTime)}` : "等待同步";
  sync.title = syncTime ? formatFullDateTime(syncTime) : "";
  scope.querySelector(".signal-dot").classList.toggle(
    "is-error",
    unified.reachable === false,
  );
  fillFilterOptions(payload);
  renderGatewayFilter(sources);
  renderUsagePeople(payload);
}

function renderCodexPool(pool, sources) {
  if (!pool) return;
  const accounts = pool.accounts || [];
  const source = sources?.[pool.source_id];
  const stale = pool.state !== "ready" || source?.availability === "offline";
  const count = pool.read_at ? `${accounts.length} 个账号` : "额度待同步";
  byId("codex-pool-count").textContent = stale && pool.read_at ? `${count} · 上次快照` : count;

  const meta = pool.read_at && (!consoleRoot || stale)
    ? [source?.label, `读取于 ${formatDateTime(pool.read_at)}（北京时间）`]
    : [];
  if (pool.state === "loading") meta.push("正在读取工位额度");
  else if (pool.state === "error") meta.push("额度读取失败");
  else if (pool.state === "offline" || source?.availability === "offline") meta.push("额度来源当前离线");
  if (!accounts.length && pool.read_at && !stale) meta.push("暂无账号");
  const metaNode = byId("codex-pool-meta");
  const metaText = meta.filter(Boolean).join(" · ");
  if (metaNode.textContent !== metaText) metaNode.textContent = metaText;

  const accountList = byId("codex-pool-accounts");
  if (accountList.dataset.readAt === pool.read_at) return;
  accountList.dataset.readAt = pool.read_at || "";
  accountList.replaceChildren(...accounts.map((account) => {
    const card = make("article", "codex-account");
    const plan = { plus: "Plus", pro: "Pro", prolite: "Pro Lite", team: "Business" }[account.plan];
    const header = make("div", "codex-account-name");
    header.append(make("h3", "", account.account || "账号名未返回"));
    if (account.plan) header.append(make("span", "", plan || account.plan));
    const windows = make("div", "codex-quota-windows");
    [
      ["five_hour", "5 小时"],
      ["seven_day", "7 天"],
    ].forEach(([key, label]) => {
      const window = account.windows?.[key];
      const remaining = window?.remaining;
      const item = make("div", "codex-quota-window");
      const title = make("div", "codex-quota-title");
      title.append(
        make("span", "", label),
        make("strong", "", remaining == null ? "未返回" : `剩 ${remaining}%`),
      );
      item.append(title);
      if (remaining != null) {
        const progress = make("progress", "codex-quota-progress");
        progress.max = 100;
        progress.value = remaining;
        progress.setAttribute("aria-label", `${label}剩余额度`);
        item.append(progress);
      }
      if (window) {
        item.append(make("span", "codex-quota-reset", window.resets_at
          ? `重置 ${formatDateTime(window.resets_at)}` : "重置时间未返回"));
      }
      windows.append(item);
    });
    card.append(header, windows);
    return card;
  }));
}

function fillFilterOptions(status) {
  const personSelect = byId("person-filter");
  const current = personSelect.value;
  const available = new Map();
  (status.people || []).forEach((person) => {
    if (person.enabled || state.includeDisabled) {
      available.set(person.id, person.name);
    }
  });
  const options = [new Option("全部人员", "")];
  if (status.has_unassigned) options.push(new Option("未归属", "unassigned"));
  Object.entries(status.person_groups || {}).forEach(([id, group]) => {
    const members = group.members.filter((member) => available.has(member));
    if (!members.length) return;
    options.push(new Option(group.name, id));
    const devices = make("optgroup");
    devices.label = `${group.name} · 设备`;
    members.forEach((member) => {
      devices.append(new Option(available.get(member), member));
      available.delete(member);
    });
    options.push(devices);
  });
  available.forEach((name, id) => options.push(new Option(name, id)));
  personSelect.replaceChildren(...options);
  if ([...personSelect.options].some((option) => option.value === current)) {
    personSelect.value = current;
  } else {
    personSelect.value = "";
    state.person = "";
  }
}

function filterQuery(includePage = false, forUsage = false) {
  const params = new URLSearchParams({
    range: state.range,
    person: forUsage ? state.usagePerson : state.person,
  });
  const source = forUsage ? state.usageGateway : state.source;
  if (source) params.set("source", source);
  if (!forUsage) {
    params.set("result", state.result);
    params.set("include_disabled", state.includeDisabled ? "1" : "0");
  }
  if (includePage) {
    params.set("page", String(state.page));
    params.set("page_size", "50");
  }
  return params.toString();
}

function renderUsagePeople(status) {
  const people = new Map((status.people || []).filter((person) => person.enabled)
    .map((person) => [person.id, person]));
  const choices = [{ id: "", name: "全部人员" }];
  for (const [id, group] of Object.entries(status.person_groups || {})) {
    const members = group.members.map((member) => people.get(member)).filter(Boolean);
    if (!members.length) continue;
    const states = members.map((member) => member.device_state);
    choices.push({ id, name: group.name, device_state: states.includes("online") ? "online"
      : states.every((value) => value === "offline") ? "offline" : "unknown" });
    for (const member of group.members) people.delete(member);
  }
  choices.push(...people.values());
  if (status.has_unassigned) choices.push({ id: "unassigned", name: "未归属" });

  state.usageNames = new Map(choices.map(({ id, name }) => [id, name]));
  const changedScope = !state.usageNames.has(state.usagePerson);
  if (changedScope) state.usagePerson = "";
  const list = byId("usage-people");
  const signature = JSON.stringify(choices.map(({ id, name, device_state }) => [id, name, device_state]));
  if (list.dataset.choices !== signature) {
    const focused = list.contains(document.activeElement) ? document.activeElement.dataset.person : null;
    list.dataset.choices = signature;
    list.replaceChildren(...choices.map(({ id, name, device_state }) => {
      const button = make("button", "usage-person");
      button.type = "button";
      button.dataset.person = id;
      if (device_state) {
        const dot = statusDot(device_state);
        button.title = { online: "在线", offline: "离线", unknown: "在线状态未知" }[device_state] || "";
        dot.setAttribute("aria-hidden", "true");
        button.append(dot);
      }
      button.append(document.createTextNode(name));
      return button;
    }));
    Array.from(list.children).find((item) => item.dataset.person === focused)?.focus({ preventScroll: true });
  }
  updateUsageSelection();
  if (changedScope && state.tab === "overview") loadOverview().catch((error) => showToast(error.message));
}

function updateUsageSelection() {
  byId("usage-people").querySelectorAll("button").forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.person === state.usagePerson));
  });
}

function summarizeMachines(machines) {
  const totals = { requests: 0, tokens: 0, costs: {}, costs_max: {}, uncertain_price_requests: 0 };
  for (const machine of machines) {
    totals.requests += machine.requests || 0;
    totals.tokens += tokenCount(machine.input_tokens, machine.output_tokens,
      machine.cache_read_tokens, machine.cache_write_tokens);
    totals.uncertain_price_requests += machine.uncertain_price_requests || 0;
    for (const field of ["costs", "costs_max"]) {
      for (const [currency, amount] of Object.entries(machine[field] || {})) {
        totals[field][currency] = (totals[field][currency] || 0) + amount;
      }
    }
  }
  return totals;
}

function renderUsageComparison(machines, latestRequestTimes) {
  const section = byId("usage-comparison");
  section.hidden = Boolean(state.usagePerson);
  if (section.hidden) return;

  const focused = section.contains(document.activeElement) ? document.activeElement.dataset.person : null;
  const cards = [];
  for (const [id, name] of state.usageNames) {
    if (!id || id === "unassigned") continue;
    const members = state.status?.person_groups?.[id]?.members || [id];
    const totals = summarizeMachines(machines.filter((machine) => members.includes(machine.person_id)));
    const card = make("article", "usage-comparison-card");
    const title = make("h3");
    const button = make("button", "usage-comparison-name", name);
    button.type = "button";
    button.dataset.person = id;
    button.append(svgIcon("chevron-right"));
    title.append(button);

    const metrics = make("dl", "usage-comparison-metrics");
    const token = formatCompact(totals.tokens);
    for (const [label, value, exact] of [
      ["请求数", formatInteger(totals.requests)],
      ["总 Token", token, formatInteger(totals.tokens)],
      ["GPT 估算费用", totals.requests ? formatPriceRange(totals) : "—"],
    ]) {
      const row = make("div");
      const valueNode = make("dd", "", value);
      if (exact && value !== exact) valueNode.title = exact;
      row.append(make("dt", "", label), valueNode);
      metrics.append(row);
    }
    let latest = "";
    for (const member of members) {
      const time = latestRequestTimes[member];
      if (time && time > latest) latest = time;
    }
    const lastCall = latest ? `最近调用 ${formatDateTime(latest)}` : "暂无调用记录";
    card.append(title, make("p", "usage-comparison-last", lastCall), metrics);
    cards.push(card);
  }
  section.replaceChildren(...cards);
  if (focused !== null) {
    [...section.querySelectorAll("button")].find((button) => button.dataset.person === focused)
      ?.focus({ preventScroll: true });
  }
}

function renderSummary(payload) {
  const total = payload.totals || {};
  const machines = payload.machines || [];
  const unassigned = state.usagePerson ? 0 : (payload.people?.unassigned?.requests || 0);
  const group = state.status?.person_groups?.[state.usagePerson];
  const modelScope = group?.gpt_only_members ? "Mac 仅计远程" : group?.gpt_only ? "仅 GPT" : "";
  byId("usage-scope").textContent = state.usageNames.get(state.usagePerson) || "全部人员";
  const caption = [modelScope, unassigned && `${formatInteger(unassigned)} 条未归属`]
    .filter(Boolean).join(" · ");
  byId("total-caption").textContent = caption;
  byId("total-caption").hidden = !caption;
  byId("total-requests").textContent = formatInteger(total.requests);
  byId("total-results").textContent = "成功 " + formatInteger(total.success) +
    " · 失败 " + formatInteger(total.failed) + " · 取消 " + formatInteger(total.canceled);
  byId("total-token").textContent = formatTokenTotal(total.input_tokens, total.output_tokens,
    total.cache_read_tokens, total.cache_write_tokens);
  byId("total-token-detail").textContent = "输入 " + formatCompact(total.input_tokens) +
    " · 输出 " + formatCompact(total.output_tokens) +
    " · 缓存 " + formatCompact(Number(total.cache_read_tokens || 0) + Number(total.cache_write_tokens || 0));
  byId("total-cost").textContent = total.requests ? formatPriceRange(summarizeMachines(machines)) : "—";
  byId("total-image").textContent = formatInteger(total.image_requests);
  renderUsageComparison(machines, payload.latest_request_times || {});
  byId("usage-devices").hidden = !state.usagePerson;
  if (state.usagePerson) renderMachines(machines);
  renderTrend(payload.trend || []);
  renderModels(payload.models || []);
}

function machineModelRow(model) {
  const row = make("div", "machine-model-row");
  const copy = make("div", "machine-model-copy");
  const modelTitle = make("div", "machine-model-title");
  modelTitle.append(
    make("strong", "", model.model),
    make("span", "", model.provider),
  );
  const details = make("p");
  details.append(
    make("span", "", `总 ${formatTokenTotal(
      model.input_tokens,
      model.output_tokens,
      model.cache_read_tokens,
      model.cache_write_tokens,
    )}`),
    make("span", "", `入 ${formatCompact(model.input_tokens)}`),
    make("span", "", `出 ${formatCompact(model.output_tokens)}`),
    make("span", "", `缓存 ${formatCompact(model.cache_read_tokens)}`),
  );
  if (model.reasoning_tokens) {
    details.appendChild(make("span", "", `推理 ${formatCompact(model.reasoning_tokens)}`));
  }
  if (model.image_requests) {
    details.appendChild(make("span", "image-count", `生图 ${formatInteger(model.image_requests)} 次`));
  }
  copy.append(modelTitle, details);
  const price = make("div", "machine-model-price");
  const priced = model.priced_requests || 0;
  const unpriced = model.unpriced_requests || 0;
  price.appendChild(
    make(
      "strong",
      "",
      priced ? `${unpriced ? "部分 " : ""}${formatPriceRange(model)}` : "不计价",
    ),
  );
  price.appendChild(
    make(
      "small",
      "",
      priced
        ? unpriced
          ? "GPT 可计价，其余只记 Token"
          : model.uncertain_price_requests
            ? `${model.uncertain_price_requests} 条缓存写入期限未知 · 显示范围`
            : model.pricing_sources.join(" · ")
        : unpriced
          ? "只记录 Token"
          : "等待结果",
    ),
  );
  row.append(copy, price);
  return row;
}

function renderMachines(machines) {
  const grid = byId("machine-grid");
  const openModels = new Set([...grid.querySelectorAll("details[open]")].map((item) => item.dataset.machine));
  grid.replaceChildren(...(machines.length
    ? machines.map((machine) => machineCard(machine, openModels))
    : [make("p", "empty-state", "这个时段没有设备记录")]));
}

function machineCard(machine, openModels) {
  const card = make("article", "machine-card");
  const head = make("div", "machine-head");
  const title = make("div");
  title.append(
    make("h3", "", machine.machine_name),
    make(
      "span",
      "",
      `${formatInteger(machine.requests)} 次请求 · ${
        machine.last_request_at
          ? `最近 ${formatDateTime(machine.last_request_at)}`
          : "还没有请求"
      }`,
    ),
  );
  const totalCost = make("div", "machine-total-cost");
  totalCost.append(
    make("span", "", "GPT 估算"),
    make("strong", "", machine.requests ? formatPriceRange(machine) : "—"),
  );
  head.append(title, totalCost);

  const tokenGrid = make("div", "machine-token-grid");
  [
    ["总 Token", tokenCount(
      machine.input_tokens,
      machine.output_tokens,
      machine.cache_read_tokens,
      machine.cache_write_tokens,
    )],
    ["输入", machine.input_tokens],
    ["输出", machine.output_tokens],
    ["缓存读取", machine.cache_read_tokens],
    ["缓存写入", machine.cache_write_tokens],
  ].forEach(([label, value]) => {
    const token = make("div");
    token.append(make("span", "", label), make("strong", "", formatCompact(value)));
    tokenGrid.appendChild(token);
  });

  card.append(head, tokenGrid);
  if (machine.models?.length) {
    const models = make("details", "machine-models machine-other-models");
    models.dataset.machine = machine.person_id + ":" + machine.client_os;
    models.open = openModels.has(models.dataset.machine);
    const summary = make("summary");
    summary.append(document.createTextNode("模型明细"),
      make("span", "", machine.models.length + " 个模型"));
    models.append(summary, ...machine.models.map(machineModelRow));
    card.append(models);
  }
  return card;
}

function svgNode(tag, attributes = {}) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  Object.entries(attributes).forEach(([key, value]) => node.setAttribute(key, value));
  return node;
}

function renderTrend(trend) {
  const container = byId("trend-chart");
  if (!trend.length || trend.every((day) => day.success + day.failed + day.canceled + day.unknown === 0)) {
    container.replaceChildren(
      make("div", "chart-empty", "这段时间没有请求"),
    );
    return;
  }
  const width = 780;
  const height = 255;
  const left = 38;
  const right = 12;
  const top = 18;
  const bottom = 35;
  const plotWidth = width - left - right;
  const plotHeight = height - top - bottom;
  const totals = trend.map((day) => day.success + day.failed + day.canceled + day.unknown);
  const maxValue = Math.max(...totals, 1);
  const roundedMax = Math.max(1, Math.ceil(maxValue / 4) * 4);
  const svg = svgNode("svg", {
    viewBox: `0 0 ${width} ${height}`,
    role: "img",
    "aria-label": "每日请求结果柱状图",
  });

  [0, 0.25, 0.5, 0.75, 1].forEach((ratio) => {
    const y = top + plotHeight * (1 - ratio);
    svg.appendChild(
      svgNode("line", {
        x1: left,
        y1: y,
        x2: width - right,
        y2: y,
        class: "chart-grid-line",
      }),
    );
    const label = svgNode("text", {
      x: left - 8,
      y: y + 3,
      "text-anchor": "end",
    });
    label.textContent = formatCompact(Math.round(roundedMax * ratio));
    svg.appendChild(label);
  });

  const count = trend.length;
  const slotWidth = plotWidth / count;
  const barWidth = Math.min(count === 1 ? 110 : 34, slotWidth * 0.68);
  const labelEvery = Math.max(1, Math.ceil(count / 8));
  trend.forEach((day, index) => {
    const total = day.success + day.failed + day.canceled + day.unknown;
    const x = left + slotWidth * index + (slotWidth - barWidth) / 2;
    let y = top + plotHeight;
    const segments = [
      ["success", "var(--blue)"],
      ["failed", "var(--danger)"],
      ["canceled", "var(--warning)"],
      ["unknown", "var(--unknown)"],
    ];
    segments.forEach(([key, color]) => {
      const value = day[key];
      if (!value) return;
      const segmentHeight = (value / roundedMax) * plotHeight;
      y -= segmentHeight;
      const rect = svgNode("rect", {
        x,
        y,
        width: barWidth,
        height: Math.max(1.5, segmentHeight),
        rx: segments.indexOf(segments.find((segment) => segment[0] === key)) === 0 ? 3 : 0,
        fill: color,
      });
      const title = svgNode("title");
      title.textContent = `${day.date} ${resultLabel(key)} ${value}`;
      rect.appendChild(title);
      svg.appendChild(rect);
    });
    if (index % labelEvery === 0 || index === count - 1) {
      const label = svgNode("text", {
        x: x + barWidth / 2,
        y: height - 12,
        "text-anchor": "middle",
      });
      label.textContent = day.date.slice(5);
      svg.appendChild(label);
    }
    if (total === 0) {
      const tick = svgNode("rect", {
        x,
        y: top + plotHeight - 2,
        width: barWidth,
        height: 2,
        rx: 1,
        fill: "var(--line)",
      });
      svg.appendChild(tick);
    }
  });
  container.replaceChildren(svg);
}

function renderModels(models) {
  byId("model-list").replaceChildren(...(models.length
    ? models.map((item) =>
        make("span", "model-tag", item.model + " · " + formatInteger(item.requests) + " 次"))
    : [make("span", "model-tag", "没有模型记录")]));
}

function renderRequests(payload) {
  state.requests = payload;
  const body = byId("magpie-request-rows");
  if (!payload.rows.length) {
    const row = make("tr");
    const cell = make("td", "table-empty", "没有符合条件的请求");
    cell.colSpan = 7;
    row.appendChild(cell);
    body.replaceChildren(row);
  } else {
    body.replaceChildren(
      ...payload.rows.map((request) => {
        const row = make("tr", "request-row");
        row.tabIndex = 0;
        row.dataset.source = request.source_id;
        row.dataset.row = request.source_row;
        row.setAttribute("aria-label", `查看 ${request.person_name} 的请求详情`);

        const time = make("td");
        time.append(
          make("div", "mono", formatDateTime(request.request_time)),
          make("span", "visually-muted", request.kind || "request"),
        );
        const person = make("td", "table-person");
        person.append(
          make("strong", "", request.person_name),
          make("span", "", osLabel(request.client_os)),
        );
        const source = make("td");
        source.append(make("strong", "", sourceShort(request.source_id)));
        const model = make("td", "model-path");
        model.append(
          make("strong", "", request.served_model || request.requested_model || "未知模型"),
          make(
            "span",
            "",
            request.is_image ? `生图 · ${request.requested_model || ""}` : request.requested_model || "",
          ),
        );
        if (request.provider_account) model.appendChild(make("span", "", request.provider_account));
        const tokens = make("td", "request-token-cell");
        const tokenTotal = formatTokenTotal(request.input_tokens, request.output_tokens,
          request.cache_read_tokens, request.cache_write_tokens);
        tokens.append(
          make("strong", "", `总计 ${tokenTotal}`),
          make("span", "", `入 ${formatCompact(request.input_tokens)} · 出 ${formatCompact(request.output_tokens)}`),
          make("span", "", `缓读 ${formatCompact(request.cache_read_tokens)} · 缓写 ${formatCompact(request.cache_write_tokens)}`),
        );
        tokens.title = `总计 ${formatInteger(tokenCount(
          request.input_tokens,
          request.output_tokens,
          request.cache_read_tokens,
          request.cache_write_tokens,
        ))}，输入 ${formatInteger(request.input_tokens)}，输出 ${formatInteger(request.output_tokens)}，缓存读取 ${formatInteger(request.cache_read_tokens)}，缓存写入 ${formatInteger(request.cache_write_tokens)}`;
        const result = make("td");
        result.appendChild(resultChip(request.result));
        const duration = make("td", "mono", formatDuration(request.duration_ms));
        row.append(time, person, source, model, tokens, result, duration);
        const open = () => openRequest(request);
        row.addEventListener("click", open);
        row.addEventListener("keydown", (event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            open();
          }
        });
        return row;
      }),
    );
  }
  byId("request-count").textContent = `${formatInteger(payload.total)} 条 · 每页 ${payload.page_size} 条`;
  byId("page-label").textContent = `第 ${payload.page} / ${payload.pages} 页`;
  byId("page-prev").disabled = payload.page <= 1;
  byId("page-next").disabled = payload.page >= payload.pages;
  byId("export-link").href = `${apiBase}/api/export.csv?${filterQuery(false)}`;
}

function detailField(label, value, code = false) {
  const field = make("div", "detail-field");
  field.appendChild(make("span", "", label));
  field.appendChild(make(code ? "code" : "strong", "", value ?? "不可用"));
  return field;
}

function detailSection(title, fields) {
  const section = make("section", "detail-section");
  section.appendChild(make("h3", "", title));
  const grid = make("div", "detail-grid");
  fields.forEach((field) => grid.appendChild(field));
  section.appendChild(grid);
  return section;
}

function timingFields(attempt) {
  const net = attempt.net || {};
  const fields = [
    ["排队等空位", attempt.queued],
    ["Magpie 内部", net.own],
    ["等待此前请求", net.before],
    ["等待连接", net.pool],
    ["DNS", net.dns],
    ["连接上游", net.connect],
    ["TLS 握手", net.tls],
    ["发送请求", net.send],
    ["等待上游首字节", net.wait],
    ["从发起到首字节", net.head],
    ["从发起到首内容", attempt.ttft],
    ["从发起到首段文本", attempt.firstText],
    ["内容传输时长", attempt.flow],
    ["本次上游总耗时", attempt.ms],
  ];
  return fields.filter(([, value]) => typeof value === "number" && value > 0)
    .map(([label, value]) => detailField(label, formatDuration(value), true));
}

async function openRequest(request) {
  const drawer = byId("request-drawer");
  const backdrop = byId("drawer-backdrop");
  backdrop.hidden = false;
  drawer.setAttribute("aria-hidden", "false");
  requestAnimationFrame(() => drawer.classList.add("is-open"));
  byId("drawer-title").textContent = `${request.person_name} · ${resultLabel(request.result)}`;
  byId("drawer-body").replaceChildren(make("div", "drawer-loading", "正在读这条请求"));
  byId("drawer-close").focus();
  try {
    const row = await fetchJSON(
      `/api/requests/${encodeURIComponent(request.source_id)}/${request.source_row}`,
    );
    const sections = [
      detailSection("请求", [
        detailField("时间", formatFullDateTime(row.request_time)),
        detailField("人员", row.person_name),
        detailField("客户端系统", osLabel(row.client_os)),
        detailField("记录来源", sourceShort(row.source_id)),
        detailField("请求模型", row.requested_model || "不可用", true),
        detailField("实际模型", row.served_model || "不可用", true),
        detailField("回答账号", row.provider_account || "上游未提供", true),
      ]),
      detailSection("结果与耗时", [
        detailField("结果", resultLabel(row.result)),
        detailField("HTTP 状态", row.http_status ?? "不可用", true),
        detailField("网关耗时", formatDuration(row.duration_ms), true),
        detailField("首字耗时", formatDuration(row.ttft_ms), true),
        detailField("重试次数", row.tries ?? "不可用", true),
        detailField("Handed on", row.handed_on === null ? "不可用" : row.handed_on ? "是" : "否"),
      ]),
      detailSection("Token 与记录", [
        detailField("总 Token", `${formatTokenTotal(
          row.input_tokens,
          row.output_tokens,
          row.cache_read_tokens,
          row.cache_write_tokens,
        )}（${formatInteger(tokenCount(
          row.input_tokens,
          row.output_tokens,
          row.cache_read_tokens,
          row.cache_write_tokens,
        ))}）`, true),
        detailField("输入", `${formatCompact(row.input_tokens)}（${formatInteger(row.input_tokens)}）`, true),
        detailField("输出", `${formatCompact(row.output_tokens)}（${formatInteger(row.output_tokens)}）`, true),
        detailField("缓存读取", `${formatCompact(row.cache_read_tokens)}（${formatInteger(row.cache_read_tokens)}）`, true),
        detailField("缓存写入", `${formatCompact(row.cache_write_tokens)}（${formatInteger(row.cache_write_tokens)}）`, true),
        detailField("推理", `${formatCompact(row.reasoning_tokens)}（${formatInteger(row.reasoning_tokens)}）`, true),
        detailField("GPT 标准价估算", row.pricing?.available
          ? formatPriceRange({costs: {USD: row.pricing.amount_min}, costs_max: {USD: row.pricing.amount_max}, uncertain_price_requests: !row.pricing.exact})
          : "不计价", true),
        detailField("计价说明", row.pricing?.reason || (row.pricing?.price_band === "long" ? "长上下文价" : "标准上下文价")),
        detailField(
          "Magpie 日志金额",
          row.cost_usd === null ? "不可用" : `$${Number(row.cost_usd).toFixed(6)}`,
          true,
        ),
        detailField("Route ID", row.route_id || "不可用", true),
        detailField("密钥名称", row.caller_key_name || "不可用", true),
      ]),
    ];
    const timing = row.route_timing;
    if (timing?.tries?.length) {
      timing.tries.forEach((attempt, index) => {
        const fields = timingFields(attempt);
        const section = detailSection(`链路耗时 · 上游尝试 ${index + 1}`, [
          detailField("上游模型", attempt.served || attempt.model || "未知", true),
          detailField("回答账号", attempt.account || row.provider_account || "上游未提供", true),
          detailField("状态", attempt.status ?? "未知", true),
          ...fields,
        ]);
        if (!attempt.net) section.appendChild(make("p", "scope-note", "这次调用没有提供网络分段数据。"));
        sections.splice(sections.length - 1, 0, section);
      });
    } else {
      const section = detailSection("链路耗时", []);
      section.appendChild(make("p", "scope-note", "没有采集到这条请求的分段耗时；原有网关总耗时仍显示在上方。"));
      sections.splice(sections.length - 1, 0, section);
    }
    const timingNote = make("p", "scope-note", "分段从 Magpie 收到请求后开始。客户端连不上网关时，这里不会有该请求的记录。");
    sections.splice(sections.length - 1, 0, timingNote);
    if (row.error_type || row.error_message) {
      const errorSection = make("section", "detail-section");
      errorSection.appendChild(make("h3", "", "错误信息"));
      if (row.error_type) {
        const type = make("div", "detail-field");
        type.append(make("span", "", "错误类型"), make("code", "", row.error_type));
        errorSection.appendChild(type);
      }
      if (row.error_message) {
        errorSection.appendChild(make("div", "error-box", row.error_message));
      }
      sections.push(errorSection);
    }
    byId("drawer-title").textContent = `${row.person_name} · ${resultLabel(row.result)}`;
    byId("drawer-body").replaceChildren(...sections);
  } catch (error) {
    byId("drawer-body").replaceChildren(
      make("div", "error-box", `读取详情失败：${error.message}`),
    );
  }
}

function closeDrawer() {
  const drawer = byId("request-drawer");
  drawer.classList.remove("is-open");
  drawer.setAttribute("aria-hidden", "true");
  byId("drawer-backdrop").hidden = true;
}

async function loadStatus() {
  if (!state.statusRequest) {
    state.statusRequest = fetchJSON("/api/status").then((payload) => {
      const previous = state.status?.collection?.usage_revision;
      const revision = payload.collection?.usage_revision;
      renderStatus(payload);
      if (!document.hidden && previous != null && revision != null && revision !== previous
          && (dashboardVisible() || state.tab === "overview")) {
        loadOverview().catch((error) => { if (dashboardVisible()) showToast(error.message); });
      }
      return payload;
    }).finally(() => { state.statusRequest = null; });
  }
  return state.statusRequest;
}

async function loadSummary() {
  const query = filterQuery(false, true);
  const content = byId("usage-content");
  if (content.dataset.query !== query) content.setAttribute("aria-busy", "true");
  const key = `${state.status?.collection?.usage_revision}:${query}`;
  if (state.summaryRequest?.key === key) return state.summaryRequest.promise;
  const request = { key, promise: fetchJSON(`/api/summary?${query}`) };
  state.summaryRequest = request;
  try {
    const payload = await request.promise;
    if (state.summaryRequest !== request || state.tab !== "overview" || query !== filterQuery(false, true)) return;
    renderSummary(payload);
    content.dataset.query = query;
  } finally {
    if (state.summaryRequest === request) {
      state.summaryRequest = null;
      if (query === filterQuery(false, true)) content.setAttribute("aria-busy", "false");
    }
  }
}

async function loadRequests() {
  const query = filterQuery(true);
  const key = `${state.status?.collection?.usage_revision}:${query}`;
  if (state.requestsRequest?.key === key) return state.requestsRequest.promise;
  const request = { key, promise: fetchJSON(`/api/requests?${query}`) };
  state.requestsRequest = request;
  try {
    const payload = await request.promise;
    if (state.requestsRequest === request && state.tab === "requests" && query === filterQuery(true)) renderRequests(payload);
  } finally {
    if (state.requestsRequest === request) state.requestsRequest = null;
  }
}

async function loadOverview() {
  if (state.tab === "overview") await loadSummary();
  else if (state.tab === "requests") await loadRequests();
}

async function loadDiagnostics() {
  const payload = await fetchJSON("/api/diagnostics");
  const list = byId("diagnostic-records");
  if (!payload.records.length) {
    const empty = make("div", "empty-state");
    empty.append(make("h3", "", "还没有客户端连接记录"),
      make("p", "", "先在待检查的电脑运行诊断工具，再导入生成的 JSONL 日志。连接失败时记录也会留在那台电脑上。"));
    list.replaceChildren(empty);
    return;
  }
  const labels = {
    dns: "域名解析", unified_tcp: "统一入口 TCP", unified_http: "统一入口 HTTP",
    vip_http: "Service IP HTTP", ubuntu_ping: "Ubuntu 节点探测", ubuntu_tcp: "Ubuntu 端口",
    ubuntu_http: "Ubuntu 网关", windows_ping: "Windows 节点探测", windows_tcp: "Windows 端口",
    windows_http: "Windows 网关",
  };
  list.replaceChildren(...payload.records.map((record) => {
    const card = make("article", "live-route");
    const head = make("div", "route-headline");
    head.append(make("strong", "", `${record.person_name} · ${osLabel(record.client_os)}`),
      make("small", "", formatFullDateTime(record.time)));
    const finding = make("div", "diagnostic-finding");
    finding.append(resultChip(record.assessment.level === "success" ? "success"
      : record.assessment.level === "failed" ? "failed" : "unknown"),
      make("strong", "", record.assessment.label));
    const grid = make("div", "detail-grid");
    grid.appendChild(detailField("客户端 Tailscale", record.tailscale_state));
    Object.entries(record.probes).forEach(([key, probe]) => {
      const status = probe.status ? `HTTP ${probe.status}` : probe.ok === true ? "可达"
        : probe.ok === false ? `失败${probe.error ? ` · ${probe.error}` : ""}` : "没测到";
      grid.appendChild(detailField(labels[key] || key, `${status} · ${formatDuration(probe.ms)}`));
    });
    card.append(head, finding, make("p", "scope-note", record.assessment.detail), grid);
    return card;
  }));
}

async function importDiagnostics(event) {
  const file = event.target.files?.[0];
  if (!file) return;
  try {
    if (file.size > 1_500_000) throw new Error("单个日志最多 1.5 MB，请按天导入");
    const contents = (await file.text()).replace(/^\uFEFF/, "");
    const records = contents.split(/\r?\n/).filter((line) => line.trim()).map((line) => JSON.parse(line));
    const headers = { "Content-Type": "application/json" };
    if (!consoleRoot) headers["X-Dashboard-Control"] = (await fetchJSON("/api/control")).token;
    const result = await fetchJSON("/api/diagnostics/import", {
      method: "POST",
      headers,
      body: JSON.stringify({ records }),
    });
    await loadDiagnostics();
    showToast(`已新增 ${result.imported} 条，重复记录自动跳过`);
  } catch (error) {
    showToast(`导入失败：${error.message}`);
  } finally {
    event.target.value = "";
  }
}

function stopLivePolling() {
  state.livePollGeneration += 1;
  if (state.livePollController) {
    state.livePollController.abort();
    state.livePollController = null;
  }
}

function renderLiveError(error) {
  state.liveSignature = "";
  state.routeGraphSignature = "";
  state.previousActive.clear();
  state.returningRoutes.clear();
  state.routeFlights.clear();
  state.routeLanes.clear();
  state.lastLivePayload = null;
  const routes = byId("live-routes");
  routes.firstElementChild?._routeWireObserver?.disconnect();
  const empty = make("div", "empty-state");
  empty.append(
    svgIcon("x"),
    make("h3", "", "现在看不到实时请求"),
    make("p", "", error.message),
  );
  routes.replaceChildren(empty);
  byId("live-activity").hidden = true;
}

async function pollLive() {
  if (state.tab !== "live" || !dashboardVisible()) return;
  stopLivePolling();
  const generation = state.livePollGeneration;
  const controller = new AbortController();
  state.livePollController = controller;
  while (state.tab === "live" && dashboardVisible() && generation === state.livePollGeneration) {
    const params = new URLSearchParams();
    if (state.liveRevision !== null) {
      params.set("after", String(state.liveRevision));
      params.set("wait", "1");
    }
    const query = params.size ? `?${params}` : "";
    try {
      const payload = await fetchJSON(`/api/live${query}`, {
        signal: controller.signal,
      });
      if (generation !== state.livePollGeneration) return;
      if (payload.stopped) {
        if (consoleRoot) renderLiveError(new Error("采集服务已停止"));
        else showDashboardClosed();
        return;
      }
      if (payload.revision === undefined) {
        throw new Error("实时接口缺少 revision");
      }
      const revision = Number(payload.revision);
      if (state.liveRevision !== null && revision < state.liveRevision) {
        state.liveSignature = "";
      }
      state.liveRevision = revision;
      renderLive(payload);
    } catch (error) {
      if (error.name === "AbortError" || generation !== state.livePollGeneration) return;
      renderLiveError(error);
      await new Promise((resolve) => {
        const timer = setTimeout(resolve, 3000);
        controller.signal.addEventListener(
          "abort",
          () => {
            clearTimeout(timer);
            resolve();
          },
          { once: true },
        );
      });
    }
  }
}

function liveSourceStateLabel(sourceState) {
  return {
    connecting: "连接中",
    live: "在线",
    stale: "掉线了",
    unavailable: "没连上",
  }[sourceState] || "状态未知";
}

function routingLabel(value) {
  return {
    order: "按顺序",
    smart: "智能选择",
    rotate: "轮流使用",
    usage: "按余量选择",
    pace: "按消耗速度",
    weight: "按权重选择",
    free: "优先空闲",
    fast: "优先速度",
    cheap: "优先便宜",
    drain: "优先消耗余额",
    expiring: "优先到期额度",
  }[value] || value || "自动选择";
}

function routeCurvePath(start, end) {
  const dx = end.x - start.x;
  return `M ${start.x.toFixed(1)} ${start.y.toFixed(1)}`
    + ` C ${(start.x + dx * 0.42).toFixed(1)} ${start.y.toFixed(1)}`
    + ` ${(end.x - dx * 0.42).toFixed(1)} ${end.y.toFixed(1)}`
    + ` ${end.x.toFixed(1)} ${end.y.toFixed(1)}`;
}

function routeBird(returning) {
  const bird = svgNode("svg", {
    viewBox: "-35 -24 40 31",
    class: returning ? "is-returning" : "",
    "aria-hidden": "true",
  });
  const lift = svgNode("g", { class: "route-bird-lift" });
  const flyer = svgNode("g", { transform: "scale(1.08) translate(-6.5 3.2)" });
  flyer.append(
    svgNode("path", {
      class: "route-bird-wing far",
      d: "M-14.5 -3.4C-16.5 -9.5 -14.2 -15 -8.6 -18.6C-9.4 -12.6 -9.6 -7.4 -9.2 -3.2Z",
    }),
    svgNode("path", {
      class: "route-bird-tail",
      d: "M-31.5 3.1L-18.6 -1.8L-17.4 1.2L-30.8 4.6Z",
    }),
    svgNode("ellipse", { class: "route-bird-body", cx: "-12.2", cy: "-1.4", rx: "7.6", ry: "3.9" }),
    svgNode("ellipse", { class: "route-bird-belly", cx: "-12.8", cy: "0.4", rx: "4.3", ry: "1.6" }),
    svgNode("circle", { class: "route-bird-body", cx: "-4.9", cy: "-3.7", r: "3.1" }),
    svgNode("path", {
      class: "route-bird-beak",
      d: "M-2.3 -4.8L1.4 -3.3L-2.3 -2.2Z",
    }),
    svgNode("circle", { class: "route-bird-eye", cx: "-4.5", cy: "-4.4", r: "0.55" }),
  );
  const nearWing = svgNode("g", { class: "route-bird-wing near" });
  nearWing.append(
    svgNode("path", {
      d: "M-15.6 -3.2C-17.8 -10.2 -15.2 -16.4 -8.4 -20.4C-9.3 -13.6 -9.4 -7.8 -8.8 -2.8Z",
    }),
    svgNode("path", {
      class: "route-bird-wing-bar",
      d: "M-14.6 -5.6C-15.4 -10.4 -13.8 -14.4 -10.4 -17.2",
    }),
  );
  flyer.append(
    nearWing,
    svgNode("circle", {
      class: "route-cargo-dot",
      cx: "3",
      cy: "-3.3",
      r: returning ? "2" : "2.3",
    }),
  );
  lift.appendChild(flyer);
  bird.appendChild(lift);
  return bird;
}

function queueRouteFlights(events, flights, now) {
  const times = events.map((event) => event.time).filter(Number.isFinite);
  const first = Math.min(...times);
  const span = Math.max(...times) - first;
  for (const event of events) {
    const queue = (flights.get(event.key) || []).filter((flight) => flight.endsAt > now);
    // A poll can contain several events. Preserve their relative spacing within a short window.
    const delay = Number.isFinite(event.time) && span > 0
      ? (event.time - first) * Math.min(1, 360 / span)
      : 0;
    const startsAt = Math.max(now + delay, queue.at(-1)?.endsAt ?? now);
    const duration = event.leg === "inbound" ? 1000 : event.leg === "outbound" ? 1400 : 2200;
    Object.assign(event, { startsAt, endsAt: startsAt + duration, duration });
    queue.push(event);
    flights.set(event.key, queue);
  }
}

function routeFlightEvent(key, route, previous) {
  const attempt = (route.tries || []).at(-1);
  const started = Date.parse(route.time);
  if (route.result !== "processing") {
    return previous && {
      key, phase: "return", leg: attempt ? "full" : "inbound",
      time: route.ms == null ? NaN : started + route.ms,
      failed: route.result !== "success",
    };
  }
  if (!previous) {
    return { key, phase: "send", leg: attempt ? "full" : "inbound", time: started };
  }
  if (attempt && route.tries.length > (previous.tries || []).length) {
    return { key, phase: "send", leg: "outbound", time: Date.parse(attempt.start) };
  }
  return null;
}

function liveRouteKey(route) {
  return `${route.source_id}:${route.id}`;
}

function groupLiveRoutes(routes) {
  const lanes = new Map();
  for (const route of routes) {
    // Older gateways may omit the client session. Same person/model is insufficient evidence.
    const key = route.session_ref
      ? JSON.stringify([route.source_id, route.callerKey || route.callerKeyName || "",
        route.agent || "", route.session_ref])
      : liveRouteKey(route);
    if (!lanes.has(key)) lanes.set(key, []);
    lanes.get(key).push(route);
  }
  return lanes;
}

function drawRouteWires(canvas) {
  if (!canvas.isConnected) return;
  const canvasRect = canvas.getBoundingClientRect();
  const hub = canvas.querySelector(".route-hub");
  if (!hub || !canvasRect.width || !canvasRect.height) return;
  const hubRect = hub.getBoundingClientRect();
  const hubLeft = { x: hubRect.left - canvasRect.left - 5, y: hubRect.top - canvasRect.top + hubRect.height / 2 };
  const hubRight = { x: hubRect.right - canvasRect.left + 5, y: hubLeft.y };
  const clients = canvas.querySelectorAll(".route-client[data-route-keys]");
  const providers = new Map();
  for (const provider of canvas.querySelectorAll(".route-provider[data-route-keys]")) {
    for (const key of JSON.parse(provider.dataset.routeKeys)) providers.set(key, provider);
  }
  let layer = canvas.querySelector(".route-wire-layer");
  if (!layer) {
    layer = make("div", "route-wire-layer");
    canvas.appendChild(layer);
  }
  layer.querySelector(".route-wire-svg")?.remove();
  const svg = svgNode("svg", {
    class: "route-wire-svg",
    viewBox: `0 0 ${canvasRect.width} ${canvasRect.height}`,
    "aria-hidden": "true",
  });
  const paths = svgNode("g");
  svg.appendChild(paths);
  layer.appendChild(svg);
  const appendFlight = (d, color, flight, failed) => {
    const now = performance.now();
    if (flight.endsAt <= now) return;
    if (flight.packet?.parentNode === layer) {
      flight.packet.style.offsetPath = `path("${d}")`;
      return;
    }
    const returning = flight.phase === "return";
    const packet = make(
      "span",
      `route-packet ${returning ? "is-returning" : "is-sending"}${failed ? " is-failed" : ""}`,
    );
    packet.dataset.routeKey = flight.key;
    packet.setAttribute("aria-hidden", "true");
    packet.style.offsetPath = `path("${d}")`;
    packet.style.animationDuration = `${flight.duration}ms`;
    packet.style.animationDelay = `${flight.startsAt - now}ms`;
    packet.style.setProperty("--route-color", color);
    packet.appendChild(routeBird(returning));
    packet.addEventListener("animationend", (event) => {
      if (event.target === packet) packet.remove();
    });
    flight.packet = packet;
    layer.appendChild(packet);
  };

  const appendWire = (d, color, returning, failed) => {
    const group = svgNode("g", {
      class: `route-wire is-active${returning ? " is-returning" : ""}${failed ? " is-failed" : ""}`,
    });
    group.style.setProperty("--route-color", color);
    ["route-pipe-halo", "route-pipe-outline", "route-pipe-shell", "route-pipe-flow"].forEach((className) => {
      group.appendChild(svgNode("path", { class: className, d, pathLength: "100" }));
    });
    paths.appendChild(group);
  };

  clients.forEach((client) => {
    const rect = client.getBoundingClientRect();
    const start = { x: rect.right - canvasRect.left + 4, y: rect.top - canvasRect.top + rect.height / 2 };
    const inbound = routeCurvePath(start, hubLeft);
    const color = client.style.getPropertyValue("--route-color") || "#3168ed";
    const returning = client.dataset.returning === "true";
    const failed = client.dataset.failed === "true";
    appendWire(inbound, color, returning, failed);
    const outgoingPaths = new Map();
    for (const key of JSON.parse(client.dataset.routeKeys)) {
      const provider = providers.get(key);
      if (provider && !outgoingPaths.has(provider)) {
        const providerRect = provider.getBoundingClientRect();
        const end = {
          x: providerRect.left - canvasRect.left - 4,
          y: providerRect.top - canvasRect.top + providerRect.height / 2,
        };
        const outgoing = routeCurvePath(hubRight, end);
        outgoingPaths.set(provider, outgoing);
        appendWire(outgoing, color, provider.dataset.returning === "true", provider.dataset.failed === "true");
      }
      for (const flight of state.routeFlights.get(key) || []) {
        const outgoing = outgoingPaths.get(provider);
        let flightPath = inbound;
        if (outgoing && flight.leg !== "inbound") {
          const outgoingTail = outgoing.replace(/^M\s+[-\d.]+\s+[-\d.]+\s+/, "");
          flightPath = flight.leg === "outbound"
            ? `M ${hubLeft.x.toFixed(1)} ${hubLeft.y.toFixed(1)} L ${hubRight.x.toFixed(1)} ${hubRight.y.toFixed(1)} ${outgoingTail}`
            : `${inbound} L ${hubRight.x.toFixed(1)} ${hubRight.y.toFixed(1)} ${outgoingTail}`;
        }
        appendFlight(flightPath, color, flight, flight.failed);
      }
    }
  });
}

function currentRouteChoice(route, attempt) {
  if (!attempt?.id) return undefined;
  const orders = (route.order || []).filter(Boolean);
  return orders.find((order) => order.id === attempt.id && order.model === attempt.model)
    || orders.find((order) => order.id === attempt.id);
}

function renderLive(payload) {
  const signature = JSON.stringify(payload.sources || {});
  if (signature === state.liveSignature) return;
  state.liveSignature = signature;
  const sources = Object.entries(payload.sources || {}).map(([id, source]) => ({ ...source, id }));
  const previousSources = state.lastLivePayload?.sources || {};
  state.lastLivePayload = payload;
  byId("live-sources").replaceChildren(
    ...sources.map((source) => {
      const item = make("div", "live-source");
      const status = make("span", "live-source-state");
      status.append(
        statusDot(source.state),
        document.createTextNode(liveSourceStateLabel(source.state)),
      );
      item.append(make("h3", "", source.label), status);
      if (source.error) item.title = source.error;
      return item;
    }),
  );

  const allRoutes = sources
    .filter((source) => source.state === "live")
    .flatMap((source) => source.routes || []);
  const routeKey = liveRouteKey;
  const active = allRoutes
    .filter((route) => route.result === "processing")
    .sort((a, b) => new Date(a.time || 0) - new Date(b.time || 0)
      || String(a.source_id).localeCompare(String(b.source_id))
      || String(a.id).localeCompare(String(b.id)));
  const activeKeys = new Set(active.map(routeKey));
  const flights = [];
  for (const route of allRoutes) {
    const key = routeKey(route);
    if (previousSources[route.source_id]?.state !== "live") continue;
    const previous = state.previousActive.get(key);
    if (route.result !== "processing" && (
      state.returningRoutes.has(key) || !["success", "failed", "canceled"].includes(route.result)
    )) continue;
    const event = routeFlightEvent(key, route, previous);
    if (event) flights.push(event);
  }
  const now = performance.now();
  queueRouteFlights(flights, state.routeFlights, now);
  for (const flight of flights) {
    if (flight.phase !== "return") continue;
    const route = allRoutes.find((item) => routeKey(item) === flight.key);
    const returning = { ...route, returning: true };
    state.returningRoutes.set(flight.key, returning);
    setTimeout(() => {
      if (state.returningRoutes.get(flight.key) !== returning) return;
      state.returningRoutes.delete(flight.key);
      state.liveSignature = "";
      if (state.lastLivePayload) renderLive(state.lastLivePayload);
    }, flight.endsAt - now + 80);
  }
  state.previousActive = new Map(active.map((route) => [routeKey(route), route]));
  for (const [key, route] of state.returningRoutes) {
    const source = sources.find((item) => item.id === route.source_id);
    if (activeKeys.has(key) || !source || source.state !== "live") state.returningRoutes.delete(key);
  }
  const routes = [...active, ...state.returningRoutes.values()];
  const shownKeys = new Set(routes.map(routeKey));
  for (const [key, queue] of state.routeFlights) {
    const running = queue.filter((flight) => flight.endsAt > now);
    if (shownKeys.has(key) && running.length) state.routeFlights.set(key, running);
    else state.routeFlights.delete(key);
  }
  const sessions = groupLiveRoutes(routes);
  for (const key of state.routeLanes.keys()) {
    if (!sessions.has(key)) state.routeLanes.delete(key);
  }
  const usedNumbers = new Set(state.routeLanes.values());
  for (const key of sessions.keys()) {
    if (state.routeLanes.has(key)) continue;
    let number = 1;
    while (usedNumbers.has(number)) number++;
    state.routeLanes.set(key, number);
    usedNumbers.add(number);
  }
  const lanes = [...sessions].sort(([a], [b]) => state.routeLanes.get(a) - state.routeLanes.get(b));
  const graphSignature = JSON.stringify(routes.map((route) => ({
    key: routeKey(route), session: route.session_ref, caller: route.callerKey || route.callerKeyName,
    agent: route.agent, name: route.person_name, os: route.client_os, model: route.model,
    provider: route.provider, served: route.served,
    tries: (route.tries || []).map((item) => [item.id, item.model, item.served, item.done, item.status, item.net]),
    choice: currentRouteChoice(route, (route.tries || []).at(-1)),
    answering: Boolean(route.contentAt || route.bytes), returning: route.returning, result: route.result,
  })));
  if (graphSignature === state.routeGraphSignature) {
    if (flights.length) {
      const canvas = byId("live-routes").querySelector(".route-canvas");
      if (canvas) drawRouteWires(canvas);
    }
    return;
  }
  state.routeGraphSignature = graphSignature;
  byId("live-routes").firstElementChild?._routeWireObserver?.disconnect();
  const liveActivity = byId("live-activity");
  liveActivity.hidden = !routes.length;
  if (!routes.length) {
    const empty = make("div", "empty-state");
    const liveCount = sources.filter((source) => source.state === "live").length;
    empty.append(svgIcon("route"), make("h3", "", liveCount ? "没有在途请求" : "实时数据暂不可用"));
    byId("live-routes").replaceChildren(empty);
    return;
  }

  const card = make("article", "live-route is-processing");
  const knownSessions = lanes.filter(([, members]) => members[0].session_ref).length;
  const returning = state.returningRoutes.size;
  const counts = [active.length && `${active.length} 个在途`, returning && `${returning} 个回传`];
  if (knownSessions) counts.unshift(`${knownSessions} 个会话`);
  liveActivity.textContent = counts.filter(Boolean).join(" · ");
  const unlinked = lanes.length - knownSessions;
  liveActivity.title = unlinked ? `${unlinked} 条路线未提供会话标识` : "";
  const canvas = make("div", "route-canvas route-canvas-multiple");
  const routeColors = ["#3168ed", "#b451ae", "#058a7b", "#cc7335", "#7754c9", "#ba4f5d", "#2c83a7", "#638a2f"];
  const hubColumn = make("div", "route-hub-column");
  hubColumn.style.gridRow = `1 / span ${lanes.length}`;
  const hubNode = make("div", "route-node route-hub");
  hubNode.append(
    routeLogo("route-hub-icon", routeBrand("magpie"), "route"),
    make("strong", "", "Magpie"),
  );
  hubColumn.appendChild(hubNode);
  canvas.appendChild(hubColumn);

  lanes.forEach(([sessionKey, members], index) => {
      const seat = state.routeLanes.get(sessionKey);
      const number = String(seat);
      const color = routeColors[(seat - 1) % routeColors.length];
      const running = members.filter((item) => !item.returning);
      const route = running.at(-1) || members.at(-1);
      const clientNode = make("div", "route-node route-client");
      const brand = routeBrand(route.agent);
      const clientName = brand?.[1] || route.agent;
      const clientCopy = make("div", "route-node-copy");
      const clientTitle = route.person_name || clientName || "未归属";
      clientCopy.append(
        make("strong", "", clientTitle),
        make("code", "route-model", route.model || (route.is_image ? "生图" : "等待模型")),
      );
      clientNode.title = [...new Set([clientTitle, clientName, osLabel(route.client_os),
        route.source_short || sourceShort(route.source_id)].filter(Boolean))].join(" · ");
      clientNode.append(routeLogo("route-client-icon", brand, "activity"), clientCopy);
      if (lanes.length > 1) clientNode.append(make("span", "route-number", number));
      clientNode.dataset.routeKeys = JSON.stringify(members.map(routeKey));
      clientNode.dataset.returning = route.returning ? "true" : "false";
      clientNode.dataset.failed = route.returning && route.result !== "success" ? "true" : "false";
      clientNode.style.setProperty("--route-color", color);
      clientNode.style.gridColumn = 1;
      clientNode.style.gridRow = index + 1;
      canvas.appendChild(clientNode);

      const targets = new Map();
      for (const member of members) {
        const attempt = (member.tries || []).at(-1);
        if (!attempt) continue;
        const choice = currentRouteChoice(member, attempt) || {};
        const model = attempt.served || member.served || attempt.model || choice.model;
        const targetId = attempt.id
          ? JSON.stringify([choice.provider || member.provider, attempt.id, model])
          : routeKey(member);
        const target = targets.get(targetId);
        const keys = [...(target?.keys || []), routeKey(member)];
        if (!target || !member.returning || target.route.returning) {
          targets.set(targetId, { route: member, activeTry: attempt, choice, model, keys });
        } else {
          target.keys = keys;
        }
      }
      const providerStack = make("div", "route-provider-stack");
      for (const { route, activeTry, choice, model, keys } of targets.values()) {
        const provider = make("div", "route-provider is-current");
        provider.dataset.routeKeys = JSON.stringify(keys);
        provider.dataset.returning = route.returning ? "true" : "false";
        provider.dataset.failed = route.returning && route.result !== "success" ? "true" : "false";
        const providerName = choice.name || choice.provider || route.provider || "上游";
        const brand = routeBrand(choice.provider) || routeBrand(providerName);
        const providerCopy = make("div", "route-node-copy");
        const identity = choice.account || providerName;
        const providerIdentity = make("div", "route-provider-identity");
        const accountName = make("strong", "", identity);
        accountName.title = identity;
        providerIdentity.append(accountName);
        if (choice.plan) providerIdentity.append(make("span", "route-provider-plan", choice.plan));
        const info = make("div", "route-provider-info");
        if (choice.account) info.append(make("span", "", providerName));
        info.append(make("code", "route-provider-model", model || "等待模型"));
        providerCopy.append(providerIdentity, info);
        const status = route.returning
          ? (route.result === "failed" ? "失败" : route.result === "canceled" ? "已取消" : "已完成")
          : route.contentAt || route.bytes ? "回答中" : "等待响应";
        const duration = formatDuration(route.ms);
        const stateLabel = make("span", "route-provider-state", duration === "—" || !duration
          ? status : `${status} · ${duration}`);
        const meta = make("div", "route-provider-meta");
        meta.append(stateLabel);
        if (lanes.length > 1) meta.append(make("span", "route-number", number));
        const head = make("div", "route-provider-head");
        head.append(routeLogo("route-provider-icon", brand, "server"), providerCopy, meta);
        provider.append(head);
        const used = Number(choice.used);
        if (choice.used != null && Number.isFinite(used)) {
          const quota = make("div", "route-quota");
          const fill = make("span");
          const usage = Math.max(0, Math.min(100, used));
          fill.style.width = `${usage}%`;
          quota.title = `额度已用 ${usage}%`;
          quota.setAttribute("role", "meter");
          quota.setAttribute("aria-label", "额度已用");
          quota.setAttribute("aria-valuemin", "0");
          quota.setAttribute("aria-valuemax", "100");
          quota.setAttribute("aria-valuenow", usage);
          quota.appendChild(fill);
          provider.appendChild(quota);
        }
        const net = activeTry.net || {};
        const timings = [
          ["连接", net.connect], ["TLS", net.tls], ["发送", net.send], ["上游首字节", net.wait],
        ].filter(([, value]) => typeof value === "number" && value > 0);
        if (timings.length) {
          stateLabel.title = timings.map(([label, value]) => `${label} ${formatDuration(value)}`).join(" · ");
        }
        providerStack.appendChild(provider);
      }
      if (targets.size) {
        providerStack.style.setProperty("--route-color", color);
        providerStack.style.gridColumn = 5;
        providerStack.style.gridRow = index + 1;
        canvas.appendChild(providerStack);
      }
  });
  card.append(canvas);
  byId("live-routes").replaceChildren(card);
  requestAnimationFrame(() => drawRouteWires(canvas));
  const resizeObserver = new ResizeObserver(() => drawRouteWires(canvas));
  resizeObserver.observe(canvas);
  card._routeWireObserver = resizeObserver;
}

async function triggerRefresh() {
  if (state.refreshing) return;
  state.refreshing = true;
  const button = byId("refresh-button");
  button.disabled = true;
  button.querySelector("span").textContent = "同步中";
  try {
    const queued = await fetchJSON("/api/refresh", { method: "POST" });
    byId("last-sync").textContent = "正在同步";
    const deadline = Date.now() + 45000;
    while (dashboardVisible() && Date.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, consoleRoot ? 750 : 2000));
      if (!dashboardVisible()) return;
      const status = await loadStatus();
      const collection = status.collection || {};
      if (queued.refresh_id != null
        ? collection.completed_refresh_id >= queued.refresh_id
        : collection.last_refresh_finished >= queued.queued_at) {
        if (collection.refresh_error) throw new Error(collection.refresh_error);
        if (dashboardVisible()) {
          if (collection.usage_revision == null) {
            loadOverview().catch((error) => showToast(error.message));
          }
          showToast(consoleRoot ? "棒子数据已更新" : "数据已刷新");
        }
        return;
      }
    }
    if (dashboardVisible()) showToast("正在后台同步");
  } catch (error) {
    if (dashboardVisible()) showToast(`刷新失败：${error.message}`);
  } finally {
    state.refreshing = false;
    button.disabled = false;
    button.querySelector("span").textContent = "刷新";
  }
}

function showDashboardClosed() {
  stopLivePolling();
  clearInterval(state.statusTimer);
  clearInterval(state.overviewTimer);
  document.body.replaceChildren(make("div", "empty-state", "看台已关闭。再点拓展坞里的 Magpie 看台就能打开。"));
  window.close();
}

async function shutdownDashboard() {
  stopLivePolling();
  clearInterval(state.statusTimer);
  clearInterval(state.overviewTimer);
  try {
    const control = await fetchJSON("/api/control");
    await fetchJSON("/api/shutdown", {
      method: "POST", headers: { "Content-Type": "application/json", "X-Dashboard-Control": control.token }, body: "{}",
    });
    shutdownChannel.postMessage("close");
    showDashboardClosed();
  } catch (error) {
    showToast(`关闭失败：${error.message}，可刷新页面重试`);
  }
}

function switchTab(tabName) {
  state.tab = tabName;
  scope.querySelectorAll(".tab").forEach((button) => {
    const selected = button.dataset.tab === tabName;
    button.classList.toggle("is-active", selected);
    button.setAttribute("aria-selected", selected ? "true" : "false");
  });
  byId("dashboard-filters").classList.toggle(
    "is-hidden",
    tabName !== "requests",
  );
  byId("overview-view").classList.toggle("is-hidden", tabName !== "overview");
  byId("requests-view").classList.toggle("is-hidden", tabName !== "requests");
  byId("live-view").classList.toggle("is-hidden", tabName !== "live");
  byId("diagnostics-view").classList.toggle("is-hidden", tabName !== "diagnostics");
  stopLivePolling();
  if (tabName === "overview" || tabName === "requests") {
    loadOverview().catch((error) => showToast(error.message));
  }
  updateLiveView();
  if (tabName === "diagnostics") loadDiagnostics().catch((error) => showToast(error.message));
}

function bindEvents() {
  scope.querySelectorAll(".tab").forEach((button) => {
    button.addEventListener("click", () => switchTab(button.dataset.tab));
  });

  scope.querySelectorAll("[data-range]").forEach((button) => {
    button.addEventListener("click", () => {
      state.range = button.dataset.range;
      state.page = 1;
      scope.querySelectorAll("[data-range]").forEach((item) => {
        const selected = item.dataset.range === state.range;
        item.classList.toggle("is-active", selected);
        item.setAttribute("aria-pressed", String(selected));
      });
      loadOverview().catch((error) => showToast(error.message));
    });
  });

  for (const id of ["usage-people", "usage-comparison"]) {
    byId(id).addEventListener("click", (event) => {
      const button = event.target.closest("[data-person]");
      if (!button || button.dataset.person === state.usagePerson) return;
      state.usagePerson = button.dataset.person;
      updateUsageSelection();
      if (id === "usage-comparison") {
        byId("usage-people").querySelector('[aria-pressed="true"]')?.focus();
      }
      loadOverview().catch((error) => showToast(error.message));
    });
  }
  byId("usage-gateway").addEventListener("change", (event) => {
    state.usageGateway = event.target.value;
    renderGatewayHistory();
    loadOverview().catch((error) => showToast(error.message));
  });
  byId("usage-open-logs").addEventListener("click", () => {
    state.person = state.usagePerson;
    byId("person-filter").value = state.person;
    state.source = byId("source-filter").value = state.usageGateway;
    state.result = byId("result-filter").value = "";
    state.page = 1;
    switchTab("requests");
  });

  byId("person-filter").addEventListener("change", (event) => {
    state.person = event.target.value;
    state.page = 1;
    loadOverview();
  });
  byId("source-filter").addEventListener("change", (event) => {
    state.source = event.target.value;
    state.page = 1;
    loadOverview();
  });
  byId("result-filter").addEventListener("change", (event) => {
    state.result = event.target.value;
    state.page = 1;
    loadOverview();
  });
  byId("include-disabled").addEventListener("change", (event) => {
    state.includeDisabled = event.target.checked;
    state.page = 1;
    if (state.status) fillFilterOptions(state.status);
    loadOverview();
  });
  byId("page-prev").addEventListener("click", () => {
    if (state.page > 1) {
      state.page -= 1;
      loadRequests();
    }
  });
  byId("page-next").addEventListener("click", () => {
    if (state.requests && state.page < state.requests.pages) {
      state.page += 1;
      loadRequests();
    }
  });
  byId("refresh-button").addEventListener("click", triggerRefresh);
  byId("shutdown-button")?.addEventListener("click", shutdownDashboard);
  byId("diagnostic-file").addEventListener("change", importDiagnostics);
  byId("drawer-close").addEventListener("click", closeDrawer);
  byId("drawer-backdrop").addEventListener("click", closeDrawer);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && dashboardVisible()) closeDrawer();
  });
}

function dashboardVisible() {
  return !document.hidden && (!consoleRoot || !consoleRoot.closest(".screen").hidden);
}

function updateLiveView() {
  const shown = state.tab === "live" && dashboardVisible();
  if (!nativeRoute) {
    if (shown && !state.livePollController) pollLive();
    return;
  }
  const {frame, selected, ready, origin} = nativeRoute;
  const showNative = selected && ready;
  byId("native-route-panel").hidden = !selected;
  byId("show-native-route").setAttribute("aria-pressed", String(selected));
  byId("show-aggregate-route").setAttribute("aria-pressed", String(!selected));
  byId("live-sources").hidden = byId("live-routes").hidden = showNative;
  if (showNative) {
    byId("live-activity").hidden = true;
    if (state.livePollController) {
      stopLivePolling();
      state.liveRevision = null;
      state.liveSignature = "";
    }
  } else if (shown && !state.livePollController) {
    pollLive();
  }
  if (shown && selected && !frame.hasAttribute("src")) {
    frame.src = new URL("/?view=routing&sp970=route", origin);
    byId("native-route-status").textContent = "正在打开树莓派的原生路由…";
    nativeRoute.timeout = setTimeout(() => {
      if (nativeRoute.ready) return;
      frame.removeAttribute("src");
      nativeRoute.selected = false;
      updateLiveView();
      if (state.tab === "live" && dashboardVisible()) showToast("原生路由暂未响应，已切换到跨机器汇总");
    }, 45000);
  }
  if (ready) frame.contentWindow?.postMessage({type:"sp970:route-visible", visible:shown && showNative}, origin.origin);
}

let warmDashboardTimer;

async function warmDashboard() {
  try {
    await loadStatus();
  } catch (error) {
    if (!state.status) byId("last-sync").textContent = "同步状态不可用";
    if (dashboardVisible()) showToast(error.message);
  }
  if (document.hidden) return;
  try {
    if (state.tab === "diagnostics" && dashboardVisible()) await loadDiagnostics();
    else if (state.tab === "overview" || dashboardVisible()) await loadOverview();
  } catch (error) {
    if (dashboardVisible()) showToast(error.message);
  }
}

function updateVisibleDashboard() {
  const visible = dashboardVisible();
  if (!visible) {
    stopLivePolling();
    closeDrawer();
  }
  updateLiveView();
  if (document.hidden) {
    clearTimeout(warmDashboardTimer);
    warmDashboardTimer = undefined;
    clearInterval(state.statusTimer);
    clearInterval(state.overviewTimer);
    state.statusTimer = state.overviewTimer = null;
    return;
  }
  if (state.statusTimer === null) {
    state.statusTimer = setInterval(() => {
      if (!state.refreshing) loadStatus().catch(() => {});
    }, 15000);
    state.overviewTimer = setInterval(() => {
      if (!state.refreshing && (state.tab === "overview" || dashboardVisible())) {
        loadOverview().catch(() => {});
      }
    }, 30000);
    if (visible) warmDashboard();
    else warmDashboardTimer = setTimeout(() => {
      warmDashboardTimer = undefined;
      warmDashboard();
    }, 2100);
  } else if (visible && warmDashboardTimer !== undefined) {
    clearTimeout(warmDashboardTimer);
    warmDashboardTimer = undefined;
    warmDashboard();
  }
}

if (consoleRoot) {
  const writable = consoleRoot.hasAttribute("data-writable");
  scope.querySelectorAll("[data-magpie-admin]").forEach((node) => {
    node.hidden = !writable;
  });
  byId("diagnostic-file").disabled = !writable;
  const native = new URL("/", location.href);
  native.port = "18469";
  byId("native-magpie-link").href = native.href;
  consoleRoot.addEventListener("magpie:visibility", updateVisibleDashboard);
  if (nativeRoute) {
    byId("native-route-toolbar").hidden = false;
    byId("show-native-route").addEventListener("click", () => {
      nativeRoute.selected = true;
      updateLiveView();
    });
    byId("show-aggregate-route").addEventListener("click", () => {
      nativeRoute.selected = false;
      updateLiveView();
    });
    window.addEventListener("message", (event) => {
      if (event.origin !== nativeRoute.origin.origin || event.source !== nativeRoute.frame.contentWindow
          || !nativeRoute.frame.hasAttribute("src") || event.data?.type !== "sp970:route-ready") return;
      nativeRoute.ready = true;
      clearTimeout(nativeRoute.timeout);
      nativeRoute.frame.hidden = false;
      byId("native-route-status").hidden = true;
      updateLiveView();
    });
  }
}
bindEvents();
document.addEventListener("visibilitychange", updateVisibleDashboard);
updateVisibleDashboard();
