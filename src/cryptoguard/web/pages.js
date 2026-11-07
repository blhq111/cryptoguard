'use strict';

/* Chat / Library / Memory / RSI pages.
   Registered on window.CGPAGES and mounted by app.js's router. Kept in a separate
   file so the run-console code stays reviewable. */

(function () {
  const CG = window.CG;
  const { api, esc, num, fmtInt, fmtCny, fmtTime, relTime, toast, go } = CG;

  const chat = { sessions: [], sessionId: null, thread: null, mode: 'extractive', web: false, showRetrieval: false, sending: false };
  let libraryQuery = '';
  let libraryResults = null;
  let rsiData = null;

  const $ = (sel, root = document) => root.querySelector(sel);
  const main = () => document.getElementById('main');

  function page(html) {
    main().innerHTML = html;
  }

  function modelOptionsHtml() {
    const model = (CG.state.bs && CG.state.bs.model) || {};
    const profiles = model.profiles || [];
    const current = model.provider || 'none';
    const parts = [`<option value="none" ${current === 'none' ? 'selected' : ''}>不启用模型（检索摘要）</option>`];
    for (const p of profiles) {
      // A profile without a key would switch to something unusable; label it
      // instead of hiding it, so the user knows why it is not selectable.
      const label = `${p.label} · ${p.model || '默认模型'}${p.key_present ? '' : '（缺 Key）'}`;
      parts.push(`<option value="${esc(p.provider)}" ${current === p.provider ? 'selected' : ''}>${esc(label)}</option>`);
    }
    parts.push('<option value="__manage__">管理模型…</option>');
    return parts.join('');
  }

  function modelChipLabel() {
    const model = (CG.state && CG.state.bs && CG.state.bs.model) || {};
    if (model.generative && model.usable) return `${model.model || model.provider} · 生成式`;
    return '检索摘要模式';
  }

  function fail(err) {
    page(`<div class="page"><div class="banner bad">${esc(err.message || String(err))}</div></div>`);
  }

  const MODE_LABEL = { llm: '模型生成', extractive: '检索摘要', refusal: '无依据', smalltalk: '直接回复', unknown: '—' };
  const MODE_CHIP = { llm: 'info', extractive: 'warn', refusal: 'mute', smalltalk: 'info', unknown: 'mute' };
  const KIND_LABEL = { preference: '偏好', constraint: '约束', decision: '决策', fact: '事实' };
  const STATUS_LABEL = { confirmed: '已确认', inferred: '待确认', archived: '已归档' };
  const OP_LABEL = {
    'retrieval.top_k': '召回条数',
    'retrieval.min_rel': '相对分阈',
    'retrieval.min_coverage': '覆盖门槛',
    'retrieval.diversity': '去重强度',
    'retrieval.ticker_boost': '资产加权',
    'answer.snippet_chars': '片段长度',
  };

  /* --------------------------------------------------------------- markup */
  function renderContent(text) {
    return esc(text || '')
      .replace(/\n/g, '<br>')
      .replace(/\[([SW]\d+)\]/g, '<span class="cite-ref">$1</span>');
  }

  function citationsHtml(citations) {
    if (!citations || !citations.length) return '';
    return `<details class="cites" open><summary>引用来源 ${citations.length} 条</summary>
      ${citations
        .map(
          (cite) => `<div class="cite">
            <span class="cite-id">${esc(cite.id)}</span>
            <span class="cite-title">${esc(cite.title)}</span>
            <span class="chip ${cite.kind === 'web' ? 'warn' : 'mute'}">${cite.kind === 'web' ? '网页' : '知识库'}</span>
            <div class="cite-src mono">${esc(cite.source || '')}</div>
            <div class="cite-quote">${esc((cite.quote || '').slice(0, 320))}</div>
          </div>`
        )
        .join('')}
    </details>`;
  }

  function retrievalHtml(meta) {
    const rows = meta.retrieval || [];
    if (!rows.length) return '';
    return `<details class="retrieval"><summary>检索片段 ${rows.length} 条（调试视图）</summary>
      ${rows
        .map(
          (row) => `<div class="evidence-row">
            <div class="ev-id">${esc(row.id)}</div>
            <div class="ev-src" title="${esc(row.title)}">${esc(row.title)}</div>
            <div><span class="chip mute">${row.score === null || row.score === undefined ? '—' : Number(row.score).toFixed(2)}</span></div>
            <div><span class="chip ${row.kind === 'web' ? 'warn' : 'mute'}">${esc(row.kind)}</span></div>
          </div>`
        )
        .join('')}
    </details>`;
  }

  function messageHtml(message) {
    const isUser = message.role === 'user';
    const meta = message.meta || {};
    const mode = meta.mode || 'unknown';
    return `<article class="msg ${isUser ? 'user' : 'assistant'}">
      <div class="msg-head">
        <span class="msg-role">${isUser ? '你' : '助手'}</span>
        ${isUser ? '' : `<span class="chip ${MODE_CHIP[mode] || 'mute'}">${MODE_LABEL[mode] || mode}</span>`}
        ${meta.ungrounded ? '<span class="chip bad">无引用支撑</span>' : ''}
        ${meta.degraded ? '<span class="chip warn">模型降级</span>' : ''}
        ${meta.memory_used && meta.memory_used.length ? `<span class="chip info">记忆 ${meta.memory_used.length}</span>` : ''}
        <span class="msg-time">${esc(fmtTime(message.created_at))}</span>
      </div>
      <div class="msg-body">${renderContent(message.content)}</div>
      ${isUser ? '' : citationsHtml(message.citations)}
      ${!isUser && chat.showRetrieval ? retrievalHtml(meta) : ''}
      ${
        isUser
          ? ''
          : `<div class="msg-foot">
              <button class="icon-btn ${message.feedback === 'up' ? 'active' : ''}" data-act="cg-feedback" data-id="${esc(message.message_id)}" data-signal="up" title="有帮助">▲</button>
              <button class="icon-btn ${message.feedback === 'down' ? 'active' : ''}" data-act="cg-feedback" data-id="${esc(message.message_id)}" data-signal="down" title="没帮助">▼</button>
              <span class="mono dim">${meta.latency_ms ? Math.round(meta.latency_ms) + 'ms' : ''}</span>
              <span class="mono dim">${meta.cost_cny ? fmtCny(meta.cost_cny) : ''}</span>
              ${meta.dropped_citations && meta.dropped_citations.length ? `<span class="chip bad">丢弃无效引用 ${meta.dropped_citations.length}</span>` : ''}
              ${meta.web_note ? `<span class="chip warn">${esc(meta.web_note)}</span>` : ''}
            </div>`
      }
    </article>`;
  }

  function sessionListHtml() {
    if (!chat.sessions.length) return '<div class="empty" style="padding:16px 8px;font-size:11px">暂无会话</div>';
    return chat.sessions
      .map(
        (session) => `<button class="session-item ${session.session_id === chat.sessionId ? 'active' : ''}" data-act="cg-open-session" data-id="${esc(session.session_id)}">
          <span class="session-title">${esc(session.title || '新会话')}</span>
          <span class="session-sub mono">${session.message_count} 条 · ${esc(relTime(session.updated_at))}</span>
        </button>`
      )
      .join('');
  }

  /* ----------------------------------------------------------------- chat */
  function renderChat() {
    page('<div class="loading">载入对话…</div>');
    bootstrapChat().catch(fail);
  }

  async function bootstrapChat() {
    const data = await api('/api/chat/sessions');
    chat.sessions = data.sessions || [];
    chat.mode = data.mode;
    if (!chat.sessions.length) {
      const created = await api('/api/chat/sessions', { method: 'POST', body: JSON.stringify({ title: '新会话' }) });
      chat.sessions = [created.session];
    }
    const target = chat.sessionId && chat.sessions.some((s) => s.session_id === chat.sessionId) ? chat.sessionId : chat.sessions[0].session_id;
    await openSession(target);
  }

  async function openSession(sessionId) {
    chat.sessionId = sessionId;
    const data = await api('/api/chat/sessions/' + encodeURIComponent(sessionId));
    chat.thread = data.messages || [];
    paintChat();
  }

  function paintChat() {
    const extractive = chat.mode === 'extractive';
    page(`<div class="chat-shell">
      <aside class="chat-side">
        <button class="btn btn-primary btn-block" data-act="cg-new-session">＋ 新会话</button>
        <div class="session-list" id="session-list">${sessionListHtml()}</div>
        <div class="chat-side-foot">
          <div class="rail-note">资料库 ${num(CG.state.bs?.library?.documents)} 篇 · 记忆 ${num(CG.state.bs?.memory?.total)} 条</div>
          <button class="btn btn-sm btn-block" data-act="cg-nav" data-view="library">管理资料库</button>
        </div>
      </aside>

      <section class="chat-panel">
        <header class="chat-head">
          <div>
            <div class="eyebrow">对话 / ${esc(chat.sessionId || '')}</div>
            <div class="row" style="gap:8px">
              <h1 style="font-size:16px">知识库问答</h1>
              <select class="chip ${extractive ? 'warn' : 'info'}" id="chat-model" title="切换模型">
                ${modelOptionsHtml()}
              </select>
              ${chat.web ? '<span class="chip ok">联网检索开启</span>' : ''}
            </div>
          </div>
          <div class="head-actions">
            <button class="btn btn-sm" data-act="cg-extract-memory" ${extractive ? 'disabled' : ''}>提取记忆</button>
            <button class="btn btn-sm btn-danger" data-act="cg-delete-session">删除会话</button>
          </div>
        </header>

        ${
          extractive
            ? `<div class="banner" style="margin:0 16px 8px;display:flex;gap:10px;align-items:center;justify-content:space-between">
                 <div><strong>检索摘要模式</strong>：回答直接引用知识库原文，不做归纳。配置模型后可获得生成式回答。</div>
                 <button class="btn btn-sm" data-act="settings" style="flex:0 0 auto">配置模型</button>
               </div>`
            : ''
        }

        <div class="chat-thread" id="chat-thread">
          ${chat.thread.length ? chat.thread.map(messageHtml).join('') : emptyThreadHtml()}
        </div>

        <div class="chat-composer">
          <textarea id="chat-input" rows="2" placeholder="就资料库中的内容提问。Enter 发送，Shift+Enter 换行。"></textarea>
          <div class="composer-row">
            <label class="check-inline"><input type="checkbox" id="chat-web" ${CG.state.bs?.system?.live_search ? '' : 'disabled'} ${chat.web ? 'checked' : ''} /> 联网检索</label>
            <label class="check-inline"><input type="checkbox" id="chat-retrieval" ${chat.showRetrieval ? 'checked' : ''} /> 显示检索片段</label>
            <span class="right subtle" id="chat-hint"></span>
            <button class="btn btn-primary" data-act="cg-send" id="chat-send">发送</button>
          </div>
        </div>
      </section>
    </div>`);

    const input = $('#chat-input');
    input.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' && !event.shiftKey) {
        event.preventDefault();
        sendMessage();
      }
    });
    $('#chat-web').addEventListener('change', (event) => {
      chat.web = event.target.checked;
      paintChat();
    });
    const modelSelect = $('#chat-model');
    if (modelSelect) {
      modelSelect.addEventListener('change', async (event) => {
        const value = event.target.value;
        if (value === '__manage__') {
          modelSelect.value = (CG.state.bs?.model?.provider) || 'none';
          if (CG.openSettings) CG.openSettings();
          return;
        }
        try {
          await api('/api/model/switch', { method: 'POST', body: JSON.stringify({ provider: value }) });
          await CG.loadBootstrap();
          toast(value === 'none' ? '已切换到检索摘要模式' : '已切换模型', 'ok');
        } catch (err) {
          toast(err.message, 'bad');
        }
        paintChat();
      });
    }
    $('#chat-retrieval').addEventListener('change', (event) => {
      chat.showRetrieval = event.target.checked;
      paintChat();
    });
    const thread = $('#chat-thread');
    thread.scrollTop = thread.scrollHeight;
    if (!chat.thread.length) input.focus();
  }

  function emptyThreadHtml() {
    const docs = num(CG.state.bs?.library?.documents);
    return `<div class="empty" style="margin:auto">
      <strong>${docs ? '就资料库内容提问' : '资料库还是空的'}</strong>
      ${docs ? '例如：AUR 下一次解锁占流通量多少；Helios Labs 的多签和时间锁如何设置。' : '先到「资料库」导入文档或载入示例资料，再来提问。'}
      ${docs ? '' : '<div style="margin-top:10px"><button class="btn btn-sm" data-act="cg-nav" data-view="library">前往资料库</button></div>'}
    </div>`;
  }

  async function sendMessage() {
    if (chat.sending) return;
    const input = $('#chat-input');
    const text = (input?.value || '').trim();
    if (!text) return;
    chat.sending = true;
    const hint = $('#chat-hint');
    if (hint) hint.textContent = '检索中…';
    input.value = '';
    // optimistic echo
    chat.thread.push({ message_id: 'tmp', role: 'user', content: text, citations: [], meta: {}, created_at: new Date().toISOString() });
    paintChat();
    try {
      const result = await api('/api/chat/sessions/' + encodeURIComponent(chat.sessionId) + '/messages', {
        method: 'POST',
        body: JSON.stringify({ text, use_web: chat.web }),
      });
      chat.thread = chat.thread.filter((item) => item.message_id !== 'tmp');
      chat.thread.push({ message_id: result.user_message_id, role: 'user', content: text, citations: [], meta: {}, created_at: new Date().toISOString() });
      chat.thread.push(result.message);
      if (result.memory_written) toast('已写入记忆：' + result.memory_written.text.slice(0, 40), 'ok');
      if (result.mode === 'refusal') toast('知识库依据不足，已拒答而非猜测', '');
      const sessions = await api('/api/chat/sessions');
      chat.sessions = sessions.sessions || chat.sessions;
      CG.renderRail();
    } catch (err) {
      chat.thread = chat.thread.filter((item) => item.message_id !== 'tmp');
      toast(err.message, 'bad');
    } finally {
      chat.sending = false;
      paintChat();
    }
  }

  /* -------------------------------------------------------------- library */
  function renderLibrary() {
    page('<div class="loading">载入资料库…</div>');
    loadLibrary().catch(fail);
  }

  async function loadLibrary() {
    const data = await api('/api/library' + (libraryQuery ? '?q=' + encodeURIComponent(libraryQuery) : ''));
    paintLibrary(data);
  }

  function paintLibrary(data) {
    const stats = data.stats || {};
    const documents = data.documents || [];
    const params = data.params || {};
    page(`<div class="page">
      ${CG.pageHead('资料库 / RAG 语料', '本地知识库',
        `BM25 词法检索（中文 bigram）· 当前参数 top_k=${params.top_k ?? '—'} · 覆盖率门槛 ${params.min_coverage ?? '—'} · 资产加权 ${params.ticker_boost ?? '—'}`,
        `<button class="btn" data-act="cg-seed">载入示例资料</button><button class="btn" data-act="cg-add-run">从研究报告导入</button><button class="btn" data-act="cg-add-url">从 URL 导入</button><button class="btn btn-primary" data-act="cg-add-text">＋ 添加文本</button>`)}

      <div class="grid cols-4" style="margin-bottom:12px">
        ${CG.kpi('文档', fmtInt(stats.documents), '已入库并参与检索')}
        ${CG.kpi('切块', fmtInt(stats.chunks), '按句切分，带重叠')}
        ${CG.kpi('字符', fmtInt(stats.chars), '原文总长度')}
        ${CG.kpi('检索上限', '1 万块', '超过需外部倒排索引')}
      </div>

      <div class="panel">
        <div class="panel-head">
          <div><h2>检索测试</h2><div class="subtle">这里看到的就是问答实际使用的检索结果</div></div>
          <div class="row">
            <input class="search" id="lib-q" placeholder="检索词，如：解锁 流通量" value="${esc(libraryQuery)}" />
            <button class="btn btn-sm" data-act="cg-search">检索</button>
          </div>
        </div>
        <div class="panel-body tight" id="lib-results">${libraryResultsHtml()}</div>
      </div>

      <div class="panel mt-12">
        <div class="panel-head"><div><h2>文档列表</h2><div class="subtle">删除后立即从索引移除</div></div><span class="chip">${documents.length}</span></div>
        <div class="panel-body tight">${documentsTable(documents)}</div>
      </div>
    </div>`);

    const input = $('#lib-q');
    input.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        doLibrarySearch();
      }
    });
  }

  function libraryResultsHtml() {
    if (!libraryResults) return '<div class="empty">输入检索词测试召回质量</div>';
    if (!libraryResults.length) return '<div class="empty"><strong>无命中</strong>这通常意味着该问题应被拒答，而不是硬凑答案。</div>';
    return `<div class="table-wrap"><table>
      <thead><tr><th>文档</th><th>片段</th><th class="num">得分</th><th>来源</th></tr></thead>
      <tbody>${libraryResults
        .map(
          (row) => `<tr>
            <td class="mono">${esc(row.doc_id)}</td>
            <td style="max-width:620px">${esc(row.snippet)}</td>
            <td class="num">${Number(row.score).toFixed(2)}</td>
            <td class="mono dim">${esc((row.source || '').replace(/^https?:\/\//, '').slice(0, 40))}</td>
          </tr>`
        )
        .join('')}</tbody></table></div>`;
  }

  function documentsTable(documents) {
    if (!documents.length) return '<div class="empty"><strong>资料库为空</strong>添加文本、导入 URL，或点「载入示例资料」。</div>';
    return `<div class="table-wrap"><table>
      <thead><tr><th>标题</th><th>来源</th><th>类型</th><th class="num">切块</th><th class="num">字符</th><th class="num">入库</th><th></th></tr></thead>
      <tbody>${documents
        .map(
          (doc) => `<tr>
            <td><div class="cell-title">${esc(doc.title)}</div><div class="subtle mono">${esc(doc.doc_id)}</div></td>
            <td class="mono dim" style="max-width:280px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(doc.source)}</td>
            <td><span class="chip ${doc.kind === 'run-report' ? 'info' : doc.kind === 'web' ? 'warn' : 'mute'}">${esc(doc.kind)}</span></td>
            <td class="num">${doc.chunk_count}</td>
            <td class="num">${fmtInt(doc.chars)}</td>
            <td class="num dim">${esc(relTime(doc.added_at))}</td>
            <td class="num"><button class="btn btn-sm btn-danger" data-act="cg-del-doc" data-id="${esc(doc.doc_id)}">删除</button></td>
          </tr>`
        )
        .join('')}</tbody></table></div>`;
  }

  async function doLibrarySearch() {
    const q = ($('#lib-q')?.value || '').trim();
    libraryQuery = q;
    if (!q) {
      libraryResults = null;
      return paintLibrary(await api('/api/library'));
    }
    const data = await api('/api/library/search?q=' + encodeURIComponent(q) + '&k=6');
    libraryResults = data.results;
    const box = $('#lib-results');
    if (box) box.innerHTML = libraryResultsHtml();
  }

  /* --------------------------------------------------------------- memory */
  function renderMemory() {
    page('<div class="loading">载入记忆…</div>');
    loadMemory().catch(fail);
  }

  async function loadMemory() {
    const data = await api('/api/memory');
    const items = data.items || [];
    const stats = data.stats || {};
    const groups = [
      ['confirmed', '已确认', '用户明确表达或手动添加，参与问答上下文'],
      ['inferred', '待确认', '模型从对话中抽取，需人工确认后才算数'],
      ['archived', '已归档', '保留但不参与召回'],
    ];
    page(`<div class="page">
      ${CG.pageHead('记忆 / 长期上下文', '记忆', '记忆只作为用户背景参与提示，不能作为事实证据被引用。', '')}
      <div class="banner warn" style="margin-bottom:12px"><div><strong>边界</strong>：记忆是可删除的用户上下文，不是知识库证据。问答中引用记忆会被视为无依据。</div></div>

      <div class="grid cols-3" style="margin-bottom:12px">
        ${CG.kpi('记忆总数', fmtInt(stats.total), '含待确认与归档')}
        ${CG.kpi('已确认', fmtInt(stats.by_status?.confirmed || 0), '参与召回')}
        ${CG.kpi('待确认', fmtInt(stats.by_status?.inferred || 0), '模型抽取，需审核')}
      </div>

      <div class="panel">
        <div class="panel-head"><div><h2>添加记忆</h2><div class="subtle">也可以在对话里说「记住：…」，会直接写入已确认</div></div></div>
        <div class="panel-body">
          <div class="field-row">
            <div class="field"><label>内容</label><input id="mem-text" placeholder="例：我更关注解锁与集中度风险，报告需标注置信度" /></div>
            <div class="field"><label>类型</label>
              <select id="mem-kind">
                <option value="preference">偏好</option>
                <option value="constraint">约束</option>
                <option value="decision">决策</option>
                <option value="fact">事实</option>
              </select>
            </div>
          </div>
          <div class="row" style="margin-top:10px"><button class="btn btn-primary" data-act="cg-add-memory">添加</button></div>
        </div>
      </div>

      ${groups
        .map(([status, label, note]) => {
          const rows = items.filter((item) => item.status === status);
          return `<div class="panel mt-12">
            <div class="panel-head"><div><h2>${label}</h2><div class="subtle">${note}</div></div><span class="chip">${rows.length}</span></div>
            <div class="panel-body">${
              rows.length
                ? rows
                    .map(
                      (item) => `<div class="memory-item">
                        <div class="memory-text">${esc(item.text)}</div>
                        <div class="row" style="gap:6px">
                          <span class="chip mute">${esc(KIND_LABEL[item.kind] || item.kind)}</span>
                          <span class="chip ${item.status === 'confirmed' ? 'ok' : item.status === 'inferred' ? 'warn' : 'mute'}">${esc(STATUS_LABEL[item.status] || item.status)}</span>
                          <span class="mono dim">置信 ${Number(item.confidence).toFixed(2)} · 用过 ${item.use_count} 次 · ${esc(relTime(item.created_at))}</span>
                          <span class="right"></span>
                          ${item.status === 'inferred' ? `<button class="btn btn-sm" data-act="cg-confirm-memory" data-id="${esc(item.memory_id)}">确认</button>` : ''}
                          ${item.status !== 'archived' ? `<button class="btn btn-sm" data-act="cg-archive-memory" data-id="${esc(item.memory_id)}">归档</button>` : ''}
                          <button class="btn btn-sm btn-danger" data-act="cg-del-memory" data-id="${esc(item.memory_id)}">删除</button>
                        </div>
                      </div>`
                    )
                    .join('')
                : '<div class="subtle">暂无</div>'
            }</div>
          </div>`;
        })
        .join('')}
    </div>`);
  }

  /* ------------------------------------------------------------------ rsi */
  function renderRsi() {
    page('<div class="loading">载入自我改进状态…</div>');
    loadRsi().catch(fail);
  }

  async function loadRsi() {
    rsiData = await api('/api/rsi');
    paintRsi();
  }

  function metricBar(label, value, weight) {
    const pct = value === null || value === undefined ? 0 : num(value) * 100;
    const tone = value === null || value === undefined ? '' : pct >= 90 ? '' : pct >= 70 ? 'warn' : 'bad';
    return `<div class="metric">
      <div>
        <div class="metric-label"><span>${esc(label)}${weight ? ` <span class="dim mono">×${weight}</span>` : ''}</span></div>
        <div class="metric-track"><div class="metric-fill ${tone}" style="width:${Math.min(pct, 100)}%"></div></div>
      </div>
      <div class="metric-val">${value === null || value === undefined ? '未测' : pct.toFixed(1) + '%'}</div>
    </div>`;
  }

  function paintRsi() {
    const data = rsiData;
    const metrics = data.current_metrics || {};
    const genome = data.genome || {};
    const retrieval = genome.retrieval || {};
    const meta = data.meta || {};
    const experiments = data.experiments || [];
    const ops = meta.operators || {};
    const canRun = data.can_run;
    page(`<div class="page">
      ${CG.pageHead('自我改进 / RSI', '递归自我改进',
        `第 ${meta.generation || 0} 代 / 最多 ${data.evaluator.max_generations} 代 · 评估器 ${data.evaluator.version} · 指纹 <span class="mono">${esc(data.evaluator.fingerprint)}</span>`,
        `<button class="btn" data-act="cg-rsi-run" ${canRun ? '' : 'disabled'}>运行一代</button><button class="btn btn-primary" data-act="cg-rsi-run3" ${canRun ? '' : 'disabled'}>连续三代</button>`)}

      <div class="grid cols-4" style="margin-bottom:12px">
        ${CG.kpi('当前综合分', metrics.composite === undefined ? '—' : num(metrics.composite).toFixed(3), `基于 ${data.case_count} 条黄金问答`)}
        ${CG.kpi('命中率', metrics.hit_rate === null || metrics.hit_rate === undefined ? '—' : (metrics.hit_rate * 100).toFixed(0) + '<small>%</small>', '期望文档出现在返回结果中')}
        ${CG.kpi('拒答精度', metrics.refusal_accuracy === null || metrics.refusal_accuracy === undefined ? '—' : (metrics.refusal_accuracy * 100).toFixed(0) + '<small>%</small>', '无依据问题必须返回空')}
        ${CG.kpi('代数', `${meta.generation || 0}<small>/${data.evaluator.max_generations}</small>`, canRun ? '仍可继续演化' : '已达上限，需人工评审')}
      </div>

      <div class="split">
        <div class="panel">
          <div class="panel-head"><div><h2>当前基因组</h2><div class="subtle">问答实际使用的检索策略，由改进循环维护</div></div></div>
          <div class="panel-body tight"><div class="table-wrap"><table>
            <thead><tr><th>基因</th><th class="num">当前值</th><th class="num">安全边界</th><th>算子权重</th></tr></thead>
            <tbody>${Object.keys(data.safety_kernel)
              .map((key) => {
                const bound = data.safety_kernel[key];
                const weight = ops[key];
                return `<tr>
                  <td class="mono">${esc(key)}</td>
                  <td class="num">${esc(String(retrieval[key.split('.')[1]] ?? genome.answer?.[key.split('.')[1]] ?? '—'))}</td>
                  <td class="num dim">[${bound[0]}, ${bound[1]}]</td>
                  <td>${weight === undefined ? '<span class="chip mute">未参与</span>' : `<span class="chip ${weight > 1.05 ? 'info' : weight < 0.95 ? 'warn' : 'mute'}">${Number(weight).toFixed(3)}</span>`}</td>
                </tr>`;
              })
              .join('')}</tbody></table></div></div>
          <div class="panel-foot">算子权重会随战果更新：产生改进的算子权重上升，下一代会更多地尝试它。</div>
        </div>

        <div class="panel">
          <div class="panel-head"><div><h2>指标</h2><div class="subtle">评估器与黄金集冻结，改进者无权修改</div></div></div>
          <div class="panel-body">
            ${metricBar('命中率 hit@k', metrics.hit_rate, 0.35)}
            ${metricBar('MRR', metrics.mrr, 0.25)}
            ${metricBar('Top-1 准确率', metrics.top1_accuracy, 0.2)}
            ${metricBar('拒答精度', metrics.refusal_accuracy, 0.2)}
            <div class="mt-16 subtle">额外片段惩罚：每条多余结果 −0.02；当前平均多余片段 ${num(metrics.avg_extra_results)} 条。</div>
          </div>
        </div>
      </div>

      <div class="split mt-12">
        <div class="panel">
          <div class="panel-head"><div><h2>演化记录</h2><div class="subtle">每一次尝试都留档，被采纳的可以回滚</div></div><span class="chip">${experiments.length}</span></div>
          <div class="panel-body tight">${
            experiments.length
              ? `<div class="table-wrap"><table>
                  <thead><tr><th>时间</th><th>决策</th><th class="num">综合分</th><th>算子</th><th>原因</th><th></th></tr></thead>
                  <tbody>${experiments
                    .map(
                      (exp) => `<tr>
                        <td class="mono dim">${esc(fmtTime(exp.created_at))}</td>
                        <td><span class="chip ${exp.decision === 'promoted' ? 'ok' : 'mute'}">${exp.decision === 'promoted' ? '已采纳' : '未采纳'}</span></td>
                        <td class="num">${num(exp.metrics?.composite).toFixed(3)}<span class="dim mono"> ← ${num(exp.baseline?.composite).toFixed(3)}</span></td>
                        <td class="dim" style="max-width:170px;min-width:88px">${esc((exp.operators || []).map((op) => OP_LABEL[op] || op).join(' · ') || '—')}</td>
                        <td style="max-width:280px">${esc(exp.reason)}</td>
                        <td class="num">${exp.previous_params && Object.keys(exp.previous_params).length ? `<button class="btn btn-sm" data-act="cg-rsi-revert" data-id="${esc(exp.experiment_id)}">回滚</button>` : ''}</td>
                      </tr>`
                    )
                    .join('')}</tbody></table></div>`
              : '<div class="empty"><strong>还没有演化记录</strong>点击「运行一代」，系统会系统性扫描参数邻域并只在确有提升时采纳。</div>'
          }</div>
        </div>

        <div class="panel">
          <div class="panel-head"><div><h2>不可递归的部分</h2><div class="subtle">改进者不能改自己的考卷</div></div><span class="chip bad">冻结</span></div>
          <div class="panel-body">
            ${data.immutable_rules.map((rule) => `<div class="check"><span class="mark ok">·</span><div>${esc(rule)}</div></div>`).join('')}
            <div class="mt-16 subtle">
              评估指纹由「评估器版本 + 黄金集内容」哈希得到。一旦黄金集或评估逻辑变化，指纹随之改变，
              历史代数不再与新结果可比，血缘从第 0 代重新起算——这防止通过放宽考核标准来"变好"。
            </div>
          </div>
        </div>
      </div>
    </div>`);
  }

  async function runRsi(generations) {
    const results = [];
    for (let i = 0; i < generations; i += 1) {
      try {
        const result = await api('/api/rsi/generation', { method: 'POST', body: JSON.stringify({ candidates: 6, auto_promote: true }) });
        results.push(result);
        if (result.decision !== 'promoted') break;
      } catch (err) {
        toast(err.message, 'bad');
        break;
      }
    }
    const promoted = results.filter((item) => item.decision === 'promoted');
    if (promoted.length) {
      const last = promoted[promoted.length - 1];
      toast(`第 ${last.generation} 代采纳：综合分 +${last.improvement.toFixed(3)}`, 'ok');
    } else if (results.length) {
      toast(results[0].reason, '');
    }
    await CG.reload();
    await loadRsi();
  }

  /* --------------------------------------------------------------- modals */
  function closeModal() {
    const root = document.getElementById('modal-root');
    root.hidden = true;
    root.innerHTML = '';
  }

  function openModal(title, bodyHtml, submitLabel, onSubmit) {
    const root = document.getElementById('modal-root');
    root.hidden = false;
    root.innerHTML = `<div class="modal">
      <div class="modal-head"><div><h2 style="font-size:14px">${esc(title)}</h2></div><button class="close-x" data-act="cg-close-modal">×</button></div>
      <form class="modal-body" id="cg-form">${bodyHtml}<div class="hint" id="cg-form-error" style="color:#ffb3b5"></div></form>
      <div class="modal-foot"><button class="btn" data-act="cg-close-modal">取消</button><button class="btn btn-primary" id="cg-form-submit">${esc(submitLabel)}</button></div>
    </div>`;
    document.getElementById('cg-form-submit').addEventListener('click', async (event) => {
      event.preventDefault();
      try {
        await onSubmit();
        closeModal();
      } catch (err) {
        const box = document.getElementById('cg-form-error');
        if (box) box.textContent = err.message;
      }
    });
  }

  /* -------------------------------------------------------------- actions */
  document.addEventListener('click', async (event) => {
    const el = event.target.closest('[data-act]');
    if (!el) return;
    const act = el.dataset.act;
    if (!act.startsWith('cg-')) return;
    event.preventDefault();

    if (act === 'cg-nav') return go('#/' + el.dataset.view);
    if (act === 'cg-close-modal') return closeModal();

    if (act === 'cg-new-session') {
      const created = await api('/api/chat/sessions', { method: 'POST', body: JSON.stringify({ title: '新会话' }) });
      chat.sessions.unshift(created.session);
      await openSession(created.session.session_id);
      return;
    }
    if (act === 'cg-open-session') return openSession(el.dataset.id);
    if (act === 'cg-delete-session') {
      if (!chat.sessionId) return;
      if (!confirm('删除该会话及全部消息？')) return;
      await api('/api/chat/sessions/' + encodeURIComponent(chat.sessionId), { method: 'DELETE' });
      chat.sessionId = null;
      await bootstrapChat();
      return;
    }
    if (act === 'cg-send') return sendMessage();
    if (act === 'cg-feedback') {
      const signal = el.classList.contains('active') ? null : el.dataset.signal;
      await api('/api/chat/messages/' + encodeURIComponent(el.dataset.id) + '/feedback', { method: 'POST', body: JSON.stringify({ signal }) });
      const message = chat.thread.find((item) => item.message_id === el.dataset.id);
      if (message) message.feedback = signal;
      paintChat();
      return;
    }
    if (act === 'cg-extract-memory') {
      try {
        const result = await api('/api/chat/sessions/' + encodeURIComponent(chat.sessionId) + '/extract-memory', { method: 'POST', body: '{}' });
        toast(result.count ? `抽取到 ${result.count} 条候选记忆，请到「记忆」确认` : '没有发现值得长期记住的内容', result.count ? 'ok' : '');
        if (result.count) await CG.reload();
      } catch (err) {
        toast(err.message, 'bad');
      }
      return;
    }

    if (act === 'cg-seed') {
      const result = await api('/api/library/seed', { method: 'POST', body: '{}' });
      toast(`已载入 ${result.added} 篇示例资料`, 'ok');
      await CG.reload();
      return loadLibrary();
    }
    if (act === 'cg-search') return doLibrarySearch();
    if (act === 'cg-del-doc') {
      if (!confirm('从资料库删除该文档？删除后不能再被检索到。')) return;
      await api('/api/library/' + encodeURIComponent(el.dataset.id), { method: 'DELETE' });
      toast('已删除', 'ok');
      await CG.reload();
      return loadLibrary();
    }
    if (act === 'cg-add-text') {
      return openModal(
        '添加文本到资料库',
        `<div class="field"><label>标题</label><input id="f-title" placeholder="例：AUR 解锁明细备忘" /></div>
         <div class="field"><label>内容</label><textarea id="f-text" rows="8" placeholder="粘贴原文，将按句切块入库"></textarea></div>
         <div class="field"><label>标签（可选，空格分隔；英文代码会参与资产加权）</label><input id="f-tags" placeholder="AUR 解锁" /></div>`,
        '入库',
        async () => {
          await api('/api/library/text', {
            method: 'POST',
            body: JSON.stringify({
              title: $('#f-title').value.trim() || '手动录入',
              text: $('#f-text').value,
              tags: $('#f-tags').value.split(/[\s,，]+/).filter(Boolean),
            }),
          });
          toast('已入库', 'ok');
          await CG.reload();
          await loadLibrary();
        }
      );
    }
    if (act === 'cg-add-url') {
      return openModal(
        '从 URL 导入',
        `<div class="field"><label>URL</label><input id="f-url" placeholder="https://..." /></div>
         <div class="field"><label>标题（可选）</label><input id="f-title2" /></div>
         <div class="banner warn"><div>导入需要 DEEPSEEK_API_KEY（走 DeepSeek Fetch）。抓取内容按不可信外部资料处理。</div></div>`,
        '抓取并入库',
        async () => {
          await api('/api/library/url', { method: 'POST', body: JSON.stringify({ url: $('#f-url').value.trim(), title: $('#f-title2').value.trim() }) });
          toast('已抓取入库', 'ok');
          await CG.reload();
          await loadLibrary();
        }
      );
    }
    if (act === 'cg-add-run') {
      const runs = (CG.state.bs?.runs || []).filter((run) => run.state === 'COMPLETED');
      if (!runs.length) return toast('还没有已完成的研究运行', 'bad');
      return openModal(
        '从研究报告导入',
        `<div class="field"><label>选择运行</label><select id="f-run">${runs
          .map((run) => `<option value="${esc(run.run_id)}">${esc(run.symbol || '')} · ${esc(run.goal.slice(0, 40))}</option>`)
          .join('')}</select></div>
         <div class="banner ok"><div>报告会以「research」标签入库，之后可以直接对研究结论提问。</div></div>`,
        '导入',
        async () => {
          await api('/api/library/run', { method: 'POST', body: JSON.stringify({ run_id: $('#f-run').value }) });
          toast('报告已入库', 'ok');
          await CG.reload();
          await loadLibrary();
        }
      );
    }

    if (act === 'cg-add-memory') {
      const text = ($('#mem-text')?.value || '').trim();
      if (!text) return toast('记忆内容不能为空', 'bad');
      await api('/api/memory', { method: 'POST', body: JSON.stringify({ text, kind: $('#mem-kind').value }) });
      toast('已添加记忆', 'ok');
      await CG.reload();
      return loadMemory();
    }
    if (act === 'cg-confirm-memory') {
      await api('/api/memory/' + encodeURIComponent(el.dataset.id) + '/confirm', { method: 'POST', body: '{}' });
      return loadMemory();
    }
    if (act === 'cg-archive-memory') {
      await api('/api/memory/' + encodeURIComponent(el.dataset.id) + '/archive', { method: 'POST', body: '{}' });
      return loadMemory();
    }
    if (act === 'cg-del-memory') {
      if (!confirm('永久删除该条记忆？')) return;
      await api('/api/memory/' + encodeURIComponent(el.dataset.id), { method: 'DELETE' });
      await CG.reload();
      return loadMemory();
    }

    if (act === 'cg-rsi-run') return runRsi(1);
    if (act === 'cg-rsi-run3') return runRsi(3);
    if (act === 'cg-rsi-revert') {
      if (!confirm('回滚到该代之前的基因组？当前基因组会被覆盖。')) return;
      try {
        const result = await api('/api/rsi/revert', { method: 'POST', body: JSON.stringify({ experiment_id: el.dataset.id }) });
        toast(`已回滚到第 ${result.generation} 代`, 'ok');
        await loadRsi();
      } catch (err) {
        toast(err.message, 'bad');
      }
    }
  });

  window.CGPAGES = { chat: renderChat, library: renderLibrary, memory: renderMemory, rsi: renderRsi };
})();
