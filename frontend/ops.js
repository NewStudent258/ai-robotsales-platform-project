// 运营看板：只读展示服务端聚合结果。
// 约定：不在页面里重算金额与比率——这里只做本地化格式化与相对宽度（纯展示）。
const authForm = document.querySelector('#ops-auth');
const tokenInput = document.querySelector('#ops-token');
const daysSelect = document.querySelector('#ops-days');
const refreshButton = document.querySelector('#ops-refresh');
const submitButton = document.querySelector('#ops-submit');
const board = document.querySelector('#ops-board');
const skeleton = document.querySelector('#ops-skeleton');
const errorBox = document.querySelector('#ops-error');
const emptyBox = document.querySelector('#ops-empty');
const kpiRow = document.querySelector('#ops-kpis');
const funnelList = document.querySelector('#ops-funnel');
const trendBox = document.querySelector('#ops-trend');
const quoteStatusList = document.querySelector('#ops-quote-status');
const orderStatusList = document.querySelector('#ops-order-status');
const topBody = document.querySelector('#ops-top-products');
const footnote = document.querySelector('#ops-footnote');

// 令牌只驻留内存：不写任何浏览器持久存储，刷新即失效。
let adminToken = '';

const errorMessages = {
  ADMIN_AUTH_INVALID: '运营令牌不正确，请检查后重试。',
  ADMIN_AUTH_REQUIRED: '服务端未配置 ADMIN_API_TOKEN，看板默认拒绝访问。',
  VALIDATION_ERROR: '统计窗口参数不合法，请重新选择。',
};

function node(tag, className, text) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (text !== undefined) item.textContent = text;
  return item;
}

function number(value) {
  return new Intl.NumberFormat('zh-CN').format(Number(value) || 0);
}

function money(value, currency = 'CNY') {
  return new Intl.NumberFormat('zh-CN', { style: 'currency', currency }).format(Number(value) || 0);
}

function percent(ratio) {
  return `${(Number(ratio) * 100).toFixed(2)}%`;
}

function stamp(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString('zh-CN', { hour12: false });
}

function setBusy(busy) {
  submitButton.disabled = busy;
  refreshButton.disabled = busy;
  skeleton.hidden = !busy;
  if (busy) {
    board.hidden = true;
    errorBox.hidden = true;
    emptyBox.hidden = true;
  }
}

function showError(message, trace) {
  errorBox.replaceChildren();
  errorBox.append(node('strong', '', message));
  if (trace) {
    errorBox.append(document.createTextNode(' 追踪标识 '));
    errorBox.append(node('code', '', trace));
  }
  errorBox.hidden = false;
  refreshButton.hidden = false;
}

async function fetchMetrics(days) {
  const response = await fetch(`/api/v1/admin/metrics/overview?days=${encodeURIComponent(days)}`, {
    headers: { Accept: 'application/json', 'X-Admin-Token': adminToken },
  });
  let body = null;
  try {
    body = await response.json();
  } catch { /* 非 JSON 响应按状态码处理。 */ }
  if (!response.ok) {
    const code = body?.error?.code || body?.detail?.code;
    const trace = body?.trace_id || response.headers.get('X-Trace-Id') || '';
    const failure = new Error(errorMessages[code] || `请求失败（${response.status}）。`);
    failure.code = code;
    failure.trace = trace;
    throw failure;
  }
  return { data: body, trace: response.headers.get('X-Trace-Id') || body?.trace_id || '' };
}

function renderKpis(data) {
  kpiRow.replaceChildren();
  const counts = Object.fromEntries(data.funnel.map((stage) => [stage.stage, stage.count]));
  const revenue = data.revenue[0];
  const cards = [
    ['会话', number(counts.conversations), '窗口内新建会话'],
    ['报价', number(counts.quotes), '同期群口径'],
    ['确认', number(counts.confirmed), '已确认或已建单'],
    ['订单', number(counts.orders), '窗口内创建'],
    ['有效成交额', revenue ? money(revenue.gross_amount, revenue.currency) : '—', revenue ? `${revenue.order_count} 笔有效订单` : '窗口内无有效订单'],
    ['转人工会话', number(data.handoff_required_count), '需要人工跟进'],
  ];
  for (const [label, value, note] of cards) {
    const card = node('article', 'ops-kpi');
    card.append(node('span', '', label), node('strong', '', value), node('small', '', note));
    kpiRow.append(card);
  }
  if (data.revenue.length > 1) {
    const extra = node('p', 'ops-card-note', `另有 ${data.revenue.length - 1} 个币种未计入首卡`);
    kpiRow.append(extra);
  }
}

function renderFunnel(stages) {
  funnelList.replaceChildren();
  const peak = Math.max(1, ...stages.map((stage) => stage.count));
  for (const stage of stages) {
    const row = node('li');
    row.append(node('span', 'funnel-label', stage.label));
    const track = node('div', 'funnel-track');
    const fill = node('span', 'funnel-fill');
    fill.style.width = `${Math.round((stage.count / peak) * 100)}%`;
    track.append(fill);
    const value = node('span', 'funnel-value', number(stage.count));
    if (stage.conversion_from_previous !== null) {
      value.append(node('small', '', percent(stage.conversion_from_previous)));
    }
    row.append(track, value);
    funnelList.append(row);
  }
}

function renderTrend(daily) {
  trendBox.replaceChildren();
  const peak = Math.max(1, ...daily.map((day) => Math.max(day.conversations, day.quotes, day.orders)));
  let conversations = 0;
  let quotes = 0;
  let orders = 0;
  for (const day of daily) {
    conversations += day.conversations;
    quotes += day.quotes;
    orders += day.orders;
    const column = node('div', 'trend-day');
    column.title = `${day.date}：会话 ${day.conversations}，报价 ${day.quotes}，订单 ${day.orders}`;
    for (const [kind, value] of [['conversation', day.conversations], ['quote', day.quotes], ['order', day.orders]]) {
      const bar = node('span', `trend-bar is-${kind}`);
      bar.style.height = `${Math.max(2, Math.round((value / peak) * 100))}%`;
      column.append(bar);
    }
    trendBox.append(column);
  }
  trendBox.setAttribute(
    'aria-label',
    `每日新增趋势，共 ${daily.length} 天：会话 ${conversations}，报价 ${quotes}，订单 ${orders}`,
  );
}

function renderStatus(list, target, primaryStatus) {
  target.replaceChildren();
  if (!list.length) {
    target.append(node('li', '', '暂无数据'));
    return;
  }
  const peak = Math.max(1, ...list.map((entry) => entry.count));
  for (const entry of list) {
    const row = node('li');
    if (entry.status === primaryStatus) row.classList.add('is-primary');
    row.append(node('span', 'status-name', entry.status), node('span', 'status-count', number(entry.count)));
    const track = node('div', 'status-track');
    const fill = node('span', 'status-fill');
    fill.style.width = `${Math.round((entry.count / peak) * 100)}%`;
    track.append(fill);
    row.append(track);
    target.append(row);
  }
}

function renderTopProducts(products, currency) {
  topBody.replaceChildren();
  if (!products.length) {
    const row = node('tr');
    const cell = node('td', '', '窗口内还没有报价明细');
    cell.colSpan = 3;
    row.append(cell);
    topBody.append(row);
    return;
  }
  for (const product of products) {
    const row = node('tr');
    row.append(node('td', '', product.product_name), node('td', '', number(product.quantity)), node('td', '', money(product.amount, currency)));
    topBody.append(row);
  }
}

function render(data, trace) {
  const currency = data.revenue[0]?.currency || 'CNY';
  renderKpis(data);
  renderFunnel(data.funnel);
  renderTrend(data.daily);
  renderStatus(data.quotes_by_status, quoteStatusList, 'CONFIRMED');
  renderStatus(data.orders_by_status, orderStatusList, 'CREATED');
  renderTopProducts(data.top_products, currency);

  const hasData = data.funnel.some((stage) => stage.count > 0);
  emptyBox.hidden = hasData;
  footnote.textContent = `窗口 ${stamp(data.window.start)} → ${stamp(data.window.end)}（UTC 自然日，共 ${data.window.days} 天）· 数据截至 ${stamp(data.generated_at)}${trace ? ` · trace ${trace}` : ''}`;
  board.hidden = false;
  board.setAttribute('aria-busy', 'false');
}

async function submit(days) {
  if (!adminToken) return;
  setBusy(true);
  board.setAttribute('aria-busy', 'true');
  try {
    const { data, trace } = await fetchMetrics(days);
    render(data, trace);
  } catch (failure) {
    board.hidden = true;
    showError(failure.message, failure.trace);
  } finally {
    setBusy(false);
    // 无论成功还是失败，都允许用户用同一令牌重试。
    refreshButton.hidden = false;
  }
}

authForm.addEventListener('submit', (event) => {
  event.preventDefault();
  const token = tokenInput.value.trim();
  if (!token) {
    showError('请先填写运营令牌。', '');
    return;
  }
  adminToken = token;
  submit(daysSelect.value);
});

refreshButton.addEventListener('click', () => submit(daysSelect.value));
daysSelect.addEventListener('change', () => {
  if (adminToken) submit(daysSelect.value);
});
