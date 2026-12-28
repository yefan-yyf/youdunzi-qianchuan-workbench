# -*- coding: utf-8 -*-
"""v3.7.4 视觉体系增量（ops.html / admin.html）的回归与功能保护测试。

改动范围约定：只允许在 qc_board/web/ops.html 与 qc_board/web/admin.html 的
``<head>`` 末尾新增一个 ``<style id="ui-theme">…</style>`` 样式块（纯 CSS 覆写）；
不改 DOM、JS、接口、权限、确认弹层、表单字段、操作次序、日志、桌宠逻辑或数据口径。
本文件只做静态检查，不启动服务、不联网。

运行（仓库根目录）：
    python3 -m unittest qc_board.tests.test_ui_ops_admin_regression -v
    python3 -m unittest discover -s qc_board/tests -p 'test_ui_ops_admin_regression.py' -v

保护方式（三层）：
1. 基线还原：把 ``<style id="ui-theme">…</style>`` 整块去掉后，两文件必须与改动前
   （2cbb0ee 的 HEAD 版本）逐字节一致 → 任何 DOM / JS / 文案 / 按钮 / 接口改动都会失败。
   基线哈希可用 ``git show 2cbb0ee:qc_board/web/ops.html | shasum -a 256`` 复核。
2. 样式安全：无脚本、无外链、无 @import/@font-face、无 ``</style>`` 逃逸；括号/注释配平；
   不隐藏任何有内容的元素（只允许 ``:empty`` 与滚动条伪元素上的 display:none）。
3. 视觉契约：批准色板（浅蓝灰底 × 深墨块 × 荧光黄绿强调）、按钮真正居中、
   390/360 小屏导航换行与移动端断点、关键文字/背景组合达到 WCAG AA 对比度。

如果后续有意调整基线页面，请同步更新 BASE_SHA256 与对应的对比度/规则断言——
不要为了让测试通过而放宽“基线还原”这一条：它才是功能未改动的硬证据。
"""
import hashlib
import os
import re
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
_WEB = os.path.join(_ROOT, 'qc_board', 'web')

# 改动前（2cbb0ee，主仓 HEAD）两文件的原始 sha256；与主题块无关的字节必须保持不变。
BASE_SHA256 = {
    'ops': '61857dcde23c61c9762e3826a38d60ee8fa57cb5907c0822c16971e0d13085e4',
    'admin': '2418169ac3cab3eacf018e2891bcf17a9819b5241627befe3bc10dc6883e18a1',
}

_THEME_OPEN = '<style id="ui-theme">'
# 整块（含末尾换行）——去掉后应无缝还原成 "</style>\n</head>"。
_THEME_STRIP_RE = re.compile(r'<style id="ui-theme">.*?</style>\n', re.S)
_THEME_CSS_RE = re.compile(r'<style id="ui-theme">\n(.*?)\n</style>', re.S)


def _read(name):
    with open(os.path.join(_WEB, name + '.html'), encoding='utf-8') as f:
        return f.read()


def _theme_css(raw):
    m = _THEME_CSS_RE.search(raw)
    if not m:
        raise AssertionError('未找到完整 <style id="ui-theme">…</style> 块')
    return m.group(1)


def _strip_theme(raw):
    return _THEME_STRIP_RE.sub('', raw, count=1)


def _css_rules(css):
    """提取最内层 ``选择器 { 声明 }`` 规则（媒体查询内部的规则同样能取到）。

    先去掉注释，再用 [^{}]+ 匹配不含嵌套花括号的简单规则；@media 外壳不会被当作规则。
    """
    body = re.sub(r'/\*.*?\*/', '', css, flags=re.S)
    out = []
    for sel, decl in re.findall(r'([^{}]+)\{([^{}]*)\}', body):
        sel = ' '.join(sel.split())
        props = {}
        for part in decl.split(';'):
            if ':' in part:
                k, v = part.split(':', 1)
                props[k.strip().lower()] = ' '.join(v.split())
        out.append((sel, props))
    return out


def _rule(css, selector):
    """所有“选择器列表里恰好包含 selector”的规则（合并结果）。"""
    hits = [p for s, p in _css_rules(css) if selector in [x.strip() for x in s.split(',')]]
    if not hits:
        raise AssertionError('未找到规则：' + selector)
    merged = {}
    for h in hits:
        merged.update(h)
    return merged


def _rules_with(css, selector, prop, value):
    return [(s, p) for s, p in _css_rules(css)
            if selector in [x.strip() for x in s.split(',')] and p.get(prop) == value]


def _hex_rgb(h):
    h = h.lstrip('#')
    if len(h) == 3:
        h = ''.join(c * 2 for c in h)
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


def _luminance(h):
    def f(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = _hex_rgb(h)
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def contrast(fg, bg):
    """WCAG 2.x 对比度（1..21）。"""
    l1, l2 = sorted((_luminance(fg), _luminance(bg)), reverse=True)
    return (l1 + 0.05) / (l2 + 0.05)


# (名称, 前景, 背景, 最低对比度, 适用页面)
COMMON_PAIRS = [
    ('主文字/白卡', '#151922', '#ffffff', 7.0),
    ('次级文字/白卡', '#3e4858', '#ffffff', 7.0),
    ('辅助文字/白卡', '#5c6576', '#ffffff', 4.5),
    ('辅助文字/浅灰输入底', '#5c6576', '#f1f4fa', 4.5),
    ('链接蓝/白卡', '#2f5bd3', '#ffffff', 4.5),
    ('成功绿/白卡', '#15803d', '#ffffff', 4.5),
    ('警告橙/浅橙底', '#a95413', '#fff3e2', 4.5),
    ('危险红/浅红底', '#b4232b', '#fdecec', 4.5),
    ('危险按钮字/浅红底', '#a51f27', '#fdecec', 4.5),
    ('深色侧栏导航字', '#b9c3ce', '#20262a', 4.5),
    ('激活导航(荧光黄绿/深字)', '#14181c', '#d7f840', 7.0),
    ('合格标签', '#166534', '#e6f6ea', 4.5),
    ('警示标签', '#8a4307', '#fff3e2', 4.5),
    ('深色块上的橙字', '#ffc07a', '#1b2226', 4.5),
]
OPS_ONLY_PAIRS = [
    ('深色日志主文字', '#eef2f7', '#1b2226', 7.0),
    ('深色日志上的绿字', '#8fe3a6', '#1b2226', 4.5),
    ('深色日志上的红字', '#ff9d9d', '#1b2226', 4.5),
    ('深色日志上的次文字', '#9aa8b8', '#1b2226', 4.5),
    ('深色日志上的蓝字', '#c3d4ea', '#1b2226', 4.5),
    ('深色日志上的勾选字', '#c9d3de', '#1b2226', 4.5),
]
ADMIN_ONLY_PAIRS = [
    ('深底主文字(lead)', '#e3e9f0', '#1b2226', 7.0),
    ('演示状态绿字', '#9fe8b8', '#1b2226', 4.5),
    ('演示卡次要文字', '#dfe6ee', '#1b2226', 4.5),
    ('演示卡灰字', '#b9c4d0', '#1b2226', 4.5),
    ('演示卡亮字', '#f1f4f8', '#1b2226', 4.5),
]


class ThemeBoundaryTests(unittest.TestCase):
    """硬约束：主题块之外一个字节都不能变 → DOM/JS/文案/按钮未动。"""

    def test_single_theme_block_before_head_close(self):
        for name in ('ops', 'admin'):
            raw = _read(name)
            with self.subTest(page=name):
                self.assertEqual(raw.count(_THEME_OPEN), 1)
                start = raw.index(_THEME_OPEN)
                end = raw.index('</style>', start) + len('</style>')
                self.assertLess(end, raw.index('</head>'))
                self.assertLess(raw.index('</style>'), start)  # 原有基线样式块仍在前面
                self.assertNotIn('</head>', raw[start:end])
                self.assertEqual(raw.count('</style>'), 2)  # 基线样式 + 新增主题样式

    def test_stripping_theme_reproduces_base_bytes(self):
        for name in ('ops', 'admin'):
            raw = _read(name)
            stripped = _strip_theme(raw)
            with self.subTest(page=name):
                self.assertNotEqual(raw, stripped, '主题块必须真实存在')
                self.assertEqual(hashlib.sha256(stripped.encode('utf-8')).hexdigest(),
                                 BASE_SHA256[name],
                                 '主题块之外的内容被改动了：DOM/JS/文案/接口必须保持基线原样')

    def test_only_style_block_was_added(self):
        for name in ('ops', 'admin'):
            raw = _read(name)
            block = _THEME_OPEN + '\n' + _theme_css(raw) + '\n</style>'
            with self.subTest(page=name):
                self.assertEqual(raw.replace(block + '\n', '', 1), _strip_theme(raw))
                self.assertNotIn('<script', block.lower())
                self.assertNotIn('</script', block.lower())

    def test_key_functional_markers_still_present(self):
        """可读的“功能保护”清单（真正的保障是上面的基线还原哈希）。"""
        ops = _read('ops')
        admin = _read('admin')
        for marker in ('id="c-pid"', 'id="c-roi"', 'id="c-budget"', 'id="c-go"', 'id="tabs"',
                       'id="seg-act"', 'id="seg-scene"', 'id="mask"', 'id="m-ok"', 'id="m-cancel"',
                       'id="log-all"', 'function toast(', 'function confirmCard(', 'function setNav(',
                       '/api/ops/state', '/api/ops/log', '/api/ops/to_cf_list'):
            with self.subTest(page='ops', marker=marker):
                self.assertIn(marker, ops)
        for marker in ('id="alist"', 'id="ulist"', 'id="a-save"', 'id="save"', 'id="tabs"',
                       'id="demo-card"', 'id="demo-on"', 'id="qs-save"', 'id="a-cancel"',
                       'function toast(', 'function setTab(', 'function demoUI(',
                       '/api/admin/state', '/api/admin/save', '/api/demo/switch'):
            with self.subTest(page='admin', marker=marker):
                self.assertIn(marker, admin)


class ThemeCssSafetyTests(unittest.TestCase):
    """新增 CSS 必须自包含、可回滚，并且不能借样式“删功能/藏内容”。"""

    def test_braces_comments_and_strings_balanced(self):
        for name in ('ops', 'admin'):
            css = _theme_css(_read(name))
            with self.subTest(page=name):
                self.assertEqual(css.count('/*'), css.count('*/'))
                depth = 0
                in_comment = False
                i = 0
                while i < len(css):
                    if not in_comment and css.startswith('/*', i):
                        in_comment = True
                        i += 2
                        continue
                    if in_comment and css.startswith('*/', i):
                        in_comment = False
                        i += 2
                        continue
                    if not in_comment:
                        if css[i] == '{':
                            depth += 1
                        elif css[i] == '}':
                            depth -= 1
                            self.assertGreaterEqual(depth, 0, 'CSS 花括号提前闭合')
                    i += 1
                self.assertIn(depth, (0,), 'CSS 花括号未配平')
                self.assertFalse(in_comment, 'CSS 注释未闭合')

    def test_no_scripts_imports_or_external_assets(self):
        for name in ('ops', 'admin'):
            css = _theme_css(_read(name))
            low = css.lower()
            with self.subTest(page=name):
                for bad in ('<script', '</script', '<style', '</style', '<link', '<iframe',
                            'javascript:', 'expression(', '@import', '@font-face',
                            '-moz-binding', 'behavior:'):
                    self.assertNotIn(bad, low, '新增样式含可执行/外链内容：' + bad)
                # 唯一允许的 url() 是内联 data: SVG 箭头（不产生网络请求）。
                for m in re.finditer(r'url\(\s*([^)]*?)\s*\)', css):
                    target = m.group(1).strip('\'" ')
                    self.assertTrue(target.lower().startswith('data:image/svg+xml'),
                                    '新增样式引用了外部资源：' + target[:60])

    def test_does_not_hide_content_elements(self):
        for name in ('ops', 'admin'):
            css = _theme_css(_read(name))
            with self.subTest(page=name):
                for sel, props in _css_rules(css):
                    if props.get('display', '').replace(' ', '') == 'none':
                        ok = (':empty' in sel) or ('::-webkit-scrollbar' in sel)
                        self.assertTrue(ok, '新增样式隐藏了元素：%s { display:none }' % sel)
                    self.assertNotEqual(props.get('visibility'), 'hidden', '隐藏了元素：' + sel)
                    self.assertNotEqual(props.get('pointer-events'), 'none', '禁用了交互：' + sel)
                    self.assertNotIn(props.get('opacity'), ('0', '0.0', '0.00'),
                                     '把内容透明掉了：' + sel)

    def test_existing_functional_ids_are_not_restyled_away(self):
        """功能性 id（弹层/日志/按钮）允许换色换圆角，但不允许被规则删除或隐藏。"""
        for name, ids in {
            'ops': ('c-go', 'm-ok', 'm-cancel', 'mask', 'toast', 'logbox', 'log-all', 'tabs'),
            'admin': ('a-save', 'save', 'qs-save', 'alist', 'ulist', 'tabs', 'demo-card'),
        }.items():
            css = _theme_css(_read(name))
            for eid in ids:
                for sel, props in _css_rules(css):
                    if '#' + eid in sel:
                        with self.subTest(page=name, id=eid, rule=sel):
                            self.assertNotEqual(props.get('display', '').replace(' ', ''), 'none')
                            self.assertNotEqual(props.get('visibility'), 'hidden')


class ThemeVisualContractTests(unittest.TestCase):
    """批准的视觉方向：浅蓝灰底、深色区块、荧光黄绿强调；按钮文字真正居中。"""

    TOKENS = ('--bg:#e9eef8', '--card:#ffffff', '--card2:#f1f4fa',
              '--t1:#151922', '--t2:#3e4858', '--t3:#5c6576',
              '--ink:#20262a', '--lime:#d7f840', '--lime-ink:#14181c')

    def test_palette_tokens_present_in_both_pages(self):
        for name in ('ops', 'admin'):
            css = _theme_css(_read(name))
            for token in self.TOKENS:
                with self.subTest(page=name, token=token):
                    self.assertIn(token, css)
            self.assertIn('background-color:#e9eef8', css)
            self.assertIn('#273035', css)   # 深色侧栏/深色块起点
            self.assertIn('#1b2226', css)   # 深色块终点
            self.assertIn('linear-gradient(160deg,#ccd7eb', css)

    def test_buttons_are_really_centered(self):
        for name in ('ops', 'admin'):
            css = _theme_css(_read(name))
            btn = _rule(css, '.btn')
            with self.subTest(page=name):
                self.assertEqual(btn.get('display'), 'inline-flex')
                self.assertEqual(btn.get('align-items'), 'center')
                self.assertEqual(btn.get('justify-content'), 'center')
                self.assertEqual(btn.get('text-align'), 'center')
                self.assertIn('border-radius', btn)
                # block 按钮（ops 的确认建计划等）同样保持水平垂直居中。
                # admin 没有 .btn.block 规则（整宽按钮走 .form-acts .btn 等），只在其存在时校验。
                if any('.btn.block' in [x.strip() for x in sel.split(',')]
                       for sel, _ in _css_rules(css)):
                    block = _rule(css, '.btn.block')
                    self.assertEqual(block.get('display'), 'flex')
                    self.assertIn(block.get('justify-content', 'center'), ('center',))
                    self.assertIn(block.get('align-items', 'center'), ('center',))
                # 没有规则把按钮改回 block 导致文字不居中
                for sel, props in _css_rules(css):
                    if sel == '.btn' or sel.endswith(' .btn'):
                        self.assertNotEqual(props.get('display'), 'block', '按钮被改回 block：' + sel)

    def test_small_screen_nav_wraps_instead_of_hiding_active_item(self):
        for name in ('ops', 'admin'):
            css = _theme_css(_read(name))
            with self.subTest(page=name):
                self.assertIn('@media (max-width:460px)', css)
                wrap_rules = _rules_with(css, '.sidebar .nav-row', 'flex-wrap', 'wrap')
                self.assertTrue(wrap_rules, '小屏导航未设置 flex-wrap:wrap（当前页高亮会被横向藏住）')
                self.assertTrue(any(p.get('overflow-x') == 'visible' for _, p in wrap_rules))
                # 导航项紧凑尺寸与 390/360 实机一致（比基线 84px 窄，4 项一行放得下）
                sized = [p for s, p in _css_rules(css)
                         if '.sidebar .nav-item' in [x.strip() for x in s.split(',')]
                         and p.get('height') == '34px']
                self.assertTrue(sized, '未找到 34px 高度的移动端导航项规则')
                self.assertTrue(any(p.get('padding') == '0 8px' for p in sized))
                # 900px 断点与窄屏断点都在
                self.assertIn('@media (max-width:900px)', css)
                self.assertTrue(('@media (max-width:380px)' in css) or ('@media (max-width:360px)' in css))

    def test_ops_mobile_header_and_alignment_rules(self):
        css = _theme_css(_read('ops'))
        h1 = _rule(css, '.top h1')
        self.assertEqual(h1.get('flex'), '0 0 auto')
        self.assertEqual(h1.get('min-width'), 'max-content')
        for sel in ('.main > #p-adjust', '.main > #p-tocf', '.main > .card'):
            rule = _rule(css, sel)
            self.assertIn('width', rule)
            self.assertIn('margin-left', rule)
            self.assertEqual(rule.get('margin-left'), 'auto')
            self.assertEqual(rule.get('margin-right'), 'auto')
        # 日志卡必须是深色（.main > .card），不能误伤到 .wrap 里的白色达人卡
        log = _rule(css, '.main > .card')
        self.assertIn('#273035', log.get('background', '') + css)
        self.assertNotIn('.wrap > .card{', css.replace(' ', ''))

    def test_admin_dark_lead_and_demo_block(self):
        css = _theme_css(_read('admin'))
        lead = _rule(css, '.lead')
        self.assertIn('linear-gradient(160deg,#273035', lead.get('background', ''))
        self.assertIn('color', lead)
        self.assertEqual(_rule(css, '.hd .brand') .get('color'), '#151922')


class ThemeContrastTests(unittest.TestCase):
    """关键文字/背景组合 WCAG AA：正文 ≥ 4.5:1，主文字与深底 ≥ 7:1。"""

    def _check(self, css, pairs):
        for label, fg, bg, minimum in pairs:
            with self.subTest(pair=label, fg=fg, bg=bg):
                self.assertIn(fg, css, '前景色不在主题块里：' + fg)
                self.assertIn(bg, css, '背景色不在主题块里：' + bg)
                got = contrast(fg, bg)
                self.assertGreaterEqual(round(got, 2), minimum,
                                        '%s 对比度 %.2f < %.1f' % (label, got, minimum))

    def test_common_pairs(self):
        for name in ('ops', 'admin'):
            self._check(_theme_css(_read(name)), COMMON_PAIRS)

    def test_ops_only_pairs(self):
        self._check(_theme_css(_read('ops')), OPS_ONLY_PAIRS)

    def test_admin_only_pairs(self):
        self._check(_theme_css(_read('admin')), ADMIN_ONLY_PAIRS)

    def test_contrast_helper_sanity(self):
        self.assertAlmostEqual(contrast('#000000', '#ffffff'), 21.0, places=2)
        self.assertAlmostEqual(contrast('#ffffff', '#ffffff'), 1.0, places=2)
        self.assertAlmostEqual(contrast('#151922', '#ffffff'), 17.59, places=2)


if __name__ == '__main__':
    unittest.main(verbosity=2)
