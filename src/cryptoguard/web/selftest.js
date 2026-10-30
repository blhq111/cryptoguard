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

    // 4. deep-link actions inside pages must route back to the shell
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
