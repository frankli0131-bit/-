/* 集团通讯卡台账管理系统 —— 前端逻辑（原生 JS，无外部依赖） */
'use strict';

const State = {
  token: localStorage.getItem('token') || '',
  user: JSON.parse(localStorage.getItem('user') || 'null'),
  options: null,
  view: 'dashboard',
  rn: { page: 1, size: 20, q: '', status: '', operator: '', manage_unit: '' },
  iot: { page: 1, size: 20, q: '', sim_status: '', operator: '', usage_desc: '' },
  app: { page: 1, size: 20, q: '', status: '', app_type: '', selected: new Set() },
  log: { page: 1, size: 20, q: '', module: '', action: '', date_from: '', date_to: '' },
  bill: { period: '', tab: 'stats', q: '', severe: 0, page: 1, size: 20, aperiod: '', apage: 1 },
  contract: { q: '', operator: '' },
  project: { expanded: {} },
  applyM: { period: '' },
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
    State.token = r.token; State.user = { username: r.username, role: r.role, unit: r.unit, display: r.display };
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
  realname: () => Object.assign(State.rn, { page: 1, q: '', status: '', operator: '', manage_unit: '' }),
  iot: () => Object.assign(State.iot, { page: 1, q: '', sim_status: '', operator: '', usage_desc: '' }),
  applications: () => Object.assign(State.app, { page: 1, q: '', status: '', app_type: '', selected: new Set() }),
};
document.querySelectorAll('.nav-item').forEach(el => {
  el.addEventListener('click', () => {
    const v = el.dataset.view;
    if (VIEW_RESET[v]) VIEW_RESET[v]();
    switchView(v);
  });
});
const VIEW_TITLE = { dashboard: '查询看板', realname: '实名制卡台账', iot: '物联网卡台账',
  applications: '申请审批', bills: '账单分析', contracts: '合同费用台账（专线&通讯卡）',
  projects: '续建项目预算台账', apply: '月度申报（信息化专线项目）', logs: '操作日志' };
function switchView(v) {
  State.view = v;
  document.querySelectorAll('.nav-item').forEach(el => el.classList.toggle('active', el.dataset.view === v));
  $('#crumb').textContent = VIEW_TITLE[v];
  if (v === 'dashboard') renderDashboard();
  else if (v === 'realname') renderRealname();
  else if (v === 'iot') renderIot();
  else if (v === 'applications') renderApplications();
  else if (v === 'bills') renderBills();
  else if (v === 'contracts') renderContracts();
  else if (v === 'projects') renderProjects();
  else if (v === 'apply') renderApply();
  else if (v === 'logs') renderLogs();
}

async function refreshBadge() {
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
      <details class="action-menu"><summary>更多操作</summary><div class="action-menu-pop">
        <button id="rnTpl">下载导入模板</button><button id="rnImport">导入 Excel</button><button id="rnExport">导出当前筛选</button>
        ${isGroup ? '<button id="rnPdf">导入申请单 PDF</button>' : ''}
        ${isGroup ? '<button id="rnPhones">批量开卡补号</button>' : ''}
      </div></details>
      <button class="btn-primary" id="rnAdd">+ 新增卡</button>
      <input type="file" id="rnFile" accept=".xlsx" style="display:none">
    </div>
    <div class="table-wrap" id="rnTable"><div class="empty">加载中…</div></div>
    <div class="pager" id="rnPager"></div>`;

  const reload = () => { st.page = 1; loadRealname(); };
  $('#rnQ').addEventListener('keydown', e => { if (e.key === 'Enter') { st.q = e.target.value.trim(); reload(); } });
  $('#rnQ').addEventListener('input', debounce(e => { st.q = e.target.value.trim(); reload(); }, 400));
  $('#rnStatus').addEventListener('change', e => { st.status = e.target.value; reload(); });
  $('#rnOperator').addEventListener('change', e => { st.operator = e.target.value; reload(); });
  if (isGroup) $('#rnUnit').addEventListener('change', e => { st.manage_unit = e.target.value; reload(); });
  $('#rnAdd').addEventListener('click', () => editRealname(null));
  $('#rnTpl').addEventListener('click', () => downloadFile('/realname/template'));
  $('#rnExport').addEventListener('click', () => downloadFile('/realname/export?' + new URLSearchParams(
    { q: st.q, status: st.status, operator: st.operator, manage_unit: st.manage_unit })));
  $('#rnImport').addEventListener('click', () => $('#rnFile').click());
  if (isGroup) $('#rnPdf').addEventListener('click', () => importPdfModal(loadRealname));
  if (isGroup) $('#rnPhones').addEventListener('click', () => importPhonesModal(loadRealname));
  $('#rnFile').addEventListener('change', e => uploadImport('/realname/import', e.target.files[0], loadRealname));
  loadRealname();
}

async function loadRealname() {
  const st = State.rn;
  const qs = new URLSearchParams({ q: st.q, status: st.status, operator: st.operator,
    manage_unit: st.manage_unit, page: st.page, size: st.size });
  const d = await api('/realname?' + qs.toString());
  const isGroup = State.user.role === 'group';
  if (!d.items.length) { $('#rnTable').innerHTML = '<div class="empty">没有符合条件的记录</div>'; $('#rnPager').innerHTML = ''; return; }
  const rows = d.items.map(c => `
    <tr>
      ${isGroup ? `<td><input type="checkbox" class="rn-ck" data-id="${c.id}"></td>` : ''}
      <td>${statusTag(c.status)}</td>
      <td>${c.phone ? `<b>${esc(c.phone)}</b>` : '<span class="muted">（待补）</span>'}</td>
      <td>${esc(c.user_name)}</td>
      <td>${esc(c.position || '')}</td>
      <td title="${esc(c.user_unit)}">${esc(c.user_unit || '')}</td>
      <td>${esc(c.operator || '')}</td>
      ${isGroup ? `<td>${esc(c.manage_unit || '')}</td>` : ''}
      <td title="${esc(c.device_model)}">${esc(c.device_model || '-')}</td>
      <td>
        ${c.status === '待开卡' ? `<button class="btn-link" data-act="fill" data-id="${c.id}" style="font-weight:700">补号</button>` : ''}
        <button class="btn-link" data-act="edit" data-id="${c.id}">编辑</button>
        <button class="btn-link" data-act="bill" data-id="${c.id}">账单</button>
        ${c.status === '待开卡' ? '' : `<button class="btn-link" data-act="chg" data-id="${c.id}">变更申请</button>
        <button class="btn-link" data-act="cancel" data-id="${c.id}">注销申请</button>`}
        <button class="btn-link danger" data-act="del" data-id="${c.id}">删除</button>
      </td>
    </tr>`).join('');
  $('#rnTable').innerHTML = `<table>
    <thead><tr>${isGroup ? '<th><input type="checkbox" id="rnCkAll" title="全选本页"></th>' : ''}
      <th>状态</th><th>电话号</th><th>使用人</th><th>岗位</th><th>使用人单位</th><th>运营商</th>
      ${isGroup ? '<th>主管单位</th>' : ''}<th>绑定设备</th><th>操作</th></tr></thead>
    <tbody>${rows}</tbody></table>`;
  $('#rnTable').querySelectorAll('button[data-act]').forEach(b => b.addEventListener('click', () => {
    const id = +b.dataset.id, item = d.items.find(x => x.id === id);
    if (b.dataset.act === 'edit') editRealname(item);
    else if (b.dataset.act === 'del') delRealname(item);
    else if (b.dataset.act === 'bill') showBills(item);
    else if (b.dataset.act === 'chg') applyChange(item);
    else if (b.dataset.act === 'cancel') applyCancel(item);
    else if (b.dataset.act === 'fill') fillPhone(item);
  }));
  renderPager('#rnPager', d, State.rn, loadRealname);
  if (isGroup) wireBatchSelect('rn', d.items, '/realname/batch-delete', loadRealname,
    id => { const c = d.items.find(x => x.id === id); return `${c.user_name || ''} ${c.phone || '(无号)'}`; });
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

function editRealname(item) {
  const o = State.options, isGroup = State.user.role === 'group';
  const v = item || { status: '正常' };
  const sel = (name, list) => `<select name="${name}">${['', ...list].map(x =>
    `<option value="${esc(x)}" ${x === (v[name] || '') ? 'selected' : ''}>${x || '（请选择）'}</option>`).join('')}</select>`;
  const inp = (name, extra = '') => `<input name="${name}" value="${esc(v[name] || '')}" ${extra}>`;
  const ta = (name) => `<textarea name="${name}">${esc(v[name] || '')}</textarea>`;
  const body = `<div class="form-grid">
    <div class="fld"><label>电话号 *</label>${inp('phone')}</div>
    <div class="fld"><label>运营商</label>${sel('operator', o.rn_operator)}</div>
    <div class="fld"><label>使用人姓名 *</label>${inp('user_name')}</div>
    <div class="fld"><label>身份证号</label>${inp('id_card')}</div>
    <div class="fld"><label>岗位</label>${inp('position')}</div>
    <div class="fld"><label>使用人单位</label>${inp('user_unit')}</div>
    <div class="fld full"><label>业务场景</label>${ta('business_scene')}</div>
    <div class="fld full"><label>访问系统</label>${ta('access_system')}</div>
    <div class="fld"><label>APN</label>${inp('apn')}</div>
    <div class="fld"><label>固定套餐</label>${inp('package')}</div>
    <div class="fld"><label>绑定设备名称/型号</label>${inp('device_model')}</div>
    <div class="fld"><label>绑定设备编号</label>${inp('device_no')}</div>
    <div class="fld"><label>设备安装地点</label>${inp('device_location')}</div>
    <div class="fld"><label>双卡双待</label>${sel('dual_sim', ['支持', '不支持'])}</div>
    <div class="fld"><label>连续性要求</label>${sel('continuity', ['高', '中', '低'])}</div>
    <div class="fld"><label>使用状态</label>${sel('status', o.rn_status.length ? o.rn_status : ['正常', '已停机', '已注销', '待核实'])}</div>
    ${isGroup ? `<div class="fld"><label>主管单位</label>${sel('manage_unit', o.rn_manage_unit)}</div>` : ''}
    <div class="fld full"><label>备注</label>${ta('remark')}</div>
  </div>`;
  openModal(item ? '编辑实名制卡' : '新增实名制卡', body, async (form) => {
    if (!form.phone || !form.user_name) { toast('电话号和使用人为必填', 'err'); return false; }
    if (item) await api('/realname/' + item.id, { method: 'PUT', body: JSON.stringify(form) });
    else await api('/realname', { method: 'POST', body: JSON.stringify(form) });
    toast('保存成功', 'ok'); loadRealname(); return true;
  });
}

async function delRealname(item) {
  if (!confirm(`确认删除 ${item.user_name || ''} 的卡 ${item.phone}？此操作会从台账移除该记录。`)) return;
  await api('/realname/' + item.id, { method: 'DELETE' });
  toast('已删除', 'ok'); loadRealname();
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
  const o = State.options, isGroup = State.user.role === 'group', st = State.iot;
  $('#view').innerHTML = `
    <div class="toolbar">
      <input class="search" id="iotQ" placeholder="搜索 ICCID/MSISDN/项目编号/用途" value="${esc(st.q)}">
      <select id="iotStatus">${optSelect(o.iot_status, st.sim_status, '全部SIM状态')}</select>
      <select id="iotOperator">${optSelect(o.iot_operator, st.operator, '全部运营商')}</select>
      <select id="iotUsage">${optSelect(o.iot_usage, st.usage_desc, '全部用途')}</select>
      <div class="spacer"></div>
      <details class="action-menu"><summary>更多操作</summary><div class="action-menu-pop"><button id="iotExport">导出当前筛选</button>${isGroup ? '<button id="iotPdf">导入申请单 PDF</button>' : ''}</div></details>
      ${isGroup ? '<button class="btn-primary" id="iotAdd">+ 新增卡</button>' : '<span class="muted">物联网卡由集团统一维护</span>'}
    </div>
    <div class="table-wrap" id="iotTable"><div class="empty">加载中…</div></div>
    <div class="pager" id="iotPager"></div>`;
  const reload = () => { st.page = 1; loadIot(); };
  $('#iotQ').addEventListener('input', debounce(e => { st.q = e.target.value.trim(); reload(); }, 400));
  $('#iotStatus').addEventListener('change', e => { st.sim_status = e.target.value; reload(); });
  $('#iotOperator').addEventListener('change', e => { st.operator = e.target.value; reload(); });
  $('#iotUsage').addEventListener('change', e => { st.usage_desc = e.target.value; reload(); });
  $('#iotExport').addEventListener('click', () => downloadFile('/iot/export?' + new URLSearchParams(
    { q: st.q, sim_status: st.sim_status, operator: st.operator, usage_desc: st.usage_desc })));
  if (isGroup) $('#iotAdd').addEventListener('click', () => editIot(null));
  if (isGroup) $('#iotPdf').addEventListener('click', () => importPdfModal(loadIot));
  loadIot();
}

async function loadIot() {
  const st = State.iot, isGroup = State.user.role === 'group';
  const qs = new URLSearchParams({ q: st.q, sim_status: st.sim_status, operator: st.operator,
    usage_desc: st.usage_desc, page: st.page, size: st.size });
  const d = await api('/iot?' + qs.toString());
  if (!d.items.length) { $('#iotTable').innerHTML = '<div class="empty">没有符合条件的记录</div>'; $('#iotPager').innerHTML = ''; return; }
  const rows = d.items.map(c => `
    <tr>
      ${isGroup ? `<td><input type="checkbox" class="iot-ck" data-id="${c.id}"></td>` : ''}
      <td>${statusTag(c.sim_status)}</td>
      <td>${esc(c.msisdn || '')}</td>
      <td style="font-size:12px">${esc(c.iccid || '')}</td>
      <td>${esc(c.operator || '')}</td>
      <td>${esc(c.usage_desc || '')}</td>
      <td>${esc(c.package || '')}</td>
      <td>${esc(c.project_no || '')}</td>
      <td>${esc((c.open_time || '').slice(0, 10))}</td>
      <td>${isGroup ? `<button class="btn-link" data-act="edit" data-id="${c.id}">编辑</button>
        <button class="btn-link danger" data-act="del" data-id="${c.id}">删除</button>` : '<span class="muted">只读</span>'}</td>
    </tr>`).join('');
  $('#iotTable').innerHTML = `<table>
    <thead><tr>${isGroup ? '<th><input type="checkbox" id="iotCkAll" title="全选本页"></th>' : ''}
      <th>状态</th><th>MSISDN</th><th>ICCID</th><th>运营商</th><th>用途</th><th>套餐</th><th>项目编号</th><th>开卡时间</th><th>操作</th></tr></thead>
    <tbody>${rows}</tbody></table>`;
  if (isGroup) $('#iotTable').querySelectorAll('button[data-act]').forEach(b => b.addEventListener('click', () => {
    const item = d.items.find(x => x.id === +b.dataset.id);
    b.dataset.act === 'edit' ? editIot(item) : delIot(item);
  }));
  renderPager('#iotPager', d, State.iot, loadIot);
  if (isGroup) wireBatchSelect('iot', d.items, '/iot/batch-delete', loadIot,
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
  const stBadge = it => ({ auto: '<span class="tag ok">自动匹配</span>', ambiguous: '<span class="tag warn">需人工指定</span>', unmatched: '<span class="tag gray">无待开卡</span>', conflict: '<span class="tag danger">号码冲突</span>', no_phone: '<span class="tag gray">无号码</span>' }[it.status] || '');
  const rowHtml = it => {
    let action = '';
    if (it.status === 'auto') { const c = it.candidates[0] || {}; action = `<label><input type="checkbox" class="ph-inc" data-idx="${it.idx}" checked> 配 ${esc(c.user_name || '')}（${esc(c.user_unit || '')}）· ${esc(it.method || '')}</label>`; }
    else if (it.status === 'ambiguous') { action = `<select class="ph-pick" data-idx="${it.idx}"><option value="">— 暂不导入 —</option>${it.candidates.map(c => `<option value="${c.card_id}">${esc(c.user_name || '')}（${esc(c.user_unit || '')}）${c.device_no ? '·' + esc(c.device_no) : ''}${c.business_scene ? '·' + esc((c.business_scene || '').slice(0, 12)) : ''}</option>`).join('')}</select>`; }
    else if (it.status === 'conflict') action = `<span class="muted">已被 ${esc(it.conflict_holder || '')} 占用，跳过</span>`;
    else if (it.status === 'unmatched') action = `<span class="muted">找不到对应待开卡（可先导 PDF）</span>`;
    else action = `<span class="muted">该行无号码</span>`;
    return `<tr>
      <td>${esc(it.name || '')}</td><td>${esc(it.phone || '')}</td>
      <td title="${esc(it.business_scene || '')}">${esc(it.device_no || '') || '<span class="muted">-</span>'}</td>
      <td>${stBadge(it)}</td><td>${action}</td></tr>`;
  };
  $('#phPreview').innerHTML = `
    <div style="margin-bottom:8px;font-size:13px">待开卡库存 <b>${d.pending_cards}</b> 张 · 表内 <b>${d.count}</b> 行 ·
      ${badge('auto', '自动', 'ok')} ${badge('ambiguous', '需指定', 'warn')} ${badge('conflict', '冲突', 'danger')} ${badge('unmatched', '无待开卡', 'gray')} ${badge('no_phone', '无号码', 'gray')}</div>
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
  $('#modalSave').style.display = readonly ? 'none' : '';
  $('#modalSave').onclick = async () => {
    const form = {};
    $('#modalBody').querySelectorAll('input,select,textarea').forEach(el => { if (el.name) form[el.name] = el.value; });
    try { const ok = await onSave(form); if (ok !== false) closeModal(); }
    catch (e) { toast(e.message, 'err'); }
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
  // 操作日志仅集团可见
  const isGroup = State.user.role === 'group';
  document.querySelectorAll('.nav-group-only').forEach(el => el.classList.toggle('hidden', !isGroup));
  State.options = await api('/options');
  await refreshBadge();
  switchView('dashboard');
}

/* ================= Excel 导入 / 导出 ================= */
async function downloadFile(path) {
  try {
    const res = await fetch('/api' + path, { headers: { 'X-Token': State.token } });
    if (!res.ok) { toast('导出失败', 'err'); return; }
    const blob = await res.blob();
    const cd = res.headers.get('Content-Disposition') || '';
    const m = cd.match(/filename=([^;]+)/);
    const name = m ? m[1].trim() : 'export.xlsx';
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

/* ================= 发起 变更 / 注销 申请 ================= */
function applyChange(item) {
  const o = State.options;
  const sel = (name, list, cur) => `<select name="${name}">${['', ...list].map(x =>
    `<option value="${esc(x)}" ${x === (cur || '') ? 'selected' : ''}>${x || '（不修改/请选择）'}</option>`).join('')}</select>`;
  const inp = (name, cur) => `<input name="${name}" value="${esc(cur || '')}">`;
  const ta = (name, cur) => `<textarea name="${name}">${esc(cur || '')}</textarea>`;
  const body = `<div class="muted" style="margin-bottom:10px">对 <b>${esc(item.user_name)} · ${esc(item.phone)}</b> 发起变更申请，提交后由集团审批，通过后自动更新台账。</div>
    <div class="form-grid">
    <div class="fld"><label>电话号</label>${inp('phone', item.phone)}</div>
    <div class="fld"><label>运营商</label>${sel('operator', o.rn_operator, item.operator)}</div>
    <div class="fld"><label>使用人姓名</label>${inp('user_name', item.user_name)}</div>
    <div class="fld"><label>身份证号</label>${inp('id_card', item.id_card)}</div>
    <div class="fld"><label>岗位</label>${inp('position', item.position)}</div>
    <div class="fld"><label>使用人单位</label>${inp('user_unit', item.user_unit)}</div>
    <div class="fld"><label>固定套餐</label>${inp('package', item.package)}</div>
    <div class="fld"><label>使用状态</label>${sel('status', o.rn_status.length ? o.rn_status : ['正常', '已停机', '已注销', '待核实'], item.status)}</div>
    <div class="fld"><label>绑定设备名称/型号</label>${inp('device_model', item.device_model)}</div>
    <div class="fld"><label>绑定设备编号</label>${inp('device_no', item.device_no)}</div>
    <div class="fld full"><label>业务场景</label>${ta('business_scene', item.business_scene)}</div>
    <div class="fld full"><label>访问系统</label>${ta('access_system', item.access_system)}</div>
    <div class="fld full"><label>备注</label>${ta('remark', item.remark)}</div>
    <div class="fld full"><label>申请事由</label><textarea name="__reason" placeholder="填写变更原因，便于审批"></textarea></div>
  </div>`;
  openModal('发起变更申请', body, async (form) => {
    const reason = form.__reason; delete form.__reason;
    const r = await api('/applications', { method: 'POST', body: JSON.stringify(
      { app_type: 'change', target_card_id: item.id, payload: form, reason }) });
    toast(r.oa_pushed ? `变更申请已提交并推送OA（${r.oa_info}）` : '已提交，但推送OA失败，可稍后重推', r.oa_pushed ? 'ok' : 'err');
    refreshBadge(); return true;
  });
}

function applyCancel(item) {
  const body = `<div>确认对 <b>${esc(item.user_name)} · ${esc(item.phone)}</b> 发起<b>注销</b>申请？</div>
    <div class="muted" style="margin:8px 0">提交后由集团审批，通过后该卡状态将置为「已注销」并写入变更记录。</div>
    <div class="fld"><label>申请事由</label><textarea name="__reason" placeholder="如：人员离职、号码停用"></textarea></div>`;
  openModal('发起注销申请', body, async (form) => {
    const r = await api('/applications', { method: 'POST', body: JSON.stringify(
      { app_type: 'cancel', target_card_id: item.id, reason: form.__reason }) });
    toast(r.oa_pushed ? `注销申请已提交并推送OA（${r.oa_info}）` : '已提交，但推送OA失败，可稍后重推', r.oa_pushed ? 'ok' : 'err');
    refreshBadge(); return true;
  });
}

/* ================= 申请审批 视图（审批在OA完成，本系统发起+留痕） ================= */
const APP_TYPE = { new: '新增', change: '变更', cancel: '注销' };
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
  $('#view').innerHTML = `
    <div class="page-head">
      <div><h1>开卡申请</h1><p>先核对申请人资料，再一次性合并提交 OA；点击申请可补齐管理员信息。</p></div>
      <div class="page-actions"><button class="btn-ghost" id="apOpenPublic">打开公开申请页</button><button class="btn-primary" id="apSubmitSel" disabled>批量提交OA（0）</button></div>
    </div>
    <div class="banner" id="apDraftBanner"></div>
    <div id="apWorkspace"></div>
    <div class="toolbar">
      <input class="search" id="apQ" placeholder="搜索 申请单号/申请人" value="${esc(st.q)}">
      <select id="apStatus">${optSelect(['draft', 'pending_oa', 'approved', 'rejected', 'revoked'].map(k => k), st.status, '全部状态')}</select>
      <select id="apType">${optSelect(['new', 'change', 'cancel'], st.app_type, '全部类型')}</select>
      <div class="spacer"></div>
      <span class="muted">开卡申请由 <b>开卡人自助页</b> 提交；负责人勾选后合并送 OA</span>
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
  $('#apSubmitSel').addEventListener('click', submitSelectedApps);
  $('#apOpenPublic').addEventListener('click', () => window.open('/apply', '_blank'));
  loadApplications();
  renderApplicationWorkspace();
}

function appDraftComplete(p) {
  return !!(p.operator && p.package && p.access_category && p.access_system);
}

async function renderApplicationWorkspace() {
  const box = $('#apWorkspace');
  if (!box) return;
  try {
    const d = await api('/applications?status=draft&page=1&size=100');
    const isGroup = State.user.role === 'group';
    const items = d.items.filter(a => isGroup || a.apply_unit === State.user.unit);
    if (!items.length) { box.innerHTML = ''; return; }
    const cards = items.map(a => {
      const p = a.payload || {}, ready = appDraftComplete(p);
      const device = p.is_unit_device === '是' ? `单位配发${p.device_model ? ' · ' + p.device_model : ''}` : (p.is_unit_device === '否' ? '非单位配发' : '未填写');
      const missing = [];
      if (!p.operator) missing.push('运营商');
      if (!p.package) missing.push('套餐');
      if (!p.access_category || !p.access_system) missing.push('访问系统');
      return `<div class="apply-person">
        <div class="apply-person-top"><input type="checkbox" class="ap-chk" data-id="${a.id}" ${State.app.selected.has(a.id) ? 'checked' : ''}>
          <span class="apply-person-name">${esc(p.user_name || a.applicant_display || '')}</span>
          ${a.source === 'public' ? '<span class="tag blue">自助申请</span>' : ''}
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

async function loadApplications() {
  const st = State.app, isGroup = State.user.role === 'group';
  const qs = new URLSearchParams({ q: st.q, status: st.status, app_type: st.app_type, page: st.page, size: st.size });
  const d = await api('/applications?' + qs.toString());
  // 待提交提醒条（本页/本单位有多少张开卡申请待送审）
  updateDraftBanner();
  if (!d.items.length) { $('#apTable').innerHTML = '<div class="empty">暂无申请单</div>'; $('#apPager').innerHTML = ''; syncApSel(); return; }
  const canSubmit = a => a.status === 'draft' && (isGroup || a.apply_unit === State.user.unit);
  const editable = a => a.status === 'draft' && (isGroup || a.apply_unit === State.user.unit);
  const rows = d.items.map(a => `<tr>
    <td class="chk-col">${canSubmit(a) ? `<input type="checkbox" class="ap-chk" data-id="${a.id}" ${State.app.selected.has(a.id) ? 'checked' : ''}>` : ''}</td>
    <td><a class="btn-link" data-act="${editable(a) ? 'edit' : 'view'}" data-id="${a.id}" title="${editable(a) ? '点击核对/修改' : '查看详情'}"><b>${esc(a.app_no)}</b></a>${a.source === 'public' ? ' <span class="tag blue" style="font-size:11px">自助</span>' : ''}</td>
    <td>${esc(APP_TYPE[a.app_type] || a.app_type)}</td>
    <td>${appStatusTag(a.status)}</td>
    <td>${a.oa_no ? `<b>${esc(a.oa_no)}</b>` : '<span class="muted">—</span>'}</td>
    <td>${esc(a.apply_unit || '')}</td>
    <td>${esc(a.applicant_display || '')}</td>
    <td>${esc((a.created_at || '').slice(0, 16))}</td>
    <td>
      ${editable(a) ? `<button class="btn-link" data-act="edit" data-id="${a.id}">编辑</button>`
                    : `<button class="btn-link" data-act="view" data-id="${a.id}">查看</button>`}
      ${a.status === 'submitted' ? `<button class="btn-link" data-act="push" data-id="${a.id}">重推OA</button>` : ''}
      ${isGroup && (a.status === 'pending_oa' || a.status === 'submitted') ? `<button class="btn-link" data-act="reg" data-id="${a.id}">登记OA结果</button>` : ''}
      ${(a.status === 'draft' || a.status === 'submitted' || a.status === 'pending_oa') && (a.apply_unit === State.user.unit || isGroup) ? `<button class="btn-link danger" data-act="revoke" data-id="${a.id}">撤销</button>` : ''}
    </td></tr>`).join('');
  $('#apTable').innerHTML = `<table>
    <thead><tr><th class="chk-col"></th><th>申请单号</th><th>类型</th><th>状态</th><th>OA流程单号</th><th>申请单位</th><th>申请人/使用人</th><th>提交时间</th><th>操作</th></tr></thead>
    <tbody>${rows}</tbody></table>`;
  $('#apTable').querySelectorAll('.ap-chk').forEach(c => c.addEventListener('change', syncApSel));
  $('#apTable').querySelectorAll('[data-act]').forEach(b => b.addEventListener('click', () => {
    const id = +b.dataset.id, act = b.dataset.act;
    if (act === 'view') showApplicationDetail(id);
    else if (act === 'edit') editApplicationModal(id);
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
    if (s.drafts) bits.push(`<b>${s.drafts}</b> 张开卡申请待提交OA（勾选后点「批量提交OA」）`);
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
    toast('已推送OA，流程单号 ' + r.oa_no, 'ok'); loadApplications();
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
    content = `<h3 style="margin:6px 0">注销目标</h3><div class="kv">
      <div class="k">电话号</div><div>${esc(t ? t.phone : '')}</div>
      <div class="k">使用人</div><div>${esc(t ? t.user_name : '')}</div>
      <div class="k">当前状态</div><div>${t ? statusTag(t.status) : ''}</div></div>`;
  }
  const body = `<div class="kv" style="margin-bottom:12px">
      <div class="k">申请单号</div><div><b>${esc(a.app_no)}</b></div>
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
      <div class="fld"><label>身份证号</label>${inp('id_card', p.id_card)}</div>
      <div class="fld"><label>现单位/部门</label>${inp('user_unit', p.user_unit)}</div>
      <div class="fld"><label>职务</label>${inp('position', p.position)}</div>
      <div class="fld"><label>业务场景</label>${inp('business_scene', p.business_scene)}</div>
      <div class="fld"><label>通信连续性要求</label>${sel('continuity', CONTINUITY, p.continuity)}</div>
      <div class="fld"><label>是否单位配发设备</label>${sel('is_unit_device', ['是', '否'], p.is_unit_device)}</div>
      <div class="fld"><label>绑定设备型号</label>${inp('device_model', p.device_model)}</div>
      <div class="fld"><label>绑定设备编号</label>${inp('device_no', p.device_no)}</div>
      <div class="fld"><label>绑定设备地点</label>${inp('device_location', p.device_location)}</div>
      <div class="fld"><label>联系电话</label>${inp('__contact_phone', a.contact_phone)}</div>
      <div class="fld full"><label>申请事由</label>${ta('__reason', a.reason)}</div>
    </div>
    <h4 class="mod-sec">管理员补充信息（OA 申请单头部）</h4>
    <div class="form-grid">
      <div class="fld"><label>申请类别</label>${sel('app_category', APP_CATEGORY, p.app_category || '新增')}</div>
      <div class="fld"><label>申请部门</label>${inp('apply_dept', p.apply_dept)}</div>
      <div class="fld"><label>申请人(经办)</label>${inp('submit_applicant', p.submit_applicant || State.user.display)}</div>
      <div class="fld"><label>访问系统类别</label>${sel('access_category', ACCESS_CATEGORY, p.access_category)}</div>
      <div class="fld"><label>访问系统(具体)</label>${inp('access_system', p.access_system)}</div>
      <div class="fld"><label>运营商</label>${sel('operator', o.rn_operator || [], p.operator)}</div>
      <div class="fld"><label>资费套餐</label>${inp('package', p.package)}</div>
    </div>`;
  openModal('编辑开卡申请 · ' + a.app_no, body, async (form) => {
    if (!form.user_name || !form.user_name.trim()) { toast('使用人姓名必填', 'err'); return false; }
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
  try { await api(`/applications/${id}/revoke`, { method: 'POST' }); toast('已撤销', 'ok'); refreshBadge(); loadApplications(); }
  catch (e) { toast(e.message, 'err'); }
}

/* ================= 账单 视图（分析 / 明细 / 账户账单 / 导入） ================= */
async function renderBills() {
  const isGroup = State.user.role === 'group', st = State.bill;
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
      ${isGroup ? '<button class="btn-primary" id="blImport">⇪ 导入账单</button>' : ''}
    </div>
    <div id="blBody"><div class="empty">加载中…</div></div>`;
  document.querySelectorAll('.bl-tab').forEach(b => b.addEventListener('click', () => {
    st.tab = b.dataset.tab; renderBills();
  }));
  if (isGroup) $('#blImport').addEventListener('click', importBillsModal);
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

/* ================= 合同费用台账（专线&通讯卡，仅集团） ================= */
/* 付款类型：报销与核销已统一命名为「核销」；核销批次的付款条件文本仍用「报销」措辞（与财务系统格式一致） */
const CT_TYPES = ['核销', '支付', '预付'];
const CT_VERBS = { 核销: ['报销', '核销'], 支付: ['支付', '支付'], 预付: ['预付', '预付'] };
const fmtAmt = v => { const s = Number(v).toFixed(2); return s.replace(/\.00$/, '').replace(/(\.\d)0$/, '$1'); };
const money2 = v => v == null ? '-' : Number(v).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const pct = v => v == null ? '-' : (v * 100).toFixed(1) + '%';

function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(() => toast('已复制', 'ok'), () => copyFallback(text));
  } else copyFallback(text);
}
function copyFallback(text) {
  const ta = document.createElement('textarea');
  ta.value = text; ta.style.cssText = 'position:fixed;opacity:0';
  document.body.appendChild(ta); ta.select();
  try { document.execCommand('copy'); toast('已复制', 'ok'); } catch { toast('复制失败，请手动选择文本', 'err'); }
  ta.remove();
}

async function renderContracts() {
  const st = State.contract;
  $('#view').innerHTML = '<div class="empty">加载中…</div>';
  const d = await api('/contracts?' + new URLSearchParams({ q: st.q, operator: st.operator }));
  State.contract._d = d;
  const s = d.summary;
  const progCell = c => {
    const p = c.amount ? (c.written_off || 0) / c.amount : null;
    if (p == null) return '<span class="muted">-</span>';
    const w = Math.min(100, p * 100).toFixed(1);
    return `<div class="prog"><div class="prog-fill ${p > 1 ? 'over' : ''}" style="width:${w}%"></div></div>${pct(p)}`;
  };
  const rows = d.items.map(c => `<tr>
    <td>${esc(c.project_no || '')}</td>
    <td><b>${esc(c.contract_key || '')}</b></td>
    <td>${esc(c.operator || '')}</td>
    <td title="${esc(c.project_name)}">${esc((c.project_name || '').slice(0, 24))}</td>
    <td class="num-cell">${money2(c.amount)}</td>
    <td class="num-cell">${money2(c.paid_amount)}</td>
    <td class="num-cell" style="color:${(c.amount || 0) - (c.paid_amount || 0) < 0 ? 'var(--danger)' : 'inherit'}">${money2((c.amount || 0) - (c.paid_amount || 0))}</td>
    <td class="num-cell">${money2(c.written_off)}</td>
    <td class="num-cell">${money2(c.unwritten)}</td>
    <td>${progCell(c)}</td>
    <td>${c.txn_count || 0}${c.pending_txns ? ` <span class="tag warn" title="有未入账的登记批次">待入账${c.pending_txns}</span>` : ''}</td>
    <td>
      <button class="btn-link" data-act="txn" data-id="${c.id}">登记</button>
      <button class="btn-link" data-act="view" data-id="${c.id}">详情</button>
      <button class="btn-link" data-act="edit" data-id="${c.id}">编辑</button>
      <button class="btn-link danger" data-act="del" data-id="${c.id}">删除</button>
    </td></tr>`).join('');
  $('#view').innerHTML = `
    <div class="kpi-row">
      <div class="kpi accent"><div class="k-label">在管合同</div><div class="k-val">${num(s.cnt)}</div><div class="k-sub">专线 · 数据卡 · 互联网</div></div>
      <div class="kpi"><div class="k-label">合同总金额</div><div class="k-val">${num(Math.round(s.amount_sum))}</div><div class="k-sub">元</div></div>
      <div class="kpi"><div class="k-label">已付款合计</div><div class="k-val">${num(Math.round(s.paid_sum))}</div><div class="k-sub">元</div></div>
      <div class="kpi warn"><div class="k-label">合同剩余金额</div><div class="k-val">${num(Math.round(s.remain_sum))}</div><div class="k-sub">元 · 已付未核销 ${num(Math.round(s.unwritten_sum))} 元</div></div>
    </div>
    <div class="card"><h3>各运营商 · 合同金额（元）</h3>${barList(d.by_operator)}</div>
    <div class="toolbar">
      <input class="search" id="ctQ" placeholder="搜索 项目编号/所属合同/合同名称/项目名称" value="${esc(st.q)}">
      <select id="ctOperator">${optSelect(d.operators, st.operator, '全部运营商')}</select>
      <div class="spacer"></div>
      <details class="action-menu"><summary>更多操作</summary><div class="action-menu-pop"><button id="ctDocImport">导入付款说明</button><button id="ctImport">导入合同明细</button><button id="ctExport">导出 Excel</button></div></details>
      <button class="btn-primary" id="ctAdd">+ 新增合同</button>
    </div>
    <div class="table-wrap">${d.items.length ? `<table>
      <thead><tr><th>项目编号</th><th>所属合同</th><th>运营商</th><th>项目名称</th><th>合同金额</th>
      <th>已付款</th><th>合同剩余</th><th>已核销</th><th>已付未核销</th><th>核销进度</th><th>登记</th><th>操作</th></tr></thead>
      <tbody>${rows}</tbody></table>` : '<div class="empty">暂无合同，请点击「导入合同明细」或「新增合同」</div>'}</div>`;
  $('#ctQ').addEventListener('input', debounce(e => { st.q = e.target.value.trim(); renderContracts(); }, 400));
  $('#ctOperator').addEventListener('change', e => { st.operator = e.target.value; renderContracts(); });
  $('#ctDocImport').addEventListener('click', importPaymentDocModal);
  $('#ctImport').addEventListener('click', importContractsModal);
  $('#ctExport').addEventListener('click', () => downloadFile('/contracts/export'));
  $('#ctAdd').addEventListener('click', () => editContract(null));
  $('#view').querySelectorAll('button[data-act]').forEach(b => b.addEventListener('click', () => {
    const id = +b.dataset.id, item = d.items.find(x => x.id === id), act = b.dataset.act;
    if (act === 'txn') txnModal(item);
    else if (act === 'view') showContractDetail(id);
    else if (act === 'edit') editContract(item);
    else if (act === 'del') delContract(item);
  }));
}

const CT_LABELS = { project_no: '项目编号', contract_key: '所属合同 *', operator: '运营商',
  contract_name: '合同名称', project_name: '项目名称', contract_no: '合同编号(OA)',
  amount: '合同金额(元)', start_period: '起始账期(YYYYMM)', end_period: '截止账期(YYYYMM)',
  reimburse_period: '报销账期(YYYYMM)', prepay_period: '预付账期(YYYYMM)',
  paid_amount: '已付款金额(元)', written_off: '已核销金额(元)' };

function editContract(item) {
  const v = item || {};
  const flds = Object.entries(CT_LABELS).map(([f, lb]) => {
    if (f === 'operator') return `<div class="fld"><label>${lb}</label><select name="operator">${['', '移动', '联通', '电信', '北控数科', '北控大数据'].map(x =>
      `<option value="${x}" ${x === (v.operator || '') ? 'selected' : ''}>${x || '（请选择/可在导入后自动带出）'}</option>`).join('')}</select></div>`;
    const full = (f === 'contract_name' || f === 'project_name') ? ' full' : '';
    return `<div class="fld${full}"><label>${lb}</label><input name="${f}" value="${esc(v[f] == null ? '' : v[f])}"></div>`;
  }).join('');
  const body = `<div class="form-grid">${flds}
    <div class="fld full"><label>备注</label><textarea name="remark">${esc(v.remark || '')}</textarea></div></div>
    <div class="muted" style="margin-top:8px;font-size:12px">「已付款 / 已核销」为累计数：登记核销/付款批次并入账时会自动增减，此处仅用于初始值或人工校正。「已付款-未核销」不需填写，始终按 已付款 − 已核销 自动计算。</div>`;
  openModal(item ? '编辑合同 · ' + (item.contract_key || '') : '新增合同', body, async (form) => {
    if (!form.contract_key) { toast('「所属合同」为必填', 'err'); return false; }
    ['amount', 'paid_amount', 'written_off'].forEach(f => { form[f] = form[f] === '' ? null : Number(form[f]); });
    if (item) await api('/contracts/' + item.id, { method: 'PUT', body: JSON.stringify(form) });
    else await api('/contracts', { method: 'POST', body: JSON.stringify(form) });
    toast('保存成功', 'ok'); renderContracts(); return true;
  });
}

async function delContract(item) {
  if (!confirm(`确认删除合同 ${item.contract_key}（${item.project_name || ''}）？\n其下的报销登记记录将一并删除，操作会留痕。`)) return;
  await api('/contracts/' + item.id, { method: 'DELETE' });
  toast('已删除', 'ok'); renderContracts();
}

function ctTxnTag(t) {
  const m = { 核销: 'blue', 支付: 'ok', 预付: 'warn' };
  return `<span class="tag ${m[t.txn_type] || 'gray'}">${esc(t.txn_type)}</span>`;
}

async function showContractDetail(id) {
  const d = await api('/contracts/' + id);
  const c = d.contract;
  const kv = [['项目编号', c.project_no], ['所属合同', c.contract_key], ['运营商', c.operator],
    ['合同名称', c.contract_name], ['项目名称', c.project_name], ['合同编号', c.contract_no],
    ['合同金额', money2(c.amount) + ' 元'], ['起止账期', `${c.start_period || '-'} ~ ${c.end_period || '-'}`],
    ['报销/预付账期', `${c.reimburse_period || '-'} / ${c.prepay_period || '-'}`],
    ['已付款金额', money2(c.paid_amount) + ' 元'], ['合同剩余金额', money2((c.amount || 0) - (c.paid_amount || 0)) + ' 元'],
    ['已核销金额', money2(c.written_off) + ' 元'], ['已付款-未核销', money2(c.unwritten) + ' 元'],
    ['备注', c.remark || '—']]
    .map(([k, v]) => `<div class="k">${k}</div><div>${esc(v == null ? '-' : v)}</div>`).join('');
  const rows = d.txns.length ? d.txns.map(t => `<tr>
    <td>${ctTxnTag(t)}</td>
    <td>${esc(t.period_text || '')}</td>
    <td class="num-cell"><b>${money2(t.amount)}</b></td>
    <td class="num-cell">${money2(t.invoice_total)}</td>
    <td>${pct(t.progress)} / ${pct(t.cum_progress)}</td>
    <td>${t.applied ? '<span class="tag ok">已入账</span>' : '<span class="tag warn">未入账</span>'}</td>
    <td>${esc((t.created_at || '').slice(0, 10))}${t.source === 'import' ? '<span class="muted">·导入</span>' : ''}</td>
    <td>
      <button class="btn-link" data-tact="texts" data-tid="${t.id}">文本</button>
      <button class="btn-link" data-tact="toggle" data-tid="${t.id}">${t.applied ? '冲销' : '入账'}</button>
      <button class="btn-link danger" data-tact="tdel" data-tid="${t.id}">删除</button>
    </td></tr>`).join('') : '<tr><td colspan="8" class="muted">暂无登记记录，点右上「登记核销/付款」新增</td></tr>';
  const body = `<div class="kv" style="margin-bottom:14px">${kv}</div>
    <div style="display:flex;align-items:center;justify-content:space-between">
      <h3 style="margin:6px 0">核销 / 付款登记记录</h3>
      <button class="btn-primary btn-sm" id="ctdAdd">登记核销/付款</button></div>
    <div class="table-wrap"><table>
      <thead><tr><th>类型</th><th>费用期间</th><th>本次金额</th><th>发票合计</th><th>本次/累计进度</th><th>状态</th><th>登记时间</th><th>操作</th></tr></thead>
      <tbody>${rows}</tbody></table></div>
    <div class="muted" style="margin-top:10px;font-size:12px">「入账」= 将该批次金额计入合同累计数（核销→已核销；预付→已付款；支付→两者）；「冲销」为反向操作。导入的历史批次默认未入账，累计数以导入时表内数字为准。</div>`;
  openModal(`合同 ${esc(c.contract_key)} · ${esc((c.project_name || '').slice(0, 26))}`, body, null, true);
  $('#ctdAdd').addEventListener('click', () => { closeModal(); txnModal(c); });
  $('#modalBody').querySelectorAll('button[data-tact]').forEach(b => b.addEventListener('click', async () => {
    const tid = +b.dataset.tid, t = d.txns.find(x => x.id === tid), act = b.dataset.tact;
    if (act === 'texts') { showTxnTexts(t, c, () => showContractDetail(id)); return; }
    if (act === 'toggle') {
      if (!confirm(t.applied ? `确认把该批次 ${money2(t.amount)} 元从合同累计数中冲销？` : `确认把该批次 ${money2(t.amount)} 元计入合同累计数？`)) return;
      await api(`/contracts/txns/${tid}/toggle-apply`, { method: 'POST' });
      toast(t.applied ? '已冲销' : '已入账', 'ok'); showContractDetail(id); return;
    }
    if (act === 'tdel') {
      if (!confirm(`确认删除该登记记录（${t.txn_type} ${t.period_text || ''} ${money2(t.amount)} 元）？${t.applied ? '\n该批次已入账，删除会同步从累计数中冲销。' : ''}`)) return;
      await api('/contracts/txns/' + tid, { method: 'DELETE' });
      toast('已删除', 'ok'); showContractDetail(id);
    }
  }));
}

/* 登记核销/付款：录入发票 → 自动算合计/进度 → 自动生成OA申请文本 */
function txnModal(c) {
  const body = `
    <div class="muted" style="margin-bottom:10px">合同 <b>${esc(c.contract_key)}</b> · ${esc(c.project_name || '')} · 合同金额 <b>${money2(c.amount)}</b> 元，已付款 ${money2(c.paid_amount)} 元，已核销 ${money2(c.written_off)} 元</div>
    <div class="form-grid">
      <div class="fld"><label>业务类型 *</label><select name="txn_type">${CT_TYPES.map(t => `<option>${t}</option>`).join('')}</select></div>
      <div class="fld"><label>费用期间 *（写入申请文本）</label><input name="period_text" placeholder="如 2026年5月-2026年8月"></div>
      <div class="fld full"><label>发票金额（每行一张，自动合计；预付可不填）</label><textarea name="__invoices" rows="3" placeholder="51458.92&#10;1640.02"></textarea></div>
      <div class="fld"><label>本次金额(元)（留空 = 发票合计）</label><input name="amount" placeholder="自动取发票合计"></div>
      <div class="fld"><label>账单金额(元)（用于金额核对）</label><input name="bill_amount"></div>
      <div class="fld"><label>发票号</label><input name="invoice_no"></div>
      <div class="fld"><label>内部备注</label><input name="note" placeholder="如 2025.10-2026.2报销"></div>
      <div class="fld full"><label style="display:flex;gap:6px;align-items:center"><input type="checkbox" name="__apply" checked style="width:auto">保存后立即计入合同累计数（到账/办结后再入账可去掉勾选）</label></div>
    </div>
    <div class="card" style="margin-top:12px;margin-bottom:0"><h3 style="font-size:13px">自动生成预览</h3><div id="ctPreview" class="muted">填写类型、期间和金额后自动生成申请文本。</div></div>`;
  openModal('登记核销/付款 · ' + (c.contract_key || ''), body, async (form) => {
    const invoices = (form.__invoices || '').split(/[\n,，、;；]+/).map(s => s.trim()).filter(Boolean).map(Number).filter(x => !isNaN(x) && x !== 0);
    const payload = {
      txn_type: form.txn_type, period_text: form.period_text.trim(),
      amount: form.amount === '' ? null : Number(form.amount),
      invoices, bill_amount: form.bill_amount === '' ? null : Number(form.bill_amount),
      invoice_no: form.invoice_no || null, note: form.note || null,
      apply_now: $('#modalBody [name=__apply]').checked,
    };
    if (!payload.period_text) { toast('请填写费用期间', 'err'); return false; }
    if (!payload.amount && !invoices.length) { toast('请填写本次金额或发票金额', 'err'); return false; }
    const r = await api(`/contracts/${c.id}/txns`, { method: 'POST', body: JSON.stringify(payload) });
    toast('登记成功', 'ok');
    renderContracts();
    setTimeout(() => showTxnTexts(r.txn, c), 60);
    return true;
  });
  // 实时预览
  const upd = () => {
    const f = {}; $('#modalBody').querySelectorAll('input,select,textarea').forEach(el => { if (el.name) f[el.name] = el.value; });
    const invoices = (f.__invoices || '').split(/[\n,，、;；]+/).map(s => s.trim()).filter(Boolean).map(Number).filter(x => !isNaN(x) && x !== 0);
    const invTotal = invoices.reduce((a, b) => a + b, 0);
    const amt = f.amount !== '' ? Number(f.amount) : (invoices.length ? invTotal : null);
    if (!f.period_text || !amt || isNaN(amt)) { $('#ctPreview').innerHTML = '<span class="muted">填写类型、期间和金额后自动生成申请文本。</span>'; return; }
    const [v1, v2] = CT_VERBS[f.txn_type] || [f.txn_type, f.txn_type];
    const p = c.amount ? amt / c.amount : null;
    const base = (f.txn_type === '预付') ? (c.paid_amount || 0) : (c.written_off || 0);
    const cum = c.amount ? (base + amt) / c.amount : null;
    const bill = f.bill_amount !== '' ? Number(f.bill_amount) : null;
    const check = (invoices.length && bill != null) ? (Math.abs(invTotal - bill) < 0.01
      ? '<span class="tag ok">发票=账单 ✓</span>'
      : `<span class="tag danger">差额 ${fmtAmt(invTotal - bill)} 元</span>`) : '';
    $('#ctPreview').innerHTML = `
      <div style="margin-bottom:6px">发票 <b>${invoices.length}</b> 张，合计 <b>${money2(invTotal || null) || 0}</b> 元 ${check}
        · 本次进度 <b>${pct(p)}</b> · 累计进度 <b>${pct(cum)}</b> · 附件数量 <b>${invoices.length ? invoices.length + 3 : '-'}</b></div>
      <div class="copy-line"><span class="cl-label">付款条件</span><span class="cl-text">现需要按照合同要求${v1}${esc(f.period_text)}费用，费用为${fmtAmt(amt)}元。</span></div>
      <div class="copy-line"><span class="cl-label">摘要</span><span class="cl-text">${v2}${esc(c.project_name || '')}项目${esc(f.period_text)}费用。</span></div>
      <div class="copy-line"><span class="cl-label">备注</span><span class="cl-text">${esc(c.contract_name || '')}（${esc(c.project_no || '')}）</span></div>
      <div class="copy-line"><span class="cl-label">拨款额计算</span><span class="cl-text">${c.amount ? `${fmtAmt(c.amount)}*${(p * 100).toFixed(1)}%` : '-'}</span></div>`;
  };
  $('#modalBody').querySelectorAll('input,select,textarea').forEach(el => {
    el.addEventListener('input', debounce(upd, 200)); el.addEventListener('change', upd);
  });
}

/* 批次文本查看 + 一键复制（报OA时直接粘贴） */
function showTxnTexts(t, c, onClose) {
  const lines = [['付款条件实际完成情况', t.condition_text], ['摘要', t.summary_text],
    ['备注', t.remark_text], ['本次拨款额计算', t.calc_text],
    ['发票号', t.invoice_no], ['附件数量', t.attach_count == null ? null : String(t.attach_count)]];
  const html = `<div class="muted" style="margin-bottom:8px">
      ${esc(c.contract_key)} · ${ctTxnTag(t)} ${esc(t.period_text || '')} · 本次 <b>${money2(t.amount)}</b> 元
      · 本次进度 ${pct(t.progress)} · 累计进度 ${pct(t.cum_progress)} ${t.applied ? '<span class="tag ok">已入账</span>' : '<span class="tag warn">未入账</span>'}</div>` +
    lines.filter(([, v]) => v).map(([k, v]) => `
      <div class="copy-line"><span class="cl-label">${k}</span><span class="cl-text">${esc(v)}</span>
        <button class="btn-link" data-copy="${esc(v)}">复制</button></div>`).join('') +
    `<div class="copy-line"><span class="cl-label">全部</span><span class="cl-text muted">一次复制以上全部文本</span>
      <button class="btn-link" id="ctCopyAll">复制全部</button></div>`;
  openModal('申请文本 · ' + (t.period_text || ''), html, null, true);
  $('#modalBody').querySelectorAll('button[data-copy]').forEach(b =>
    b.addEventListener('click', () => copyText(b.dataset.copy)));
  $('#ctCopyAll').addEventListener('click', () =>
    copyText(lines.filter(([, v]) => v).map(([k, v]) => `${k}：${v}`).join('\n')));
  if (onClose) $('#modalClose').addEventListener('click', onClose, { once: true });
}

/* 导入《付款说明》docx：识别 项目/类型/期间/金额 → 预览确认 → 登记批次并更新合同进度 */
function importPaymentDocModal() {
  const body = `
    <div class="muted" style="margin-bottom:10px">
      上传报账材料中的《付款说明》Word 文档（.docx），自动识别 <b>项目编号 / 付款类型 / 费用期间 / 付款金额</b>，
      确认后登记为付款批次并更新合同进度，同时生成「摘要」「付款条件实际完成情况」等财务系统填写文本。
    </div>
    <input type="file" id="ctDocFile" accept=".docx">
    <div id="ctDocPreview" style="margin-top:12px"></div>`;
  openModal('导入付款说明', body, null, true);
  const preview = async (contractId) => {
    const f = $('#ctDocFile').files[0];
    if (!f) return;
    $('#ctDocPreview').innerHTML = '<div class="muted">识别中…</div>';
    try {
      const d = await uploadPaymentDoc(f, { dry_run: 1, contract_id: contractId || '' });
      const p = d.parsed;
      const chosen = d.candidates.find(c => c.id === d.chosen_id);
      const warn = d.warnings.length
        ? `<div class="card" style="border-color:var(--warn);margin:8px 0"><b>请注意：</b>${d.warnings.map(esc).join('；')}</div>` : '';
      const candSel = d.candidates.length > 1 ? `
        <div class="fld full" style="margin-top:8px"><label>该项目编号对应多个合同，请确认归属</label>
          <select id="ctDocCand">${d.candidates.map(c =>
            `<option value="${c.id}" ${c.id === d.chosen_id ? 'selected' : ''}>${esc(c.contract_key)} · ${esc(c.operator || '')} · ${esc((c.project_name || '').slice(0, 20))} · ${money2(c.amount)}元</option>`).join('')}</select></div>` : '';
      const kv = [['项目编号', p.project_no], ['项目名称（费用列支）', p.project_name],
        ['付款类型', p.txn_type ? `${p.txn_type}${p.type_word && p.type_word !== p.txn_type ? `（文档措辞：${p.type_word}）` : ''}` : null],
        ['费用期间', p.period_text], ['付款金额', p.amount != null ? money2(p.amount) + ' 元' : null],
        ['文档中合同总价', p.contract_total != null ? money2(p.contract_total) + ' 元' : null],
        ['落款日期', p.doc_date],
        ['匹配合同', chosen ? `${chosen.contract_key} · ${chosen.operator || ''} · 合同金额 ${money2(chosen.amount)} 元` : null]]
        .map(([k, v]) => `<div class="k">${k}</div><div>${v == null ? '<span class="muted">未识别</span>' : esc(v)}</div>`).join('');
      const texts = d.texts ? `
        <div class="card" style="margin:8px 0 0"><h3 style="font-size:13px">将生成的申请文本（确认后随批次保存）</h3>
          <div class="copy-line"><span class="cl-label">付款条件</span><span class="cl-text">${esc(d.texts.condition_text)}</span></div>
          <div class="copy-line"><span class="cl-label">摘要</span><span class="cl-text">${esc(d.texts.summary_text)}</span></div>
          <div class="copy-line"><span class="cl-label">备注</span><span class="cl-text">${esc(d.texts.remark_text)}</span></div>
          <div class="copy-line"><span class="cl-label">拨款额计算</span><span class="cl-text">${esc(d.texts.calc_text || '-')} · 本次进度 ${pct(d.texts.progress)} · 累计进度 ${pct(d.texts.cum_progress)}</span></div>
        </div>` : '';
      const canCommit = chosen && p.txn_type && p.period_text && p.amount != null;
      $('#ctDocPreview').innerHTML = `
        <div class="kv">${kv}</div>${candSel}${warn}${texts}
        <div class="fld full" style="margin-top:10px"><label style="display:flex;gap:6px;align-items:center">
          <input type="checkbox" id="ctDocApply" checked style="width:auto">登记后立即计入合同累计数（更新合同进度）</label></div>
        <button class="btn-primary" id="ctDocConfirm" style="margin-top:8px" ${canCommit ? '' : 'disabled'}>
          ${canCommit ? `确认登记：${esc(chosen.contract_key)} ${esc(p.txn_type)} ${esc(p.period_text)} ${money2(p.amount)}元` : '识别信息不完整，无法登记'}</button>`;
      const sel = $('#ctDocCand');
      if (sel) sel.addEventListener('change', () => preview(+sel.value));
      if (!canCommit) return;
      $('#ctDocConfirm').addEventListener('click', async () => {
        $('#ctDocConfirm').disabled = true; $('#ctDocConfirm').textContent = '登记中…';
        try {
          const r = await uploadPaymentDoc(f, {
            dry_run: 0, contract_id: chosen.id,
            apply_now: $('#ctDocApply').checked ? 1 : 0,
          });
          toast('已登记' + ($('#ctDocApply').checked ? '并更新合同进度' : '（未入账）'), 'ok');
          closeModal(); renderContracts();
          setTimeout(() => showTxnTexts(r.txn, r.contract), 60);
        } catch (e) {
          toast(e.message, 'err');
          $('#ctDocConfirm').disabled = false; $('#ctDocConfirm').textContent = '重试登记';
        }
      });
    } catch (e) {
      $('#ctDocPreview').innerHTML = `<div class="card" style="border-color:var(--danger)"><b style="color:var(--danger)">识别失败：</b>${esc(e.message)}</div>`;
    }
  };
  $('#ctDocFile').addEventListener('change', () => preview());
}

async function uploadPaymentDoc(file, params) {
  const fd = new FormData();
  fd.append('file', file);
  const qs = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => { if (v !== '' && v != null) qs.set(k, v); });
  const res = await fetch('/api/contracts/import-payment-doc?' + qs,
    { method: 'POST', headers: { 'X-Token': State.token }, body: fd });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = data.detail;
    const msg = typeof d === 'string' ? d
      : Array.isArray(d) ? d.map(x => x.msg || JSON.stringify(x)).join('；')
        : '识别失败 ' + res.status;
    throw new Error(msg);
  }
  return data;
}

/* 导入《合同明细》sheet（两步：预览 → 确认） */
function importContractsModal() {
  const body = `
    <div class="muted" style="margin-bottom:10px">
      上传《集团专线&通讯卡台账汇总》xlsx（自动读取其中的 <b>合同明细</b> 页）。<br>
      合同按「所属合同 + 合同编号」更新或新建；每行携带的当前付款批次会存为登记记录（默认<b>未入账</b>，累计数直接采用表内「已付款/已核销」，「已付款-未核销」按两者之差自动计算）。重复导入同一批次会覆盖，该合同下此前已入账的批次会重置为未入账（累计数以表内为准）。
    </div>
    <input type="file" id="ctFile" accept=".xlsx">
    <div id="ctImpPreview" style="margin-top:12px"></div>`;
  openModal('导入合同明细', body, null, true);
  $('#ctFile').addEventListener('change', async () => {
    const f = $('#ctFile').files[0];
    if (!f) return;
    $('#ctImpPreview').innerHTML = '<div class="muted">解析中…</div>';
    try {
      const d = await uploadContracts(f, 1);
      const rows = d.items.map(i => `<tr><td><b>${esc(i.contract_key)}</b></td><td>${esc(i.operator || '')}</td>
        <td title="${esc(i.project_name)}">${esc((i.project_name || '').slice(0, 22))}</td>
        <td class="num-cell">${money2(i.amount)}</td><td>${esc(i.txn || '—')}</td></tr>`).join('');
      $('#ctImpPreview').innerHTML = `
        <div class="muted" style="margin-bottom:8px">解析到 <b>${d.count}</b> 个合同行（跳过 ${d.skipped} 行）：</div>
        <div class="table-wrap" style="max-height:300px"><table>
          <thead><tr><th>所属合同</th><th>运营商</th><th>项目名称</th><th>合同金额</th><th>当前批次</th></tr></thead>
          <tbody>${rows}</tbody></table></div>
        <button class="btn-primary" id="ctImpConfirm" style="margin-top:10px">确认导入 ${d.count} 个合同</button>`;
      $('#ctImpConfirm').addEventListener('click', async () => {
        $('#ctImpConfirm').disabled = true; $('#ctImpConfirm').textContent = '导入中…';
        try {
          const r = await uploadContracts(f, 0);
          toast(`导入完成：新增 ${r.inserted}、更新 ${r.updated}、批次 ${r.txns}`, 'ok');
          closeModal(); renderContracts();
        } catch (e) { toast(e.message, 'err'); $('#ctImpConfirm').disabled = false; $('#ctImpConfirm').textContent = '重试导入'; }
      });
    } catch (e) {
      $('#ctImpPreview').innerHTML = `<div class="card" style="border-color:var(--danger)"><b style="color:var(--danger)">解析失败：</b>${esc(e.message)}</div>`;
    }
  });
}

async function uploadContracts(file, dryRun) {
  const fd = new FormData();
  fd.append('file', file);
  const res = await fetch(`/api/contracts/import?dry_run=${dryRun}`,
    { method: 'POST', headers: { 'X-Token': State.token }, body: fd });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || '导入失败 ' + res.status);
  return data;
}

/* ================= 操作日志 视图 ================= */
const LOG_MODULE = { realname: '实名制卡', iot: '物联网卡', application: '申请单', import: '导入', bills: '账单', contract: '合同费用' };
const LOG_ACTION = { create: '新增', update: '编辑', delete: '删除', submit: '提交',
  approve: '审批通过', reject: '审批拒绝', revoke: '撤销', import: '导入', txn: '付款登记' };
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

/* ---------------- 续建项目预算台账 ---------------- */
function loadErr(e) {
  const msg = esc(e && e.message || '未知错误');
  const hint = /404|未找到|not found/i.test(msg)
    ? '接口不存在，通常是<b>后端服务还是旧版本</b>——请关闭启动窗口后重新双击「启动系统」，让新功能与数据表生效。'
    : '请重试；若持续失败，检查后端启动窗口的报错信息。';
  return `<div class="card" style="border-color:var(--danger)">
    <b style="color:var(--danger)">加载失败：</b>${msg}
    <div class="muted" style="margin-top:6px;font-size:12px">${hint}</div>
    <button class="btn-ghost btn-sm" style="margin-top:10px" onclick="switchView(State.view)">重试</button></div>`;
}
const wan = v => v == null ? '-' : (Number(v) / 10000).toLocaleString('zh-CN',
  { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const mLabel = p => { const s = String(p == null ? '' : p).replace(/\D/g, ''); return s.length >= 6 ? `${+s.slice(4, 6)}月` : (p || '-'); };

async function renderProjects() {
  const st = State.project;
  $('#view').innerHTML = '<div class="empty">加载中…</div>';
  let d;
  try { d = await api('/projects/overview'); }
  catch (e) { $('#view').innerHTML = loadErr(e); return; }
  State.project._d = d;
  const sumZ = d.projects.reduce((a, p) => a + (p.payable || 0), 0);
  const sumW = d.projects.reduce((a, p) => a + (p.W || 0), 0);
  const rowHtml = p => {
    const exp = st.expanded[p.project_no];
    const warnBudget = p.AE != null && p.AE < 0;
    const miss = p.missing_period;
    const detail = exp ? `<tr class="sub-row"><td colspan="9"><div class="table-wrap">
      <table class="sub"><thead><tr><th>所属合同</th><th>运营商</th><th>截止</th><th>预付账期</th><th>报销账期</th>
      <th>月费用O</th><th>剩余月份G</th><th>修正P</th><th>剩余应付</th><th>操作</th></tr></thead>
      <tbody>${p.contracts.map(c => `<tr class="${c.expired ? 'muted' : ''}">
        <td>${esc(c.contract_key)}${c.expired ? ' <span class="tag gray">已到期</span>' : ''}${c.missing_period && !c.expired ? ' <span class="tag warn">缺账期</span>' : ''}</td>
        <td>${esc(c.operator || '')}</td><td>${esc(c.end_period || '-')}</td>
        <td>${esc(c.prepay_period || '-')}</td><td>${esc(c.reimburse_period || '-')}</td>
        <td class="num-cell">${money2(c.O)}</td><td class="num-cell">${c.G == null ? '-' : c.G}</td>
        <td class="num-cell">${money2(c.P)}</td>
        <td class="num-cell"><b>${money2(c.payable)}</b></td>
        <td><button class="btn-link" data-adj="${c.contract_id}" data-p="${c.payment_adjust || 0}">修正</button></td>
      </tr>`).join('')}</tbody></table></div></td></tr>` : '';
    return `<tr>
      <td><button class="btn-link" data-exp="${p.project_no}">${exp ? '▾' : '▸'}</button> ${esc(p.project_no)}</td>
      <td title="${esc(p.project_name)}">${esc((p.project_name || '').slice(0, 26))}${miss ? ' <span class="tag warn" title="有合同缺账期">!</span>' : ''}</td>
      <td class="num-cell">${money2(p.W)}</td>
      <td class="num-cell"><b>${money2(p.payable)}</b>${p.fully_paid ? ' <span class="tag ok">已付清</span>' : ''}</td>
      <td class="num-cell">${p.annual_budget == null ? '<span class="muted">未填</span>' : money2(p.annual_budget)}</td>
      <td class="num-cell">${money2(p.year_paid)}</td>
      <td class="num-cell">${p.AD == null ? '-' : money2(p.AD)}</td>
      <td class="num-cell" style="color:${warnBudget ? 'var(--danger)' : 'inherit'}">${p.AE == null ? '-' : money2(p.AE)}</td>
      <td><button class="btn-link" data-budget="${p.project_no}">编辑预算</button></td>
    </tr>${detail}`;
  };
  $('#view').innerHTML = `
    <div class="kpi-row">
      <div class="kpi accent"><div class="k-label">续建项目数</div><div class="k-val">${num(d.projects.length)}</div></div>
      <div class="kpi"><div class="k-label">月费用合计</div><div class="k-val">${num(Math.round(sumW))}</div><div class="k-sub">元/月</div></div>
      <div class="kpi warn"><div class="k-label">预计剩余付款总额</div><div class="k-val">${num(Math.round(sumZ))}</div><div class="k-sub">元 · 到合同截止</div></div>
    </div>
    <div class="muted" style="margin:2px 0 10px;font-size:12px">
      预计剩余付款总额 = Σ(剩余付款月份 × 月费用 + 修正)，其中<b>剩余付款月份 = 合同截止 − 预付账期</b>；预付账期到达合同截止即为 0（已付清）。月费用来自资产统计；在「合同费用」登记预付/核销后，预付账期自动前移、此处实时重算。金额单位：元。</div>
    <div class="toolbar">
      <div class="spacer"></div>
      <button class="btn-ghost btn-sm" id="pjAssets">导入资产统计</button>
      <button class="btn-ghost btn-sm" id="pjToApply">去月度申报 →</button>
    </div>
    <div class="table-wrap">${d.projects.length ? `<table>
      <thead><tr><th>项目编号</th><th>项目名称</th><th>月费用</th><th>预计剩余付款总额</th>
      <th>年度预算</th><th>年度已付款</th><th>年度预算剩余</th><th>预算差额</th><th>操作</th></tr></thead>
      <tbody>${d.projects.map(rowHtml).join('')}</tbody></table>`
      : '<div class="empty">暂无数据，请先在「合同费用」导入合同明细，并在此「导入资产统计」</div>'}</div>`;
  $('#pjAssets').addEventListener('click', importAssetsModal);
  $('#pjToApply').addEventListener('click', () => switchView('apply'));
  $('#view').querySelectorAll('button[data-exp]').forEach(b => b.addEventListener('click', () => {
    const k = b.dataset.exp; st.expanded[k] = !st.expanded[k]; renderProjects();
  }));
  $('#view').querySelectorAll('button[data-budget]').forEach(b => b.addEventListener('click', () => {
    editProjectBudget(d.projects.find(p => p.project_no === b.dataset.budget));
  }));
  $('#view').querySelectorAll('button[data-adj]').forEach(b => b.addEventListener('click', () => {
    editAdjust(+b.dataset.adj, +b.dataset.p);
  }));
}

function editProjectBudget(p) {
  const body = `<div class="form-grid">
    <div class="fld full"><label>项目名称</label><input name="project_name" value="${esc(p.project_name || '')}"></div>
    <div class="fld"><label>2026申报年度预算(元)</label><input name="annual_budget" value="${p.annual_budget == null ? '' : p.annual_budget}"></div>
    <div class="fld"><label>2026年度已付款(元)</label><input name="year_paid" value="${p.year_paid || 0}"></div>
    <div class="fld full"><label>备注</label><input name="remark" value="${esc(p.remark || '')}"></div>
  </div><div class="muted" style="margin-top:8px;font-size:12px">年度预算、已付款为人工申报值；年度预算剩余 = 年度预算 − 已付款，预算差额 = 年度预算剩余 − 预计剩余付款总额。</div>`;
  openModal('编辑年度预算 · ' + p.project_no, body, async (form) => {
    ['annual_budget', 'year_paid'].forEach(f => { form[f] = form[f] === '' ? null : Number(form[f]); });
    await api('/projects/' + encodeURIComponent(p.project_no), { method: 'PUT', body: JSON.stringify(form) });
    toast('已保存', 'ok'); renderProjects(); return true;
  });
}

function editAdjust(cid, cur) {
  const body = `<div class="fld"><label>付款总额修正 P（元，可为负）</label><input name="payment_adjust" value="${cur || 0}"></div>
    <div class="muted" style="margin-top:8px;font-size:12px">对应 Excel 续建项目 P 列，手工调整。预计剩余付款总额 R = 剩余月份×月费用 + P − 剩余待核销。</div>`;
  openModal('付款总额修正', body, async (form) => {
    await api('/contracts/' + cid + '/adjust', { method: 'PUT', body: JSON.stringify({ payment_adjust: Number(form.payment_adjust || 0) }) });
    toast('已保存', 'ok'); renderProjects(); return true;
  });
}

function importAssetsModal() {
  const body = `<div class="muted" style="margin-bottom:10px">
    上传《集团专线&通讯卡台账汇总》xlsx（自动读取 <b>资产统计</b> 页）。<br>
    月费用 = Σ 数量 ×(实际单价，缺失则基础单价)，按「所属合同 + 类别」汇总。<br>
    <b>整表替换</b>：文件中出现的合同，其旧资产明细会先删除再导入（重复导入不翻倍）。</div>
    <input type="file" id="asFile" accept=".xlsx">
    <div id="asPreview" style="margin-top:12px"></div>`;
  openModal('导入资产统计', body, null, true);
  $('#asFile').addEventListener('change', async () => {
    const f = $('#asFile').files[0]; if (!f) return;
    $('#asPreview').innerHTML = '<div class="muted">解析中…</div>';
    try {
      const d = await uploadAssets(f, 1);
      const rows = d.lines.map(i => `<tr><td>${esc(i.contract_key)}</td><td>${esc(i.category)}</td><td class="num-cell">${money2(i.monthly_fee)}</td></tr>`).join('');
      $('#asPreview').innerHTML = `<div class="muted" style="margin-bottom:8px">解析到 <b>${d.count}</b> 行资产，按合同+类别汇总的月费用：</div>
        <div class="table-wrap" style="max-height:300px"><table><thead><tr><th>所属合同</th><th>类别</th><th>月费用(元)</th></tr></thead><tbody>${rows}</tbody></table></div>
        <button class="btn-primary" id="asConfirm" style="margin-top:10px">确认导入</button>`;
      $('#asConfirm').addEventListener('click', async () => {
        $('#asConfirm').disabled = true; $('#asConfirm').textContent = '导入中…';
        try {
          const r = await uploadAssets(f, 0);
          toast(`导入完成：${r.inserted} 行，覆盖合同 ${r.contracts} 个，新建项目 ${r.new_projects} 个`, 'ok');
          closeModal(); renderProjects();
        } catch (e) { toast(e.message, 'err'); $('#asConfirm').disabled = false; $('#asConfirm').textContent = '重试导入'; }
      });
    } catch (e) {
      $('#asPreview').innerHTML = `<div class="card" style="border-color:var(--danger)"><b style="color:var(--danger)">解析失败：</b>${esc(e.message)}</div>`;
    }
  });
}

async function uploadAssets(file, dryRun) {
  const fd = new FormData(); fd.append('file', file);
  const res = await fetch(`/api/assets/import?dry_run=${dryRun}`, { method: 'POST', headers: { 'X-Token': State.token }, body: fd });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || '导入失败 ' + res.status);
  return data;
}

/* ---------------- 月度申报 ---------------- */
function nextMonthYYYYMM() {
  const n = new Date();
  let y = n.getFullYear(), m = n.getMonth() + 2;   // getMonth 0起：+2=下个月
  if (m > 12) { m -= 12; y++; }
  return `${y}${String(m).padStart(2, '0')}`;
}
const ymText = p => { const s = String(p || '').replace(/\D/g, ''); return s.length >= 6 ? `${+s.slice(0, 4)}年${+s.slice(4, 6)}月` : ''; };
const ymAddMonth = p => { const s = String(p || '').replace(/\D/g, ''); if (s.length < 6) return ''; let y = +s.slice(0, 4), m = +s.slice(4, 6) + 1; if (m > 12) { m = 1; y++; } return `${y}${String(m).padStart(2, '0')}`; };
const ymDiff = (a, b) => { const sa = String(a || '').replace(/\D/g, ''), sb = String(b || '').replace(/\D/g, ''); if (sa.length < 6 || sb.length < 6) return null; return (+sa.slice(0, 4) - +sb.slice(0, 4)) * 12 + (+sa.slice(4, 6) - +sb.slice(4, 6)); };

/* 月度申报页内快捷登记预付/核销：直接对该项目的合同下批次，自动前移账期 */
function applyTxnModal(item) {
  const cs = item.contracts || [];
  if (!cs.length) { toast('该项目没有可登记的合同', 'err'); return; }
  const defFor = c => {
    const from = ymAddMonth(c.prepay_period), to = c.end_period;
    const months = ymDiff(to, c.prepay_period);
    return {
      period: (from && to) ? `${ymText(from)}-${ymText(to)}` : '',
      amount: (months && months > 0) ? Math.round((c.O || 0) * months * 100) / 100 : (c.payable || 0),
    };
  };
  const d0 = defFor(cs[0]);
  const body = `<div class="form-grid">
    ${cs.length > 1
      ? `<div class="fld full"><label>合同</label><select name="cid" id="atCid">${cs.map((c, i) =>
          `<option value="${i}">${esc(c.contract_key)}（${esc(c.operator || '')}，预付至${esc(c.prepay_period || '-')}，截止${esc(c.end_period || '-')}）</option>`).join('')}</select></div>`
      : `<input type="hidden" name="cid" value="0"><div class="fld full"><label>合同</label><div class="muted">${esc(cs[0].contract_key)}（预付至 ${esc(cs[0].prepay_period || '-')}，截止 ${esc(cs[0].end_period || '-')}）</div></div>`}
    <div class="fld"><label>类型</label><select name="txn_type"><option value="预付">预付</option><option value="核销">核销</option><option value="支付">支付</option></select></div>
    <div class="fld"><label>金额(元)</label><input name="amount" id="atAmt" value="${d0.amount}"></div>
    <div class="fld full"><label>费用期间</label><input name="period_text" id="atPeriod" value="${esc(d0.period)}" placeholder="如 2026年6月-2026年8月"></div>
  </div>
  <div class="muted" style="margin-top:8px;font-size:12px">登记后：预付→预付账期前移、核销→报销账期前移（取费用期间末月）。付清后本项目会自动移出月度申报。金额可大于实付。</div>`;
  openModal('登记预付/核销 · ' + item.project_no, body, async (form) => {
    const c = cs[+(form.cid || 0)];
    if (!form.period_text) { toast('请填费用期间', 'err'); return false; }
    if (!form.amount) { toast('请填金额', 'err'); return false; }
    await api('/contracts/' + c.contract_id + '/txns', {
      method: 'POST', body: JSON.stringify({
        txn_type: form.txn_type, period_text: form.period_text,
        amount: Number(form.amount), apply_now: true })
    });
    toast('已登记，账期已更新', 'ok');
    renderApply();
    return true;
  });
  const sel = document.getElementById('atCid');
  if (sel) sel.addEventListener('change', () => {
    const dd = defFor(cs[+sel.value]);
    document.getElementById('atPeriod').value = dd.period;
    document.getElementById('atAmt').value = dd.amount;
  });
}

async function renderApply() {
  const st = State.applyM;
  if (!st.period) st.period = nextMonthYYYYMM();     // 默认预填下个月
  $('#view').innerHTML = '<div class="empty">加载中…</div>';
  let d;
  try { d = await api('/apply/' + st.period); }
  catch (e) { $('#view').innerHTML = loadErr(e); return; }
  // 预付账期已到合同截止 → 剩余应付=0 → 已付清，自动移出本期申报（缺账期的仍保留待处理）
  st._items = d.items.map(x => {
    const active = !!x.saved || !x.fully_paid;
    return { ...x, active,
      amount_wan: active ? (x.amount == null ? '' : +(x.amount / 10000).toFixed(2)) : '' };
  });
  paintApply();
}

/* 从内存中的 st._items 渲染（不请求后端），供「加入」等本地改动后重绘 */
function paintApply() {
  const st = State.applyM;
  const activeIdx = st._items.map((it, i) => i).filter(i => st._items[i].active);
  const paidIdx = st._items.map((it, i) => i).filter(i => !st._items[i].active);
  const rowHtml = i => { const it = st._items[i]; return `<tr>
    <td>${esc(it.project_no)}${it.missing_period ? ' <span class="tag warn" title="有合同缺账期，账期补齐后金额才准">缺账期</span>' : ''}</td>
    <td title="${esc(it.project_name)}">${esc((it.project_name || '').slice(0, 26))}</td>
    <td class="num-cell muted">${wan(it.default_amount)}</td>
    <td><input class="cell-input" style="width:90px;text-align:right" data-amt="${i}" value="${it.amount_wan}"></td>
    <td><input class="cell-input" style="width:80px" data-mon="${i}" value="${esc(it.apply_month || st.period)}"></td>
    <td><input class="cell-input" style="width:100%" data-note="${i}" value="${esc(it.note || '')}" placeholder="备注"></td>
    <td><button class="btn-link" data-txn="${i}">登记预付/核销</button></td>
  </tr>`; };
  const rows = activeIdx.map(rowHtml).join('');
  const paidHtml = paidIdx.length ? `
    <details style="margin-top:14px"><summary class="muted" style="cursor:pointer;font-size:13px">
      已付清 · 本期无需申报（${paidIdx.length}）—— 预付账期已到合同截止；如需仍纳入，点「加入」</summary>
      <div class="table-wrap" style="margin-top:8px"><table>
        <thead><tr><th>项目编号</th><th>项目名称</th><th>预计剩余(万)</th><th></th></tr></thead>
        <tbody>${paidIdx.map(i => { const it = st._items[i]; return `<tr class="muted">
          <td>${esc(it.project_no)}</td><td>${esc((it.project_name || '').slice(0, 28))}</td>
          <td class="num-cell">${wan(it.default_amount)}</td>
          <td><button class="btn-link" data-add="${i}">加入</button></td></tr>`; }).join('')}</tbody></table></div></details>` : '';
  $('#view').innerHTML = `
    <div class="toolbar">
      <label class="muted" style="align-self:center">申报期(YYYYMM)：</label>
      <input class="search" id="apPeriod" style="max-width:120px" value="${esc(st.period)}">
      <span class="muted" style="align-self:center;font-size:12px">默认预填下月</span>
      <div class="spacer"></div>
      <button class="btn-ghost btn-sm" id="apSave">保存</button>
      <button class="btn-primary btn-sm" id="apExport">导出 Excel</button>
    </div>
    <div class="muted" style="margin:2px 0 10px;font-size:12px">金额单位<b>万元</b>。「默认」为预计剩余付款总额(按合同进度自动算)；<b>预付账期到达合同截止即视为已付清，自动移出本期申报</b>。你在「合同费用」里登记预付/核销后，回本页刷新即自动更新。</div>
    <div class="table-wrap"><table>
      <thead><tr><th>项目编号</th><th>项目名称</th><th>默认(万)</th><th>申请金额(万)</th><th>申报月</th><th>备注</th><th>操作</th></tr></thead>
      <tbody>${rows || '<tr><td colspan="7" class="muted" style="text-align:center;padding:16px">本期所有项目均已付清，无需申报</td></tr>'}</tbody></table></div>
    ${paidHtml}`;
  $('#apPeriod').addEventListener('change', e => { st.period = e.target.value.replace(/\D/g, '').slice(0, 6); renderApply(); });
  $('#view').querySelectorAll('input[data-amt]').forEach(inp => inp.addEventListener('input', e => { st._items[+e.target.dataset.amt].amount_wan = e.target.value; }));
  $('#view').querySelectorAll('input[data-mon]').forEach(inp => inp.addEventListener('input', e => { st._items[+e.target.dataset.mon].apply_month = e.target.value; }));
  $('#view').querySelectorAll('input[data-note]').forEach(inp => inp.addEventListener('input', e => { st._items[+e.target.dataset.note].note = e.target.value; }));
  $('#view').querySelectorAll('button[data-add]').forEach(b => b.addEventListener('click', () => {
    const it = st._items[+b.dataset.add];
    it.active = true;
    if (it.amount_wan === '' || it.amount_wan == null) it.amount_wan = +((it.default_amount || 0) / 10000).toFixed(2);
    paintApply();
  }));
  $('#view').querySelectorAll('button[data-txn]').forEach(b => b.addEventListener('click', () => applyTxnModal(st._items[+b.dataset.txn])));
  $('#apSave').addEventListener('click', saveApply);
  $('#apExport').addEventListener('click', async () => { await saveApply(true); downloadFile('/apply/' + st.period + '/export'); });
}

async function saveApply(silent) {
  const st = State.applyM;
  const items = st._items.map(it => ({
    project_no: it.project_no,
    amount: (it.amount_wan === '' || it.amount_wan == null) ? null : Math.round(Number(it.amount_wan) * 10000 * 100) / 100,
    apply_month: (String(it.apply_month || st.period).replace(/\D/g, '').slice(0, 6)) || st.period,
    note: it.note || null,
  }));
  await api('/apply/' + st.period, { method: 'PUT', body: JSON.stringify({ items }) });
  if (!silent) toast('已保存', 'ok');
}

/* 启动：有 token 直接进入，否则显示登录 */
(async function init() {
  if (State.token && State.user) {
    try { await api('/me'); await boot(); }
    catch { logout(); }
  }
})();
