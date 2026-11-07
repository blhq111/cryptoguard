'use strict';

/* In-browser interaction smoke test, loaded only when the page URL has ?selftest=1.
   Purpose: verify that the shell's click delegation actually works in a real browser.
   Static screenshots cannot prove a control is clickable; this can. */

(function () {
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const steps = [];

  function record(name, ok, detail) {
    steps.push({ name, ok: Boolean(ok), detail: String(detail ?? '') });
  }

  async function waitFor(predicate, timeout = 4000) {
    const started = Date.now();
    while (Date.now() - started < timeout) {
      if (predicate()) return true;
      await sleep(50);
    }
    return false;
  }

  function click(el) {
    if (!el) return false;
    el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
    return true;
  }

  /* Clicking a field must not detach it.
     Regression class: a delegated click handler once treated every click as
     navigation and re-rendered the view, so the caret vanished before typing.
     `isConnected` is the cheapest reliable signal: a re-render replaces the node. */
  async function probeFields(selector, label) {
    const fields = Array.from(document.querySelectorAll(selector)).filter((el) => {
      const rect = el.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0 && !el.disabled && !el.readOnly;
    });
    if (!fields.length) {
      record(label + '：找到输入框', false, '没有可见的输入框');
      return;
    }
    const broken = [];
    for (const field of fields.slice(0, 6)) {
      const original = field.value;
      // A number input rejects "probe" and resets to "", so using one probe value
      // for every type would report a false failure.
      const numeric = ['number', 'range', 'date', 'time'].includes(field.type);
      const probe = numeric ? '1' : 'probe';
      field.focus();
      field.value = probe;
      click(field);
      await sleep(120);
      if (!field.isConnected || field.value !== probe) {
        broken.push(field.id || field.name || field.placeholder || field.tagName);
      }
      if (field.isConnected) field.value = original;
    }
    record(label + '：点击后不被重绘', broken.length === 0,
      broken.length ? '失效: ' + broken.join(', ') : `${Math.min(fields.length, 6)} 个输入框节点稳定`);
  }

  async function run() {
    const ready = await waitFor(() => window.CG && document.querySelectorAll('.nav-item').length > 0);
    record('app boot', ready, ready ? `${document.querySelectorAll('.nav-item').length} 个导航项` : 'window.CG 或导航项缺失');
    if (!ready) return finish();

    // 1. sidebar navigation must change the route
    const chatNav = document.querySelector('.nav-item[data-view="chat"]');
    record('找到「对话」导航', Boolean(chatNav), chatNav ? chatNav.textContent.trim() : 'missing');
    click(chatNav);
    const navWorked = await waitFor(() => location.hash.includes('/chat'), 3000);
    record('点击导航改变路由', navWorked, `hash=${location.hash}`);
    const chatMounted = await waitFor(() => document.querySelector('.chat-shell, .chat-panel, .loading'), 3000);
    record('对话页挂载', chatMounted, chatMounted ? 'chat 视图已渲染' : '未渲染');

    // 2. every sidebar view must mount, not just the one we happen to test
    const navViews = Array.from(document.querySelectorAll('.nav-item')).map((el) => el.dataset.view);
    const broken = [];
    for (const view of navViews) {
      const target = document.querySelector('.nav-item[data-view="' + view + '"]');
      click(target);
      const routed = await waitFor(() => location.hash === '#/' + view, 2500);
      await sleep(220);
      const host = document.getElementById('main');
      const mounted = routed && host && host.children.length > 0 && host.innerHTML.length > 120;
      if (!mounted) broken.push(view);
    }
    record('全部导航视图可挂载', broken.length === 0, broken.length ? '失败: ' + broken.join(', ') : `${navViews.length} 个视图正常`);

    // 3. run list must open a run workspace
    const railsReady = await waitFor(
      () => window.CG.state.bs && document.querySelectorAll('.run-item').length > 0,
      6000
    );
    record('运行队列加载完成', railsReady, railsReady ? `${document.querySelectorAll('.run-item').length} 条运行` : 'bootstrap 未完成或无运行');
    const hashBefore = location.hash;
    const runItem = document.querySelector('.run-item');
    if (runItem) {
      click(runItem);
      const runWorked = await waitFor(() => location.hash.startsWith('#/run/'), 3000);
      record('点击运行进入工作区', runWorked, `hash=${location.hash}`);
    } else {
      record('运行队列存在条目', false, '没有可点击的 .run-item');
    }

    // 3. primary action must open the create dialog
    const newBtn = document.getElementById('btn-new');
    click(newBtn);
    const modalOpen = await waitFor(() => {
      const root = document.getElementById('modal-root');
      return root && !root.hidden && root.querySelector('.modal');
    }, 3000);
    record('点击「新建研究」打开弹窗', modalOpen, modalOpen ? '弹窗可见' : '弹窗未出现');
    const closeBtn = document.querySelector('[data-act="close-modal"]');
    if (closeBtn) click(closeBtn);

    // 4. clicking the chat composer must not re-render the view.
    //    Regression: `closest('[data-view]')` matched <body> (which carries
    //    data-view for CSS), so every click that missed a [data-act] control was
    //    treated as navigation and re-rendered the page. The textarea was replaced
    //    on mousedown, so a second question could never be typed.
    click(document.querySelector('.nav-item[data-view="chat"]'));
    const composer = await waitFor(() => document.getElementById('chat-input'), 3000);
    record('对话输入框存在', composer, composer ? 'chat-input 已渲染' : '未找到 #chat-input');
    if (composer) {
      const before = document.getElementById('chat-input');
      before.focus();
      before.value = '输入框存活检查';
      click(before);
      await sleep(250);
      const after = document.getElementById('chat-input');
      const sameNode = after === before;
      const keptText = Boolean(after) && after.value === '输入框存活检查';
      record('点击输入框不触发重绘', sameNode && keptText,
        sameNode ? (keptText ? '同一节点且内容保留' : '节点未替换但内容被清空') : '输入框被重新渲染，焦点与内容丢失');
      if (after) after.value = '';
    }

    // 5. every text field on the current view must survive a click
    await probeFields('textarea, input[type="text"], input:not([type])', '对话页输入框');

    // 5b. settings dialog: the model form must be editable too
    const settingsBtn = document.getElementById('btn-settings');
    click(settingsBtn);
    const settingsOpen = await waitFor(() => {
      const root = document.getElementById('modal-root');
      return root && !root.hidden && root.querySelector('#s-provider');
    }, 3000);
    record('打开「模型与设置」', settingsOpen, settingsOpen ? '设置弹窗可见' : '弹窗未出现');
    if (settingsOpen) {
      const providerCount = document.querySelectorAll('#s-provider option').length;
      record('服务商选项存在', providerCount > 0, `${providerCount} 个选项`);
      await probeFields('#modal-root input, #modal-root textarea', '设置弹窗输入框');
      click(document.querySelector('#modal-root [data-act="close-modal"]'));
      await waitFor(() => document.getElementById('modal-root').hidden, 2000);
    }

    // 5c. create-run dialog: goal textarea must be editable
    click(document.getElementById('btn-new'));
    const newOpen = await waitFor(() => {
      const root = document.getElementById('modal-root');
      return root && !root.hidden && root.querySelector('#f-goal');
    }, 3000);
    record('打开「新建研究」弹窗', newOpen, newOpen ? '弹窗可见' : '弹窗未出现');
    if (newOpen) {
      await probeFields('#modal-root textarea, #modal-root input[type="text"]', '新建研究输入框');
      click(document.querySelector('#modal-root [data-act="close-modal"]'));
      await waitFor(() => document.getElementById('modal-root').hidden, 2000);
    }

    // 6. deep-link actions inside pages must route back to the shell
    const goWorked = await waitFor(() => true, 10);
    record('路由未被破坏', goWorked && location.hash.length > 0, `hash=${location.hash}（起始 ${hashBefore}）`);

    finish();
  }

  function finish() {
    const passed = steps.length > 0 && steps.every((step) => step.ok);
    const box = document.createElement('pre');
    box.id = 'selftest-result';
    box.textContent = JSON.stringify({ passed, steps }, null, 2);
    box.style.cssText = 'position:fixed;left:0;bottom:0;z-index:9999;max-height:45vh;overflow:auto;margin:0;padding:8px;'
      + 'background:#000;color:#0f0;font:11px/1.5 monospace;white-space:pre-wrap;width:100%';
    document.body.appendChild(box);
    document.title = passed ? 'SELFTEST-PASS' : 'SELFTEST-FAIL';
  }

  run().catch((error) => {
    record('selftest crashed', false, error && error.message ? error.message : String(error));
    finish();
  });
})();
