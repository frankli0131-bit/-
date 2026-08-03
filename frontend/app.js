/* 集团通讯卡台账管理系统 —— 前端逻辑（原生 JS，无外部依赖） */
'use strict';

const State = {
  token: localStorage.getItem('token') || '',
  user: JSON.parse(localStorage.getItem('user') || 'null'),
  options: null,
  view: 'dashboard',
  rn: { page: 1, size: 20, q: '', status: '', operator: '', manage_unit: '', selected: new Map() },
  iot: { page: 1, size: 20, q: '', sim_status: '', operator: '', usage_desc: '' },
  app: { page: 1, size: 20, q: '', status: '', app_type: '', selected: new Set() },
  log: { page: 1, size: 20, q: '', module: '', action: '', date_from: '', date_to: '' },
  bill: { period: '', tab: 'stats', q: '', severe: 0, page: 1, size: 20, aperiod: '', apage: 1 },
  permissions: { q: '', selected: new Set(), data: null },
};

/* ---------------- 请求封装 ---------------- */
async function api(path, opts = {}) {
  opts.headers = Object.assign({ 'Content-Type': 'application/json' }, opts.headers || {});
  if (State.token) opts.headers['X-Token'] = State.token;
  const res = await fetch('/api' + path, opts);
  if (res.status === 401) { logout(); throw new Error('未登录'); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || ('请求失败 ' + res.status));
  return data;
}

/* ---------------- 工具 ---------------- */
const $ = (s, r = document) => r.querySelector(s);
const esc = (v) => v == null ? '' : String(v).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const num = (n) => (n == null ? '-' : Number(n).toLocaleString('zh-CN'));

function normalizeMobile(value) {
  let s = String(value || '').trim().replace(/[０-９]/g, c => String(c.charCodeAt(0) - 0xFEE0));
  s = s.replace(/[\s\-（）()]/g, '').replace(/^\+86/, '').replace(/^0086/, '');
  if (/^86\d{11}$/.test(s)) s = s.slice(2);
  return /^1[3-9]\d{9}$/.test(s) ? s : '';
}

function personNameError(value) {
  const name = String(value || '').trim().replace(/\s+/g, ' ');
  if (!name) return '使用人姓名不能为空';
  if (name.length > 30) return '使用人姓名不能超过30个字符';
  const isLetter = ch => /[\u3400-\u9FFF\uF900-\uFAFF]/.test(ch) || ch.toLowerCase() !== ch.toUpperCase();
  if (![...name].some(isLetter)) return '使用人姓名必须包含文字，不能填写纯数字或符号';
  if (![...name].every(ch => isLetter(ch) || " ·•.'’-－".includes(ch))) return '使用人姓名不能包含数字及其他符号';
  return '';
}

function idCardError(value) {
  const id = String(value || '').trim().replace(/\s+/g, '').replace(/[０-９]/g, c => String(c.charCodeAt(0) - 0xFEE0)).toUpperCase();
  if (!/^\d{17}[\dX]$/.test(id)) return '身份证号格式不正确（应为18位，末位可为X）';
  const y = +id.slice(6, 10), m = +id.slice(10, 12), d = +id.slice(12, 14);
  const born = new Date(y, m - 1, d);
  if (born.getFullYear() !== y || born.getMonth() !== m - 1 || born.getDate() !== d) return '身份证号中的出生日期无效';
  if (born > new Date()) return '身份证号中的出生日期不能晚于今天';
  const weights = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2];
  const checks = '10X98765432';
  const expected = checks[id.slice(0, 17).split('').reduce((sum, n, i) => sum + (+n) * weights[i], 0) % 11];
  return id[17] === expected ? '' : '身份证号校验码不正确';
}

function applicantBoundaryError(form, contactKey = '__contact_phone') {
  const nameError = personNameError(form.user_name);
  if (nameError) return nameError;
  const identityError = idCardError(form.id_card);
  if (identityError) return identityError;
  const contact = String(form[contactKey] || '').trim();
  if (contact && !normalizeMobile(contact)) return '联系电话格式不正确（应为11位中国大陆手机号）';
  return '';
}

function cardChangeBoundaryError(form) {
  if (form.phone && !normalizeMobile(form.phone)) return '电话号格式不正确（应为11位中国大陆手机号）';
  if (form.user_name) {
    const nameError = personNameError(form.user_name);
    if (nameError) return nameError;
  }
  if (form.id_card) {
    const identityError = idCardError(form.id_card);
    if (identityError) return identityError;
  }
  return '';
}

function toast(msg, kind = '') {
  const t = $('#toast'); t.textContent = msg; t.className = 'toast ' + kind;
  clearTimeout(t._t); t._t = setTimeout(() => t.classList.add('hidden'), 2200);
}

function statusTag(s) {
  const map = { '正常': 'ok', '已注销': 'gray', '已停机': 'danger', '待核实': 'warn',
                '已激活': 'ok', '可测试': 'blue', '已失效': 'danger',
                '待开卡': 'blue', '待销号': 'warn', '待停用': 'warn' };
  return `<span class="tag ${map[s] || 'gray'}">${esc(s || '未填')}</span>`;
}

/* ---------------- 登录 ---------------- */
$('#loginForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  $('#loginErr').textContent = '';
  try {
    const r = await api('/login', { method: 'POST', body: JSON.stringify({
      username: $('#username').value.trim(), password: $('#password').value }) });
    State.token = r.token; State.user = {
      username: r.username, role: r.role, unit: r.unit, display: r.display,
      permissions: r.permissions || [],
    };
    localStorage.setItem('token', State.token);
    localStorage.setItem('user', JSON.stringify(State.user));
    await boot();
  } catch (err) { $('#loginErr').textContent = err.message; }
});

function logout() {
  api('/logout', { method: 'POST' }).catch(() => {});
  State.token = ''; State.user = null;
  localStorage.removeItem('token'); localStorage.removeItem('user');
  $('#app').classList.add('hidden'); $('#login').classList.remove('hidden');
}
$('#logoutBtn').addEventListener('click', logout);

/* ---------------- 导航 ---------------- */
// 从侧边栏直接进入某模块时，清空该模块筛选条件；
// 而看板KPI/提醒条等「深链」是先设好 State 再调 switchView，不走这里，故筛选仍生效。
const VIEW_RESET = {
  realname: () => Object.assign(State.rn, {
    page: 1, q: '', status: '', operator: '', manage_unit: '', selected: new Map(),
  }),
  iot: () => Object.assign(State.iot, { page: 1, q: '', sim_status: '', operator: '', usage_desc: '' }),
  applications: () => Object.assign(State.app, { page: 1, q: '', status: '', app_type: '', selected: new Set() }),
};
const NAV_PERMISSION = {
  dashboard: 'dashboard.view', realname: 'realname.view', iot: 'iot.view',
  applications: 'applications.view', bills: 'bills.view',
  permissions: 'permissions.manage', logs: 'logs.view',
};
function hasPerm(permission) {
  return !!(State.user && (State.user.permissions || []).includes(permission));
}
document.querySelectorAll('.nav-item').forEach(el => {
  el.addEventListener('click', () => {
    const v = el.dataset.view;
    if (VIEW_RESET[v]) VIEW_RESET[v]();
    switchView(v);
  });
});
const VIEW_TITLE = { dashboard: '查询看板', realname: '实名制卡台账', iot: '物联网卡台账',
  applications: '申请审批', bills: '账单分析',
  permissions: '权限管理', logs: '操作日志' };
function switchView(v) {
  const permission = NAV_PERMISSION[v];
  if (permission && !hasPerm(permission)) {
    $('#view').innerHTML = '<div class="empty">当前账号没有访问该功能的权限</div>';
    return;
  }
  State.view = v;
  document.querySelectorAll('.nav-item').forEach(el => el.classList.toggle('active', el.dataset.view === v));
  $('#crumb').textContent = VIEW_TITLE[v];
  if (v === 'dashboard') renderDashboard();
  else if (v === 'realname') renderRealname();
  else if (v === 'iot') renderIot();
  else if (v === 'applications') renderApplications();
  else if (v === 'bills') renderBills();
  else if (v === 'permissions') renderPermissions();
  else if (v === 'logs') renderLogs();
}

async function refreshBadge() {
  if (!hasPerm('applications.view')) {
    $('#navBadge').classList.add('hidden');
    return;
  }
  try {
    const s = await api('/applications/stats');
    const b = $('#navBadge');
    // 徽标 = 待我处理的量：待提交草稿 + OA审批中 + 待补号码
    const n = (s.drafts || 0) + (s.pending || 0) + (s.pending_open || 0);
    if (n > 0) { b.textContent = n; b.classList.remove('hidden'); }
    else b.classList.add('hidden');
  } catch (e) {}
}

/* ---------------- 看板 ---------------- */
function barList(items, max) {
  const m = max || Math.max(1, ...items.map(i => i.v));
  return items.map(i => `
    <div class="bar-row">
      <div class="bl" title="${esc(i.k)}">${esc(i.k)}</div>
      <div class="bar-track"><div class="bar-fill" style="width:${(i.v / m * 100).toFixed(1)}%"></div></div>
      <div class="bv">${num(i.v)}</div>
    </div>`).join('');
}

async function renderDashboard() {
  const view = $('#view');
  view.innerHTML = '<div class="empty">加载中…</div>';
  const d = await api('/dashboard');
  const isGroup = State.user.role === 'group';
  const openCount = (d.realname.status.find(s => s.k === '待开卡') || {}).v || 0;
  view.innerHTML = `
    <div class="page-head">
      <div><h1>查询看板</h1><p>集中查看台账规模、待办事项与数据质量提醒。</p></div>
      <div class="page-actions"><button class="btn-ghost" id="dashOpenPublic">公开开卡申请</button><button class="btn-ghost" id="dashGoApps">开卡申请</button><button class="btn-primary" id="dashGoRealname">查看实名卡</button></div>
    </div>
    <div class="work-notice">
      <span><strong>待办提醒：</strong>开卡申请、OA 审批与待补号码卡都可在此快速跟进。</span>
      <button class="notice-link" id="dashNoticeLink">前往处理 →</button>
    </div>
    <div class="kpi-row">
      <div class="kpi accent">
        <div class="k-label">实名制卡总数${isGroup ? '' : '（本单位）'}</div>
        <div class="k-val">${num(d.realname.total)}</div>
        <div class="k-sub">正常 ${num((d.realname.status.find(s => s.k === '正常') || {}).v || 0)} 张</div>
      </div>
      <div class="kpi">
        <div class="k-label">物联网卡总数</div>
        <div class="k-val">${num(d.iot.total)}</div>
        <div class="k-sub">已激活 ${num((d.iot.status.find(s => s.k === '已激活') || {}).v || 0)} 张</div>
      </div>
      <div class="kpi blue clickable" id="kpiOpen">
        <div class="k-label">待开卡（待补号码）</div>
        <div class="k-val">${num(openCount)}</div>
        <div class="k-sub">运营商发号后补录 ›</div>
      </div>
      <div class="kpi warn clickable" id="kpiPending">
        <div class="k-label">待核实实名卡</div>
        <div class="k-val">${num(d.realname.dq_pending)}</div>
        <div class="k-sub">点击查看具体号码 ›</div>
      </div>
      <div class="kpi warn clickable" id="kpiSevere">
        <div class="k-label">${d.bills.last_period || ''} 严重超套</div>
        <div class="k-val">${num(d.bills.severe_over)}</div>
        <div class="k-sub">点击查看具体号码 ›</div>
      </div>
    </div>

    <div class="grid-2">
      <div class="card"><h3>实名制卡 · 使用状态</h3>${barList(d.realname.status)}</div>
      <div class="card"><h3>实名制卡 · 运营商</h3>${barList(d.realname.operator)}</div>
    </div>
    ${isGroup ? `<div class="card"><h3>实名制卡 · 各主管单位分布（前20）</h3>${barList(d.realname.by_unit)}</div>` : ''}
    <div class="grid-2">
      <div class="card"><h3>物联网卡 · SIM 状态</h3>${barList(d.iot.status)}</div>
      <div class="card"><h3>物联网卡 · 运营商</h3>${barList(d.iot.operator)}</div>
    </div>
    <div class="card"><h3>物联网卡 · 用途分布（前8）</h3>${barList(d.iot.usage)}</div>
    <div class="card">
      <h3>数据质量提醒</h3>
      <div class="bar-row"><span class="muted">实名卡缺"绑定设备"信息：</span><b>${num(d.realname.dq_no_device)}</b> 张</div>
      <div class="bar-row"><span class="muted">实名卡状态为"待核实"：</span><b>${num(d.realname.dq_pending)}</b> 张</div>
    </div>`;
  $('#kpiPending').addEventListener('click', showPendingModal);
  $('#kpiSevere').addEventListener('click', () => showSevereModal());
  $('#kpiOpen').addEventListener('click', () => { State.rn.status = '待开卡'; switchView('realname'); });
  $('#dashGoApps').addEventListener('click', () => switchView('applications'));
  $('#dashGoRealname').addEventListener('click', () => switchView('realname'));
  $('#dashNoticeLink').addEventListener('click', () => switchView('applications'));
  $('#dashOpenPublic').addEventListener('click', () => window.open('/apply', '_blank'));
}

/* 点击弹窗内号码 → 跳到实名制卡台账并检索该号码 */
function wireJumpLinks() {
  $('#modalBody').querySelectorAll('a.jump').forEach(a => a.addEventListener('click', () => {
    const phone = a.dataset.phone;
    closeModal();
    Object.assign(State.rn, { q: phone, status: '', operator: '', manage_unit: '', page: 1 });
    switchView('realname');
  }));
}

async function showPendingModal() {
  const d = await api('/realname?status=' + encodeURIComponent('待核实') + '&size=500');
  const isGroup = State.user.role === 'group';
  if (!d.items.length) { openModal('待核实实名卡', '<div class="muted">当前没有待核实的实名卡。</div>', null, true); return; }
  const rows = d.items.map(c => `<tr>
    <td><a class="btn-link jump" data-phone="${esc(c.phone)}"><b>${esc(c.phone)}</b></a></td>
    <td>${esc(c.user_name || '')}</td>
    <td>${esc(c.position || '')}</td>
    <td title="${esc(c.user_unit)}">${esc(c.user_unit || '')}</td>
    ${isGroup ? `<td>${esc(c.manage_unit || '')}</td>` : ''}
    <td title="${esc(c.remark)}">${esc((c.remark || '').slice(0, 40))}</td>
  </tr>`).join('');
  const body = `<div class="muted" style="margin-bottom:10px">共 <b>${d.total}</b> 个待核实号码，点击号码可在台账中定位处理。</div>
    <div class="table-wrap"><table>
    <thead><tr><th>电话号</th><th>使用人</th><th>岗位</th><th>使用人单位</th>${isGroup ? '<th>主管单位</th>' : ''}<th>备注</th></tr></thead>
    <tbody>${rows}</tbody></table></div>`;
  openModal(`待核实实名卡（${d.total}）`, body, null, true);
  wireJumpLinks();
}

async function showSevereModal(period) {
  if (typeof period !== 'string') period = '';   // 防止被当作事件回调时误收 Event 对象
  const d = await api('/dashboard/severe-over' + (period ? '?period=' + encodeURIComponent(period) : ''));
  const isGroup = State.user.role === 'group';
  if (!d.items.length) { openModal('严重超套号码', '<div class="muted">该账期没有严重超套号码。</div>', null, true); return; }
  const rows = d.items.map(b => `<tr>
    <td><a class="btn-link jump" data-phone="${esc(b.phone)}"><b>${esc(b.phone)}</b></a></td>
    <td>${esc(b.user_name || '-')}</td>
    ${isGroup ? `<td>${esc(b.manage_unit || '-')}</td>` : ''}
    <td>${num(b.total)}</td>
    <td style="color:var(--danger);font-weight:600">${num(b.over_fee)}</td>
    <td>${b.over_ratio != null ? Number(b.over_ratio).toFixed(1) + '×' : ''}</td>
    <td>${esc(b.over_type || '')}</td>
  </tr>`).join('');
  const body = `<div class="muted" style="margin-bottom:10px">账期 <b>${esc(d.period)}</b>，共 <b>${d.items.length}</b> 个严重超套号码（按超套费用降序）。点击号码可在台账中定位。</div>
    <div class="table-wrap"><table>
    <thead><tr><th>号码</th><th>使用人</th>${isGroup ? '<th>主管单位</th>' : ''}<th>合计(元)</th><th>超套费用(元)</th><th>超套倍数</th><th>类型</th></tr></thead>
    <tbody>${rows}</tbody></table></div>`;
  openModal(`严重超套号码 · ${esc(d.period)}`, body, null, true);
  wireJumpLinks();
}

/* ---------------- 通用：筛选下拉 ---------------- */
function optSelect(list, cur, ph) {
  return `<option value="">${ph}</option>` +
    list.map(o => `<option value="${esc(o)}" ${o === cur ? 'selected' : ''}>${esc(o)}</option>`).join('');
}

/* ---------------- 实名制卡 ---------------- */
const RN_LABELS = {
  operator: '运营商', phone: '电话号', user_name: '使用人姓名', id_card: '身份证号',
  position: '岗位', user_unit: '使用人单位', business_scene: '业务场景', access_system: '访问系统',
  apn: 'APN', device_model: '绑定设备名称/型号', device_no: '绑定设备编号',
  device_location: '设备安装地点', dual_sim: '双卡双待', continuity: '连续性要求',
  package: '固定套餐', manage_unit: '主管单位', remark: '备注', status: '使用状态'
};

async function renderRealname() {
  const o = State.options, isGroup = State.user.role === 'group', st = State.rn;
  const canApply = hasPerm('realname.apply');
  const canManageApps = hasPerm('applications.manage');
  const canBatchApply = canApply && canManageApps;
  $('#view').innerHTML = `
    <div class="page-head">
      <div><h1>实名制卡台账</h1><p>按状态、运营商和主管单位快速定位卡片；待开卡卡可直接补录号码。</p></div>
    </div>
    <div class="toolbar">
      <input class="search" id="rnQ" placeholder="搜索 号码/姓名/身份证/单位/设备号" value="${esc(st.q)}">
      <select id="rnStatus">${optSelect(o.rn_status, st.status, '全部状态')}</select>
      <select id="rnOperator">${optSelect(o.rn_operator, st.operator, '全部运营商')}</select>
      ${isGroup ? `<select id="rnUnit">${optSelect(o.rn_manage_unit, st.manage_unit, '全部主管单位')}</select>` : ''}
      <div class="spacer"></div>
      ${canBatchApply ? '<button class="btn-link" id="rnSelectFiltered">选择筛选结果</button><span class="muted" id="rnBatchSelected">已选 0 个号码</span><button class="btn-link hidden" id="rnBatchClear">清空</button><button class="btn-ghost" id="rnBatchApply" disabled>创建多人申请</button>' : ''}
      <details class="action-menu"><summary>更多操作</summary><div class="action-menu-pop">
        ${(canApply || canManageApps) ? '<button id="rnTpl">下载批量申请模板</button>' : ''}
        ${canManageApps ? '<button id="rnImport">批量新增申请</button>' : ''}
        <button id="rnExport">导出当前筛选</button>
        ${canManageApps ? '<button id="rnPdf">导入申请单 PDF</button>' : ''}
        ${canApply ? '<button id="rnPhones">批量开卡补号</button>' : ''}
      </div></details>
      ${canApply ? '<button class="btn-primary" id="rnAdd">+ 新增卡申请</button>' : ''}
    </div>
    <div class="table-wrap ledger-table-wrap" id="rnTable"><div class="empty">加载中…</div></div>
    <div class="pager" id="rnPager"></div>`;

  const reload = () => { st.page = 1; loadRealname(); };
  $('#rnQ').addEventListener('keydown', e => { if (e.key === 'Enter') { st.q = e.target.value.trim(); reload(); } });
  $('#rnQ').addEventListener('input', debounce(e => { st.q = e.target.value.trim(); reload(); }, 400));
  $('#rnStatus').addEventListener('change', e => { st.status = e.target.value; reload(); });
  $('#rnOperator').addEventListener('change', e => { st.operator = e.target.value; reload(); });
  if (isGroup) $('#rnUnit').addEventListener('change', e => { st.manage_unit = e.target.value; reload(); });
  if (canApply) $('#rnAdd').addEventListener('click', createNewApplicationModal);
  if (canApply || canManageApps) $('#rnTpl').addEventListener('click', () => downloadFile('/applications/new-template'));
  $('#rnExport').addEventListener('click', () => downloadFile('/realname/export?' + new URLSearchParams(
    { q: st.q, status: st.status, operator: st.operator, manage_unit: st.manage_unit })));
  if (canManageApps) $('#rnImport').addEventListener('click', importNewApplicationsModal);
  if (canManageApps) $('#rnPdf').addEventListener('click', () => importPdfModal(loadRealname));
  if (canApply) $('#rnPhones').addEventListener('click', () => importPhonesModal(loadRealname));
  if (canBatchApply) $('#rnBatchApply').addEventListener('click', batchCardApplicationModal);
  if (canBatchApply) $('#rnSelectFiltered').addEventListener('click', selectFilteredRealname);
  if (canBatchApply) $('#rnBatchClear').addEventListener('click', () => {
    State.rn.selected = new Map();
    loadRealname();
    syncRnBatchSelection();
  });
  syncRnBatchSelection();
  loadRealname();
}

async function loadRealname() {
  const st = State.rn;
  const qs = new URLSearchParams({ q: st.q, status: st.status, operator: st.operator,
    manage_unit: st.manage_unit, page: st.page, size: st.size });
  const d = await api('/realname?' + qs.toString());
  const isGroup = State.user.role === 'group';
  const canApply = hasPerm('realname.apply');
  const canBatchApply = canApply && hasPerm('applications.manage');
  const canBills = hasPerm('bills.view');
  if (!d.items.length) { $('#rnTable').innerHTML = '<div class="empty">没有符合条件的记录</div>'; $('#rnPager').innerHTML = ''; return; }
  const rows = d.items.map(c => {
    const pending = c.pending_application;
    const eligible = c.status !== '待开卡' && c.status !== '已注销' && !pending;
    if (pending) st.selected.delete(c.id);
    return `
    <tr>
      ${canBatchApply ? `<td>${eligible
        ? `<input type="checkbox" class="rn-batch-ck" data-id="${c.id}" ${st.selected.has(c.id) ? 'checked' : ''}>`
        : (pending ? '<span class="muted" title="已有未办结申请">锁定</span>' : '')}</td>` : ''}
      <td>${statusTag(c.status)}${pending ? ` <span class="tag warn" title="${esc(pending.app_no)}">${esc(APP_TYPE[pending.app_type] || '')}${pending.status === 'draft' ? '草稿' : '审批中'}</span>` : ''}</td>
      <td>${c.phone ? `<b>${esc(c.phone)}</b>` : '<span class="muted">（待补）</span>'}</td>
      <td>${esc(c.user_name)}</td>
      <td>${esc(c.position || '')}</td>
      <td title="${esc(c.user_unit)}">${esc(c.user_unit || '')}</td>
      <td>${esc(c.operator || '')}</td>
      ${isGroup ? `<td>${esc(c.manage_unit || '')}</td>` : ''}
      <td title="${esc(c.device_model)}">${esc(c.device_model || '-')}</td>
      <td>
        ${pending ? `<button class="btn-link" data-batch="${esc(pending.batch_no || '')}">查看${pending.batch_no ? '批次' : '申请'}</button>` : ''}
        ${!pending && canApply && c.status === '待开卡' ? `<button class="btn-link" data-act="fill" data-id="${c.id}" style="font-weight:700">补号</button>` : ''}
        ${!pending && canApply && c.status !== '待开卡' && c.status !== '已注销' ? `<button class="btn-link" data-act="chg" data-id="${c.id}">变更申请</button>` : ''}
        ${!pending && canApply && c.status !== '待开卡' && c.status !== '已停机' && c.status !== '已注销' ? `<button class="btn-link" data-act="suspend" data-id="${c.id}">停机申请</button>` : ''}
        ${!pending && canApply && c.status !== '待开卡' && c.status !== '已注销' ? `<button class="btn-link danger" data-act="cancel" data-id="${c.id}">销卡申请</button>` : ''}
        ${canBills ? `<button class="btn-link" data-act="bill" data-id="${c.id}">账单</button>` : ''}
        ${!canApply && !canBills ? '<span class="muted">只读</span>' : ''}
      </td>
    </tr>`; }).join('');
  $('#rnTable').innerHTML = `<table>
    <thead><tr>${canBatchApply ? '<th><input type="checkbox" id="rnBatchCkAll" title="全选本页可申请号码"></th>' : ''}<th>状态</th><th>电话号</th><th>使用人</th><th>岗位</th><th>使用人单位</th><th>运营商</th>
      ${isGroup ? '<th>主管单位</th>' : ''}<th>绑定设备</th><th>操作</th></tr></thead>
    <tbody>${rows}</tbody></table>`;
  $('#rnTable').querySelectorAll('button[data-act]').forEach(b => b.addEventListener('click', () => {
    const id = +b.dataset.id, item = d.items.find(x => x.id === id);
    if (b.dataset.act === 'bill') showBills(item);
    else if (b.dataset.act === 'chg') applyChange(item);
    else if (b.dataset.act === 'suspend') applySuspend(item);
    else if (b.dataset.act === 'cancel') applyCancel(item);
    else if (b.dataset.act === 'fill') fillPhone(item);
  }));
  $('#rnTable').querySelectorAll('button[data-batch]').forEach(button => button.addEventListener('click', () => {
    const batchNo = button.dataset.batch;
    if (batchNo) {
      switchView('applications');
      setTimeout(() => showApplicationBatch(batchNo), 80);
    } else {
      switchView('applications');
    }
  }));
  if (canBatchApply) {
    d.items.forEach(item => {
      if (st.selected.has(item.id)) st.selected.set(item.id, item);
    });
    const checks = [...$('#rnTable').querySelectorAll('.rn-batch-ck')];
    const all = $('#rnBatchCkAll');
    all.checked = checks.length > 0 && checks.every(ck => ck.checked);
    all.addEventListener('change', () => {
      checks.forEach(ck => {
        ck.checked = all.checked;
        const item = d.items.find(row => row.id === +ck.dataset.id);
        if (all.checked) st.selected.set(item.id, item);
        else st.selected.delete(item.id);
      });
      syncRnBatchSelection();
    });
    checks.forEach(ck => ck.addEventListener('change', () => {
      const item = d.items.find(row => row.id === +ck.dataset.id);
      if (ck.checked) st.selected.set(item.id, item);
      else st.selected.delete(item.id);
      all.checked = checks.length > 0 && checks.every(itemCk => itemCk.checked);
      syncRnBatchSelection();
    }));
    syncRnBatchSelection();
  }
  renderPager('#rnPager', d, State.rn, loadRealname);
}

function syncRnBatchSelection() {
  const selected = State.rn.selected || new Map();
  const count = selected.size;
  const text = $('#rnBatchSelected');
  const button = $('#rnBatchApply');
  const clear = $('#rnBatchClear');
  if (text) text.textContent = `已选 ${count} 个号码`;
  if (clear) clear.classList.toggle('hidden', count === 0);
  if (button) {
    button.disabled = count === 0;
    button.textContent = count ? `创建多人申请（${count}）` : '创建多人申请';
  }
}

async function selectFilteredRealname() {
  const st = State.rn;
  try {
    const qs = new URLSearchParams({
      q: st.q, status: st.status, operator: st.operator, manage_unit: st.manage_unit,
      page: 1, size: 200,
    });
    const result = await api('/realname?' + qs.toString());
    const eligible = result.items.filter(item =>
      item.status !== '待开卡' && item.status !== '已注销' && !item.pending_application);
    if (!eligible.length) {
      toast('当前筛选结果中没有可创建申请的号码', 'err');
      return;
    }
    const chosen = eligible.slice(0, 100);
    State.rn.selected = new Map(chosen.map(item => [item.id, item]));
    loadRealname();
    syncRnBatchSelection();
    toast(eligible.length > 100 || result.total > 200
      ? `已选择前100个可申请号码；单次申请最多100人`
      : `已选择当前筛选中的 ${chosen.length} 个可申请号码`, 'ok');
  } catch (e) {
    toast(e.message, 'err');
  }
}

function batchCardApplicationModal() {
  const items = [...(State.rn.selected || new Map()).values()];
  if (!items.length) return;
  if (items.length > 100) {
    toast('单次多人申请最多选择100个号码', 'err');
    return;
  }
  const units = [...new Set(items.map(item => item.manage_unit || ''))];
  const unitCounts = units.map(unit => ({
    unit: unit || '集团', count: items.filter(item => (item.manage_unit || '') === unit).length,
  }));
  const previewRows = items.slice(0, 20).map((item, index) => `<tr>
    <td>${index + 1}</td><td><b>${esc(item.phone || '（无号码）')}</b></td>
    <td>${esc(item.user_name || '')}</td><td>${esc(item.user_unit || '')}</td>
    <td>${statusTag(item.status)}</td></tr>`).join('');
  const body = `
    <div class="muted" style="margin-bottom:10px">已选择 <b>${items.length}</b> 个号码。本步骤只保存草稿，不会立即推送 OA；请在申请审批页复核后提交。</div>
    <div class="batch-unit-summary">${unitCounts.map(item => `<span class="tag blue">${esc(item.unit)} · ${item.count}人</span>`).join('')}
      ${unitCounts.length > 1 ? '<span class="muted">将自动按主管单位拆分为多个批次</span>' : ''}</div>
    <div class="table-wrap batch-card-preview"><table>
      <thead><tr><th>#</th><th>号码</th><th>使用人</th><th>使用人单位</th><th>当前状态</th></tr></thead>
      <tbody>${previewRows}</tbody></table></div>
    ${items.length > 20 ? `<div class="muted" style="margin:6px 0 12px">仅预览前20人，另有 ${items.length - 20} 人已选择。</div>` : ''}
    <h4 class="mod-sec">多人申请信息</h4>
    <div class="form-grid">
      <div class="fld"><label>申请类型 *</label><select name="__type" id="rnBatchType">
        <option value="change">批量变更</option><option value="suspend">批量停机保号</option><option value="cancel">批量销卡</option>
      </select></div>
      <div class="fld"><label>主管单位</label><input value="${esc(unitCounts.length === 1 ? unitCounts[0].unit : `自动拆分为${unitCounts.length}个单位批次`)}" readonly></div>
      <div class="fld"><label>申请部门 *</label><input name="__apply_dept" value="${esc(unitCounts.length === 1 ? unitCounts[0].unit : '按主管单位自动填写')}" ${unitCounts.length > 1 ? 'readonly' : ''}></div>
      <div class="fld"><label>申请人(经办) *</label><input name="__submit_applicant" value="${esc(State.user.display || '')}"></div>
      <div class="fld full"><label>申请事由 *</label><textarea name="__reason" placeholder="说明本次多人申请的统一事由"></textarea></div>
    </div>
    <div id="rnBatchChangeFields">
      <h4 class="mod-sec">统一变更内容（至少填写一项）</h4>
      <div class="muted" style="margin-bottom:8px">以下内容会统一应用到所有已选号码；留空表示保持不变，勾选“清空”可删除原值。姓名、身份证号等个人字段不会批量覆盖。</div>
      <div class="form-grid">
        <div class="fld"><label>运营商 <span class="clear-field"><input type="checkbox" name="__clear_operator">清空</span></label><select name="__operator">${optSelect(State.options.rn_operator || [], '', '保持不变')}</select></div>
        <div class="fld"><label>固定套餐 <span class="clear-field"><input type="checkbox" name="__clear_package">清空</span></label><input name="__package" placeholder="留空表示保持不变"></div>
        <div class="fld full"><label>访问系统 <span class="clear-field"><input type="checkbox" name="__clear_access_system">清空</span></label><input name="__access_system" placeholder="留空表示保持不变"></div>
        <div class="fld full"><label>业务场景 <span class="clear-field"><input type="checkbox" name="__clear_business_scene">清空</span></label><textarea name="__business_scene" placeholder="留空表示保持不变"></textarea></div>
        <div class="fld full"><label>备注 <span class="clear-field"><input type="checkbox" name="__clear_remark">清空</span></label><textarea name="__remark" placeholder="留空表示保持不变"></textarea></div>
      </div>
    </div>`;
  openModal('创建多人实名卡申请', body, async (form) => {
    const required = [
      ['__apply_dept', '申请部门'], ['__submit_applicant', '申请人(经办)'],
      ['__reason', '申请事由'],
    ];
    const missing = required.filter(([key]) => !(form[key] || '').trim()).map(([, label]) => label);
    if (missing.length) {
      toast('请填写：' + missing.join('、'), 'err');
      return false;
    }
    const payloadPatch = {};
    if (form.__type === 'change') {
      const mapping = {
        __operator: 'operator', __package: 'package', __access_system: 'access_system',
        __business_scene: 'business_scene', __remark: 'remark',
      };
      Object.entries(mapping).forEach(([source, target]) => {
        const value = (form[source] || '').trim();
        const clear = $(`#modalBody [name=__clear_${target}]`);
        if (clear && clear.checked) payloadPatch[target] = { clear: true };
        else if (value) payloadPatch[target] = value;
      });
      if (!Object.keys(payloadPatch).length) {
        toast('批量变更至少填写一项统一变更内容', 'err');
        return false;
      }
    }
    const result = await api('/applications/batch-cards', {
      method: 'POST',
      body: JSON.stringify({
        card_ids: items.map(item => item.id),
        app_type: form.__type,
        payload_patch: payloadPatch,
        apply_dept: form.__apply_dept,
        submit_applicant: form.__submit_applicant,
        reason: form.__reason,
      }),
    });
    State.rn.selected = new Map();
    syncRnBatchSelection();
    refreshBadge();
    const typeLabel = { change: '变更', suspend: '停机', cancel: '销卡' }[form.__type];
    toast(`已保存${result.count}人${typeLabel}草稿${result.batch_count > 1 ? `，自动拆为${result.batch_count}批` : ''}`, 'ok');
    setTimeout(() => switchView('applications'), 80);
    return true;
  });
  const type = $('#rnBatchType');
  const toggleChange = () => {
    $('#rnBatchChangeFields').classList.toggle('hidden', type.value !== 'change');
  };
  type.addEventListener('change', toggleChange);
  toggleChange();
  $('#rnBatchChangeFields').querySelectorAll('.clear-field input').forEach(checkbox => {
    checkbox.addEventListener('change', () => {
      const field = checkbox.name.replace('__clear_', '__');
      const input = $(`#modalBody [name=${field}]`);
      if (input) {
        input.disabled = checkbox.checked;
        if (checkbox.checked) input.value = '';
      }
    });
  });
}

/* ---- 批量选择/删除（实名、物联网共用） ---- */
function wireBatchSelect(prefix, items, delPath, reload, labelFn) {
  const all = $(`#${prefix}CkAll`);
  const cks = () => [...document.querySelectorAll(`.${prefix}-ck`)];
  const bar = () => {
    let btn = $(`#${prefix}BatchDel`);
    const n = cks().filter(c => c.checked).length;
    if (!btn) {
      const pager = $(`#${prefix}Pager`);
      btn = document.createElement('button');
      btn.id = `${prefix}BatchDel`;
      btn.className = 'btn-ghost btn-sm';
      btn.style.cssText = 'color:var(--danger);border-color:#e3b4b2;margin-right:auto';
      pager.prepend(btn);
      btn.addEventListener('click', async () => {
        const ids = cks().filter(c => c.checked).map(c => +c.dataset.id);
        if (!ids.length) return;
        const names = ids.slice(0, 5).map(labelFn).join('、');
        if (!confirm(`确认删除选中的 ${ids.length} 条记录？\n${names}${ids.length > 5 ? ' 等…' : ''}\n此操作不可恢复（有操作日志留痕）。`)) return;
        try {
          const r = await api(delPath, { method: 'POST', body: JSON.stringify({ ids }) });
          toast(`已删除 ${r.deleted} 条`, 'ok'); reload();
        } catch (e) { toast(e.message, 'err'); }
      });
    }
    btn.textContent = `删除选中（${n}）`;
    btn.style.display = n ? '' : 'none';
  };
  if (all) all.addEventListener('change', () => { cks().forEach(c => { c.checked = all.checked; }); bar(); });
  cks().forEach(c => c.addEventListener('change', bar));
  bar();
}

function createNewApplicationModal() {
  const isGroup = State.user.role === 'group';
  const units = (State.options && State.options.rn_manage_unit) || [];
  const unitField = isGroup ? `<div class="fld"><label>申请单位 *</label>
    <select name="manage_unit">${optSelect(units, '', '请选择申请单位')}</select></div>` : '';
  const body = `<div class="muted" style="margin-bottom:10px">此处只登记新增开卡申请，不直接写入台账。负责人补齐管理员信息并提交 OA，审批通过后才生成待开卡记录。</div>
    <div class="form-grid">
      <div class="fld"><label>使用人姓名 *</label><input name="user_name" maxlength="30" autocomplete="off"></div>
      ${unitField}
      <div class="fld"><label>身份证号 *</label><input name="id_card" maxlength="18"></div>
      <div class="fld"><label>现单位/部门 *</label><input name="user_unit"></div>
      <div class="fld"><label>职务</label><input name="position"></div>
      <div class="fld"><label>通信连续性要求 *</label>
        <select name="continuity"><option value="">（请选择）</option><option>高</option><option>中</option><option>低</option></select></div>
      <div class="fld full"><label>业务场景 *</label><textarea name="business_scene"></textarea></div>
      <div class="fld"><label>是否单位配发设备 *</label>
        <select name="is_unit_device"><option value="">（请选择）</option><option>是</option><option>否</option></select></div>
      <div class="fld"><label>绑定设备型号（单位配发时必填）</label><input name="device_model"></div>
      <div class="fld"><label>绑定设备编号</label><input name="device_no"></div>
      <div class="fld"><label>绑定设备地点</label><input name="device_location"></div>
      <div class="fld"><label>联系电话</label><input name="__contact_phone" maxlength="20" inputmode="tel" placeholder="11位手机号"></div>
      <div class="fld full"><label>申请事由</label><textarea name="__reason"></textarea></div>
    </div>`;
  openModal('新增实名卡申请', body, async (form) => {
    const required = [['user_name', '使用人姓名'], ['id_card', '身份证号'],
      ['user_unit', '现单位/部门'], ['business_scene', '业务场景'],
      ['continuity', '通信连续性要求'], ['is_unit_device', '是否单位配发设备']];
    if (isGroup) required.push(['manage_unit', '申请单位']);
    const missing = required.filter(([key]) => !(form[key] || '').trim()).map(([, label]) => label);
    if (missing.length) { toast('请填写：' + missing.join('、'), 'err'); return false; }
    const boundaryError = applicantBoundaryError(form);
    if (boundaryError) { toast(boundaryError, 'err'); return false; }
    if (form.is_unit_device === '是' && !(form.device_model || '').trim()) {
      toast('单位配发设备时，绑定设备型号必填', 'err'); return false;
    }
    const payload = {};
    ['user_name', 'id_card', 'user_unit', 'position', 'business_scene', 'continuity',
      'is_unit_device', 'device_model', 'device_no', 'device_location'].forEach(k => { payload[k] = form[k]; });
    if (isGroup) payload.manage_unit = form.manage_unit;
    const r = await api('/applications', { method: 'POST', body: JSON.stringify({
      app_type: 'new', payload, contact_phone: form.__contact_phone, reason: form.__reason,
    }) });
    toast(`申请 ${r.app_no} 已加入申请审批页`, 'ok');
    refreshBadge(); return true;
  });
}

function importNewApplicationsModal() {
  const isGroup = State.user.role === 'group';
  const units = (State.options && State.options.rn_manage_unit) || [];
  const body = `<div class="muted" style="margin-bottom:12px">请使用“实名卡批量新增申请模板”。系统会先校验全部行，全部通过后才一次性加入申请审批页。</div>
    <div class="form-grid">
      ${isGroup ? `<div class="fld"><label>申请单位 *</label><select name="__unit">${optSelect(units, '', '请选择申请单位')}</select></div>` : ''}
      <div class="fld ${isGroup ? '' : 'full'}"><label>填写后的模板 *</label><input type="file" name="__file" accept=".xlsx"></div>
      <div class="fld full"><div id="batchImportErrors" class="batch-import-errors hidden"></div></div>
    </div>`;
  openModal('批量新增实名卡申请', body, async (form) => {
    const errorBox = $('#batchImportErrors');
    errorBox.classList.add('hidden'); errorBox.textContent = '';
    const fileInput = $('#modalBody input[name=__file]');
    const file = fileInput && fileInput.files[0];
    if (!file) { toast('请选择填写后的模板', 'err'); return false; }
    if (isGroup && !form.__unit) { toast('请选择申请单位', 'err'); return false; }
    const fd = new FormData();
    fd.append('file', file);
    const qs = isGroup ? `?apply_unit=${encodeURIComponent(form.__unit)}` : '';
    const res = await fetch('/api/applications/import-new' + qs, {
      method: 'POST', headers: { 'X-Token': State.token }, body: fd,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      errorBox.textContent = data.detail || '导入失败';
      errorBox.classList.remove('hidden');
      return false;
    }
    toast(`已导入 ${data.imported} 条待提交申请`, 'ok');
    refreshBadge();
    if (State.view === 'applications') {
      State.app.page = 1; loadApplications(); renderApplicationWorkspace();
    }
    return true;
  });
}

/* 待开卡补号：运营商发号后录入号码，状态转「正常」 */
function fillPhone(item) {
  const body = `<div class="muted" style="margin-bottom:10px">为 <b>${esc(item.user_name || '')}</b>（${esc(item.manage_unit || item.user_unit || '')}）填写运营商发放的号码，保存后状态由「待开卡」转「正常」。</div>
    <div class="form-grid">
      <div class="fld full"><label>电话号 *</label><input name="__phone" placeholder="运营商发放的号码" inputmode="tel"></div>
    </div>`;
  openModal('开卡补号 · ' + (item.user_name || ''), body, async (form) => {
    const phone = (form.__phone || '').trim();
    if (!phone) { toast('请填写号码', 'err'); return false; }
    if (!normalizeMobile(phone)) { toast('手机号格式不正确（应为11位中国大陆手机号）', 'err'); return false; }
    await api(`/realname/${item.id}/fill-phone`, { method: 'POST', body: JSON.stringify({ phone }) });
    toast('已补号，状态转为「正常」', 'ok');
    refreshBadge(); loadRealname(); return true;
  });
}

async function showBills(item) {
  const d = await api('/realname/' + item.id + '/bills');
  const rows = d.items.length ? d.items.map(b => `
    <tr><td>${esc(b.period)}</td><td>${num(b.total)}</td><td>${num(b.over_fee)}</td>
    <td>${b.severe_over ? '<span class="tag danger">严重超套</span>' : ''} ${esc(b.over_type || '')}</td></tr>`).join('')
    : '<tr><td colspan="4" class="muted">该号码暂无账单记录</td></tr>';
  const body = `<div><b>${esc(item.user_name)}</b> · ${esc(item.phone)}</div>
    <div class="bills-box"><table><thead><tr><th>账期</th><th>合计(元)</th><th>超套费用</th><th>说明</th></tr></thead>
    <tbody>${rows}</tbody></table></div>`;
  openModal('账单明细', body, null, true);
}

/* ---------------- 物联网卡 ---------------- */
async function renderIot() {
  const o = State.options, canManage = hasPerm('iot.manage'), st = State.iot;
  $('#view').innerHTML = `
    <div class="toolbar">
      <input class="search" id="iotQ" placeholder="搜索 ICCID/MSISDN/项目编号/用途" value="${esc(st.q)}">
      <select id="iotStatus">${optSelect(o.iot_status, st.sim_status, '全部SIM状态')}</select>
      <select id="iotOperator">${optSelect(o.iot_operator, st.operator, '全部运营商')}</select>
      <select id="iotUsage">${optSelect(o.iot_usage, st.usage_desc, '全部用途')}</select>
      <div class="spacer"></div>
      <details class="action-menu"><summary>更多操作</summary><div class="action-menu-pop"><button id="iotExport">导出当前筛选</button>${canManage && hasPerm('applications.manage') ? '<button id="iotPdf">导入申请单 PDF</button>' : ''}</div></details>
      ${canManage ? '<button class="btn-primary" id="iotAdd">+ 新增卡</button>' : '<span class="muted">当前账号仅有查看权限</span>'}
    </div>
    <div class="table-wrap ledger-table-wrap" id="iotTable"><div class="empty">加载中…</div></div>
    <div class="pager" id="iotPager"></div>`;
  const reload = () => { st.page = 1; loadIot(); };
  $('#iotQ').addEventListener('input', debounce(e => { st.q = e.target.value.trim(); reload(); }, 400));
  $('#iotStatus').addEventListener('change', e => { st.sim_status = e.target.value; reload(); });
  $('#iotOperator').addEventListener('change', e => { st.operator = e.target.value; reload(); });
  $('#iotUsage').addEventListener('change', e => { st.usage_desc = e.target.value; reload(); });
  $('#iotExport').addEventListener('click', () => downloadFile('/iot/export?' + new URLSearchParams(
    { q: st.q, sim_status: st.sim_status, operator: st.operator, usage_desc: st.usage_desc })));
  if (canManage) $('#iotAdd').addEventListener('click', () => editIot(null));
  if (canManage && hasPerm('applications.manage')) $('#iotPdf').addEventListener('click', () => importPdfModal(loadIot));
  loadIot();
}

async function loadIot() {
  const st = State.iot, canManage = hasPerm('iot.manage');
  const qs = new URLSearchParams({ q: st.q, sim_status: st.sim_status, operator: st.operator,
    usage_desc: st.usage_desc, page: st.page, size: st.size });
  const d = await api('/iot?' + qs.toString());
  if (!d.items.length) { $('#iotTable').innerHTML = '<div class="empty">没有符合条件的记录</div>'; $('#iotPager').innerHTML = ''; return; }
  const rows = d.items.map(c => `
    <tr>
      ${canManage ? `<td><input type="checkbox" class="iot-ck" data-id="${c.id}"></td>` : ''}
      <td>${statusTag(c.sim_status)}</td>
      <td>${esc(c.msisdn || '')}</td>
      <td style="font-size:12px">${esc(c.iccid || '')}</td>
      <td>${esc(c.operator || '')}</td>
      <td>${esc(c.usage_desc || '')}</td>
      <td>${esc(c.package || '')}</td>
      <td>${esc(c.project_no || '')}</td>
      <td>${esc((c.open_time || '').slice(0, 10))}</td>
      <td>${canManage ? `<button class="btn-link" data-act="edit" data-id="${c.id}">编辑</button>
        <button class="btn-link danger" data-act="del" data-id="${c.id}">删除</button>` : '<span class="muted">只读</span>'}</td>
    </tr>`).join('');
  $('#iotTable').innerHTML = `<table>
    <thead><tr>${canManage ? '<th><input type="checkbox" id="iotCkAll" title="全选本页"></th>' : ''}
      <th>状态</th><th>MSISDN</th><th>ICCID</th><th>运营商</th><th>用途</th><th>套餐</th><th>项目编号</th><th>开卡时间</th><th>操作</th></tr></thead>
    <tbody>${rows}</tbody></table>`;
  if (canManage) $('#iotTable').querySelectorAll('button[data-act]').forEach(b => b.addEventListener('click', () => {
    const item = d.items.find(x => x.id === +b.dataset.id);
    b.dataset.act === 'edit' ? editIot(item) : delIot(item);
  }));
  renderPager('#iotPager', d, State.iot, loadIot);
  if (canManage) wireBatchSelect('iot', d.items, '/iot/batch-delete', loadIot,
    id => { const c = d.items.find(x => x.id === id); return c.msisdn || c.iccid || '(空卡)'; });
}

function editIot(item) {
  const o = State.options, v = item || {};
  const sel = (name, list) => `<select name="${name}">${['', ...list].map(x =>
    `<option value="${esc(x)}" ${x === (v[name] || '') ? 'selected' : ''}>${x || '（请选择）'}</option>`).join('')}</select>`;
  const inp = (name) => `<input name="${name}" value="${esc(v[name] || '')}">`;
  const body = `<div class="form-grid">
    <div class="fld"><label>MSISDN</label>${inp('msisdn')}</div>
    <div class="fld"><label>ICCID</label>${inp('iccid')}</div>
    <div class="fld"><label>运营商</label>${sel('operator', o.iot_operator)}</div>
    <div class="fld"><label>SIM卡状态</label>${sel('sim_status', o.iot_status.length ? o.iot_status : ['已激活', '已停机', '可测试', '已失效'])}</div>
    <div class="fld"><label>APN</label>${inp('apn')}</div>
    <div class="fld"><label>套餐</label>${inp('package')}</div>
    <div class="fld"><label>用途</label>${inp('usage_desc')}</div>
    <div class="fld"><label>项目编号</label>${inp('project_no')}</div>
    <div class="fld"><label>卡类型</label>${inp('card_type')}</div>
    <div class="fld"><label>基础费用</label>${inp('base_fee')}</div>
    <div class="fld"><label>开卡时间</label>${inp('open_time')}</div>
  </div>`;
  openModal(item ? '编辑物联网卡' : '新增物联网卡', body, async (form) => {
    if (form.base_fee === '') form.base_fee = null;
    if (item) await api('/iot/' + item.id, { method: 'PUT', body: JSON.stringify(form) });
    else await api('/iot', { method: 'POST', body: JSON.stringify(form) });
    toast('保存成功', 'ok'); loadIot(); return true;
  });
}

async function delIot(item) {
  if (!confirm(`确认删除物联网卡 ${item.msisdn || item.iccid}？`)) return;
  await api('/iot/' + item.id, { method: 'DELETE' });
  toast('已删除', 'ok'); loadIot();
}

/* ---------------- 开卡补号导入（实名卡：给"待开卡"批量补手机号） ---------------- */
function importPhonesModal(onDone) {
  const body = `
    <div class="muted" style="margin-bottom:10px">
      上传<b>开卡后的手机号明细表</b>（xlsx）。系统按 <b>设备编号 → 身份证+业务场景 → 姓名+单位</b> 匹配到「待开卡」的卡：<br>
      同证多卡靠设备编号/业务场景区分；分不清的让你<b>人工点选</b>；号码已被在用卡占用的<b>拦下跳过</b>。只写入号码为空的待开卡卡。
    </div>
    <input type="file" id="phFile" accept=".xlsx">
    <div id="phPreview" style="margin-top:12px"></div>`;
  openModal('开卡补号导入', body, null, true);
  const st = { file: null, phoneCol: -1 };
  $('#phFile').addEventListener('change', () => {
    st.file = $('#phFile').files[0]; st.phoneCol = -1;
    if (st.file) loadPhonePreview(st, onDone);
  });
}

async function uploadPhones(file, phoneCol) {
  const fd = new FormData(); fd.append('file', file);
  const q = (phoneCol != null && phoneCol >= 0) ? `?phone_col=${phoneCol}` : '';
  const res = await fetch('/api/realname/import-phones' + q,
    { method: 'POST', headers: { 'X-Token': State.token }, body: fd });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || '解析失败 ' + res.status);
  return data;
}

async function loadPhonePreview(st, onDone) {
  $('#phPreview').innerHTML = '<div class="muted">解析匹配中…</div>';
  let d;
  try { d = await uploadPhones(st.file, st.phoneCol); }
  catch (e) { $('#phPreview').innerHTML = `<div class="card" style="border-color:var(--danger)"><b style="color:var(--danger)">解析失败：</b>${esc(e.message)}</div>`; return; }
  const S = d.summary || {};
  const badge = (k, label, cls) => S[k] ? `<span class="tag ${cls}">${label} ${S[k]}</span>` : '';
  const colOpts = d.columns.map((c, i) => `<option value="${i}" ${i === d.phone_col ? 'selected' : ''}>${esc(c || ('列' + (i + 1)))}</option>`).join('');
  const stBadge = it => ({ auto: '<span class="tag ok">自动匹配</span>', ambiguous: '<span class="tag warn">需人工指定</span>', unmatched: '<span class="tag gray">无待开卡</span>', conflict: '<span class="tag danger">号码冲突</span>', no_phone: '<span class="tag gray">无号码</span>', invalid_data: '<span class="tag danger">数据不合法</span>', duplicate_phone: '<span class="tag danger">表内重复</span>' }[it.status] || '');
  const rowHtml = it => {
    let action = '';
    if (it.status === 'auto') { const c = it.candidates[0] || {}; action = `<label><input type="checkbox" class="ph-inc" data-idx="${it.idx}" checked> 配 ${esc(c.user_name || '')}（${esc(c.user_unit || '')}）· ${esc(it.method || '')}</label>`; }
    else if (it.status === 'ambiguous') { action = `<select class="ph-pick" data-idx="${it.idx}"><option value="">— 暂不导入 —</option>${it.candidates.map(c => `<option value="${c.card_id}">${esc(c.user_name || '')}（${esc(c.user_unit || '')}）${c.device_no ? '·' + esc(c.device_no) : ''}${c.business_scene ? '·' + esc((c.business_scene || '').slice(0, 12)) : ''}</option>`).join('')}</select>`; }
    else if (it.status === 'conflict') action = `<span class="muted">已被 ${esc(it.conflict_holder || '')} 占用，跳过</span>`;
    else if (it.status === 'unmatched') action = `<span class="muted">找不到对应待开卡（可先导 PDF）</span>`;
    else if (it.status === 'invalid_data' || it.status === 'duplicate_phone') action = `<span class="muted">第 ${esc(it.row || '')} 行：${esc(it.validation_error || '数据不合法')}</span>`;
    else action = `<span class="muted">该行无号码</span>`;
    return `<tr>
      <td>${esc(it.name || '')}</td><td>${esc(it.phone || it.phone_raw || '')}</td>
      <td title="${esc(it.business_scene || '')}">${esc(it.device_no || '') || '<span class="muted">-</span>'}</td>
      <td>${stBadge(it)}</td><td>${action}</td></tr>`;
  };
  $('#phPreview').innerHTML = `
    <div style="margin-bottom:8px;font-size:13px">待开卡库存 <b>${d.pending_cards}</b> 张 · 表内 <b>${d.count}</b> 行 ·
      ${badge('auto', '自动', 'ok')} ${badge('ambiguous', '需指定', 'warn')} ${badge('conflict', '冲突', 'danger')} ${badge('invalid_data', '格式错误', 'danger')} ${badge('duplicate_phone', '表内重复', 'danger')} ${badge('unmatched', '无待开卡', 'gray')} ${badge('no_phone', '无号码', 'gray')}</div>
    <div style="margin-bottom:8px;font-size:12px">要写入的号码列：<select id="phCol">${colOpts}</select> <span class="muted">（选错可切换，例如新旧两个号码列）</span></div>
    <div class="table-wrap" style="max-height:340px"><table>
      <thead><tr><th>使用人</th><th>号码</th><th>设备编号</th><th>匹配</th><th>对应待开卡 / 处理</th></tr></thead>
      <tbody>${d.items.map(rowHtml).join('')}</tbody></table></div>
    <button class="btn-primary" id="phConfirm" style="margin-top:10px">确认导入</button>`;
  $('#phCol').addEventListener('change', e => { st.phoneCol = +e.target.value; loadPhonePreview(st, onDone); });
  $('#phConfirm').addEventListener('click', async () => {
    const asn = [];
    d.items.forEach(it => {
      if (it.status === 'auto') { const cb = $(`.ph-inc[data-idx="${it.idx}"]`); if (cb && cb.checked) asn.push({ card_id: it.card_id, phone: it.phone, name: it.name }); }
      else if (it.status === 'ambiguous') { const sel = $(`.ph-pick[data-idx="${it.idx}"]`); if (sel && sel.value) asn.push({ card_id: +sel.value, phone: it.phone, name: it.name }); }
    });
    if (!asn.length) { toast('没有勾选/指定任何可导入的行', 'err'); return; }
    $('#phConfirm').disabled = true; $('#phConfirm').textContent = '导入中…';
    try {
      const r = await api('/realname/commit-phones', { method: 'POST', body: JSON.stringify({ assignments: asn }) });
      toast(`已补号 ${r.written} 张${r.skipped && r.skipped.length ? '，跳过 ' + r.skipped.length : ''}`, 'ok');
      closeModal(); if (onDone) onDone();
    } catch (e) { toast(e.message, 'err'); $('#phConfirm').disabled = false; $('#phConfirm').textContent = '重试导入'; }
  });
}

/* ---------------- 申请单PDF导入（共享：实名/物联网页） ---------------- */
const PDF_TYPE_CN = { realname: '实名通讯卡申请单', iot: '物联网卡申请单' };

function importPdfModal(onDone) {
  const body = `
    <div class="muted" style="margin-bottom:10px">
      上传 OA 打印/导出的申请单 PDF（可多选），系统自动识别并入台账：<br>
      · <b>实名卡·新增</b> → 建卡（号码留空、状态「待开卡」，发卡后补号码）<br>
      · <b>实名卡·销号</b> → 对应号码状态改「待销号」（正式注销后手动改「已注销」）<br>
      · <b>物联网卡·新装</b> → 按卡数量建卡（ICCID 留空、状态「待开卡」）<br>
      <span style="color:var(--warn)">仅支持 OA 直接输出的文字型 PDF，扫描件暂不支持。</span>
    </div>
    <input type="file" id="pdfFiles" accept=".pdf" multiple>
    <div id="pdfPreview" style="margin-top:12px"></div>`;
  openModal('导入申请单 PDF', body, null, true);
  $('#pdfFiles').addEventListener('change', async () => {
    const files = [...$('#pdfFiles').files];
    if (!files.length) return;
    const box = $('#pdfPreview');
    box.innerHTML = '<div class="muted">解析中…</div>';
    const previews = [];
    let html = '';
    for (const fl of files) {
      try {
        const d = await uploadPdf(fl, 1);
        previews.push({ file: fl, ok: true, d });
        const rows = (d.items || []).map(i => `<div class="bar-row" style="font-size:12px">
            <span>${esc(i.phone || i.user_name || '')} ${esc(i.user_name && i.phone ? i.user_name : '')}</span>
            <span class="muted">${esc(i.action)}</span></div>`).join('');
        html += `<div class="card" style="margin-bottom:10px">
          <h3 style="font-size:13px">${esc(fl.name)}</h3>
          <div class="muted" style="margin:4px 0">
            ${esc(PDF_TYPE_CN[d.doc_type] || d.doc_type)} · <b>${esc(d.category)}</b> ·
            ${esc(d.apply_unit_pdf || '')}${d.apply_unit && d.apply_unit !== d.apply_unit_pdf ? `（归入 <b>${esc(d.apply_unit)}</b>）` : ''} ·
            申请人 ${esc(d.applicant || '-')} · ${esc(d.operator || '')} ${esc(d.package || '')}</div>
          ${d.count ? `<div class="muted">卡数量：<b>${d.count}</b>（${esc(d.card_type || '')} / APN ${esc(d.apn || '')}）</div>` : ''}
          ${rows}</div>`;
      } catch (e) {
        previews.push({ file: fl, ok: false });
        html += `<div class="card" style="margin-bottom:10px;border-color:var(--danger)">
          <h3 style="font-size:13px">${esc(fl.name)}</h3>
          <b style="color:var(--danger)">无法识别：</b>${esc(e.message)}</div>`;
      }
    }
    const okCount = previews.filter(p => p.ok).length;
    box.innerHTML = html + (okCount ? `<button class="btn-primary" id="pdfConfirm">确认导入 ${okCount} 份申请单</button>` : '');
    if (!okCount) return;
    $('#pdfConfirm').addEventListener('click', async () => {
      $('#pdfConfirm').disabled = true; $('#pdfConfirm').textContent = '导入中…';
      const msgs = [];
      for (const p of previews) {
        if (!p.ok) continue;
        try {
          const r = await uploadPdf(p.file, 0);
          if (r.created != null) msgs.push(`${p.file.name}：新建 ${r.created} 张${r.skipped ? `（跳过重复 ${r.skipped}）` : ''}`);
          if (r.marked != null) msgs.push(`${p.file.name}：${r.marked} 个号码已置待销号${(r.unmatched || []).length ? `，未匹配 ${r.unmatched.join('/')}` : ''}`);
        } catch (e) { msgs.push(`${p.file.name}：失败 - ${e.message}`); }
      }
      closeModal();
      toast(msgs.join('；'), 'ok');
      State.options = await api('/options');   // 状态下拉可能新增「待开卡/待销号」
      if (onDone) onDone();
    });
  });
}

async function uploadPdf(file, dryRun) {
  const fd = new FormData();
  fd.append('file', file);
  const res = await fetch(`/api/pdf-import?dry_run=${dryRun}`,
    { method: 'POST', headers: { 'X-Token': State.token }, body: fd });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || '导入失败 ' + res.status);
  return data;
}

/* ---------------- 分页 ---------------- */
function renderPager(sel, d, st, reload) {
  const pages = Math.max(1, Math.ceil(d.total / d.size));
  $(sel).innerHTML = `
    <span>共 ${num(d.total)} 条 · 第 ${d.page}/${pages} 页</span>
    <button class="btn-ghost btn-sm" ${d.page <= 1 ? 'disabled' : ''} data-p="prev">上一页</button>
    <button class="btn-ghost btn-sm" ${d.page >= pages ? 'disabled' : ''} data-p="next">下一页</button>`;
  $(sel).querySelectorAll('button[data-p]').forEach(b => b.addEventListener('click', () => {
    st.page += (b.dataset.p === 'next' ? 1 : -1); reload();
  }));
}

/* ---------------- 弹窗 ---------------- */
function openModal(title, bodyHtml, onSave, readonly) {
  $('#modalTitle').textContent = title;
  $('#modalBody').innerHTML = bodyHtml;
  $('#modal').classList.remove('hidden');
  $('#modalSave').disabled = false;
  $('#modalSave').textContent = '保存';
  $('#modalSave').style.display = readonly ? 'none' : '';
  $('#modalSave').onclick = async () => {
    const saveButton = $('#modalSave');
    const originalText = saveButton.textContent;
    saveButton.disabled = true;
    saveButton.textContent = '处理中…';
    const form = {};
    $('#modalBody').querySelectorAll('input,select,textarea').forEach(el => { if (el.name) form[el.name] = el.value; });
    try {
      const ok = await onSave(form);
      if (ok !== false) closeModal();
      else {
        saveButton.disabled = false;
        saveButton.textContent = originalText;
      }
    } catch (e) {
      toast(e.message, 'err');
      saveButton.disabled = false;
      saveButton.textContent = originalText;
    }
  };
}
function closeModal() { $('#modal').classList.add('hidden'); }
$('#modalClose').addEventListener('click', closeModal);
$('#modalCancel').addEventListener('click', closeModal);
$('.modal-mask').addEventListener('click', closeModal);

/* ---------------- 其它 ---------------- */
function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

async function boot() {
  $('#login').classList.add('hidden');
  $('#app').classList.remove('hidden');
  const roleLabel = State.user.role === 'group' ? '集团管理员 · 全部数据权限' : '分公司负责人 · 本单位数据权限';
  $('#userLabel').textContent = `${State.user.display}（${State.user.role === 'group' ? '集团' : '分子公司'}）`;
  $('#sideUser').textContent = State.user.display || State.user.username;
  $('#sideRole').textContent = roleLabel;
  document.querySelectorAll('.nav-item').forEach(el => {
    const permission = NAV_PERMISSION[el.dataset.view];
    el.classList.toggle('hidden', !!permission && !hasPerm(permission));
  });
  State.options = await api('/options');
  await refreshBadge();
  const firstView = hasPerm('dashboard.view') ? 'dashboard' :
    Object.keys(NAV_PERMISSION).find(view => hasPerm(NAV_PERMISSION[view]));
  if (firstView) switchView(firstView);
  else {
    $('#crumb').textContent = '无可用权限';
    $('#view').innerHTML = '<div class="empty">当前账号尚未分配任何功能权限，请联系权限管理员。</div>';
  }
}

/* ================= Excel 导入 / 导出 ================= */
async function downloadFile(path) {
  try {
    const res = await fetch('/api' + path, { headers: { 'X-Token': State.token } });
    if (!res.ok) { toast('导出失败', 'err'); return; }
    const blob = await res.blob();
    const cd = res.headers.get('Content-Disposition') || '';
    const utf = cd.match(/filename\*=UTF-8''([^;]+)/i);
    const plain = cd.match(/filename=([^;]+)/i);
    const name = utf ? decodeURIComponent(utf[1]) : (plain ? plain[1].trim().replace(/^"|"$/g, '') : 'export.xlsx');
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url; a.download = name; a.click();
    URL.revokeObjectURL(url);
    toast('已开始下载', 'ok');
  } catch (e) { toast('导出失败：' + e.message, 'err'); }
}

async function uploadImport(path, file, after) {
  if (!file) return;
  const fd = new FormData();
  fd.append('file', file);
  toast('正在导入…');
  try {
    const res = await fetch('/api' + path, { method: 'POST', headers: { 'X-Token': State.token }, body: fd });
    const d = await res.json();
    if (!res.ok) { toast(d.detail || '导入失败', 'err'); return; }
    toast(`导入完成：新增 ${d.inserted}，更新 ${d.updated}，跳过 ${d.skipped}`, 'ok');
    if (after) after();
  } catch (e) { toast('导入失败：' + e.message, 'err'); }
}

/* ================= 发起 变更 / 停机 / 销卡申请 ================= */
function oaAdminHeader(category, item) {
  return `<h4 class="mod-sec">OA 申请信息</h4><div class="form-grid">
    <div class="fld"><label>申请类别 *</label><input name="app_category" value="${esc(category)}" readonly></div>
    <div class="fld"><label>申请部门 *</label><input name="apply_dept" value="${esc(item.manage_unit || State.user.unit || '')}"></div>
    <div class="fld"><label>申请人(经办) *</label><input name="submit_applicant" value="${esc(State.user.display || '')}"></div>
  </div>`;
}

function validateOaAdmin(form) {
  const missing = [
    ['app_category', '申请类别'], ['apply_dept', '申请部门'],
    ['submit_applicant', '申请人(经办)'], ['__reason', '申请事由'],
  ].filter(([key]) => !(form[key] || '').trim()).map(([, label]) => label);
  if (missing.length) { toast('提交 OA 前请填写：' + missing.join('、'), 'err'); return false; }
  return true;
}

function applyChange(item) {
  const o = State.options;
  const sel = (name, list, cur) => `<select name="${name}">${['', ...list].map(x =>
    `<option value="${esc(x)}" ${x === (cur || '') ? 'selected' : ''}>${x || '（不修改/请选择）'}</option>`).join('')}</select>`;
  const inp = (name, cur) => `<input name="${name}" value="${esc(cur || '')}">`;
  const ta = (name, cur) => `<textarea name="${name}">${esc(cur || '')}</textarea>`;
  const body = `<div class="muted" style="margin-bottom:10px">对 <b>${esc(item.user_name)} · ${esc(item.phone)}</b> 创建变更草稿；保存后请在申请审批页复核并提交 OA。</div>
    <div class="form-grid">
    <div class="fld"><label>电话号</label>${inp('phone', item.phone)}</div>
    <div class="fld"><label>运营商</label>${sel('operator', o.rn_operator, item.operator)}</div>
    <div class="fld"><label>使用人姓名</label>${inp('user_name', item.user_name)}</div>
    <div class="fld"><label>身份证号</label>${inp('id_card', item.id_card)}</div>
    <div class="fld"><label>岗位</label>${inp('position', item.position)}</div>
    <div class="fld"><label>使用人单位</label>${inp('user_unit', item.user_unit)}</div>
    <div class="fld"><label>固定套餐</label>${inp('package', item.package)}</div>
    <div class="fld"><label>绑定设备名称/型号</label>${inp('device_model', item.device_model)}</div>
    <div class="fld"><label>绑定设备编号</label>${inp('device_no', item.device_no)}</div>
    <div class="fld full"><label>业务场景</label>${ta('business_scene', item.business_scene)}</div>
    <div class="fld full"><label>访问系统</label>${ta('access_system', item.access_system)}</div>
    <div class="fld full"><label>备注</label>${ta('remark', item.remark)}</div>
    <div class="fld full"><label>申请事由 *</label><textarea name="__reason" placeholder="填写变更原因，便于审批"></textarea></div>
  </div>${oaAdminHeader('变更', item)}`;
  openModal('发起变更申请', body, async (form) => {
    if (!validateOaAdmin(form)) return false;
    const boundaryError = cardChangeBoundaryError(form);
    if (boundaryError) { toast(boundaryError, 'err'); return false; }
    const reason = form.__reason; delete form.__reason;
    const r = await api('/applications', { method: 'POST', body: JSON.stringify(
      { app_type: 'change', target_card_id: item.id, payload: form, reason }) });
    toast('变更申请草稿已保存，请复核后提交 OA', 'ok');
    refreshBadge();
    setTimeout(() => { switchView('applications'); showApplicationBatch(r.batch_no); }, 80);
    return true;
  });
}

function applySuspend(item) {
  const body = `<div>对 <b>${esc(item.user_name)} · ${esc(item.phone)}</b> 发起<b>停机保号</b>申请。</div>
    <div class="muted" style="margin:8px 0">只有 OA 审批通过后，台账状态才会更新为“已停机”。</div>
    <div class="fld"><label>申请事由 *</label><textarea name="__reason" placeholder="请说明停机原因"></textarea></div>
    ${oaAdminHeader('停机保号', item)}`;
  openModal('发起停机申请', body, async (form) => {
    if (!validateOaAdmin(form)) return false;
    const payload = {
      app_category: form.app_category,
      apply_dept: form.apply_dept,
      submit_applicant: form.submit_applicant,
    };
    const r = await api('/applications', { method: 'POST', body: JSON.stringify(
      { app_type: 'suspend', target_card_id: item.id, payload, reason: form.__reason }) });
    toast('停机申请草稿已保存，请复核后提交 OA', 'ok');
    refreshBadge();
    setTimeout(() => { switchView('applications'); showApplicationBatch(r.batch_no); }, 80);
    return true;
  });
}

function applyCancel(item) {
  const body = `<div>确认对 <b>${esc(item.user_name)} · ${esc(item.phone)}</b> 发起<b>销卡</b>申请？</div>
    <div class="muted" style="margin:8px 0">只有 OA 审批通过后，台账状态才会更新为“已注销”。</div>
    <div class="fld"><label>申请事由 *</label><textarea name="__reason" placeholder="如：人员离职、号码停用"></textarea></div>
    ${oaAdminHeader('销号', item)}`;
  openModal('发起销卡申请', body, async (form) => {
    if (!validateOaAdmin(form)) return false;
    const payload = {
      app_category: form.app_category,
      apply_dept: form.apply_dept,
      submit_applicant: form.submit_applicant,
    };
    const r = await api('/applications', { method: 'POST', body: JSON.stringify(
      { app_type: 'cancel', target_card_id: item.id, payload, reason: form.__reason }) });
    toast('销卡申请草稿已保存，请复核后提交 OA', 'ok');
    refreshBadge();
    setTimeout(() => { switchView('applications'); showApplicationBatch(r.batch_no); }, 80);
    return true;
  });
}

/* ================= 申请审批 视图（审批在OA完成，本系统发起+留痕） ================= */
const APP_TYPE = { new: '新增', change: '变更', suspend: '停机', cancel: '销卡' };
// 开卡申请编辑：选项与可编辑 payload 键（与后端 APP_PAYLOAD_KEYS 对齐）
const APP_CATEGORY = ['新增', '变更', '停机保号', '恢复使用', '销号'];
const ACCESS_CATEGORY = ['客户服务类', '生产运营类', '客户服务类+生产运营类', '不访问内网系统'];
const CONTINUITY = ['高', '中', '低'];
const APP_PAYLOAD_KEYS = ['user_name', 'id_card', 'user_unit', 'position', 'business_scene',
  'continuity', 'is_unit_device', 'device_model', 'device_no', 'device_location',
  'app_category', 'apply_dept', 'submit_applicant', 'access_category', 'access_system',
  'operator', 'package'];
const APP_STATUS = { draft: ['待提交', 'blue'], submitted: ['待推送OA', 'danger'], pending_oa: ['OA审批中', 'warn'],
  approved: ['OA已通过', 'ok'], rejected: ['OA已驳回', 'danger'], revoked: ['已撤销', 'gray'] };
function appStatusTag(s) { const m = APP_STATUS[s] || [s, 'gray']; return `<span class="tag ${m[1]}">${m[0]}</span>`; }

function renderApplications() {
  const st = State.app;
  const canManage = hasPerm('applications.manage');
  $('#view').innerHTML = `
    <div class="page-head">
      <div><h1>实名卡申请审批</h1><p>新增、变更、停机和销卡均经 OA 审批；批量新增可先导入模板，再补齐管理员信息。</p></div>
      <div class="page-actions">${canManage ? '<button class="btn-ghost" id="apTpl">下载批量模板</button><button class="btn-ghost" id="apImport">批量新增申请</button>' : ''}<button class="btn-ghost" id="apOpenPublic">打开个人申请页</button>${canManage ? '<button class="btn-primary" id="apSubmitSel" disabled>批量提交OA（0）</button>' : ''}</div>
    </div>
    <div class="banner" id="apDraftBanner"></div>
    <div id="apBatchWorkspace"></div>
    <div id="apWorkspace"></div>
    <div class="toolbar">
      <input class="search" id="apQ" placeholder="搜索 申请单号/申请人" value="${esc(st.q)}">
      <select id="apStatus">${optSelect(['draft', 'pending_oa', 'approved', 'rejected', 'revoked'].map(k => k), st.status, '全部状态')}</select>
      <select id="apType">${optSelect(['new', 'change', 'suspend', 'cancel'], st.app_type, '全部类型')}</select>
      <div class="spacer"></div>
      <span class="muted">多人批次先保存草稿，复核影响范围后再整批提交 OA</span>
    </div>
    <div class="application-history-label"><span>全部申请记录</span><span>可按状态或申请单号检索</span></div>
    <div class="table-wrap" id="apTable"><div class="empty">加载中…</div></div>
    <div class="pager" id="apPager"></div>`;
  // 状态/类型下拉用中文显示
  const fix = (id, map) => { const s = $(id); [...s.options].forEach(op => { if (op.value) op.textContent = Array.isArray(map[op.value]) ? map[op.value][0] : map[op.value]; }); };
  fix('#apStatus', APP_STATUS); fix('#apType', APP_TYPE);
  const reload = () => { st.page = 1; loadApplications(); };
  $('#apQ').addEventListener('input', debounce(e => { st.q = e.target.value.trim(); reload(); }, 400));
  $('#apStatus').addEventListener('change', e => { st.status = e.target.value; reload(); });
  $('#apType').addEventListener('change', e => { st.app_type = e.target.value; reload(); });
  if (canManage) $('#apSubmitSel').addEventListener('click', submitSelectedApps);
  $('#apOpenPublic').addEventListener('click', () => window.open('/apply', '_blank'));
  if (canManage) $('#apTpl').addEventListener('click', () => downloadFile('/applications/new-template'));
  if (canManage) $('#apImport').addEventListener('click', importNewApplicationsModal);
  loadApplications();
  renderBatchApplicationWorkspace();
  if (canManage) renderApplicationWorkspace();
}

function appDraftComplete(p) {
  const required = ['user_name', 'id_card', 'user_unit', 'business_scene', 'continuity',
    'is_unit_device', 'app_category', 'apply_dept', 'submit_applicant',
    'access_category', 'access_system', 'operator', 'package'];
  return required.every(k => !!String(p[k] || '').trim()) &&
    (p.is_unit_device !== '是' || !!String(p.device_model || '').trim());
}

async function renderApplicationWorkspace() {
  const box = $('#apWorkspace');
  if (!box) return;
  try {
    const d = await api('/applications?status=draft&page=1&size=100');
    const isGroup = State.user.role === 'group';
    const items = d.items.filter(a => a.app_type === 'new' &&
      (isGroup || a.apply_unit === State.user.unit));
    if (!items.length) { box.innerHTML = ''; return; }
    const cards = items.map(a => {
      const p = a.payload || {}, ready = appDraftComplete(p);
      const device = p.is_unit_device === '是' ? `单位配发${p.device_model ? ' · ' + p.device_model : ''}` : (p.is_unit_device === '否' ? '非单位配发' : '未填写');
      const missing = [];
      if (!p.id_card || !p.user_unit || !p.business_scene || !p.continuity || !p.is_unit_device) missing.push('个人必填项');
      if (p.is_unit_device === '是' && !p.device_model) missing.push('设备型号');
      if (!p.app_category || !p.apply_dept || !p.submit_applicant) missing.push('申请头信息');
      if (!p.operator) missing.push('运营商');
      if (!p.package) missing.push('套餐');
      if (!p.access_category || !p.access_system) missing.push('访问系统');
      return `<div class="apply-person">
        <div class="apply-person-top"><input type="checkbox" class="ap-chk" data-id="${a.id}" ${State.app.selected.has(a.id) ? 'checked' : ''}>
          <span class="apply-person-name">${esc(p.user_name || a.applicant_display || '')}</span>
          ${a.source === 'public' ? '<span class="tag blue">个人申请</span>' : (a.source === 'batch_import' ? '<span class="tag blue">批量导入</span>' : '<span class="tag blue">负责人新增</span>')}
          ${ready ? '<span class="tag ok">信息完整</span>' : '<span class="tag warn">信息待补</span>'}
          <button class="btn-link apply-person-edit" data-app-edit="${a.id}">${ready ? '核对资料' : '补充资料'}</button>
        </div>
        <div class="apply-person-meta"><span>申请单：<b>${esc(a.app_no)}</b></span><span>所属分公司：<b>${esc(a.apply_unit || '')}</b></span>
          <span>岗位：<b>${esc(p.position || '未填写')}</b></span><span>设备：<b>${esc(device)}</b></span>
          ${missing.length ? `<span>缺少：<b class="apply-person-missing">${esc(missing.join('、'))}</b></span>` : ''}
        </div>
      </div>`;
    }).join('');
    box.innerHTML = `<div class="app-workspace">
      <div class="app-workspace-main"><div class="app-workspace-head"><span>待提交申请</span><small>${items.length} 条申请待负责人确认</small></div>${cards}</div>
      <aside class="app-workspace-summary"><h3>本次 OA 提交摘要</h3>
        <div class="apply-summary-row"><span>申请单位</span><b>${esc(items[0].apply_unit || '')}</b></div>
        <div class="apply-summary-row"><span>提交人数</span><b id="apSelectedCount">${State.app.selected.size} 人</b></div>
        <div class="apply-summary-row"><span>申请类别</span><b>新增开卡</b></div>
        <div class="apply-summary-row"><span>资料完整</span><b>${items.filter(a => appDraftComplete(a.payload || {})).length} / ${items.length}</b></div>
        <div class="apply-summary-note">提交后将生成 <b>1 条 OA 流程</b>；流程通过后，所选人员会自动进入实名制卡台账，状态为「待开卡」。</div>
        <button class="btn-primary" id="apSubmitWorkspace" ${State.app.selected.size ? '' : 'disabled'}>提交 OA（${State.app.selected.size}）</button>
      </aside></div>`;
    box.querySelectorAll('.ap-chk').forEach(c => c.addEventListener('change', syncApSel));
    box.querySelectorAll('[data-app-edit]').forEach(b => b.addEventListener('click', () => editApplicationModal(+b.dataset.appEdit)));
    $('#apSubmitWorkspace').addEventListener('click', submitSelectedApps);
    syncApSel();
  } catch (e) { box.innerHTML = ''; }
}

async function renderBatchApplicationWorkspace() {
  const box = $('#apBatchWorkspace');
  if (!box) return;
  try {
    const d = await api('/application-batches');
    const active = d.items.filter(batch => ['draft', 'submitted', 'pending_oa'].includes(batch.status));
    if (!active.length) {
      box.innerHTML = '';
      return;
    }
    const cards = active.map(batch => {
      const names = batch.members.slice(0, 6).map(member =>
        `<span>${esc(member.user_name || '未命名')} · ${esc(member.phone || '无号码')}</span>`).join('');
      return `<div class="batch-work-card">
        <div class="batch-work-head">
          <div><b>${esc(batch.batch_no)}</b>
            <span class="tag blue">${esc(APP_TYPE[batch.app_type] || batch.app_type)}</span>
            ${appStatusTag(batch.status)}</div>
          <span>${esc(batch.apply_unit || '')} · <b>${batch.count}</b>人</span>
        </div>
        <div class="batch-work-members">${names}${batch.count > 6 ? `<span>另 ${batch.count - 6} 人…</span>` : ''}</div>
        <div class="batch-work-foot">
          <span class="muted">事由：${esc(batch.reason || '—')}${batch.oa_no ? ` · OA ${esc(batch.oa_no)}` : ''}</span>
          <button class="btn-ghost btn-sm" data-batch-view="${esc(batch.batch_no)}">${batch.status === 'draft' || batch.status === 'submitted' ? '复核并提交' : '查看进度'}</button>
        </div>
      </div>`;
    }).join('');
    box.innerHTML = `<div class="batch-workspace">
      <div class="batch-workspace-title"><div><b>多人申请批次</b><span>按批次复核、提交和跟踪 OA</span></div>
        <span>${active.length} 个进行中批次</span></div>
      <div class="batch-work-list">${cards}</div></div>`;
    box.querySelectorAll('[data-batch-view]').forEach(button =>
      button.addEventListener('click', () => showApplicationBatch(button.dataset.batchView)));
  } catch (e) {
    box.innerHTML = '';
  }
}

async function showApplicationBatch(batchNo) {
  if (!batchNo) return;
  try {
    const batch = await api('/application-batches/' + encodeURIComponent(batchNo));
    const canManage = hasPerm('applications.manage');
    const rows = batch.members.map((member, index) => {
      const changes = member.changes.length
        ? member.changes.map(change =>
          `<div><b>${esc(change.label)}</b>：<span class="diff-old">${esc(change.before || '（空）')}</span> → <span class="diff-new">${esc(change.after || '（空）')}</span></div>`).join('')
        : (batch.app_type === 'change' ? '<span class="muted">无有效字段变化</span>' :
          `<span>${batch.app_type === 'suspend' ? '停机保号' : '销卡'}</span>`);
      return `<tr><td>${index + 1}</td><td><b>${esc(member.phone || '（无号码）')}</b></td>
        <td>${esc(member.user_name || '')}</td><td>${esc(member.user_unit || '')}</td>
        <td>${statusTag(member.status)}</td><td class="batch-change-list">${changes}</td></tr>`;
    }).join('');
    const actionable = canManage && ['draft', 'submitted'].includes(batch.status);
    const revokable = canManage && ['draft', 'submitted', 'pending_oa'].includes(batch.status);
    const body = `
      <div class="batch-preview-summary">
        <div><span>申请类型</span><b>${esc(APP_TYPE[batch.app_type] || batch.app_type)}</b></div>
        <div><span>申请单位</span><b>${esc(batch.apply_unit || '')}</b></div>
        <div><span>申请人数</span><b>${batch.count} 人</b></div>
        <div><span>当前状态</span><b>${appStatusTag(batch.status)}</b></div>
      </div>
      <div class="card batch-impact-note"><b>提交影响</b><span>OA 审批通过后，以下 ${batch.count} 个号码将逐卡执行${esc(APP_TYPE[batch.app_type] || '')}操作；提交前请确认人员和字段变化。</span></div>
      <div class="kv" style="margin:12px 0">
        <div class="k">批次号</div><div><b>${esc(batch.batch_no)}</b></div>
        <div class="k">申请事由</div><div>${esc(batch.reason || '—')}</div>
        <div class="k">OA流程单号</div><div>${batch.oa_no ? `<b>${esc(batch.oa_no)}</b>` : '<span class="muted">尚未提交</span>'}</div>
      </div>
      <div class="table-wrap batch-detail-table"><table>
        <thead><tr><th>#</th><th>号码</th><th>使用人</th><th>使用人单位</th><th>当前状态</th><th>${batch.app_type === 'change' ? '变更影响' : '申请内容'}</th></tr></thead>
        <tbody>${rows}</tbody></table></div>
      <div class="batch-detail-actions">
        ${revokable ? `<button class="btn-ghost danger-outline" id="batchRevoke">整批撤销</button>` : ''}
        ${actionable ? '<button class="btn-primary" id="batchSubmit">确认并提交 OA</button>' : ''}
      </div>`;
    openModal(`多人申请批次 · ${batch.batch_no}`, body, null, true);
    const submit = $('#batchSubmit');
    if (submit) submit.addEventListener('click', () => submitApplicationBatch(batch.batch_no, submit));
    const revoke = $('#batchRevoke');
    if (revoke) revoke.addEventListener('click', () => revokeApplicationBatch(batch.batch_no, batch.count));
  } catch (e) {
    toast(e.message, 'err');
  }
}

async function submitApplicationBatch(batchNo, button) {
  if (!confirm('确认人员、申请事由和变更影响均无误，并将该多人批次提交至 OA？')) return;
  if (button) {
    button.disabled = true;
    button.textContent = '正在提交 OA…';
  }
  try {
    const result = await api(`/application-batches/${encodeURIComponent(batchNo)}/submit`, { method: 'POST' });
    closeModal();
    toast(`已将 ${result.count} 人批次提交 OA（${result.oa_no}）`, 'ok');
    refreshBadge();
    loadApplications();
    renderBatchApplicationWorkspace();
  } catch (e) {
    toast(e.message, 'err');
    if (button) {
      button.disabled = false;
      button.textContent = '重试提交 OA';
    }
  }
}

async function revokeApplicationBatch(batchNo, count) {
  if (!confirm(`确认整批撤销 ${count} 人申请？${count > 1 ? '该操作会撤销同一批次内所有人员。' : ''}`)) return;
  try {
    const result = await api(`/application-batches/${encodeURIComponent(batchNo)}/revoke`, { method: 'POST' });
    closeModal();
    toast(`已整批撤销 ${result.count} 人申请`, 'ok');
    refreshBadge();
    loadApplications();
    renderBatchApplicationWorkspace();
  } catch (e) {
    toast(e.message, 'err');
  }
}

async function loadApplications() {
  const st = State.app, isGroup = State.user.role === 'group';
  const canManage = hasPerm('applications.manage');
  const qs = new URLSearchParams({ q: st.q, status: st.status, app_type: st.app_type, page: st.page, size: st.size });
  const d = await api('/applications?' + qs.toString());
  // 待提交提醒条（本页/本单位有多少张开卡申请待送审）
  updateDraftBanner();
  if (!d.items.length) { $('#apTable').innerHTML = '<div class="empty">暂无申请单</div>'; $('#apPager').innerHTML = ''; syncApSel(); return; }
  const canSubmit = a => canManage && a.app_type === 'new' && a.status === 'draft' &&
    (isGroup || a.apply_unit === State.user.unit);
  const editable = a => canManage && a.app_type === 'new' && a.status === 'draft' &&
    (isGroup || a.apply_unit === State.user.unit);
  const rows = d.items.map(a => `<tr>
    <td class="chk-col">${canSubmit(a) ? `<input type="checkbox" class="ap-chk" data-id="${a.id}" ${State.app.selected.has(a.id) ? 'checked' : ''}>` : ''}</td>
    <td><a class="btn-link" data-act="${editable(a) ? 'edit' : 'view'}" data-id="${a.id}" title="${editable(a) ? '点击核对/修改' : '查看详情'}"><b>${esc(a.app_no)}</b></a>
      ${a.batch_no ? ` <span class="tag blue" style="font-size:11px" title="${esc(a.batch_no)}">多人批次</span>` :
        (a.source === 'public' ? ' <span class="tag blue" style="font-size:11px">个人</span>' :
          (a.source === 'batch_import' ? ' <span class="tag blue" style="font-size:11px">批量导入</span>' : ''))}</td>
    <td>${esc(APP_TYPE[a.app_type] || a.app_type)}</td>
    <td>${appStatusTag(a.status)}</td>
    <td>${a.oa_no ? `<b>${esc(a.oa_no)}</b>` : '<span class="muted">—</span>'}</td>
    <td>${esc(a.apply_unit || '')}</td>
    <td>${esc(a.applicant_display || '')}</td>
    <td>${esc((a.created_at || '').slice(0, 16))}</td>
    <td>
      ${a.source === 'batch_manager'
        ? `<button class="btn-link" data-act="batch" data-batch="${esc(a.batch_no || '')}">查看批次</button>`
        : (editable(a) ? `<button class="btn-link" data-act="edit" data-id="${a.id}">编辑</button>`
                       : `<button class="btn-link" data-act="view" data-id="${a.id}">查看</button>`)}
      ${canManage && a.status === 'submitted' && a.source !== 'batch_manager' ? `<button class="btn-link" data-act="push" data-id="${a.id}">重推OA</button>` : ''}
      ${canManage && isGroup && (a.status === 'pending_oa' || a.status === 'submitted') ? `<button class="btn-link" data-act="reg" data-id="${a.id}">登记OA结果</button>` : ''}
      ${canManage && a.source !== 'batch_manager' && (a.status === 'draft' || a.status === 'submitted' || a.status === 'pending_oa') && (a.apply_unit === State.user.unit || isGroup) ? `<button class="btn-link danger" data-act="revoke" data-id="${a.id}">撤销</button>` : ''}
    </td></tr>`).join('');
  $('#apTable').innerHTML = `<table>
    <thead><tr><th class="chk-col"></th><th>申请单号</th><th>类型</th><th>状态</th><th>OA流程单号</th><th>申请单位</th><th>申请人/使用人</th><th>提交时间</th><th>操作</th></tr></thead>
    <tbody>${rows}</tbody></table>`;
  $('#apTable').querySelectorAll('.ap-chk').forEach(c => c.addEventListener('change', syncApSel));
  $('#apTable').querySelectorAll('[data-act]').forEach(b => b.addEventListener('click', () => {
    const id = +b.dataset.id, act = b.dataset.act;
    if (act === 'view') showApplicationDetail(id);
    else if (act === 'edit') editApplicationModal(id);
    else if (act === 'batch') showApplicationBatch(b.dataset.batch);
    else if (act === 'push') pushToOA(id);
    else if (act === 'reg') registerOAResult(d.items.find(x => x.id === id));
    else if (act === 'revoke') revokeApplication(id);
  }));
  syncApSel();
  renderPager('#apPager', d, State.app, loadApplications);
}

/* 勾选态 → 更新「批量提交OA（N）」按钮 */
function syncApSel() {
  const changed = arguments[0];
  if (changed && changed.currentTarget) {
    const id = +changed.currentTarget.dataset.id;
    if (changed.currentTarget.checked) State.app.selected.add(id);
    else State.app.selected.delete(id);
    document.querySelectorAll(`.ap-chk[data-id="${id}"]`).forEach(c => { c.checked = State.app.selected.has(id); });
  }
  const count = State.app.selected.size;
  const btn = $('#apSubmitSel');
  if (btn) { btn.disabled = count === 0; btn.textContent = `批量提交OA（${count}）`; }
  const workBtn = $('#apSubmitWorkspace');
  if (workBtn) { workBtn.disabled = count === 0; workBtn.textContent = `提交 OA（${count}）`; }
  const countEl = $('#apSelectedCount');
  if (countEl) countEl.textContent = `${count} 人`;
  return [...State.app.selected];
}

async function submitSelectedApps() {
  const ids = [...State.app.selected];
  if (!ids.length) return;
  if (!confirm(`将勾选的 ${ids.length} 张开卡申请合并为一条 OA 流程提交审批。确认提交？`)) return;
  try {
    const r = await api('/applications/batch-submit', { method: 'POST', body: JSON.stringify({ app_ids: ids }) });
    toast(`已合并 ${r.count} 张提交OA（批次 ${r.batch_no}，流程单号 ${r.oa_no}）`, 'ok');
    State.app.selected = new Set();
    refreshBadge(); loadApplications(); renderApplicationWorkspace();
  } catch (e) { toast(e.message, 'err'); }
}

async function updateDraftBanner() {
  const el = $('#apDraftBanner'); if (!el) return;
  try {
    const s = await api('/applications/stats');
    const bits = [];
    if (s.drafts) bits.push(`<b>${s.drafts}</b> 条申请待复核并提交 OA`);
    if (s.pending_open) bits.push(`<b>${s.pending_open}</b> 张卡待补号码（<a href="#" id="apGoPending">去补号</a>）`);
    if (!bits.length) { el.innerHTML = ''; el.className = 'banner'; return; }
    el.className = 'banner warn';
    el.innerHTML = '⚠ ' + bits.join('　·　');
    const go = $('#apGoPending');
    if (go) go.addEventListener('click', e => { e.preventDefault(); State.rn.status = '待开卡'; switchView('realname'); });
  } catch (e) { el.innerHTML = ''; }
}

async function pushToOA(id) {
  try {
    const r = await api(`/applications/${id}/push-oa`, { method: 'POST' });
    toast(`${r.count > 1 ? `多人批次 ${r.count} 人已` : '已'}推送OA，流程单号 ${r.oa_no}`, 'ok');
    loadApplications();
  } catch (e) { toast(e.message, 'err'); }
}

/* 兜底：集团人工登记 OA 审批结果（OA回调不可用时） */
function registerOAResult(a) {
  const body = `<div class="muted" style="margin-bottom:10px">申请单 <b>${esc(a.app_no)}</b>：人工登记 OA 审批结果（仅在 OA 自动回传不可用时使用）。登记「通过」将立即同步台账。</div>
    <div class="form-grid">
      <div class="fld"><label>OA 审批结果 *</label>
        <select name="__result"><option value="approved">通过</option><option value="rejected">驳回</option></select></div>
      <div class="fld"><label>OA 流程单号</label><input name="__oano" value="${esc(a.oa_no || '')}" placeholder="补录OA单号"></div>
      <div class="fld full"><label>审批意见</label><textarea name="__comment"></textarea></div>
    </div>`;
  openModal('登记OA结果 · ' + a.app_no, body, async (form) => {
    await api(`/applications/${a.id}/register-oa`, { method: 'POST', body: JSON.stringify(
      { result: form.__result, oa_no: form.__oano || null, comment: form.__comment }) });
    toast(form.__result === 'approved' ? '已登记通过并同步台账' : '已登记驳回', 'ok');
    refreshBadge(); loadApplications(); return true;
  });
}


async function showApplicationDetail(id) {
  const d = await api('/applications/' + id);
  const a = d.application, t = d.target, p = a.payload || {};
  let content = '';
  if (a.app_type === 'new') {
    // 展示台账字段 + 开卡申请特有字段（是否单位配发/申请类别等）
    const LB = Object.assign({}, RN_LABELS, {
      is_unit_device: '是否单位配发设备', app_category: '申请类别', apply_dept: '申请部门',
      submit_applicant: '申请人(经办)', access_category: '访问系统类别' });
    const order = ['app_category', 'apply_dept', 'submit_applicant', 'user_name', 'id_card',
      'user_unit', 'position', 'business_scene', 'is_unit_device', 'device_model', 'device_no',
      'device_location', 'continuity', 'access_category', 'access_system', 'operator', 'package'];
    content = `<h3 style="margin:6px 0">申请新增内容</h3><div class="kv">` +
      order.filter(f => p[f]).map(f => `<div class="k">${LB[f] || f}</div><div>${esc(p[f])}</div>`).join('') +
      (a.contact_phone ? `<div class="k">联系电话</div><div>${esc(a.contact_phone)}</div>` : '') + `</div>`;
  } else if (a.app_type === 'change') {
    const rows = Object.entries(RN_LABELS).filter(([f]) => f in p && (!t || String(p[f] || '') !== String(t[f] || '')))
      .map(([f, lb]) => `<div class="k">${lb}</div><div><span class="diff-old">${esc(t ? t[f] : '')}</span> → <span class="diff-new">${esc(p[f])}</span></div>`).join('');
    content = `<h3 style="margin:6px 0">变更内容（原值 → 新值）</h3><div class="kv">${rows || '<div class="muted">无字段变化</div>'}</div>`;
  } else {
    const actionName = a.app_type === 'suspend' ? '停机目标' : '销卡目标';
    content = `<h3 style="margin:6px 0">${actionName}</h3><div class="kv">
      <div class="k">电话号</div><div>${esc(t ? t.phone : '')}</div>
      <div class="k">使用人</div><div>${esc(t ? t.user_name : '')}</div>
      <div class="k">当前状态</div><div>${t ? statusTag(t.status) : ''}</div></div>`;
  }
  const body = `<div class="kv" style="margin-bottom:12px">
      <div class="k">申请单号</div><div><b>${esc(a.app_no)}</b></div>
      ${a.batch_no ? `<div class="k">多人批次</div><div><b>${esc(a.batch_no)}</b></div>` : ''}
      <div class="k">类型 / 状态</div><div>${esc(APP_TYPE[a.app_type])}　${appStatusTag(a.status)}</div>
      <div class="k">申请单位 / 人</div><div>${esc(a.apply_unit || '')} · ${esc(a.applicant_display || '')}</div>
      <div class="k">申请事由</div><div>${esc(a.reason || '—')}</div>
      <div class="k">OA 流程单号</div><div>${a.oa_no ? `<b>${esc(a.oa_no)}</b>` : '<span class="muted">未推送</span>'}</div>
      ${a.oa_pushed_at ? `<div class="k">推送OA时间</div><div>${esc((a.oa_pushed_at || '').slice(0, 16))}</div>` : ''}
      ${a.oa_status ? `<div class="k">OA 状态</div><div>${esc(a.oa_status)}</div>` : ''}
      ${a.reviewer ? `<div class="k">OA 审批人 / 时间</div><div>${esc(a.reviewer)} · ${esc((a.review_time || '').slice(0, 16))}</div>
      <div class="k">OA 审批意见</div><div>${esc(a.review_comment || '—')}</div>` : ''}
      ${a.oa_comment && !a.reviewer ? `<div class="k">备注</div><div>${esc(a.oa_comment)}</div>` : ''}
    </div>${content}
    ${a.status === 'pending_oa' ? '<div class="muted" style="margin-top:14px">该申请正在公司 OA 中审批，结果将自动回传；通过后自动同步台账。</div>' : ''}`;
  openModal('申请单 ' + a.app_no, body, null, true);
}

/* 管理员/负责人在提交OA前，点击申请弹出可编辑详情，核对/修改后保存 */
async function editApplicationModal(id) {
  const d = await api('/applications/' + id);
  const a = d.application, p = a.payload || {};
  const o = State.options || {};
  const inp = (name, val) => `<input name="${name}" value="${esc(val || '')}">`;
  const ta = (name, val) => `<textarea name="${name}">${esc(val || '')}</textarea>`;
  const sel = (name, list, cur) => `<select name="${name}">${['', ...list].map(x =>
    `<option value="${esc(x)}" ${String(cur || '') === String(x) ? 'selected' : ''}>${x || '（请选择）'}</option>`).join('')}</select>`;
  const body = `
    <div class="muted" style="margin-bottom:8px">申请单 <b>${esc(a.app_no)}</b> · 提交 OA 前请核对/修改。</div>
    <h4 class="mod-sec">申请人信息（开卡人自助填写）</h4>
    <div class="form-grid">
      <div class="fld"><label>使用人 *</label>${inp('user_name', p.user_name)}</div>
      <div class="fld"><label>身份证号 *</label>${inp('id_card', p.id_card)}</div>
      <div class="fld"><label>现单位/部门 *</label>${inp('user_unit', p.user_unit)}</div>
      <div class="fld"><label>职务</label>${inp('position', p.position)}</div>
      <div class="fld"><label>业务场景 *</label>${inp('business_scene', p.business_scene)}</div>
      <div class="fld"><label>通信连续性要求 *</label>${sel('continuity', CONTINUITY, p.continuity)}</div>
      <div class="fld"><label>是否单位配发设备 *</label>${sel('is_unit_device', ['是', '否'], p.is_unit_device)}</div>
      <div class="fld"><label>绑定设备型号（单位配发时必填）</label>${inp('device_model', p.device_model)}</div>
      <div class="fld"><label>绑定设备编号</label>${inp('device_no', p.device_no)}</div>
      <div class="fld"><label>绑定设备地点</label>${inp('device_location', p.device_location)}</div>
      <div class="fld"><label>联系电话</label>${inp('__contact_phone', a.contact_phone)}</div>
      <div class="fld full"><label>申请事由</label>${ta('__reason', a.reason)}</div>
    </div>
    <h4 class="mod-sec">管理员补充信息（OA 申请单头部）</h4>
    <div class="form-grid">
      <div class="fld"><label>申请类别 *</label><input name="app_category" value="新增" readonly></div>
      <div class="fld"><label>申请部门 *</label>${inp('apply_dept', p.apply_dept || a.apply_unit)}</div>
      <div class="fld"><label>申请人(经办) *</label>${inp('submit_applicant', p.submit_applicant || State.user.display)}</div>
      <div class="fld"><label>访问系统类别 *</label>${sel('access_category', ACCESS_CATEGORY, p.access_category)}</div>
      <div class="fld"><label>访问系统(具体) *</label>${inp('access_system', p.access_system)}</div>
      <div class="fld"><label>运营商 *</label>${sel('operator', o.rn_operator || [], p.operator)}</div>
      <div class="fld"><label>资费套餐 *</label>${inp('package', p.package)}</div>
    </div>`;
  openModal('编辑开卡申请 · ' + a.app_no, body, async (form) => {
    const required = [
      ['user_name', '使用人'], ['id_card', '身份证号'], ['user_unit', '现单位/部门'],
      ['business_scene', '业务场景'], ['continuity', '通信连续性要求'],
      ['is_unit_device', '是否单位配发设备'], ['app_category', '申请类别'],
      ['apply_dept', '申请部门'], ['submit_applicant', '申请人(经办)'],
      ['access_category', '访问系统类别'], ['access_system', '访问系统'],
      ['operator', '运营商'], ['package', '资费套餐'],
    ];
    const missing = required.filter(([key]) => !(form[key] || '').trim()).map(([, label]) => label);
    if (missing.length) { toast('请补齐：' + missing.join('、'), 'err'); return false; }
    const boundaryError = applicantBoundaryError(form);
    if (boundaryError) { toast(boundaryError, 'err'); return false; }
    if (form.is_unit_device === '是' && !(form.device_model || '').trim()) {
      toast('单位配发设备时，绑定设备型号必填', 'err'); return false;
    }
    const payload = {};
    APP_PAYLOAD_KEYS.forEach(k => { if (k in form) payload[k] = form[k]; });
    await api('/applications/' + id, { method: 'PUT', body: JSON.stringify(
      { payload, contact_phone: form.__contact_phone, reason: form.__reason }) });
    toast('已保存', 'ok'); loadApplications(); return true;
  });
  // 是否单位配发设备 → 设备字段可用/置灰
  const dsel = document.querySelector('#modalBody [name=is_unit_device]');
  const toggleDev = () => {
    const on = dsel.value === '是';
    ['device_model', 'device_no', 'device_location'].forEach(n => {
      const el = document.querySelector(`#modalBody [name=${n}]`);
      if (el) { el.disabled = !on; el.parentElement.style.opacity = on ? '1' : '.45'; }
    });
  };
  dsel.addEventListener('change', toggleDev); toggleDev();
}

async function revokeApplication(id) {
  if (!confirm('确认撤销该申请？')) return;
  try {
    const result = await api(`/applications/${id}/revoke`, { method: 'POST' });
    toast(result.count > 1 ? `已整批撤销 ${result.count} 人申请` : '已撤销', 'ok');
    refreshBadge(); loadApplications();
  }
  catch (e) { toast(e.message, 'err'); }
}

/* ================= 账单 视图（分析 / 明细 / 账户账单 / 导入） ================= */
async function renderBills() {
  const canManage = hasPerm('bills.manage'), st = State.bill;
  const pd = await api('/bills/periods');
  State.bill._periods = pd.periods || [];
  State.bill._aperiods = pd.account_periods || [];
  if (!st.period) st.period = State.bill._periods[0] || '';
  if (!st.aperiod) st.aperiod = State.bill._aperiods[0] || '';
  const tabs = [['stats', '账期分析'], ['detail', '号码账单明细'], ['account', '物联网账户账单']];
  $('#view').innerHTML = `
    <div class="toolbar">
      ${tabs.map(([k, cn]) => `<button class="btn-ghost bl-tab ${st.tab === k ? 'tab-on' : ''}" data-tab="${k}">${cn}</button>`).join('')}
      <div class="spacer"></div>
      ${canManage ? '<button class="btn-primary" id="blImport">⇪ 导入账单</button>' : ''}
    </div>
    <div id="blBody"><div class="empty">加载中…</div></div>`;
  document.querySelectorAll('.bl-tab').forEach(b => b.addEventListener('click', () => {
    st.tab = b.dataset.tab; renderBills();
  }));
  if (canManage) $('#blImport').addEventListener('click', importBillsModal);
  if (st.tab === 'stats') loadBills();
  else if (st.tab === 'detail') loadBillDetail();
  else loadAccountBills();
}

async function loadBills() {
  const isGroup = State.user.role === 'group';
  const periods = State.bill._periods || [];
  const d = await api('/bills/stats?period=' + encodeURIComponent(State.bill.period));
  const s = d.summary;
  $('#blBody').innerHTML = `
    <div class="toolbar">
      <label class="muted">账期</label>
      <select id="blPeriod">${periods.map(p => `<option value="${p}" ${p === State.bill.period ? 'selected' : ''}>${p}</option>`).join('')}</select>
      <div class="spacer"></div>
      <button class="btn-ghost" id="blSevere">查看严重超套明细</button>
    </div>
    <div class="kpi-row">
      <div class="kpi accent"><div class="k-label">账单数量${isGroup ? '' : '（本单位）'}</div><div class="k-val">${num(s.cnt)}</div><div class="k-sub">账期 ${esc(d.period)}</div></div>
      <div class="kpi"><div class="k-label">费用合计</div><div class="k-val">${num(Math.round(s.total_sum))}</div><div class="k-sub">元</div></div>
      <div class="kpi warn"><div class="k-label">套餐外费用合计</div><div class="k-val">${num(Math.round(s.over_sum))}</div><div class="k-sub">元</div></div>
      <div class="kpi warn clickable" id="blSevereKpi"><div class="k-label">严重超套</div><div class="k-val">${num(s.severe_cnt)}</div><div class="k-sub">点击查看明细 ›</div></div>
    </div>
    <div class="grid-2">
      <div class="card"><h3>超套类型分布</h3>${d.by_type.length ? barList(d.by_type) : '<div class="muted">无超套记录</div>'}</div>
      ${isGroup ? `<div class="card"><h3>各主管单位 · 超套费用</h3>${d.by_unit.length ? barList(d.by_unit) : '<div class="muted">无数据</div>'}</div>` : ''}
    </div>`;
  $('#blPeriod').addEventListener('change', e => { State.bill.period = e.target.value; loadBills(); });
  $('#blSevere').addEventListener('click', () => showSevereModal(State.bill.period));
  const k = $('#blSevereKpi'); if (k) k.addEventListener('click', () => showSevereModal(State.bill.period));
}

/* ---------- 号码账单明细 ---------- */
async function loadBillDetail() {
  const st = State.bill, isGroup = State.user.role === 'group';
  const periods = st._periods || [];
  $('#blBody').innerHTML = `
    <div class="toolbar">
      <label class="muted">账期</label>
      <select id="bdPeriod"><option value="">全部账期</option>${periods.map(p =>
        `<option value="${p}" ${p === st.period ? 'selected' : ''}>${p}</option>`).join('')}</select>
      <input class="search" id="bdQ" placeholder="搜索号码" value="${esc(st.q)}">
      <label style="display:flex;align-items:center;gap:5px;font-size:13px;color:var(--muted)">
        <input type="checkbox" id="bdSevere" ${st.severe ? 'checked' : ''}>仅看严重超套</label>
    </div>
    <div class="table-wrap" id="bdTable"><div class="empty">加载中…</div></div>
    <div class="pager" id="bdPager"></div>`;
  const reload = () => { st.page = 1; queryBillDetail(); };
  $('#bdPeriod').addEventListener('change', e => { st.period = e.target.value; reload(); });
  $('#bdQ').addEventListener('input', debounce(e => { st.q = e.target.value.trim(); reload(); }, 400));
  $('#bdSevere').addEventListener('change', e => { st.severe = e.target.checked ? 1 : 0; reload(); });
  queryBillDetail();
}

async function queryBillDetail() {
  const st = State.bill, isGroup = State.user.role === 'group';
  const qs = new URLSearchParams({ period: st.period, q: st.q, severe: st.severe, page: st.page, size: st.size });
  const d = await api('/bills?' + qs.toString());
  if (!d.items.length) { $('#bdTable').innerHTML = '<div class="empty">没有符合条件的账单</div>'; $('#bdPager').innerHTML = ''; return; }
  const money = v => v == null ? '-' : Number(v).toFixed(2);
  const rows = d.items.map(b => `<tr>
    <td>${esc(b.period)}</td>
    <td><b>${esc(b.phone)}</b></td>
    <td>${esc(b.user_name || '-')}</td>
    ${isGroup ? `<td>${esc(b.manage_unit || b.company || '-')}</td>` : ''}
    <td>${money(b.package_fee)}</td>
    <td>${money(b.voice_over)}</td>
    <td>${money(b.data_over)}</td>
    <td>${money(b.sms_over)}</td>
    <td><b>${money(b.total)}</b></td>
    <td style="color:${(b.over_fee || 0) > 0 ? 'var(--danger)' : 'inherit'}">${money(b.over_fee)}</td>
    <td>${b.severe_over ? '<span class="tag danger">严重超套</span>' : (b.over_fee > 0 ? '<span class="tag warn">超套</span>' : '<span class="tag ok">正常</span>')}</td>
  </tr>`).join('');
  $('#bdTable').innerHTML = `<table>
    <thead><tr><th>账期</th><th>号码</th><th>使用人</th>${isGroup ? '<th>单位</th>' : ''}<th>套餐费</th>
    <th>套外语音</th><th>套外流量</th><th>套外短信</th><th>合计(元)</th><th>超套费用</th><th>状态</th></tr></thead>
    <tbody>${rows}</tbody></table>`;
  renderPager('#bdPager', d, st, queryBillDetail);
}

/* ---------- 物联网账户账单 ---------- */
async function loadAccountBills() {
  const st = State.bill;
  const qs = new URLSearchParams({ period: st.aperiod, page: st.apage, size: 50 });
  const d = await api('/bills/accounts?' + qs.toString());
  const aperiods = st._aperiods || [];
  const money = v => v == null ? '-' : Number(v).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const gb = v => v == null ? '-' : (v / 1024).toFixed(1) + ' GB';
  const trendHtml = d.trend.length ? barList(d.trend.map(t => ({ k: t.period, v: Math.round(t.v || 0) }))) : '<div class="muted">暂无数据，请先导入运营商账户账单</div>';
  const rows = d.items.map(b => `<tr>
    <td>${esc(b.period)}</td>
    <td title="${esc(b.account_name)}">${esc((b.account_name || '').slice(0, 22))}</td>
    <td>${esc(b.carrier_account || b.account_id || '')}</td>
    <td>${esc(b.operator || '-')}</td>
    <td>${b.devices != null ? num(Math.round(b.devices)) : '-'}</td>
    <td><b>${money(b.total)}</b></td>
    <td>${gb(b.data_mb)}</td>
    <td>${money(b.contract_fee)}</td>
    <td>${money(b.adjust_fee)}</td>
    <td>${money(b.other_fee)}</td>
  </tr>`).join('');
  $('#blBody').innerHTML = `
    <div class="toolbar">
      <label class="muted">账期</label>
      <select id="abPeriod"><option value="">全部账期</option>${aperiods.map(p =>
        `<option value="${p}" ${p === st.aperiod ? 'selected' : ''}>${p}</option>`).join('')}</select>
      <span class="muted">物联网卡按运营商账户整体出账（一行 = 一个账户一个月）</span>
    </div>
    <div class="card"><h3>账户月度总费用趋势（近24期，元）</h3>${trendHtml}</div>
    <div class="table-wrap">${d.items.length ? `<table>
      <thead><tr><th>账期</th><th>账户名</th><th>运营商账户</th><th>运营商</th><th>设备数</th>
      <th>总费用(元)</th><th>总流量</th><th>签约费</th><th>调账</th><th>其他</th></tr></thead>
      <tbody>${rows}</tbody></table>` : '<div class="empty">该账期暂无账户账单</div>'}</div>
    <div class="pager" id="abPager"></div>`;
  $('#abPeriod').addEventListener('change', e => { st.aperiod = e.target.value; st.apage = 1; loadAccountBills(); });
  renderPager('#abPager', d, { get page() { return st.apage; }, set page(v) { st.apage = v; } }, loadAccountBills);
}

/* ---------- 导入账单（多模板，两步：预览→确认） ---------- */
function importBillsModal() {
  const body = `
    <div class="muted" style="margin-bottom:10px">
      支持 <b>xlsx / xls / csv</b>，自动识别运营商模板：表头包含「服务号码/账期」按<b>号码账单</b>入库；
      包含「账户ID/计费周期」按<b>物联网账户账单</b>入库。同号码/账户+账期重复导入会覆盖旧数据。
    </div>
    <div class="form-grid">
      <div class="fld"><label>账单文件 *</label><input type="file" id="biFile" accept=".xlsx,.xls,.csv"></div>
      <div class="fld"><label>运营商标注（选填，账户账单用）</label>
        <select id="biOperator"><option value="">（不标注）</option>
          <option>电信</option><option>移动</option><option>联通</option></select></div>
    </div>
    <div id="biPreview" style="margin-top:12px"></div>`;
  openModal('导入运营商账单', body, null, true);
  $('#biFile').addEventListener('change', async () => {
    const f = $('#biFile').files[0];
    if (!f) return;
    $('#biPreview').innerHTML = '<div class="muted">解析中…</div>';
    try {
      const d = await uploadBill(f, 1);
      const kindCn = d.kind === 'number' ? '号码账单' : '物联网账户账单';
      const money = v => v == null ? '-' : v;
      $('#biPreview').innerHTML = `
        <div class="card" style="margin-bottom:10px">
          <h3>解析结果：${kindCn} <span class="tag blue">${d.format}</span></h3>
          <div class="muted" style="margin:6px 0">有效 <b>${d.count}</b> 行（跳过 ${d.skipped} 行）· 账期 ${d.periods[0]} ~ ${d.periods[d.periods.length - 1]}（共 ${d.periods.length} 期）</div>
          <div class="muted" style="font-size:12px">字段映射：${Object.entries(d.mapping).map(([k, v]) => `${esc(v)}✓`).join('　')}</div>
          ${d.unmapped.length ? `<div class="muted" style="font-size:12px;margin-top:4px">未识别列（忽略）：${d.unmapped.map(esc).join('、')}</div>` : ''}
        </div>
        <button class="btn-primary" id="biConfirm">确认导入 ${d.count} 行</button>`;
      $('#biConfirm').addEventListener('click', async () => {
        $('#biConfirm').disabled = true; $('#biConfirm').textContent = '导入中…';
        try {
          const r = await uploadBill(f, 0);
          toast(`导入成功 ${r.imported} 行（覆盖 ${r.replaced} 行旧数据）`, 'ok');
          closeModal();
          State.bill.period = ''; State.bill.aperiod = '';
          State.bill.tab = r.kind === 'number' ? 'detail' : 'account';
          renderBills();
        } catch (e) { toast(e.message, 'err'); $('#biConfirm').disabled = false; $('#biConfirm').textContent = '重试导入'; }
      });
    } catch (e) {
      $('#biPreview').innerHTML = `<div class="card" style="border-color:var(--danger)"><b style="color:var(--danger)">解析失败：</b>${esc(e.message)}</div>`;
    }
  });
}

async function uploadBill(file, dryRun) {
  const fd = new FormData();
  fd.append('file', file);
  const op = ($('#biOperator') || {}).value || '';
  const res = await fetch(`/api/bills/import?dry_run=${dryRun}&operator=${encodeURIComponent(op)}`,
    { method: 'POST', headers: { 'X-Token': State.token }, body: fd });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || '导入失败 ' + res.status);
  return data;
}

/* ================= 用户权限管理 ================= */
const USER_ROLE = { group: '集团管理员', branch: '分公司负责人' };

function renderPermissions() {
  if (!hasPerm('permissions.manage')) {
    $('#view').innerHTML = '<div class="empty">当前账号没有管理用户权限的权限</div>';
    return;
  }
  State.permissions.selected = new Set();
  $('#view').innerHTML = `
    <div class="page-head">
      <div><h1>用户权限管理</h1><p>角色决定数据范围；功能权限可逐项自由组合，并对选中用户统一应用。</p></div>
    </div>
    <div class="kpi-row permission-kpis" id="pmSummary"></div>
    <div class="card permission-action-card">
      <div class="toolbar permission-toolbar">
        <input class="search" id="pmQ" placeholder="搜索 用户名/姓名/单位">
        <div class="spacer"></div>
        <span class="muted" id="pmSelected">已选择 0 人</span>
        <select id="pmRole"><option value="">不修改数据范围</option><option value="branch">本单位数据</option><option value="group">全部单位数据</option></select>
        <select id="pmUnit"><option value="">请选择所属单位</option></select>
        <button class="btn-primary" id="pmApply" disabled>应用权限</button>
      </div>
      <div class="permission-editor" id="pmPermissionEditor"><span class="muted">请先选择用户，再勾选要授予的功能权限。</span></div>
      <div class="permission-note">“全部单位/本单位”只决定数据范围；下方功能权限决定能看什么、能操作什么。批量应用会把选中用户统一设置为当前勾选组合。系统始终保留至少一个“管理用户权限”的账号。</div>
    </div>
    <div class="table-wrap ledger-table-wrap" id="pmTable"><div class="empty">加载中…</div></div>`;
  $('#pmQ').addEventListener('input', debounce(e => {
    State.permissions.q = e.target.value.trim(); renderPermissionRows();
  }, 200));
  $('#pmRole').addEventListener('change', togglePermissionUnit);
  $('#pmApply').addEventListener('click', applySelectedPermissions);
  loadPermissions();
}

async function loadPermissions() {
  try {
    const d = await api('/users');
    State.permissions.data = d;
    $('#pmSummary').innerHTML = `
      <div class="kpi accent"><div class="k-label">用户总数</div><div class="k-val">${num(d.summary.total)}</div><div class="k-sub">当前系统账号</div></div>
      <div class="kpi"><div class="k-label">全部单位数据</div><div class="k-val">${num(d.summary.groups)}</div><div class="k-sub">角色数据范围</div></div>
      <div class="kpi"><div class="k-label">权限管理员</div><div class="k-val">${num(d.summary.permission_admins)}</div><div class="k-sub">可配置用户权限</div></div>`;
    $('#pmUnit').innerHTML = '<option value="">请选择所属单位</option>' +
      d.units.map(unit => `<option value="${esc(unit)}">${esc(unit)}</option>`).join('');
    togglePermissionUnit();
    renderPermissionEditor();
    renderPermissionRows();
  } catch (e) {
    $('#pmTable').innerHTML = loadErr(e);
  }
}

function permissionFilteredItems() {
  const d = State.permissions.data;
  if (!d) return [];
  const q = State.permissions.q.toLowerCase();
  if (!q) return d.items;
  return d.items.filter(item =>
    [item.username, item.display, item.unit, USER_ROLE[item.role]]
      .some(value => String(value || '').toLowerCase().includes(q)));
}

function renderPermissionRows() {
  const box = $('#pmTable');
  if (!box || !State.permissions.data) return;
  const items = permissionFilteredItems();
  if (!items.length) {
    box.innerHTML = '<div class="empty">没有符合条件的用户</div>';
    syncPermissionSelection(); return;
  }
  const rows = items.map(item => `<tr>
    <td><input type="checkbox" class="pm-ck" data-user="${esc(item.username)}"
      ${State.permissions.selected.has(item.username) ? 'checked' : ''}></td>
    <td><b>${esc(item.username)}</b>${item.is_current ? ' <span class="tag blue">当前账号</span>' : ''}</td>
    <td>${esc(item.display || '—')}</td>
    <td>${item.role === 'group' ? '<span class="tag blue">全部单位</span>' : '<span class="tag ok">本单位</span>'}</td>
    <td>${esc(item.unit || '—')}</td>
    <td class="permission-tags">${item.permission_labels.slice(0, 5).map(label => `<span class="tag gray">${esc(label)}</span>`).join('')}
      ${item.permission_labels.length > 5 ? `<span class="muted">等 ${item.permission_labels.length} 项</span>` : ''}
      ${item.permission_labels.length ? '' : '<span class="tag danger">未授权</span>'}</td>
  </tr>`).join('');
  box.innerHTML = `<table>
    <thead><tr><th><input type="checkbox" id="pmCkAll" title="全选当前结果"></th>
      <th>用户名</th><th>显示名称</th><th>数据范围</th><th>所属单位</th><th>功能权限</th></tr></thead>
    <tbody>${rows}</tbody></table>`;
  const all = $('#pmCkAll');
  const checks = [...box.querySelectorAll('.pm-ck')];
  all.checked = checks.length > 0 && checks.every(c => State.permissions.selected.has(c.dataset.user));
  all.addEventListener('change', () => {
    checks.forEach(c => {
      c.checked = all.checked;
      if (all.checked) State.permissions.selected.add(c.dataset.user);
      else State.permissions.selected.delete(c.dataset.user);
    });
    syncPermissionSelection();
  });
  checks.forEach(c => c.addEventListener('change', () => {
    if (c.checked) State.permissions.selected.add(c.dataset.user);
    else State.permissions.selected.delete(c.dataset.user);
    all.checked = checks.every(x => x.checked);
    syncPermissionSelection();
  }));
  syncPermissionSelection();
}

function syncPermissionSelection() {
  const count = State.permissions.selected.size;
  const text = $('#pmSelected');
  const button = $('#pmApply');
  if (text) text.textContent = `已选择 ${count} 人`;
  if (button) button.disabled = count === 0;
  renderPermissionEditor();
}

function renderPermissionEditor() {
  const box = $('#pmPermissionEditor');
  const d = State.permissions.data;
  if (!box || !d) return;
  const selectedItems = d.items.filter(item => State.permissions.selected.has(item.username));
  const single = selectedItems.length === 1 ? selectedItems[0] : null;
  const selectedPermissions = new Set(single ? single.permissions : []);
  const groups = [];
  d.permission_defs.forEach(def => {
    let group = groups.find(item => item.name === def.group);
    if (!group) { group = { name: def.group, items: [] }; groups.push(group); }
    group.items.push(def);
  });
  box.innerHTML = groups.map(group => `<div class="permission-group">
    <b>${esc(group.name)}</b><div>${group.items.map(def => `<label>
      <input type="checkbox" class="pm-perm" value="${esc(def.key)}"
        ${selectedPermissions.has(def.key) ? 'checked' : ''}>${esc(def.label)}</label>`).join('')}</div>
  </div>`).join('');
  const role = $('#pmRole'), unit = $('#pmUnit');
  if (role) role.value = single ? single.role : '';
  if (unit) unit.value = single && single.role === 'branch' ? (single.unit || '') : '';
  togglePermissionUnit();
}

function togglePermissionUnit() {
  const role = $('#pmRole');
  const unit = $('#pmUnit');
  if (!role || !unit) return;
  const branch = role.value === 'branch';
  unit.classList.toggle('hidden', !branch);
  unit.disabled = !branch;
}

async function applySelectedPermissions() {
  const usernames = [...State.permissions.selected];
  if (!usernames.length) return;
  const role = $('#pmRole').value;
  const unit = role === 'branch' ? $('#pmUnit').value : null;
  if (role === 'branch' && !unit) { toast('请选择所属单位', 'err'); return; }
  const permissions = [...document.querySelectorAll('.pm-perm:checked')].map(input => input.value);
  const target = role === 'group' ? '全部单位数据' :
    (role === 'branch' ? `本单位数据（${unit}）` : '保持现有数据范围');
  if (!confirm(`确认将选中的 ${usernames.length} 个用户统一设置为 ${permissions.length} 项功能权限，并将数据范围设为“${target}”？`)) return;
  try {
    const oldUser = JSON.stringify(State.user);
    const r = await api('/users/batch-permissions', { method: 'POST', body: JSON.stringify(
      { usernames, permissions, role: role || null, unit }) });
    State.user = Object.assign({}, State.user, r.me);
    localStorage.setItem('user', JSON.stringify(State.user));
    toast(`已更新 ${r.changed} 个用户权限`, 'ok');
    if (JSON.stringify(State.user) !== oldUser) {
      await boot();
      return;
    }
    State.permissions.selected = new Set();
    await loadPermissions();
  } catch (e) { toast(e.message, 'err'); }
}

/* ================= 操作日志 视图 ================= */
const LOG_MODULE = { realname: '实名制卡', iot: '物联网卡', application: '申请单', import: '导入',
  bills: '账单', user_permission: '用户权限' };
const LOG_ACTION = { create: '新增', update: '编辑', delete: '删除', submit: '提交',
  approve: '审批通过', reject: '审批拒绝', revoke: '撤销', import: '导入',
  permission: '权限修改' };
function renderLogs() {
  const st = State.log;
  $('#view').innerHTML = `
    <div class="toolbar">
      <input class="search" id="lgQ" placeholder="搜索 对象/操作人/描述" value="${esc(st.q)}">
      <select id="lgModule">${optSelect(Object.keys(LOG_MODULE), st.module, '全部模块')}</select>
      <select id="lgAction">${optSelect(Object.keys(LOG_ACTION), st.action, '全部操作')}</select>
      <input type="date" id="lgFrom" value="${esc(st.date_from)}">
      <input type="date" id="lgTo" value="${esc(st.date_to)}">
    </div>
    <div class="table-wrap" id="lgTable"><div class="empty">加载中…</div></div>
    <div class="pager" id="lgPager"></div>`;
  const fix = (id, map) => { const s = $(id); [...s.options].forEach(op => { if (op.value) op.textContent = map[op.value]; }); };
  fix('#lgModule', LOG_MODULE); fix('#lgAction', LOG_ACTION);
  const reload = () => { st.page = 1; loadLogs(); };
  $('#lgQ').addEventListener('input', debounce(e => { st.q = e.target.value.trim(); reload(); }, 400));
  $('#lgModule').addEventListener('change', e => { st.module = e.target.value; reload(); });
  $('#lgAction').addEventListener('change', e => { st.action = e.target.value; reload(); });
  $('#lgFrom').addEventListener('change', e => { st.date_from = e.target.value; reload(); });
  $('#lgTo').addEventListener('change', e => { st.date_to = e.target.value; reload(); });
  loadLogs();
}

async function loadLogs() {
  const st = State.log;
  const qs = new URLSearchParams({ q: st.q, module: st.module, action: st.action,
    date_from: st.date_from, date_to: st.date_to, page: st.page, size: st.size });
  const d = await api('/logs?' + qs.toString());
  if (!d.items.length) { $('#lgTable').innerHTML = '<div class="empty">暂无日志</div>'; $('#lgPager').innerHTML = ''; return; }
  const rows = d.items.map(l => `<tr>
    <td>${esc((l.created_at || '').slice(0, 19))}</td>
    <td>${esc(l.operator || '')}${l.operator_unit ? `<span class="muted">（${esc(l.operator_unit)}）</span>` : ''}</td>
    <td>${esc(LOG_MODULE[l.module] || l.module)}</td>
    <td>${esc(LOG_ACTION[l.action] || l.action)}</td>
    <td title="${esc(l.object_name)}">${esc(l.object_name || '')}</td>
    <td title="${esc(l.description)}">${esc((l.description || '').slice(0, 30))}</td>
    <td>${(l.old_data || l.new_data) ? `<button class="btn-link" data-id="${l.id}">改前改后</button>` : ''}</td>
  </tr>`).join('');
  $('#lgTable').innerHTML = `<table>
    <thead><tr><th>时间</th><th>操作人</th><th>模块</th><th>操作</th><th>对象</th><th>描述</th><th></th></tr></thead>
    <tbody>${rows}</tbody></table>`;
  $('#lgTable').querySelectorAll('button[data-id]').forEach(b => b.addEventListener('click', () => {
    const l = d.items.find(x => x.id === +b.dataset.id); showLogDetail(l);
  }));
  renderPager('#lgPager', d, State.log, loadLogs);
}

function showLogDetail(l) {
  const pretty = (s) => { if (!s) return '<span class="muted">无</span>'; try { return `<div class="json-box">${esc(JSON.stringify(JSON.parse(s), null, 2))}</div>`; } catch { return `<div class="json-box">${esc(s)}</div>`; } };
  const body = `<div class="kv" style="margin-bottom:12px">
      <div class="k">时间</div><div>${esc(l.created_at)}</div>
      <div class="k">操作人</div><div>${esc(l.operator || '')} ${l.operator_unit ? '（' + esc(l.operator_unit) + '）' : ''}</div>
      <div class="k">模块 / 操作</div><div>${esc(LOG_MODULE[l.module] || l.module)} · ${esc(LOG_ACTION[l.action] || l.action)}</div>
      <div class="k">对象</div><div>${esc(l.object_name || '')}</div>
      <div class="k">描述</div><div>${esc(l.description || '')}</div>
    </div>
    <h3 style="margin:6px 0">变更前</h3>${pretty(l.old_data)}
    <h3 style="margin:12px 0 6px">变更后</h3>${pretty(l.new_data)}`;
  openModal('操作详情', body, null, true);
}

/* 启动：有 token 直接进入，否则显示登录 */
(async function init() {
  if (State.token && State.user) {
    try {
      State.user = await api('/me');
      localStorage.setItem('user', JSON.stringify(State.user));
      await boot();
    }
    catch { logout(); }
  }
})();
