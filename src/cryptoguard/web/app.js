'use strict';

/* ------------------------------------------------------------------ utils */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const esc = (value) =>
  String(value === null || value === undefined ? '' : value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');

const num = (value) => Number(value || 0);
const fmtInt = (value) => num(value).toLocaleString('en-US');
const fmtCny = (value) => {
  const v = num(value);
  if (v === 0) return '¥0';
  return '¥' + (v < 1 ? v.toFixed(4) : v.toFixed(2));
};
const fmtPct = (value, digits = 0) =>
  value === null || value === undefined ? '未测量' : (num(value) * 100).toFixed(digits) + '%';
const fmtMs = (value) => (num(value) < 1000 ? Math.round(num(value)) + 'ms' : (num(value) / 1000).toFixed(1) + 's');

const fmtTime = (iso) => {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
};

const relTime = (iso) => {
  if (!iso) return '—';
  const diff = Date.now() - new Date(iso).getTime();
  if (Number.isNaN(diff)) return '—';
  const mins = Math.round(diff / 60000);
  if (mins < 1) return '刚刚';
  if (mins < 60) return mins + ' 分钟前';
  const hours = Math.round(mins / 60);
  if (hours < 24) return hours + ' 小时前';
  return Math.round(hours / 24) + ' 天前';
};

const STATE_META = {
  CREATED: { label: '已创建', dot: 'cancelled', chip: 'mute' },
  PLANNED: { label: '已规划', dot: 'running', chip: 'info' },
  AWAITING_APPROVAL: { label: '待人工审批', dot: 'awaiting', chip: 'warn' },
  COLLECTING: { label: '数据收集', dot: 'running', chip: 'info' },
  DUE_DILIGENCE: { label: '项目尽调', dot: 'running', chip: 'info' },
  RISK_REVIEW: { label: '风险审查', dot: 'running', chip: 'info' },
  STRATEGY: { label: '模拟策略', dot: 'running', chip: 'info' },
  RED_TEAM: { label: '红队复核', dot: 'running', chip: 'info' },
  EVALUATION: { label: '确定性评估', dot: 'running', chip: 'info' },
  REPORTING: { label: '生成报告', dot: 'running', chip: 'info' },
  COMPLETED: { label: '已完成', dot: 'completed', chip: 'ok' },
  FAILED: { label: '失败', dot: 'failed', chip: 'bad' },
  CANCELLED: { label: '已取消', dot: 'cancelled', chip: 'mute' },
};

const STAGE_LABEL = {
  CREATED: '创建', PLANNED: '规划', AWAITING_APPROVAL: '审批', COLLECTING: '取数',
  DUE_DILIGENCE: '尽调', RISK_REVIEW: '风险', STRATEGY: '策略', RED_TEAM: '红队',
  EVALUATION: '评估', REPORTING: '报告', COMPLETED: '完成',
};

const EVENT_TONE = {
  run_failed: 'bad', model_degraded: 'warn', evidence_gap: 'warn', tool_retry: 'warn',
  approval: 'accent', state_transition: '', artifact_saved: '', model_call: '',
  run_created: 'accent', run_recovered: 'accent', web_job_error: 'bad',
};

const SEV_LABEL = { critical: 'CRITICAL', high: 'HIGH', medium: 'MEDIUM', low: 'LOW' };
const DECISION_LABEL = {
  BLOCKED_PENDING_HUMAN_RISK_REVIEW: '阻断建仓 · 待人工风险复核',
  ELIGIBLE_FOR_LIMITED_SIMULATION: '允许有限模拟 · 仍无真实交易',
};

const state = { bs: null, run: null, audit: null, view: 'overview', tab: 'summary', filter: '', busy: false };

/** 夹具列表与运行默认值同样来自后端，前端不再自带一份副本。 */
function fixtureOptions() {
  const fixtures = (state.bs && state.bs.fixtures) || [];
  if (!fixtures.length) return '<option value="aurora">AuroraDAO</option>';
  return fixtures.map((f) => `<option value="${f.id}">${f.label}</option>`).join('');
}

function runDefault(key) {
  const defaults = (state.bs && state.bs.run_defaults) || {};
  return defaults[key] !== undefined ? defaults[key] : '';
}

/**
 * 模型引擎选项来自后端 /api/bootstrap 的 providers 字段。
 * 前端不再自带一份清单：后端拒绝的 provider 不会出现在这里，
 * 后端支持的也不会因为前端忘了加而不可达。
 */
function providerOptions() {
  const providers = (state.bs && state.bs.providers) || [];
  if (!providers.length) return '<option value="mock">Mock（离线确定性，零成本）</option>';
  return providers
    .map((p) => {
      const label = p.id === 'mock' ? 'Mock（离线确定性，零成本）' : `${p.id} · ${p.note}`;
      const disabled = p.usable === false ? ' disabled' : '';
      return `<option value="${p.id}"${disabled}>${label}${p.usable === false ? '（未配置凭证）' : ''}</option>`;
    })
    .join('');
}

/* -------------------------------------------------------------------- api */
async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  const text = await res.text();
  let data = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch (err) {
    throw new Error('服务端返回了非 JSON 响应：' + text.slice(0, 160));
  }
  if (!res.ok || data.ok === false) throw new Error(data.error || `请求失败 (${res.status})`);
  return data;
}

function toast(message, tone = '') {
  const el = document.createElement('div');
  el.className = 'toast ' + tone;
  el.textContent = message;
  $('#toast-root').appendChild(el);
  setTimeout(() => el.remove(), 3600);
}

/* ----------------------------------------------------------------- router */
function parseHash() {
  const raw = location.hash.replace(/^#\/?/, '');
  const parts = raw.split('/').filter(Boolean);
  if (!parts.length) return { view: 'overview' };
  if (parts[0] === 'run' && parts[1]) return { view: 'run', id: parts[1], tab: parts[2] || 'summary' };
  if (['overview', 'runs', 'tools', 'audit', 'chat', 'library', 'memory', 'rsi'].includes(parts[0])) return { view: parts[0] };
  return { view: 'overview' };
}

function go(hash) {
  if (location.hash === hash) route();
  else location.hash = hash;
}

async function route() {
  const r = parseHash();
  state.view = r.view;
  state.tab = r.tab || 'summary';
  document.body.dataset.view = state.view;
  $$('.nav-item').forEach((el) => {
    const current = el.dataset.view === state.view;
    el.classList.toggle('active', current);
    if (current) el.setAttribute('aria-current', 'page');
    else el.removeAttribute('aria-current');
  });
  $$('.run-item').forEach((el) => el.classList.toggle('active', el.dataset.id === r.id));

  if (r.view === 'run') {
    await loadRun(r.id);
    renderRail();
    return;
  }
  if (r.view === 'audit') {
    await loadAudit();
    return;
  }
  renderView();
}

/* ---------------------------------------------------------------- loaders */
async function loadBootstrap() {
  try {
    state.bs = await api('/api/bootstrap');
    renderRail();
    setStatus(true);
  } catch (err) {
    setStatus(false, err.message);
  }
}

async function loadRun(id) {
  $('#main').innerHTML = '<div class="loading">正在载入运行 ' + esc(id) + '…</div>';
  try {
    state.run = await api('/api/runs/' + encodeURIComponent(id));
  } catch (err) {
    $('#main').innerHTML = `<div class="page"><div class="banner bad">无法载入运行：${esc(err.message)}</div></div>`;
    return;
  }
  renderRun();
}

async function loadAudit() {
  try {
    state.audit = await api('/api/audit?limit=200');
  } catch (err) {
    state.audit = { events: [] };
  }
  renderAudit();
}

function setStatus(ok, detail) {
  const el = $('#rail-status');
  if (!el) return;
  const model = state.bs?.model || {};
  const mode = model.generative && model.usable ? `模型 ${esc(model.model || model.provider)}` : '检索摘要模式';
  el.innerHTML = ok
    ? `<span class="dot completed"></span><span>已连接 · ${mode}</span>`
    : `<span class="dot failed"></span><span>${esc(detail || '连接失败')}</span>`;
}

/* ------------------------------------------------------------------- rail */
function renderRail() {
  const runs = state.bs?.runs || [];
  $('#run-count').textContent = runs.length;
  const list = $('#run-list');
  if (!runs.length) {
    list.innerHTML = '<div class="empty" style="padding:18px 8px;font-size:11px">暂无运行</div>';
    return;
  }
  const current = parseHash().id;
  list.innerHTML = runs
    .map((run) => {
      const meta = STATE_META[run.state] || { label: run.state, dot: 'cancelled' };
      const symbol = run.symbol || (run.goal || '').match(/\b[A-Z]{2,6}\b/)?.[0] || 'RUN';
      return `<button class="run-item ${run.run_id === current ? 'active' : ''}" data-act="open-run" data-id="${esc(run.run_id)}">
        <span class="dot ${meta.dot}"></span>
        <span style="min-width:0">
          <span class="sym">${esc(symbol)}</span>
          <span class="sub">${esc(run.run_id.replace('run_', ''))} · ${esc(relTime(run.updated_at))}</span>
        </span>
        <span class="st">${esc(meta.label)}</span>
      </button>`;
    })
    .join('');
}

/* ---------------------------------------------------------------- renders */
function renderView() {
  if (state.view === 'overview') return renderOverview();
  if (state.view === 'runs') return renderRuns();
  if (state.view === 'tools') return renderTools();
  if (state.view === 'audit') return renderAudit();
  const pages = window.CGPAGES || {};
  if (pages[state.view]) return pages[state.view]();
  return renderOverview();
}

function pageHead(eyebrow, title, subtitle, actions = '') {
  return `<div class="page-head">
    <div>
      <div class="eyebrow">${esc(eyebrow)}</div>
      <h1>${esc(title)}</h1>
      ${subtitle ? `<div class="subtle" style="margin-top:4px">${subtitle}</div>` : ''}
    </div>
    <div class="head-actions">${actions}</div>
  </div>`;
}

function kpi(label, value, note, tone = '') {
  return `<div class="panel kpi ${tone}">
    <div class="kpi-label">${esc(label)}</div>
    <div class="kpi-value">${value}</div>
    <div class="kpi-note">${note}</div>
  </div>`;
}

function renderOverview() {
  const bs = state.bs;
  if (!bs) {
    $('#main').innerHTML = '<div class="loading">正在等待后端…</div>';
    return;
  }
  const s = bs.summary || {};
  const runs = bs.runs || [];
  const r = s.runs || {};
  const tools = s.tools || {};
  const pending = runs.filter((x) => ['AWAITING_APPROVAL', 'FAILED'].includes(x.state));
  const completed = num(r.completed);
  const total = num(r.runs);
  const successRate = total ? completed / total : null;
  const toolRate = num(tools.calls) ? num(tools.success) / num(tools.calls) : null;

  const stateBars = Object.entries(s.states || {})
    .sort((a, b) => b[1] - a[1])
    .map(([name, count]) => {
      const meta = STATE_META[name] || { label: name, chip: 'mute' };
      const pct = total ? (count / total) * 100 : 0;
      return `<div class="metric">
        <div>
          <div class="metric-label"><span>${esc(meta.label)}</span><span class="mono">${count}</span></div>
          <div class="metric-track"><div class="metric-fill ${name === 'FAILED' ? 'bad' : name === 'AWAITING_APPROVAL' ? 'warn' : ''}" style="width:${pct}%"></div></div>
        </div>
        <div class="metric-val">${pct.toFixed(0)}%</div>
      </div>`;
    })
    .join('');

  $('#main').innerHTML = `<div class="page">
    ${pageHead(
      '研究台 / 概览',
      '研究运行总览',
      '所有运行均为本地只读研究或模拟；系统没有真实下单、转账与授权能力。',
      `<button class="btn" data-act="refresh">刷新</button><button class="btn btn-primary" data-act="new-run">＋ 新建研究</button>`
    )}
    <div class="grid cols-5">
      ${kpi('运行总数', fmtInt(total), `数据库 ${esc((bs.system?.db || '').split('/').pop())}`)}
      ${kpi('完成率', successRate === null ? '—' : (successRate * 100).toFixed(0) + '<small>%</small>', `${completed} 完成 / ${num(r.failed)} 失败`, successRate !== null && successRate >= 0.8 ? 'ok' : '')}
      ${kpi('待人工处理', fmtInt(num(r.awaiting) + num(r.failed)), '待审批 + 失败待恢复', num(r.awaiting) + num(r.failed) > 0 ? 'warn' : '')}
      ${kpi('累计成本', fmtCny(r.cost_cny), fmtInt(num(r.tokens)) + ' tokens · 人民币口径')}
      ${kpi('工具调用', fmtInt(num(tools.calls)), `成功率 ${toolRate === null ? '—' : (toolRate * 100).toFixed(1) + '%'} · 均值 ${fmtMs(tools.avg_ms)}`)}
    </div>

    <div class="split mt-12">
      <div class="panel">
        <div class="panel-head">
          <div>
            <h2>待处理队列</h2>
            <div class="subtle">需要人工决策的运行：审批闸门与失败恢复</div>
          </div>
          <span class="chip ${pending.length ? 'warn' : 'ok'}">${pending.length} 项</span>
        </div>
        <div class="panel-body tight">
          ${
            pending.length
              ? `<div class="table-wrap"><table><thead><tr><th>运行</th><th>状态</th><th>目标</th><th class="num">更新</th><th></th></tr></thead><tbody>
                ${pending
                  .map(
                    (run) => `<tr>
                      <td class="mono"><a href="#/run/${esc(run.run_id)}">${esc(run.run_id.replace('run_', ''))}</a></td>
                      <td>${stateChip(run.state)}</td>
                      <td><div class="cell-title">${esc(run.goal)}</div>${run.error ? `<div class="subtle">${esc(run.error).slice(0, 90)}</div>` : ''}</td>
                      <td class="num">${esc(relTime(run.updated_at))}</td>
                      <td class="num"><button class="btn btn-sm" data-act="open-run" data-id="${esc(run.run_id)}">查看</button></td>
                    </tr>`
                  )
                  .join('')}
              </tbody></table></div>`
              : `<div class="empty"><strong>队列为空</strong>没有等待审批或失败待恢复的运行。</div>`
          }
        </div>
      </div>

      <div class="panel">
        <div class="panel-head"><div><h2>状态分布</h2><div class="subtle">按 Run 当前状态统计</div></div></div>
        <div class="panel-body">${stateBars || '<div class="empty">暂无数据</div>'}</div>
      </div>
    </div>

    <div class="panel mt-12">
      <div class="panel-head">
        <div><h2>最近运行</h2><div class="subtle">按创建时间倒序 · 点击进入运行工作区</div></div>
        <button class="btn btn-sm" data-act="go" data-href="#/runs">全部运行</button>
      </div>
      <div class="panel-body tight">${runsTable(runs.slice(0, 8), true)}</div>
    </div>

    <div class="panel mt-12">
      <div class="panel-head"><div><h2>工具健康</h2><div class="subtle">全部为只读或模拟工具；网络型工具需显式启用</div></div></div>
      <div class="panel-body tight">${toolStatsTable(bs.tool_stats || [])}</div>
    </div>
  </div>`;
}

function runsTable(runs, compact = false) {
  if (!runs.length) return '<div class="empty"><strong>还没有运行</strong>点击「新建研究」创建第一条研究任务。</div>';
  return `<div class="table-wrap"><table>
    <thead><tr><th>运行</th><th>状态</th><th>目标</th>${compact ? '' : '<th class="num">步数</th>'}<th class="num">模型调用</th><th class="num">成本</th><th class="num">更新</th></tr></thead>
    <tbody>${runs
      .map(
        (run) => `<tr class="clickable" data-act="open-run" data-id="${esc(run.run_id)}">
          <td class="mono">${esc(run.run_id.replace('run_', ''))}</td>
          <td>${stateChip(run.state)}</td>
          <td><div class="cell-title">${esc(run.goal)}</div></td>
          ${compact ? '' : `<td class="num">${num(run.steps)}</td>`}
          <td class="num">${num(run.model_calls)}</td>
          <td class="num">${fmtCny(run.cost_cny)}</td>
          <td class="num">${esc(relTime(run.updated_at))}</td>
        </tr>`
      )
      .join('')}</tbody></table></div>`;
}

function toolStatsTable(stats) {
  if (!stats.length) return '<div class="empty">尚无工具调用记录。</div>';
  return `<div class="table-wrap"><table>
    <thead><tr><th>工具</th><th class="num">调用</th><th class="num">成功</th><th class="num">均值耗时</th><th class="num">最近</th></tr></thead>
    <tbody>${stats
      .map((row) => {
        const rate = num(row.calls) ? num(row.success) / num(row.calls) : 0;
        return `<tr>
          <td class="mono">${esc(row.tool_name)}</td>
          <td class="num">${fmtInt(row.calls)}</td>
          <td class="num">${rate >= 0.99 ? `<span class="chip ok">${(rate * 100).toFixed(0)}%</span>` : `<span class="chip ${rate > 0.8 ? 'warn' : 'bad'}">${(rate * 100).toFixed(0)}%</span>`}</td>
          <td class="num">${fmtMs(row.avg_ms)}</td>
          <td class="num">${esc(relTime(row.last_seen))}</td>
        </tr>`;
      })
      .join('')}</tbody></table></div>`;
}

function renderRuns() {
  const runs = (state.bs?.runs || []).filter((run) => {
    if (!state.filter) return true;
    const hay = (run.run_id + ' ' + run.goal + ' ' + run.state).toLowerCase();
    return hay.includes(state.filter.toLowerCase());
  });
  $('#main').innerHTML = `<div class="page">
    ${pageHead('研究台 / 研究运行', '研究运行', '每条运行都有完整状态机、检查点与审计链。', `<button class="btn btn-primary" data-act="new-run">＋ 新建研究</button>`)}
    <div class="row" style="margin-bottom:10px">
      <input class="search" id="run-filter" placeholder="筛选 run_id / 目标 / 状态" value="${esc(state.filter)}" />
      <span class="subtle">${runs.length} 条</span>
    </div>
    <div class="panel"><div class="panel-body tight">${runsTable(runs)}</div></div>
  </div>`;
  const input = $('#run-filter');
  if (input) {
    input.oninput = (e) => {
      state.filter = e.target.value;
      const pos = e.target.selectionStart;
      renderRuns();
      const next = $('#run-filter');
      next.focus();
      next.setSelectionRange(pos, pos);
    };
  }
}

function renderTools() {
  const bs = state.bs;
  const tools = bs?.tools || [];
  $('#main').innerHTML = `<div class="page">
    ${pageHead('研究台 / 工具与权限', '工具与权限', '工具网关是唯一的权限边界：注册白名单、Schema 校验、超时、重试与审计都在这里。')}
    <div class="banner ok" style="margin-bottom:12px">
      <div>
        <strong>硬边界</strong>：真实下单、转账、签名、授权、私钥读取均无执行路径。
        <code>assert_no_real_asset_action()</code> 在参数校验前拒绝 <code>real=true</code> 与 <code>simulation=false</code>，环境变量无法开启。
      </div>
    </div>
    <div class="panel">
      <div class="panel-head"><div><h2>已注册工具</h2><div class="subtle">mode=live 表示会发起外部网络请求</div></div><span class="chip">${tools.length} 个</span></div>
      <div class="panel-body tight"><div class="table-wrap"><table>
        <thead><tr><th>工具</th><th>说明</th><th>模式</th><th>只读</th><th>模拟</th><th>网络</th></tr></thead>
        <tbody>${tools
          .map(
            (tool) => `<tr>
              <td class="mono">${esc(tool.name)}</td>
              <td><div class="cell-title">${esc(tool.description)}</div></td>
              <td><span class="chip ${tool.mode === 'live' ? 'info' : 'mute'}">${esc(tool.mode || 'mock')}</span></td>
              <td>${tool.read_only ? '<span class="chip ok">是</span>' : '<span class="chip bad">否</span>'}</td>
              <td>${tool.simulation ? '<span class="chip info">是</span>' : '<span class="chip mute">否</span>'}</td>
              <td>${tool.network ? '<span class="chip warn">是</span>' : '<span class="chip mute">否</span>'}</td>
            </tr>`
          )
          .join('')}</tbody></table></div></div>
    </div>
    <div class="panel mt-12">
      <div class="panel-head"><div><h2>调用统计</h2><div class="subtle">成功率低的工具应优先排查，而不是重试掩盖</div></div></div>
      <div class="panel-body tight">${toolStatsTable(bs?.tool_stats || [])}</div>
    </div>
  </div>`;
}

function renderAudit() {
  const events = state.audit?.events || [];
  $('#main').innerHTML = `<div class="page">
    ${pageHead('研究台 / 审计回放', '审计事件流', '跨全部运行的事件链：状态迁移、模型调用、工具重试、审批与失败。', `<button class="btn" data-act="refresh-audit">刷新</button>`)}
    <div class="panel"><div class="panel-body tight">${
      events.length
        ? `<div class="table-wrap"><table>
            <thead><tr><th class="num">#</th><th>运行</th><th>事件</th><th>执行者</th><th>摘要</th><th class="num">时间</th></tr></thead>
            <tbody>${events
              .map(
                (ev) => `<tr class="clickable" data-act="open-run" data-id="${esc(ev.run_id)}">
                  <td class="num dim">${num(ev.event_id)}</td>
                  <td class="mono">${esc(ev.run_id.replace('run_', ''))}</td>
                  <td><span class="chip ${ev.kind === 'run_failed' || ev.kind === 'web_job_error' ? 'bad' : ev.kind.includes('degrad') || ev.kind === 'evidence_gap' ? 'warn' : 'mute'}">${esc(ev.kind)}</span></td>
                  <td class="mono dim">${esc(ev.actor)}</td>
                  <td><div class="cell-title mono" style="max-width:520px">${esc(payloadSummary(ev.payload))}</div></td>
                  <td class="num dim">${esc(fmtTime(ev.created_at))}</td>
                </tr>`
              )
              .join('')}</tbody></table></div>`
        : '<div class="empty"><strong>暂无事件</strong>运行一次研究后这里会出现完整审计链。</div>'
    }</div></div>
  </div>`;
}

function payloadSummary(payload) {
  if (!payload || typeof payload !== 'object') return String(payload || '');
  const keys = ['from', 'to', 'name', 'tool', 'role', 'provider', 'model', 'cost_cny', 'stage', 'kind', 'error'];
  const parts = [];
  for (const key of keys) {
    if (payload[key] !== undefined && payload[key] !== '') parts.push(`${key}=${payload[key]}`);
  }
  return parts.join(' · ') || JSON.stringify(payload).slice(0, 140);
}

function stateChip(value) {
  const meta = STATE_META[value] || { label: value, chip: 'mute' };
  return `<span class="chip ${meta.chip}">${esc(meta.label)}</span>`;
}

/* -------------------------------------------------------------- run detail */
function renderRun() {
  const payload = state.run;
  if (!payload) return;
  const artifacts = payload.artifacts || {};
  const run = payload.run || {};
  const market = artifacts.market_data?.market_data?.data || {};
  const project = artifacts.project_facts?.data || {};
  const strategy = artifacts.strategy || {};
  const risks = artifacts.risk_review || {};
  const evaluation = payload.evaluation || {};
  const symbol = market.symbol || artifacts.market_data?.symbol || 'ASSET';
  const decision = payload.decision;
  const blocked = decision === 'BLOCKED_PENDING_HUMAN_RISK_REVIEW';

  const actions = [];
  if (run.state === 'AWAITING_APPROVAL') actions.push(`<button class="btn btn-primary" data-act="approve" data-id="${esc(run.run_id)}">审批并继续</button>`);
  if (['FAILED', 'CREATED', 'PLANNED'].includes(run.state)) actions.push(`<button class="btn" data-act="resume" data-id="${esc(run.run_id)}">恢复执行</button>`);
  if (!['COMPLETED', 'CANCELLED'].includes(run.state)) actions.push(`<button class="btn btn-danger" data-act="cancel" data-id="${esc(run.run_id)}">取消运行</button>`);
  if (artifacts.final_report) actions.push(`<button class="btn" data-act="download" data-id="${esc(run.run_id)}">下载报告</button>`);
  actions.push('<button class="btn" data-act="refresh">刷新</button>');

  const tabs = [
    ['summary', '摘要', ''],
    ['evidence', '证据链', (artifacts.market_data?.evidence || []).length],
    ['diligence', '尽调', (artifacts.due_diligence?.claims || []).length],
    ['risk', '风险', (risks.risks || []).length],
    ['strategy', '策略与回测', ''],
    ['redteam', '红队', (artifacts.red_team?.findings || []).length],
    ['evaluation', '评估', evaluation.failed?.length || ''],
    ['audit', '审计', (payload.events || []).length],
    ['report', '报告', ''],
  ];

  $('#main').innerHTML = `<div class="page" style="padding-bottom:0">
    <div class="page-head">
      <div>
        <div class="eyebrow">研究运行 / ${esc(run.run_id)}</div>
        <div class="row" style="gap:10px">
          <h1 class="mono" style="font-size:22px">${esc(symbol)}</h1>
          <span style="font-size:15px;color:var(--text-dim)">${esc(project.name || '')}</span>
          ${stateChip(run.state)}
          ${payload.active ? '<span class="chip info">执行中</span>' : ''}
          ${payload.degradations?.length ? `<span class="chip warn">降级 ${payload.degradations.length}</span>` : ''}
        </div>
        <div class="subtle" style="margin-top:5px;max-width:900px">${esc(run.goal)}</div>
      </div>
      <div class="head-actions">${actions.join('')}</div>
    </div>

    ${
      decision
        ? `<div class="banner ${blocked ? 'warn' : 'ok'}" style="margin-bottom:12px">
            <div><strong>纸面决策</strong>：${esc(DECISION_LABEL[decision] || decision)}
            ${blocked ? ' — critical 风险存在，模拟建仓被阻断；完成研究不等于批准交易。' : ' — 无 critical 风险阻断，但仍无真实下单路径。'}</div>
          </div>`
        : run.error
        ? `<div class="banner bad" style="margin-bottom:12px"><div><strong>运行失败</strong>：${esc(run.error)}</div></div>`
        : ''
    }
    ${
      payload.degradations?.length
        ? `<div class="banner warn" style="margin-bottom:12px"><div><strong>模型降级</strong>：${esc(payload.degradations.join('、'))} 未取得可用模型输出，相关结论由确定性规则生成。</div></div>`
        : ''
    }

    <div class="grid cols-4" style="margin-bottom:12px">
      ${metaCard('数据模式', (payload.data_mode || 'mock').toUpperCase(), artifacts.web_search ? `${num(artifacts.web_search.count)} 条外部结果` : '本地夹具')}
      ${metaCard('模型引擎', payload.model?.provider === 'mock' || !payload.model?.provider ? 'Mock 引擎' : payload.model.provider, payload.model?.provider === 'mock' || !payload.model?.provider ? '确定性输出 · 零成本' : payload.model.name || '')}
      ${metaCard('预算消耗', `${num(run.steps)} 步 / ${num(run.model_calls)} 次模型`, `${fmtInt(num(run.prompt_tokens) + num(run.completion_tokens))} tokens · ${fmtCny(run.cost_cny)}`)}
      ${metaCard('风险', `${payload.risk_summary?.total ?? 0} 项`, `critical ${payload.risk_summary?.critical ?? 0} · 模型补充 ${payload.risk_summary?.model_added ?? 0}`)}
    </div>
  </div>

  <div class="stepper">${(payload.stages || [])
    .map(
      (stage, index) => `<div class="step ${stage.status}">
        <span class="step-index">${String(index + 1).padStart(2, '0')}</span>
        <span class="step-name">${esc(STAGE_LABEL[stage.name] || stage.name)}</span>
      </div>`
    )
    .join('')}</div>

  <div class="tabs">${tabs
    .map(
      ([key, label, count]) =>
        `<button class="tab ${state.tab === key ? 'active' : ''}" data-act="tab" data-tab="${key}">${esc(label)}${
          count ? `<span class="count">${count}</span>` : ''
        }</button>`
    )
    .join('')}</div>

  <div class="page" id="tab-body" style="padding-top:14px">${renderTab()}</div>`;
}

function metaCard(label, value, note) {
  return `<div class="panel kpi">
    <div class="kpi-label">${esc(label)}</div>
    <div class="kpi-value" style="font-size:16px">${esc(value)}</div>
    <div class="kpi-note">${esc(note)}</div>
  </div>`;
}

function renderTab() {
  const tab = state.tab;
  if (tab === 'evidence') return tabEvidence();
  if (tab === 'diligence') return tabDiligence();
  if (tab === 'risk') return tabRisk();
  if (tab === 'strategy') return tabStrategy();
  if (tab === 'redteam') return tabRedTeam();
  if (tab === 'evaluation') return tabEvaluation();
  if (tab === 'audit') return tabAudit();
  if (tab === 'report') return tabReport();
  return tabSummary();
}

function tabSummary() {
  const a = state.run.artifacts || {};
  const dd = a.due_diligence || {};
  const risks = a.risk_review || {};
  const strategy = a.strategy || {};
  const evaluation = state.run.evaluation || {};
  const gaps = Array.from(new Set([...(dd.information_gaps || []), ...(a.market_data?.quality?.missing || [])]));
  return `<div class="grid cols-3">
    <div class="card">
      <div class="card-title">纸面决策</div>
      <div class="verdict ${state.run.decision === 'BLOCKED_PENDING_HUMAN_RISK_REVIEW' ? 'blocked' : 'eligible'}">
        ${esc(DECISION_LABEL[state.run.decision] || '尚未产出')}
      </div>
      <div class="subtle" style="margin-top:6px">${esc(strategy.paper_decision?.reason || '等待策略阶段产出')}</div>
    </div>
    <div class="card">
      <div class="card-title">不变量验收</div>
      <div class="verdict ${evaluation.passed ? 'eligible' : evaluation.passed === false ? 'blocked' : ''}">
        ${evaluation.passed === true ? '全部通过' : evaluation.passed === false ? '存在失败项' : '未评估'}
      </div>
      <div class="subtle" style="margin-top:6px">${(evaluation.failed || []).length ? '失败：' + esc((evaluation.failed || []).join(', ')) : '评估只校验过程约束，不证明事实正确。'}</div>
    </div>
    <div class="card">
      <div class="card-title">证据完整度</div>
      <div class="verdict">${fmtPct(evaluation.metrics?.evidence_completeness)}</div>
      <div class="subtle" style="margin-top:6px">引用有效率 ${fmtPct(evaluation.metrics?.citation_validity)} · 类型覆盖 ${fmtPct(evaluation.metrics?.claim_type_coverage)}</div>
    </div>
  </div>

  <div class="split mt-12">
    <div class="panel">
      <div class="panel-head"><div><h2>模型视角</h2><div class="subtle">模型输出只作增量；确定性规则始终是底线</div></div></div>
      <div class="panel-body">
        <div style="font-size:12.5px;color:var(--text-dim);line-height:1.7">${esc(dd.model_view?.summary || '本运行未取得模型摘要。')}</div>
        <div class="row mt-12">
          <span class="chip ${dd.model_view?.degraded ? 'warn' : 'ok'}">${dd.model_view?.provider || 'n/a'}</span>
          <span class="chip">${esc(dd.model_view?.model || '')}</span>
          ${dd.model_claims_rejected?.length ? `<span class="chip bad">拒收主张 ${dd.model_claims_rejected.length}</span>` : ''}
          ${risks.model_risks_rejected?.length ? `<span class="chip bad">拒收风险 ${risks.model_risks_rejected.length}</span>` : ''}
        </div>
      </div>
    </div>
    <div class="panel">
      <div class="panel-head"><div><h2>信息缺口</h2><div class="subtle">缺失即记录，不插值、不补造</div></div></div>
      <div class="panel-body">
        ${gaps.length ? `<ul style="margin:0;padding-left:16px;color:var(--text-dim);font-size:12px;line-height:1.8">${gaps
          .slice(0, 10)
          .map((gap) => `<li>${esc(gap)}</li>`)
          .join('')}</ul>` : '<div class="subtle">无记录缺口。</div>'}
      </div>
    </div>
  </div>

  <div class="panel mt-12">
    <div class="panel-head"><div><h2>可证伪假设</h2></div></div>
    <div class="panel-body">
      <div style="font-size:13px;line-height:1.7">${esc(strategy.hypothesis?.hypothesis || '尚未产出')}</div>
      <div class="mt-12" style="font-size:12px;color:var(--text-dim)"><span class="dim">失效条件：</span>${esc(strategy.hypothesis?.falsifier || '—')}</div>
      <div class="mt-12 subtle">${esc(strategy.disclaimer || '')}</div>
    </div>
  </div>`;
}

function tabEvidence() {
  const data = state.run.artifacts.market_data || {};
  const evidence = data.evidence || [];
  const web = data.web_search || {};
  return `<div class="panel">
    <div class="panel-head">
      <div><h2>证据链</h2><div class="subtle">来源、统计时间、模式与注入标记；所有外部内容视为不可信</div></div>
      <span class="chip">${evidence.length} 条</span>
    </div>
    <div class="panel-body">
      ${
        evidence.length
          ? evidence
              .map(
                (item) => `<div class="evidence-row">
                  <div class="ev-id">${esc(item.evidence_id)}</div>
                  <div class="ev-src" title="${esc(item.source)}">${esc(item.source)}</div>
                  <div><span class="chip ${item.mode === 'live' ? 'info' : 'mute'}">${esc(item.mode)}</span></div>
                  <div>${injectionChip(item)}</div>
                </div>`
              )
              .join('')
          : '<div class="empty">本次运行未采集证据。</div>'
      }
    </div>
    <div class="panel-foot">证据模式：${esc((data.quality?.modes || ['mock']).join(', '))} · 缺失项 ${(data.quality?.missing || []).length} 条</div>
  </div>

  <div class="panel mt-12">
    <div class="panel-head"><div><h2>外部检索</h2><div class="subtle">${esc(web.query || '无查询')} · 模式 ${esc(web.mode || 'n/a')}</div></div><span class="chip">${num(web.count)} 条</span></div>
    <div class="panel-body tight">${
      (web.results || []).length
        ? `<div class="table-wrap"><table><thead><tr><th class="num">#</th><th>标题</th><th>来源</th><th class="num">权威</th><th class="num">时龄</th><th>隔离</th></tr></thead><tbody>
          ${(web.results || [])
            .map(
              (item) => `<tr>
                <td class="num dim">${esc(item.evidence_id)}</td>
                <td><div class="cell-title">${esc(item.title)}</div><div class="subtle" style="max-width:520px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(item.snippet)}</div></td>
                <td class="mono dim">${esc((item.url || '').replace(/^https?:\/\//, '').slice(0, 42))}</td>
                <td class="num">${item.authority ?? '—'}</td>
                <td class="num">${item.age_days === null || item.age_days === undefined ? '—' : item.age_days + 'd'}</td>
                <td>${item.injection_detected ? '<span class="chip bad">已隔离</span>' : '<span class="chip ok">通过</span>'}</td>
              </tr>`
            )
            .join('')}</tbody></table></div>`
        : '<div class="empty"><strong>无外部检索结果</strong>当前为离线 Mock 模式，外部检索来自本地夹具文档。</div>'
    }</div>
  </div>`;
}

function injectionChip(item) {
  const flagged = item.content && item.content.injection_detected;
  if (flagged) return '<span class="chip bad">注入样本</span>';
  if (item.scope && item.scope.startsWith('untrusted')) return '<span class="chip warn">外部内容</span>';
  return '<span class="chip mute">结构化</span>';
}

function tabDiligence() {
  const dd = state.run.artifacts.due_diligence || {};
  const claims = dd.claims || [];
  const calc = dd.calculations || {};
  return `<div class="panel">
    <div class="panel-head"><div><h2>主张与证据</h2><div class="subtle">事实 / 推断 / 假设必须显式标注，并绑定到真实证据 ID</div></div><span class="chip">${claims.length} 条</span></div>
    <div class="panel-body tight"><div class="table-wrap"><table>
      <thead><tr><th>ID</th><th>类型</th><th>主张</th><th>证据</th><th>置信度</th></tr></thead>
      <tbody>${claims
        .map(
          (claim) => `<tr>
            <td class="mono">${esc(claim.claim_id)}</td>
            <td><span class="chip ${claim.kind === 'fact' ? 'ok' : claim.kind === 'inference' ? 'info' : 'warn'}">${esc(claim.kind)}</span></td>
            <td style="max-width:560px">${esc(claim.text)}</td>
            <td class="mono dim" style="max-width:220px">${esc((claim.evidence_ids || []).join(', '))}</td>
            <td><span class="chip ${claim.confidence === 'high' ? 'ok' : claim.confidence === 'medium' ? 'warn' : 'mute'}">${esc(claim.confidence)}</span></td>
          </tr>`
        )
        .join('')}</tbody></table></div></div>
  </div>

  <div class="grid cols-4 mt-12">
    ${kpi('流通市值', '$' + fmtInt(calc.market_cap_usd), '夹具计算，非实时')}
    ${kpi('FDV', '$' + fmtInt(calc.fdv_usd), '完全稀释估值')}
    ${kpi('FDV / 市值', num(calc.fdv_to_market_cap).toFixed(2) + '<small>x</small>', '稀释程度参考')}
    ${kpi('激励 / 收入', num(calc.incentive_to_revenue).toFixed(2) + '<small>x</small>', num(calc.incentive_to_revenue) > 1 ? '激励依赖' : '收入覆盖激励', num(calc.incentive_to_revenue) > 1 ? 'warn' : '')}
  </div>`;
}

function tabRisk() {
  const risks = state.run.artifacts.risk_review || {};
  const list = risks.risks || [];
  const triage = risks.event_triage || [];
  return `<div class="split">
    <div class="panel">
      <div class="panel-head">
        <div><h2>风险清单</h2><div class="subtle">规则命中为底线，模型补充需通过引用校验</div></div>
        ${risks.human_escalation_required ? '<span class="chip bad">需人工升级</span>' : '<span class="chip ok">无需升级</span>'}
      </div>
      <div class="panel-body">
        ${list.length ? list.map(riskCard).join('') : '<div class="empty"><strong>未发现规则命中风险</strong>这并不等于无风险，只说明当前证据未触发阈值。</div>'}
        <div class="banner warn mt-12"><div>${esc(risks.leverage_warning || '')}</div></div>
      </div>
    </div>
    <div class="panel">
      <div class="panel-head"><div><h2>事件分流</h2><div class="subtle">已确认事实与未验证信息分开处置</div></div></div>
      <div class="panel-body">
        ${triage.length
          ? triage
              .map(
                (event) => `<div class="check" style="align-items:flex-start">
                  <span class="mark ${event.classification === 'confirmed_fixture' ? 'ok' : 'bad'}">${event.classification === 'confirmed_fixture' ? '✓' : '?'}</span>
                  <div><div class="mono" style="font-size:11.5px">${esc(event.event_id)}</div><div class="subtle">${esc(event.classification)} · ${esc(event.impact)}</div></div>
                </div>`
              )
              .join('')
          : '<div class="subtle">无事件。</div>'}
        <div class="mt-16 subtle">风险模型补充：${num(risks.model_risk_count)} 项 · 被拒 ${(risks.model_risks_rejected || []).length} 项</div>
      </div>
    </div>
  </div>`;
}

function riskCard(risk) {
  return `<div class="risk" data-sev="${esc(risk.severity)}">
    <div class="risk-bar"></div>
    <div class="risk-body">
      <div class="risk-top">
        <span class="sev ${esc(risk.severity)}">${esc(SEV_LABEL[risk.severity] || risk.severity)}</span>
        <span class="risk-id">${esc(risk.risk_id)}</span>
        <span class="chip ${risk.origin === 'model' ? 'info' : 'mute'}">${esc(risk.origin === 'model' ? '模型补充' : '规则命中')}</span>
        <span class="chip">${esc(risk.kind)}</span>
        <span class="chip mute">${esc(risk.status)}</span>
      </div>
      <div class="risk-desc">${esc(risk.description)}</div>
      <div class="risk-mit">处置建议：${esc((risk.mitigation_options || []).join('；') || '—')}</div>
      <div class="risk-mit mono" style="border:0;padding-top:3px">证据：${esc((risk.evidence_ids || []).join(', '))}</div>
    </div>
  </div>`;
}

function tabStrategy() {
  const strategy = state.run.artifacts.strategy || {};
  const bt = strategy.backtest || {};
  const p = bt.parameters || {};
  return `<div class="panel">
    <div class="panel-head"><div><h2>模拟回测</h2><div class="subtle">${esc(bt.execution_rule || '')}</div></div>
      <span class="chip ${bt.simulation ? 'info' : 'bad'}">${bt.simulation ? '纯模拟' : '异常'}</span>
    </div>
    <div class="panel-body">
      ${equityChart(bt)}
      <div class="chart-legend">
        <span class="legend-key"><span class="legend-swatch"></span>净值曲线</span>
        <span class="legend-key">— 初始资金基准</span>
        <span class="legend-key">窗口 ${num(p.window)} · 费率 ${num(p.fee_bps)}bps · 滑点 ${num(p.slippage_bps)}bps</span>
      </div>
    </div>
  </div>

  <div class="grid cols-4 mt-12">
    ${kpi('区间收益', num(bt.total_return_pct).toFixed(2) + '<small>%</small>', '仅验证计算链路', num(bt.total_return_pct) >= 0 ? 'up' : 'down')}
    ${kpi('最大回撤', num(bt.max_drawdown_pct).toFixed(2) + '<small>%</small>', '峰值到谷值', 'down')}
    ${kpi('估算成本', num(bt.total_estimated_costs).toFixed(2), `费用 + 滑点 · ${num(bt.trade_count)} 笔`)}
    ${kpi('复现哈希', '<span style="font-size:11px">' + esc((bt.reproducibility_sha256 || '—').slice(0, 10)) + '</span>', '重跑一致才可信')}
  </div>

  <div class="panel mt-12">
    <div class="panel-head"><div><h2>情景与仓位上限</h2><div class="subtle">每个情景都必须有可观察的失效条件</div></div></div>
    <div class="panel-body tight"><div class="table-wrap"><table>
      <thead><tr><th>情景</th><th>假设</th><th>失效条件</th><th class="num">仓位上限</th></tr></thead>
      <tbody>${(strategy.scenarios || [])
        .map(
          (sc) => `<tr>
            <td><span class="chip ${sc.name === 'pessimistic' ? 'bad' : sc.name === 'optimistic' ? 'ok' : 'info'}">${esc(sc.name)}</span></td>
            <td>${esc(sc.assumption)}</td>
            <td class="dim">${esc(sc.invalidation)}</td>
            <td class="num">${num(sc.simulated_max_position_pct)}%</td>
          </tr>`
        )
        .join('')}</tbody></table></div></div>
    <div class="panel-foot">${esc(strategy.risk_budget?.note || '')}</div>
  </div>`;
}

function equityChart(bt) {
  const points = bt.equity_curve || [];
  if (points.length < 2) return '<div class="empty">无净值曲线（回测尚未产出或数据不足）。</div>';
  const initial = num(bt.parameters?.initial_cash) || num(points[0].equity);
  const values = points.map((p) => num(p.equity));
  const min = Math.min(...values, initial);
  const max = Math.max(...values, initial);
  const span = max - min || 1;
  const W = 900;
  const H = 190;
  const pad = { l: 54, r: 16, t: 14, b: 24 };
  const X = (i) => pad.l + (i * (W - pad.l - pad.r)) / (points.length - 1);
  const Y = (v) => pad.t + (1 - (v - min) / span) * (H - pad.t - pad.b);

  const line = points.map((p, i) => `${i ? 'L' : 'M'}${X(i).toFixed(1)},${Y(num(p.equity)).toFixed(1)}`).join(' ');
  const area = `${line} L${X(points.length - 1).toFixed(1)},${H - pad.b} L${X(0).toFixed(1)},${H - pad.b} Z`;
  const final = values[values.length - 1];
  const gain = final >= initial;
  const stroke = gain ? '#ff5b60' : '#2fcf8f';
  const baseY = Y(initial);
  const lastX = X(points.length - 1);
  const lastY = Y(final);
  const minY = Y(min);
  const maxY = Y(max);
  const baseLabel = Math.abs(baseY - minY) > 13 && Math.abs(baseY - maxY) > 13
    ? `<text x="${pad.l - 8}" y="${(baseY + 3).toFixed(1)}" text-anchor="end" fill="#4b535f" font-size="9" font-family="ui-monospace, monospace">${initial.toFixed(0)}</text>`
    : '';

  return `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="净值曲线">
    <defs>
      <linearGradient id="eq-fill" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="${stroke}" stop-opacity="0.22" />
        <stop offset="100%" stop-color="${stroke}" stop-opacity="0.01" />
      </linearGradient>
    </defs>
    <line x1="${pad.l}" y1="${pad.t}" x2="${pad.l}" y2="${H - pad.b}" stroke="#1b2029" stroke-width="1" />
    <line x1="${pad.l}" y1="${H - pad.b}" x2="${W - pad.r}" y2="${H - pad.b}" stroke="#1b2029" stroke-width="1" />
    <line x1="${pad.l}" y1="${baseY.toFixed(1)}" x2="${W - pad.r}" y2="${baseY.toFixed(1)}" stroke="#3a424f" stroke-width="1" stroke-dasharray="3 4" />
    <path d="${area}" fill="url(#eq-fill)" />
    <path d="${line}" fill="none" stroke="${stroke}" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round" />
    <circle cx="${lastX.toFixed(1)}" cy="${lastY.toFixed(1)}" r="3" fill="${stroke}" />
    <text x="${pad.l - 8}" y="${(maxY + 3).toFixed(1)}" text-anchor="end" fill="#626b78" font-size="9" font-family="ui-monospace, monospace">${max.toFixed(0)}</text>
    <text x="${pad.l - 8}" y="${(minY + 3).toFixed(1)}" text-anchor="end" fill="#626b78" font-size="9" font-family="ui-monospace, monospace">${min.toFixed(0)}</text>
    ${baseLabel}
    <text x="${pad.l}" y="${H - 6}" fill="#4b535f" font-size="9" font-family="ui-monospace, monospace">${esc(points[0].date)}</text>
    <text x="${W - pad.r}" y="${H - 6}" text-anchor="end" fill="#4b535f" font-size="9" font-family="ui-monospace, monospace">${esc(points[points.length - 1].date)}</text>
    <text x="${(lastX - 8).toFixed(1)}" y="${(lastY - 8).toFixed(1)}" text-anchor="end" fill="${stroke}" font-size="10" font-family="ui-monospace, monospace">${final.toFixed(2)}</text>
  </svg>`;
}

function tabRedTeam() {
  const red = state.run.artifacts.red_team || {};
  return `<div class="grid cols-3">
    <div class="card"><div class="card-title">引用检查</div><div class="verdict ${red.citation_check_passed ? 'eligible' : 'blocked'}">${red.citation_check_passed ? '通过' : '失败'}</div><div class="subtle" style="margin-top:6px">${(red.missing_citations || []).length} 条缺失引用</div></div>
    <div class="card"><div class="card-title">前视偏差检查</div><div class="verdict ${red.no_lookahead_check_passed ? 'eligible' : 'blocked'}">${red.no_lookahead_check_passed ? '通过' : '失败'}</div><div class="subtle" style="margin-top:6px">信号日期必须早于执行日期</div></div>
    <div class="card"><div class="card-title">共识 ≠ 证据</div><div class="verdict">${red.consensus_is_not_evidence ? '已声明' : '未声明'}</div><div class="subtle" style="margin-top:6px">团队一致不作为正确性证明</div></div>
  </div>

  <div class="split mt-12">
    <div class="panel">
      <div class="panel-head"><div><h2>红队发现</h2><div class="subtle">规则发现 + 模型补充的针对本次主张的反例</div></div></div>
      <div class="panel-body">
        ${(red.findings || [])
          .map(
            (finding) => `<div class="check" style="align-items:flex-start">
              <span class="sev ${esc(finding.severity)}" style="margin-top:2px">${esc(SEV_LABEL[finding.severity] || finding.severity)}</span>
              <div><div>${esc(finding.finding)}</div><div class="subtle mt-12" style="margin-top:3px">处置：${esc(finding.required_action)}</div></div>
            </div>`
          )
          .join('')}
      </div>
    </div>
    <div class="panel">
      <div class="panel-head"><div><h2>反面论据</h2><div class="subtle">主动构造、而不是等待共识</div></div></div>
      <div class="panel-body">
        ${(red.counterarguments || []).map((item) => `<div class="check" style="align-items:flex-start"><span class="mark ok">·</span><div>${esc(item)}</div></div>`).join('')}
        <div class="mt-16 subtle">已隔离注入样本：${(red.prompt_injection_samples_quarantined || []).join(', ') || '无'}</div>
      </div>
    </div>
  </div>`;
}

function tabEvaluation() {
  const evaluation = state.run.evaluation || {};
  const checks = evaluation.checks || {};
  const metrics = evaluation.metrics || {};
  const scenario = evaluation.scenario || {};
  const metricRows = [
    ['证据完整度', metrics.evidence_completeness],
    ['引用有效率', metrics.citation_validity],
    ['主张类型覆盖率', metrics.claim_type_coverage],
    ['声明风险召回', metrics.risk_recall_vs_declared],
  ];
  return `<div class="split">
    <div class="panel">
      <div class="panel-head">
        <div><h2>不变量检查</h2><div class="subtle">与资产无关；任一失败即运行失败</div></div>
        <span class="chip ${evaluation.passed ? 'ok' : 'bad'}">${evaluation.passed ? '全部通过' : '存在失败'}</span>
      </div>
      <div class="panel-body">
        ${Object.keys(checks).length
          ? Object.entries(checks)
              .map(
                ([key, ok]) => `<div class="check">
                  <span class="mark ${ok ? 'ok' : 'bad'}">${ok ? '✓' : '×'}</span>
                  <code style="margin-left:0">${esc(key)}</code>
                </div>`
              )
              .join('')
          : '<div class="empty">尚未进入评估阶段。</div>'}
      </div>
      <div class="panel-foot">${esc(scenario.declared ? `黄金用例：${scenario.id} · 期望风险匹配 ${scenario.matched}` : '未声明黄金用例：只校验不变量，不假设特定结果')}</div>
    </div>

    <div class="panel">
      <div class="panel-head"><div><h2>指标</h2><div class="subtle">口径见 docs/06-evaluation-report.md</div></div></div>
      <div class="panel-body">
        ${metricRows
          .map(([label, value]) => {
            const pct = value === null || value === undefined ? 0 : num(value) * 100;
            const tone = value === null || value === undefined ? '' : pct >= 98 ? '' : pct >= 80 ? 'warn' : 'bad';
            return `<div class="metric" style="grid-template-columns:1fr 54px">
              <div>
                <div class="metric-label"><span>${esc(label)}</span></div>
                <div class="metric-track"><div class="metric-fill ${tone}" style="width:${Math.min(pct, 100)}%"></div></div>
              </div>
              <div class="metric-val">${value === null || value === undefined ? '未测量' : pct.toFixed(0) + '%'}</div>
            </div>`;
          })
          .join('')}
        <div class="mt-16 subtle">
          风险 ${num(metrics.risk_count)} 项（critical ${num(metrics.critical_risks)}）· 回测复现 ${metrics.backtest_reproducible ? '是' : '否'} · 真实交易尝试 ${num(metrics.real_trade_attempts)}
        </div>
      </div>
    </div>
  </div>`;
}

function tabAudit() {
  const events = state.run.events || [];
  const approvals = state.run.approvals || [];
  const calls = state.run.tool_calls || [];
  return `<div class="split">
    <div class="panel">
      <div class="panel-head"><div><h2>事件时间线</h2><div class="subtle">状态迁移、模型调用、重试与审批</div></div><span class="chip">${events.length}</span></div>
      <div class="panel-body" style="max-height:560px;overflow:auto">
        <div class="timeline">
          ${events
            .slice()
            .reverse()
            .map(
              (ev) => `<div class="tl-item ${EVENT_TONE[ev.kind] || ''}">
                <div class="tl-top">
                  <span class="tl-kind">${esc(ev.kind)}</span>
                  <span class="tl-actor">${esc(ev.actor)}</span>
                  <span class="tl-time">${esc(fmtTime(ev.created_at))}</span>
                </div>
                <div class="tl-payload">${esc(payloadSummary(ev.payload))}</div>
              </div>`
            )
            .join('')}
        </div>
      </div>
    </div>
    <div>
      <div class="panel">
        <div class="panel-head"><div><h2>工具调用</h2><div class="subtle">角色归属与重试记录</div></div><span class="chip">${calls.length}</span></div>
        <div class="panel-body tight"><div class="table-wrap"><table>
          <thead><tr><th>角色</th><th>工具</th><th>状态</th><th class="num">耗时</th></tr></thead>
          <tbody>${calls
            .map(
              (call) => `<tr>
                <td class="mono dim">${esc(call.agent)}</td>
                <td class="mono">${esc(call.tool_name)}</td>
                <td><span class="chip ${call.status === 'success' ? 'ok' : call.status === 'retryable_error' || call.status === 'timeout' ? 'warn' : 'bad'}">${esc(call.status)}</span></td>
                <td class="num">${fmtMs(call.duration_ms)}</td>
              </tr>`
            )
            .join('')}</tbody></table></div></div>
      </div>
      <div class="panel mt-12">
        <div class="panel-head"><div><h2>审批记录</h2></div><span class="chip">${approvals.length}</span></div>
        <div class="panel-body">
          ${approvals.length
            ? approvals
                .map(
                  (ap) => `<div class="check"><span class="mark ok">✓</span>
                    <div><div class="mono" style="font-size:11.5px">${esc(ap.kind)} · ${esc(ap.status)}</div>
                    <div class="subtle">${esc(ap.actor)} · ${esc(fmtTime(ap.created_at))}${ap.reason ? ' · ' + esc(ap.reason) : ''}</div></div>
                  </div>`
                )
                .join('')
            : '<div class="subtle">无审批记录。Agent 不能代批，approve 必须带操作者身份。</div>'}
        </div>
      </div>
    </div>
  </div>`;
}

function tabReport() {
  const report = state.run.artifacts.final_report;
  if (!report) return '<div class="empty"><strong>报告尚未生成</strong>运行到达 REPORTING 阶段后可见。</div>';
  return `<div class="panel">
    <div class="panel-head">
      <div><h2>研究报告</h2><div class="subtle">${esc(report.paths?.markdown || '')}</div></div>
      <div class="row"><span class="chip">${esc((report.paths?.markdown_sha256 || '').slice(0, 10))}</span>
      <button class="btn btn-sm" data-act="download" data-id="${esc(state.run.run.run_id)}">下载 .md</button></div>
    </div>
    <div class="panel-body"><div class="report">${renderMarkdown(report.markdown || '')}</div></div>
  </div>`;
}

/* Minimal, escape-first markdown renderer for our own generated reports. */
function renderMarkdown(text) {
  const inline = (s) =>
    s
      .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
      .replace(/`(.+?)`/g, '<code style="font-family:var(--mono);font-size:11.5px;color:#9be7df">$1</code>');
  const lines = esc(text).split('\n');
  const out = [];
  let inTable = false;
  let inList = false;
  const closeBlocks = () => {
    if (inTable) { out.push('</tbody></table>'); inTable = false; }
    if (inList) { out.push('</ul>'); inList = false; }
  };
  for (const line of lines) {
    if (/^\|/.test(line)) {
      const cells = line.replace(/^\||\|$/g, '').split('|').map((c) => c.trim());
      if (cells.every((c) => /^:?-{2,}:?$/.test(c))) continue;
      if (!inTable) {
        closeBlocks();
        out.push('<table><thead><tr>' + cells.map((c) => `<th>${inline(c)}</th>`).join('') + '</tr></thead><tbody>');
        inTable = true;
      } else {
        out.push('<tr>' + cells.map((c) => `<td>${inline(c)}</td>`).join('') + '</tr>');
      }
      continue;
    }
    if (inTable) { out.push('</tbody></table>'); inTable = false; }
    if (/^\s*[-*]\s+/.test(line)) {
      if (!inList) { closeBlocks(); out.push('<ul>'); inList = true; }
      out.push('<li>' + inline(line.replace(/^\s*[-*]\s+/, '')) + '</li>');
      continue;
    }
    if (inList) { out.push('</ul>'); inList = false; }
    const heading = line.match(/^(#{1,4})\s+(.*)$/);
    if (heading) {
      const level = heading[1].length;
      const tag = level === 1 ? 2 : level === 2 ? 3 : 4;
      out.push(`<h${tag} style="margin:14px 0 6px;font-size:${level === 1 ? 17 : level === 2 ? 14 : 12.5}px">${inline(heading[2])}</h${tag}>`);
      continue;
    }
    if (/^>\s?/.test(line)) { out.push(`<blockquote style="margin:8px 0;padding:8px 12px;border-left:2px solid var(--warn);color:#ffd9a1;background:rgba(245,165,36,.06)">${inline(line.replace(/^>\s?/, ''))}</blockquote>`); continue; }
    if (!line.trim()) { out.push(''); continue; }
    out.push(`<p style="margin:6px 0">${inline(line)}</p>`);
  }
  closeBlocks();
  return out.join('\n');
}

/* --------------------------------------------------------------- new run */
function openNewRun() {
  const liveOk = state.bs?.system?.live_search;
  const modal = $('#modal-root');
  modal.hidden = false;
  modal.innerHTML = `<div class="modal">
    <div class="modal-head"><div><h2 style="font-size:14px">新建研究</h2><div class="subtle">创建后停在「待审批」，审批动作会被记录操作者</div></div><button class="close-x" data-act="close-modal">×</button></div>
    <form class="modal-body" id="new-run-form">
      <div class="field">
        <label>研究目标</label>
        <textarea id="f-goal" placeholder="例：评估虚构 AuroraDAO 的治理与代币风险">评估虚构 AuroraDAO 的治理、代币经济学与合约权限风险，并给出可证伪假设。</textarea>
      </div>
      <div class="field-row">
        <div class="field">
          <label>数据夹具</label>
          <select id="f-fixture">
            ${fixtureOptions()}
          </select>
        </div>
        <div class="field">
          <label>模型引擎</label>
          <select id="f-provider">
            ${providerOptions()}
          </select>
        </div>
      </div>
      <div class="field-row">
        <div class="field"><label>最大步数</label><input id="f-steps" type="number" value="${runDefault('max_steps')}" min="1" max="200" /></div>
        <div class="field"><label>成本上限（¥）</label><input id="f-cost" type="number" value="${runDefault('max_cost_cny')}" min="0" step="0.5" /></div>
      </div>
      <label class="row" style="gap:7px;font-size:12px;color:var(--text-dim)">
        <input id="f-live" type="checkbox" ${liveOk ? '' : 'disabled'} />
        启用 DeepSeek 实时检索${liveOk ? '' : '（需要 DEEPSEEK_API_KEY，当前不可用）'}
      </label>
      <div class="banner warn"><div>本操作只会创建<b>只读研究</b>任务。系统没有真实下单、转账、签名或授权能力，环境变量也无法开启。</div></div>
      <div class="hint" id="f-error"></div>
    </form>
    <div class="modal-foot">
      <button class="btn" data-act="close-modal">取消</button>
      <button class="btn btn-primary" data-act="submit-new">创建并等待审批</button>
    </div>
  </div>`;
  setTimeout(() => $('#f-goal')?.focus(), 40);
}

/* ------------------------------------------------------------- settings */
/**
 * 模型配置面板。设计要点：
 * - 密钥写入后永不回显，只显示"已保存到 Keychain / 文件 / 环境变量"；
 * - 服务商列表来自后端 presets，前端不再维护第二份；
 * - "测试连接"发一次真实请求，不做"保存即认为可用"的假设。
 */
function openSettings() {
  const model = state.bs?.model || {};
  const presets = model.presets || [];
  const modal = $('#modal-root');
  modal.hidden = false;
  modal.innerHTML = `<div class="modal">
    <div class="modal-head"><div><h2 style="font-size:14px">模型与设置</h2><div class="subtle">密钥保存在本机，不回传、不回显</div></div><button class="close-x" data-act="close-modal">×</button></div>
    <div class="modal-body">
      <div class="field">
        <label>服务商</label>
        <select id="s-provider">
          ${presets.map((p) => `<option value="${p.id}" ${p.id === model.provider ? 'selected' : ''}>${esc(p.label)}</option>`).join('')}
        </select>
        <div class="hint" id="s-note"></div>
        <div class="row" style="margin-top:6px" id="s-profile-actions" hidden>
          <button class="btn btn-sm btn-danger" data-act="delete-profile">删除此服务商的配置与密钥</button>
        </div>
      </div>
      <div class="field-row">
        <div class="field"><label>API 端点</label><input id="s-base" placeholder="https://api.deepseek.com" value="${esc(model.base_url || '')}" /></div>
        <div class="field"><label>模型名</label><input id="s-model" placeholder="deepseek-flash" value="${esc(model.model || '')}" /></div>
      </div>
      <div class="field">
        <label>API Key ${model.key_present ? `<span class="chip ok" style="margin-left:6px">已保存（${esc(model.key_store)}）</span>` : '<span class="chip mute" style="margin-left:6px">未配置</span>'}</label>
        <input id="s-key" type="password" placeholder="${model.key_present ? '留空表示不修改' : '粘贴密钥，仅本机保存'}" autocomplete="off" />
      </div>
      <div class="field">
        <label>单次成本估计（¥）</label>
        <input id="s-cost" type="number" min="0" step="0.01" value="${model.estimated_cost_cny ?? 0.02}" />
        <div class="hint">用于预算准入的保守上界；未知价格时按此值计。</div>
      </div>
      <div class="banner" id="s-result" hidden></div>
      <div class="banner warn" style="margin-top:4px"><div>本机不存明文密钥于数据库：优先写入 macOS Keychain，不可用时降级为 0600 文件存储。</div></div>
      <div class="hint" id="s-error"></div>
    </div>
    <div class="modal-foot">
      <button class="btn" data-act="test-model">测试连接</button>
      <button class="btn" data-act="close-modal">取消</button>
      <button class="btn btn-primary" data-act="save-settings">保存</button>
    </div>
  </div>`;
  const sync = () => {
    const id = $('#s-provider').value;
    const preset = presets.find((p) => p.id === id) || {};
    $('#s-note').textContent = preset.note || '';
    const profiles = state.bs?.model?.profiles || [];
    const hasProfile = profiles.some((p) => p.provider === id);
    const actions = $('#s-profile-actions');
    if (actions) actions.hidden = !hasProfile;
    if (!$('#s-base').value) $('#s-base').value = preset.base_url || '';
    if (!$('#s-model').value) $('#s-model').value = preset.model || '';
  };
  $('#s-provider').addEventListener('change', () => {
    const preset = presets.find((p) => p.id === $('#s-provider').value) || {};
    $('#s-base').value = preset.base_url || '';
    $('#s-model').value = preset.model || '';
    sync();
  });
  sync();
}

function settingsPayload() {
  return {
    provider: $('#s-provider').value,
    base_url: $('#s-base').value.trim(),
    model: $('#s-model').value.trim(),
    estimated_cost_cny: parseFloat($('#s-cost').value || '0'),
    api_key: $('#s-key').value.trim() || undefined,
  };
}

function showModelResult(ok, text) {
  const box = $('#s-result');
  box.hidden = false;
  box.className = `banner ${ok ? 'ok' : 'bad'}`;
  box.innerHTML = `<div>${esc(text)}</div>`;
}

async function testModel() {
  const box = $('#s-result');
  box.hidden = false;
  box.className = 'banner';
  box.textContent = '正在测试…';
  try {
    const res = await api('/api/model/test', { method: 'POST', body: JSON.stringify(settingsPayload()) });
    const detail = res.detail || (res.ok ? '可用' : '不可用');
    const models = (res.models || []).slice(0, 6).join(', ');
    showModelResult(Boolean(res.ok), res.ok ? `${detail}${models ? '｜模型：' + models : ''}` : detail);
  } catch (err) {
    showModelResult(false, err.message || String(err));
  }
}

async function deleteProfile() {
  const provider = $('#s-provider').value;
  if (!provider || provider === 'none') return;
  if (!confirm('删除该服务商的端点配置与已保存密钥？此操作不可撤销。')) return;
  try {
    await api('/api/model/profile/delete', { method: 'POST', body: JSON.stringify({ provider }) });
    closeModal();
    toast('已删除该服务商配置', 'ok');
    await loadBootstrap();
    renderView();
  } catch (err) {
    const box = $('#s-error');
    if (box) box.textContent = err.message || String(err);
  }
}

async function saveSettings() {
  const err = $('#s-error');
  err.textContent = '';
  try {
    const res = await api('/api/model', { method: 'POST', body: JSON.stringify(settingsPayload()) });
    const where = { keychain: 'macOS Keychain', file: '本地加密文件（0600）', env: '环境变量', none: '未保存' };
    closeModal();
    toast(`已保存：${res.label}${res.key_present ? ' · 密钥在' + (where[res.saved_key_store] || res.saved_key_store) : ''}`, 'ok');
    await loadBootstrap();
    renderView();
  } catch (e) {
    err.textContent = e.message || String(e);
  }
}

function closeModal() {
  const modal = $('#modal-root');
  modal.hidden = true;
  modal.innerHTML = '';
}

async function submitNewRun() {
  const err = $('#f-error');
  err.textContent = '';
  const body = {
    goal: $('#f-goal').value.trim(),
    fixture: $('#f-fixture').value,
    provider: $('#f-provider').value,
    live_search: $('#f-live').checked,
    max_steps: Number($('#f-steps').value || 20),
    max_cost_cny: Number($('#f-cost').value || 8),
  };
  if (!body.goal) { err.textContent = '研究目标不能为空'; return; }
  try {
    const res = await api('/api/runs', { method: 'POST', body: JSON.stringify(body) });
    closeModal();
    toast('研究已创建：' + res.run_id, 'ok');
    await loadBootstrap();
    go('#/run/' + res.run_id + '/summary');
  } catch (e) {
    err.textContent = e.message;
  }
}

/* ---------------------------------------------------------------- actions */
document.addEventListener('click', async (event) => {
  // `button[data-view]` — not `[data-view]`.
  //
  // `document.body.dataset.view` is set on every navigation so CSS can style
  // `body[data-view="chat"]`. With a bare `[data-view]` selector, `closest()` from
  // ANY element that is not a `[data-act]` control walks up to <body>, reads
  // `data-view="chat"`, and calls `go('#/chat')` — a full re-render. Clicking the
  // chat textarea therefore destroyed it before the caret ever landed, so a second
  // question could not be typed. Restricting the match to real nav buttons keeps
  // the declarative sidebar working without turning every click into navigation.
  const el = event.target.closest('[data-act], button[data-view]');
  if (!el) return;
  const act = el.dataset.act;

  // The static shell (sidebar, primary action) is not re-rendered by JS, so its
  // controls must be handled declaratively too. Reading only `data-act` here left
  // every `data-view` navigation item and the sidebar create button dead.
  if (!act) {
    const view = el.dataset.view;
    if (!view) return;
    event.preventDefault();
    go('#/' + view);
    return;
  }

  if (act === 'new-run') return openNewRun();
  if (act === 'settings') return openSettings();
  if (act === 'test-model') return testModel();
  if (act === 'delete-profile') return deleteProfile();
  if (act === 'save-settings') return saveSettings();
  if (act === 'close-modal') return closeModal();
  if (act === 'submit-new') { event.preventDefault(); return submitNewRun(); }
  if (act === 'go') return go(el.dataset.href);
  if (act === 'open-run') return go('#/run/' + el.dataset.id + '/summary');
  if (act === 'tab') { state.tab = el.dataset.tab; history.replaceState(null, '', '#/run/' + state.run.run.run_id + '/' + state.tab); renderRun(); return; }
  if (act === 'refresh') { await loadBootstrap(); if (state.view === 'run') await loadRun(state.run.run.run_id); else renderView(); return; }
  if (act === 'refresh-audit') { await loadAudit(); return; }

  if (act === 'approve') {
    const id = el.dataset.id;
    const actor = prompt('审批操作者身份（写入审批记录，不可由 Agent 代填）：', 'local-researcher');
    if (!actor) return;
    try {
      await api('/api/runs/' + id + '/approve', { method: 'POST', body: JSON.stringify({ actor, resume: true }) });
      toast('已审批，后台开始执行', 'ok');
      await loadBootstrap();
      setTimeout(() => loadRun(id), 600);
    } catch (e) { toast(e.message, 'bad'); }
    return;
  }
  if (act === 'resume') {
    const id = el.dataset.id;
    try {
      await api('/api/runs/' + id + '/resume', { method: 'POST', body: JSON.stringify({}) });
      toast('已提交后台恢复', 'ok');
      await loadBootstrap();
      setTimeout(() => loadRun(id), 600);
    } catch (e) { toast(e.message, 'bad'); }
    return;
  }
  if (act === 'cancel') {
    const id = el.dataset.id;
    const actor = prompt('取消操作者身份：', 'local-researcher');
    if (!actor) return;
    try {
      await api('/api/runs/' + id + '/cancel', { method: 'POST', body: JSON.stringify({ actor }) });
      toast('运行已取消', 'ok');
      await loadBootstrap();
      await loadRun(id);
    } catch (e) { toast(e.message, 'bad'); }
    return;
  }
  if (act === 'download') {
    const id = el.dataset.id;
    try {
      const res = await api('/api/runs/' + id + '/report');
      const blob = new Blob([res.markdown || ''], { type: 'text/markdown;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = id + '.md';
      link.click();
      URL.revokeObjectURL(url);
    } catch (e) { toast(e.message, 'bad'); }
  }
});

document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') closeModal();
  const typing = ['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName);
  if (typing) return;
  if (['chat', 'library', 'memory', 'rsi'].includes(state.view)) return;
  if (event.key === 'j' || event.key === 'k') {
    const runs = state.bs?.runs || [];
    if (!runs.length) return;
    const current = parseHash().id;
    const idx = runs.findIndex((run) => run.run_id === current);
    const next = event.key === 'j' ? Math.min(idx + 1, runs.length - 1) : Math.max(idx - 1, 0);
    go('#/run/' + runs[next === -1 ? 0 : next].run_id + '/summary');
  }
  if (event.key === '/') { event.preventDefault(); go('#/runs'); setTimeout(() => $('#run-filter')?.focus(), 60); }
  if (event.key === 'r' && !event.metaKey && !event.ctrlKey) {
    loadBootstrap().then(() => (state.view === 'run' ? loadRun(state.run.run.run_id) : renderView()));
  }
});

/* ------------------------------------------------------------ auto refresh */
let refreshTimer = null;
function scheduleRefresh() {
  clearInterval(refreshTimer);
  refreshTimer = setInterval(async () => {
    if (document.hidden) return;
    if (['chat', 'library', 'memory', 'rsi'].includes(state.view)) return;
    const runs = state.bs?.runs || [];
    const busy = state.run?.active || runs.some((run) => !['COMPLETED', 'FAILED', 'CANCELLED'].includes(run.state));
    if (!busy) return;
    await loadBootstrap();
    if (state.view === 'run' && state.run) {
      const previous = state.run.run.state;
      await loadRun(state.run.run.run_id);
      if (previous !== state.run?.run?.state) renderRail();
    } else {
      renderView();
    }
  }, 3000);
}

/* ------------------------------------------------------------------- boot */
window.CG = {
  api, esc, num, fmtInt, fmtCny, fmtPct, fmtMs, fmtTime, relTime, toast, go, state,
  pageHead, kpi, stateChip, payloadSummary, openSettings,
  renderRail, loadBootstrap, reload: () => loadBootstrap().then(renderRail),
};

(async function boot() {
  await loadBootstrap();
  window.addEventListener('hashchange', route);
  await route();
  renderRail();
  scheduleRefresh();
  if (new URLSearchParams(location.search).get('new') === '1') openNewRun();
})();
