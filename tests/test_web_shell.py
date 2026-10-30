"""Static contract tests for the console shell.

Motivation: the sidebar navigation was dead for two releases because `index.html`
exports controls via `data-view`, while the click delegation only understood
`data-act`. Screenshots cannot catch that — a control looks identical whether or
not it is wired. These tests assert the contract between the static HTML shell
and the JS that is supposed to handle it.

The dynamic half is covered by `web/selftest.js`, which runs in a real browser at
`/?selftest=1` (checks routing, page mounting, run list and the create dialog).
"""

import re
import unittest
from html.parser import HTMLParser
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "src" / "cryptoguard" / "web"
INDEX = WEB / "index.html"
APP_JS = WEB / "app.js"
PAGES_JS = WEB / "pages.js"
SELFTEST_JS = WEB / "selftest.js"


class _ShellParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.controls = []  # (tag, attrs)

    def handle_starttag(self, tag, attrs):
        if tag in ("button", "a"):
            self.controls.append((tag, dict(attrs)))


def _parse_shell() -> list[tuple[str, dict]]:
    parser = _ShellParser()
    parser.feed(INDEX.read_text(encoding="utf-8"))
    return parser.controls


class ShellContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.controls = _parse_shell()
        cls.app_js = APP_JS.read_text(encoding="utf-8")
        cls.pages_js = PAGES_JS.read_text(encoding="utf-8")
        cls.index_html = INDEX.read_text(encoding="utf-8")

    def test_shell_has_controls(self):
        self.assertGreaterEqual(len(self.controls), 9, "侧边栏与主操作按钮应当存在")

    def test_every_static_control_declares_a_handler(self):
        """A control in the static shell must declare data-act or data-view, otherwise
        the delegation has nothing to match and the click is silently ignored."""
        orphans = [
            f"<{tag} {attrs.get('id') or attrs.get('class') or attrs}>"
            for tag, attrs in self.controls
            if not attrs.get("data-act") and not attrs.get("data-view")
        ]
        self.assertEqual(orphans, [], f"以下控件点击无处理逻辑：{orphans}")

    def test_every_data_view_is_routable(self):
        views = {attrs["data-view"] for _, attrs in self.controls if attrs.get("data-view")}
        self.assertTrue(views)
        for view in views:
            self.assertIn(f"'{view}'", self.app_js, f"路由白名单缺少视图：{view}")

    def test_every_data_act_has_a_handler(self):
        acts = {attrs["data-act"] for _, attrs in self.controls if attrs.get("data-act")}
        for act in acts:
            handled = f"act === '{act}'" in self.app_js or f"act === '{act}'" in self.pages_js
            self.assertTrue(handled, f"data-act=\"{act}\" 没有对应分支")

    def test_click_delegation_matches_both_attributes(self):
        """Regression guard: delegation must select on data-act *and* data-view."""
        match = re.search(r"closest\(\s*'([^']+)'\s*\)", self.app_js)
        self.assertIsNotNone(match, "未找到点击委托的 closest 选择器")
        selector = match.group(1)
        self.assertIn("data-act", selector)
        self.assertIn("data-view", selector)

    def test_nav_items_are_real_buttons(self):
        """Buttons (not divs) keep keyboard focus and Enter activation working."""
        nav_tags = [(tag, attrs) for tag, attrs in self.controls if attrs.get("class") == "nav-item"]
        self.assertEqual(len(nav_tags), 8)
        for tag, attrs in nav_tags:
            self.assertEqual(tag, "button")
            self.assertEqual(attrs.get("type"), "button", "避免在表单上下文中触发提交")

    def test_selftest_harness_is_available(self):
        """The in-browser check must stay loadable, or the manual gate disappears."""
        self.assertTrue(SELFTEST_JS.exists(), "selftest.js 缺失")
        self.assertIn("selftest", self.index_html, "index.html 未按需加载自测脚本")
        self.assertIn("selftest-result", SELFTEST_JS.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
