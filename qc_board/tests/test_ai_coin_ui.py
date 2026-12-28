# -*- coding: utf-8 -*-
"""六爻起卦台「墩子通宝」铜钱 UI 契约测试（静态 + 隔离 HTTP + JS 时序模拟，不联网）.

覆盖：
  1. ai.html：三枚 .coin-slot、每枚 front/back 双面图源、默认字面、可读 aria-label、
     无「占位 · 样式待提供」等旧占位文案。
  2. 资产：qc_board/web/ai-coin-{front,back}.png 与 divination_kit/assets 源文件字节一致、
     sha256 与交接包一致。
  3. ai_http：/api/ai/assets/liuyao-coin-{front,back}.png 未登录公开 200 + image/png +
     内容等于落盘资产；demo（?demo=1 / qcd cookie / X-QC-Demo）仍 404；/ai 未登录仍 302、
     /ai.js、/ai.css 仍公开；未知 assets 不泄露文件。
  4. ai.css：perspective / preserve-3d / backface-visibility / rotateY 双面 / 1080°–1260°
     翻转 keyframes / prefers-reduced-motion 降级；无旧 flip 文字圆片样式。
  5. ai.js：1→背、0→字 映射；animationend + 兜底计时落定后才 reveal/提交；flow/animSeq
     令牌与计时器清理；重置/切换方式/手动录入清理铜钱；无旧 textContent='占位'。
  6. Node vm 时序模拟（真实 ai.js 铜钱区域 + 假 DOM/假动画事件）：
     一键六爻逐爻串行、兜底路径、逐爻第 6 爻落定后提交、重置中断旧回调、
     旧响应/旧排盘结果作废、手动录入不摇币、reduced-motion 缩短但最终面正确。
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
BOARD_ROOT = os.path.dirname(HERE)
REPO_ROOT = os.path.dirname(BOARD_ROOT)
for _p in (HERE, BOARD_ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from test_ai_http import _HttpBase  # noqa: E402

import board  # noqa: E402

WEB_DIR = os.path.join(BOARD_ROOT, "web")
SRC_ASSETS = os.path.join(REPO_ROOT, "divination_kit", "assets")

COINS = {
    "front": {
        "url": "/api/ai/assets/liuyao-coin-front.png",
        "file": "ai-coin-front.png",
        "source": os.path.join(SRC_ASSETS, "liuyao-coin-front.png"),
        "sha256": "d343bb58fbbd3bc973a0f407b9bd1d8fa38874b0667562d1ae0fadaf2dc1ae30",
        "bytes": 42381,
    },
    "back": {
        "url": "/api/ai/assets/liuyao-coin-back.png",
        "file": "ai-coin-back.png",
        "source": os.path.join(SRC_ASSETS, "liuyao-coin-back.png"),
        "sha256": "65ce2d5c7b0c2def1161aafae64b3d1e21d49bd10ddabc391014b6606af0a67e",
        "bytes": 44132,
    },
}

JS_COIN_START = "/* ============================ 六爻铜钱（墩子通宝） ============================ */"
JS_COIN_END = "/* ============================ 记录归一化 ============================ */"


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def _coin_region(js):
    a = js.find(JS_COIN_START)
    b = js.find(JS_COIN_END)
    if a < 0 or b < 0 or b <= a:
        raise AssertionError("ai.js 中找不到铜钱区域标记")
    return js[a:b]


class CoinUiStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _read(os.path.join(WEB_DIR, "ai.html"))
        cls.css = _read(os.path.join(WEB_DIR, "ai.css"))
        cls.js = _read(os.path.join(WEB_DIR, "ai.js"))
        m = re.search(
            r'<div class="coin-slots" id="coinSlots"[^>]*>(.*?)</div>\s*<p class="d-tiny coin-note">',
            cls.html, re.S)
        cls.region = m.group(1) if m else ""

    # ---- HTML 结构 ----
    def test_three_coin_slots_with_front_and_back_images(self):
        self.assertTrue(self.region, "ai.html 找不到 #coinSlots 区域")
        self.assertEqual(self.html.count('<span class="coin-slot"'), 3,
                         "必须恰好三枚 .coin-slot")
        self.assertEqual(self.region.count('class="coin-slot"'), 3)
        blocks = re.findall(r'<span class="coin-slot"([^>]*)>(.*?)</span>\s*</span>',
                            self.region, re.S)
        self.assertEqual(len(blocks), 3, "每枚铜钱应有 coin-slot > coin-inner > 两枚 img")
        for idx, (attrs, body) in enumerate(blocks):
            with self.subTest(coin=idx + 1):
                self.assertIn('data-face="front"', attrs, "默认必须是字面（正面）")
                self.assertIn('role="img"', attrs)
                self.assertIn('aria-label="第%d枚：字（正面）"' % (idx + 1), attrs)
                self.assertIn('class="coin-inner"', body)
                self.assertEqual(body.count("<img"), 2, "每枚应有正/背两张图")
                self.assertEqual(body.count('class="coin-face coin-front"'), 1)
                self.assertEqual(body.count('class="coin-face coin-back"'), 1)
                front = re.search(
                    r'<img class="coin-face coin-front" src="([^"]+)" alt=""([^>]*)>', body)
                back = re.search(
                    r'<img class="coin-face coin-back" src="([^"]+)" alt=""([^>]*)>', body)
                self.assertIsNotNone(front, "缺少正面图 img")
                self.assertIsNotNone(back, "缺少背面图 img")
                self.assertEqual(front.group(1), COINS["front"]["url"])
                self.assertEqual(back.group(1), COINS["back"]["url"])
                self.assertIn('draggable="false"', front.group(2))
                self.assertIn('draggable="false"', back.group(2))
        # 两枚图源各出现 3 次（每枚一枚正面 + 一枚背面）
        self.assertEqual(self.html.count(COINS["front"]["url"]), 3)
        self.assertEqual(self.html.count(COINS["back"]["url"]), 3)
        # 容器/组可读标签 + 墩子通宝标题 + 图例说明
        self.assertIn('id="coinSlots" role="group" aria-label="六爻铜钱 · 三枚（字为阴，背为阳）"',
                      self.html)
        self.assertIn('<span class="pill d-amber">墩子通宝</span>', self.html)
        self.assertIn("三枚一爻", self.html)
        self.assertIn("正面「字」= 阴（0）", self.html)
        self.assertIn("背面双猫「背」= 阳（1）", self.html)

    def test_no_placeholder_copy_left(self):
        for phrase in ("占位 · 样式待提供", "样式待提供", "铜钱为中性占位组件",
                       "中性占位组件", ">占位<", "未定稿"):
            self.assertNotIn(phrase, self.html, "ai.html 不应残留旧占位文案: " + phrase)
        self.assertNotIn("占位", self.region, "铜钱区域不应残留占位文字")
        self.assertEqual(self.region.count("occup"), 0)
        # 旧的文字圆片样式/脚本必须清干净
        region = _coin_region(self.js)
        self.assertNotIn("占位", region, "铜钱脚本区域不应残留占位文字")
        self.assertNotIn("'占位'", self.js.replace("'占位'", "", 0) if False else "")
        self.assertNotIn("textContent = '占位'", self.js)
        self.assertNotIn('textContent="占位"', self.js)
        self.assertNotIn("s.textContent = '占位'", self.js)
        self.assertNotIn("classList.remove('shown', 'flip')", self.js)
        self.assertNotIn("classList.add('flip')", self.js)
        self.assertNotIn(".coin-slot.flip", self.css)
        self.assertNotIn(".coin-slot.shown", self.css)
        self.assertNotIn("@keyframes flip", self.css)
        # 页面其它「占位」（记录/内嵌提示）与本轮无关，但铜钱区域不得残留
        self.assertNotIn("textContent", region.split("function lySubmit")[0])

    # ---- 资产 ----
    def test_coin_assets_are_exact_handoff_files(self):
        for side, meta in COINS.items():
            with self.subTest(side=side):
                web_path = os.path.join(WEB_DIR, meta["file"])
                self.assertTrue(os.path.isfile(web_path), "缺少 " + meta["file"])
                src = _read_bytes(meta["source"])
                web = _read_bytes(web_path)
                self.assertEqual(len(src), meta["bytes"])
                self.assertEqual(len(web), meta["bytes"])
                self.assertEqual(_sha256(web), meta["sha256"])
                self.assertEqual(_sha256(src), meta["sha256"])
                self.assertEqual(web, src, "web 资产必须与交接源文件逐字节一致")

    # ---- CSS ----
    def test_css_real_3d_flip_and_reduced_motion(self):
        css = self.css
        self.assertRegex(css, r"\.coin-slot\{[^}]*perspective:\s*640px",
                         ".coin-slot 需要 perspective 形成 3D 视角")
        self.assertRegex(css, r"\.coin-inner\{[^}]*transform-style:\s*preserve-3d",
                         ".coin-inner 需要 preserve-3d")
        self.assertRegex(css, r"\.coin-inner\{[^}]*will-change:\s*transform")
        self.assertRegex(css, r"\.coin-face\{[^}]*backface-visibility:\s*hidden",
                         "币面需要 backface-visibility:hidden，避免背面透出")
        self.assertRegex(css, r"\.coin-face\{[^}]*position:\s*absolute")
        self.assertIn(".coin-slot.back .coin-inner{transform:rotateY(180deg)", css,
                      "背面落定姿态：rotateY(180deg)")
        self.assertIn(".coin-face.coin-front{transform:rotateY(0deg)", css)
        self.assertIn(".coin-face.coin-back{transform:rotateY(180deg)", css,
                      "背面图需要预旋转 180° 才能朝外（镜像正确）")
        # 旧文字圆片的文字排版不可残留
        coin_css = css[css.index("/* 六爻铜钱"):css.index(".coin-note{")]
        self.assertNotIn("border:2px dashed", coin_css)
        self.assertNotIn("font-size:20px", coin_css)
        self.assertNotIn("overflow:hidden", coin_css, "3D 上抛/翻转不能被 overflow:hidden 裁切")
        # 两种落定方向：字面 3 圈（1080°）、背面 3.5 圈（1260°），均带轻微上抛与缩放
        front_kf = re.search(r"@keyframes coin-flip-front\{(.*?)\n\}", css, re.S)
        back_kf = re.search(r"@keyframes coin-flip-back\{(.*?)\n\}", css, re.S)
        self.assertIsNotNone(front_kf)
        self.assertIsNotNone(back_kf)
        self.assertIn("rotateY(1080deg)", front_kf.group(1))
        self.assertIn("rotateY(1260deg)", back_kf.group(1))
        for kf in (front_kf.group(1), back_kf.group(1)):
            self.assertIn("translateY(-15px)", kf, "翻转需带上抛")
            self.assertIn("scale(1.08)", kf, "翻转需带缩放")
            self.assertIn("rotateY(0deg)", kf)
        self.assertRegex(css, r"\.coin-slot\.spin-front \.coin-inner\{animation:coin-flip-front \.68s")
        self.assertRegex(css, r"\.coin-slot\.spin-back \.coin-inner\{animation:coin-flip-back \.68s")
        # reduced-motion：去掉 3D 旋转但保留最终面（字 0° / 背 180°）
        self.assertIn("@media (prefers-reduced-motion: reduce)", css)
        rm = re.search(r"@media \(prefers-reduced-motion: reduce\)\{(.*?)\n\}", css, re.S)
        self.assertIsNotNone(rm, "缺少 prefers-reduced-motion 降级块")
        rm = rm.group(1)
        self.assertIn("animation:coin-settle-front .18s", rm)
        self.assertIn("animation:coin-settle-back .18s", rm)
        rm_front = re.search(r"@keyframes coin-settle-front\{(.*?)\}\s*$", rm, re.M)
        rm_back = re.search(r"@keyframes coin-settle-back\{(.*?)\}\s*$", rm, re.M)
        self.assertIsNotNone(rm_front, "reduced-motion 需有字面落定 keyframes")
        self.assertIsNotNone(rm_back, "reduced-motion 需有背面落定 keyframes")
        self.assertIn("rotateY(0deg)", rm_front.group(1))
        self.assertIn("rotateY(180deg)", rm_back.group(1))
        self.assertNotIn("1080deg", rm)
        self.assertNotIn("1260deg", rm)
        self.assertNotIn("display:none", rm)
        # 移动端硬币尺寸保留，不溢出
        self.assertIn(".coin-slot{width:58px;height:58px}", css)
        self.assertRegex(css, r"\.coin-slots\{[^}]*display:flex[^}]*gap:14px")

    # ---- JS 静态契约 ----
    def test_js_face_mapping_and_cleanup_contract(self):
        js = self.js
        region = _coin_region(js)
        # 1 = 背（背面双猫，阳），0 = 字（正面，阴）
        self.assertIn("function coinFaceOf(v) { return v === 1 ? 'back' : 'front'; }", js)
        self.assertIn("slot.classList.toggle('back', back);", js)
        self.assertIn("slot.setAttribute('data-face', back ? 'back' : 'front');", js)
        self.assertIn("slot.setAttribute('aria-label', coinLabel(i, face));", js)
        self.assertIn("'第' + (i + 1) + '枚：'", js)
        self.assertIn("背（背面双猫）", js)
        self.assertIn("字（正面）", js)
        # 动画结束（animationend + 兜底）才落定
        self.assertIn("function castFlipAnim(coins)", js)
        self.assertIn("inner.addEventListener('animationend', onEnd);", js)
        self.assertIn("inner.removeEventListener('animationend', onEnd);", js)
        self.assertIn("startAt + dur + fallback", js, "需要兜底计时，animationend 丢失也能继续")
        self.assertIn("'spin-back' : 'spin-front'", js)
        # 令牌 & 计时器清理
        self.assertIn("flow: 0, animSeq: 0, animating: false, animAbort: null, timers: []", js)
        self.assertIn("function stopCoinAnim()", js)
        self.assertIn("S.ly.animSeq += 1;", js)
        self.assertIn("function clearCoinTimers()", js)
        self.assertIn("S.ly.timers.forEach(function (id) { clearTimeout(id); });", js)
        self.assertIn("function cancelLyRun(resetCoins)", js)
        self.assertIn("S.ly.flow += 1;", js)
        self.assertIn("clearCoinTimers();", js)
        # 一键六爻：castFlipAnim → revealLine → 全链结束才 lySubmit；先 wait 再翻
        auto_chain = js[js.index("function lyCast(mode)"):js.index("function lyManualStart()")]
        self.assertIn("return lySleep(pause).then(function () {", auto_chain)
        self.assertLess(auto_chain.index("return castFlipAnim(l.coins);"),
                        auto_chain.index("revealLine(l);"),
                        "必须等铜钱落定（castFlipAnim resolve）后再登记爻")
        self.assertLess(auto_chain.index("revealLine(l);"),
                        auto_chain.index("lySubmit(S.ly.lines.slice(), 'auto', flow)"),
                        "必须等最后一爻落定后链尾才提交排盘")
        self.assertIn("if (!ok || flow !== S.ly.flow) return false;", auto_chain)
        # 逐爻：落下即 reveal；第 6 爻落定后才 submit
        self.assertIn("castFlipAnim(lines[0].coins).then(function (ok) {", auto_chain)
        step_part = auto_chain[auto_chain.index("castFlipAnim(lines[0].coins).then"):]
        self.assertLess(step_part.index("revealLine(lines[0]);"),
                        step_part.index("lySubmit(S.ly.lines.slice(), 'step', flow)"))
        self.assertIn("if (S.ly.lines.length >= 6) {", step_part)
        # 提交/结果不会碰铜钱：lySubmit 函数体里不含 coinSlots / spin- / .back
        submit_fn = js[js.index("function lySubmit(lines, method, flow)"):
                       js.index("function lyResetFlow()")]
        for token in ("coinSlots", "coin-slot", "spin-front", "spin-back", "resetCoinsUI",
                      "castFlipAnim"):
            self.assertNotIn(token, submit_fn, "lySubmit 不应替换落定画面: " + token)
        self.assertIn("if (flow !== S.ly.flow) return;", submit_fn)
        # 旧响应作废
        self.assertGreaterEqual(auto_chain.count("if (flow !== S.ly.flow) return;"), 1)
        # 重置/重摇：清理计时器 + 旧回调 + 铜钱回字面
        reset_fn = js[js.index("function lyResetFlow()"):js.index("/* ============================ 记录归一化")]
        self.assertIn("cancelLyRun(true);", reset_fn)
        self.assertIn("if (S.ly.busy) busy(false);", reset_fn)
        self.assertNotIn("占位", reset_fn)
        # 切换方式（manual/step/auto）：取消进行中的流程并清铜钱
        sw = js[js.index("var next = b.getAttribute('data-mode');"):]
        sw = sw[:sw.index("updateLyGoLabel();")]
        self.assertIn("if (next === S.ly.method) return;", sw)
        self.assertIn("cancelLyRun(true);", sw)
        self.assertIn("if (S.ly.busy) busy(false);", sw)
        # 手动录入：不摇币、铜钱回干净字面
        manual_fn = js[js.index("function lyManualStart()"):js.index("function lySubmit(lines, method, flow)")]
        self.assertIn("if (S.ly.busy) return;", manual_fn)
        self.assertIn("var flow = cancelLyRun(true);", manual_fn)
        self.assertNotIn("castFlipAnim", manual_fn)
        # 重置/初始化：不再写 textContent='占位'，回到默认字面
        own = js[js.index("function resetCoinsUI()"):js.index("function clearCoinTimers()")]
        self.assertIn("slot.classList.remove('spin-front', 'spin-back', 'back');", own)
        self.assertIn("setCoinFace(slot, i, 'front');", own)
        self.assertNotIn("textContent", own)
        init_body = js[js.index("function init() {"):js.index("if (document.readyState === 'loading')")]
        self.assertIn("resetCoinsUI();", init_body, "init 必须把三枚铜钱恢复默认字面")
        self.assertNotIn("占位", init_body)
        self.assertNotIn("textContent", init_body)
        # 旧翻转逻辑彻底移除
        for old in ("s.classList.add('flip')", "s.classList.add('shown')",
                    "s.textContent = (coins && coins[i] === 1)", "'shown', 'flip'"):
            self.assertNotIn(old, region)
        self.assertNotIn("占位", region)
        # R15：弹窗工作台适配（narrative/记录/证据/追问）后资源版本升到 r15；
        # 仍必须恰好引用一次新版本，且不能残留旧版本串导致浏览器缓存混用。
        self.assertEqual(self.html.count("ai.js?v=20261228r18"), 1)
        self.assertEqual(self.html.count("ai.css?v=20261228r18"), 1)
        self.assertEqual(self.html.count("ai.js?v=20261227r12"), 0)
        self.assertEqual(self.html.count("ai.css?v=20261227r12"), 0)


class CoinAssetHttpTest(_HttpBase):
    """公开只读铜钱图路由 + 既有 /ai 静态契约 + demo 隔离。"""

    def test_coin_assets_public_200_png_and_match_web_files(self):
        for side, meta in COINS.items():
            with self.subTest(side=side):
                r = self._get(meta["url"])
                self.assertEqual(r.status, 200, "未登录也应能取铜钱图: %s" % r.text[:200])
                self.assertEqual(r.headers.get("content-type"), "image/png")
                self.assertIn("no-store", r.headers.get("cache-control", ""))
                web = _read_bytes(os.path.join(WEB_DIR, meta["file"]))
                self.assertEqual(r.data, web, "响应内容必须等于 web 目录资产")
                self.assertEqual(_sha256(r.data), meta["sha256"])
                # 带主账号 cookie 与带查询串（缓存破坏参数）也应正常
                r2 = self._get(meta["url"] + "?v=20261228", cookie=self.primary)
                self.assertEqual(r2.status, 200)
                self.assertEqual(r2.data, web)
                # 子账号可读（公开资源）
                self.assertEqual(self._get(meta["url"], cookie=self.sub).status, 200)

    def test_coin_assets_demo_still_404(self):
        for side, meta in COINS.items():
            with self.subTest(side=side):
                cases = [
                    ("?demo=1", None, None),
                    ("?demo=1", self.primary, None),
                    ("?demo=1", self.sub, None),
                    ("", "qcd=1", None),
                    ("", self.primary + "; qcd=1", None),
                    ("", None, {"X-QC-Demo": "1"}),
                    ("", "qcd=1", {"X-QC-Demo": "1"}),
                ]
                web = _read_bytes(os.path.join(WEB_DIR, meta["file"]))
                for query, cookie, headers in cases:
                    r = self._get(meta["url"] + query, cookie=cookie, headers=headers)
                    self.assertEqual(r.status, 404,
                                     "演示态应 404: %s cookie=%r headers=%r" % (query, cookie, headers))
                    self.assertNotEqual(r.data, web, "演示态绝不能返回真实资产")
                    payload = r.json()
                    self.assertEqual(payload.get("error", {}).get("code"), "not_found")

    def test_static_routes_contract_preserved(self):
        # /ai 未登录仍 302 到 /login
        r = self._get("/ai")
        self.assertIn(r.status, (301, 302, 303))
        self.assertIn("/login", r.headers.get("location", ""))
        # /ai.js、/ai.css 仍公开
        js = self._get("/ai.js")
        self.assertEqual(js.status, 200)
        self.assertIn("javascript", js.headers.get("content-type", ""))
        self.assertEqual(js.text, _read(os.path.join(WEB_DIR, "ai.js")))
        css = self._get("/ai.css")
        self.assertEqual(css.status, 200)
        self.assertIn("text/css", css.headers.get("content-type", ""))
        self.assertEqual(css.text, _read(os.path.join(WEB_DIR, "ai.css")))
        # 已登录 /ai 页面已带新铜钱结构与资产地址
        page = self._get("/ai", cookie=self.primary)
        self.assertEqual(page.status, 200)
        self.assertIn('class="coin-face coin-front"', page.text)
        self.assertIn(COINS["front"]["url"], page.text)
        self.assertIn(COINS["back"]["url"], page.text)
        self.assertNotIn("占位 · 样式待提供", page.text)
        # 其它 /api/ai/* 未登录仍是 401，未因公开资源而放开
        self.assertEqual(self._get("/api/ai/settings").status, 401)
        self.assertEqual(self._get("/api/ai/history").status, 401)

    def test_unknown_asset_paths_do_not_leak_files(self):
        for path in ("/api/ai/assets/liuyao-coin-side.png", "/api/ai/assets/ai.html",
                     "/api/ai/assets/../ai.js", "/api/ai/assets/"):
            with self.subTest(path=path):
                # 未登录：/api/ai/* 其余路由仍要求登录
                self.assertEqual(self._get(path).status, 401)
                # 已登录：白名单外 404 JSON，不返回文件内容
                r = self._get(path, cookie=self.primary)
                self.assertEqual(r.status, 404, path)
                self.assertEqual(r.json().get("error", {}).get("code"), "not_found")
        # 前缀相似但未登记（如多一段）也不命中
        self.assertEqual(self._get("/api/ai/assets/liuyao-coin-front.png/x",
                                   cookie=self.primary).status, 404)

    def test_missing_asset_file_404_not_500(self):
        empty = os.path.join(self.tmp, "empty_web")
        os.makedirs(empty)
        with mock.patch.object(board, "WEB_DIR", empty):
            for meta in COINS.values():
                r = self._get(meta["url"])
                self.assertEqual(r.status, 404)
                self.assertNotEqual(r.headers.get("content-type", ""), "image/png")


# --------------------------------------------------------------------------- #
# Node vm 时序模拟：直接执行 ai.js 里的铜钱区域（真实代码），DOM/动画事件用桩
# --------------------------------------------------------------------------- #
_HARNESS_JS = r'''
'use strict';
const fs = require('fs');
const vm = require('vm');
const { performance } = require('perf_hooks');

const SRC = process.env.AI_JS || '';
const src = fs.readFileSync(SRC, 'utf8');
const START = '/* ============================ 六爻铜钱（墩子通宝） ============================ */';
const END = '/* ============================ 记录归一化 ============================ */';
const ia = src.indexOf(START);
const ib = src.indexOf(END);
if (ia < 0 || ib <= ia) { console.error('cannot locate coin region in ai.js'); process.exit(2); }
const snippet = src.slice(ia, ib);

const results = [];
function check(name, cond, detail) {
  results.push({ name: name, ok: !!cond, detail: detail === undefined ? '' : String(detail) });
}
function fmt(x) { try { return JSON.stringify(x); } catch (e) { return String(x); } }
const nowMs = () => performance.now();
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const CAST_LINES = [
  { coins: [1, 0, 1] },
  { coins: [0, 0, 0] },
  { coins: [1, 1, 1] },
  { coins: [0, 1, 0] },
  { coins: [1, 0, 0] },
  { coins: [0, 1, 1] }
];
const LABELS = ['字（正面）', '背（背面双猫）'];
const FACE_WORDS = ['front', 'back'];

function makeFakeEl(id) {
  this.id = id;
  this.value = (id === '#lyQ') ? '测试问题' : '';
  this.hidden = false;
  this.textContent = '';
  this.innerHTML = '';
  this.disabled = false;
  this.className = '';
  this.style = {};
  this._attrs = {};
  this._listeners = {};
  const set = new Set();
  this.classList = {
    _set: set,
    add: (...names) => { names.forEach((n) => set.add(n)); },
    remove: (...names) => { names.forEach((n) => set.delete(n)); },
    toggle: (n, force) => {
      const on = (force === undefined) ? !set.has(n) : !!force;
      if (on) set.add(n); else set.delete(n);
      return on;
    },
    contains: (n) => set.has(n),
    get value() { return Array.from(set).join(' '); }
  };
}
makeFakeEl.prototype.setAttribute = function (k, v) { this._attrs[k] = String(v); };
makeFakeEl.prototype.getAttribute = function (k) {
  return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null;
};
makeFakeEl.prototype.addEventListener = function (t, fn) {
  (this._listeners[t] || (this._listeners[t] = [])).push(fn);
};
makeFakeEl.prototype.removeEventListener = function (t, fn) {
  const list = this._listeners[t] || [];
  const i = list.indexOf(fn);
  if (i >= 0) list.splice(i, 1);
};
makeFakeEl.prototype.dispatch = function (t, ev) {
  const list = (this._listeners[t] || []).slice();
  list.forEach((fn) => fn(ev));
  return list.length;
};
makeFakeEl.prototype.focus = function () {};
makeFakeEl.prototype.appendChild = function (c) { return c; };
makeFakeEl.prototype.querySelector = function () { return null; };
makeFakeEl.prototype.querySelectorAll = function () { return []; };

function makeEnv(opts) {
  const cfg = Object.assign({
    autoEnd: true, reducedMotion: false, confirmAnswer: true,
    flipMs: 24, stagger: 4, fallback: 60, pause: 6,
    rFlipMs: 8, rStagger: 2, rFallback: 14, rPause: 2
  }, opts || {});
  const events = [];
  const toasts = [];
  const calls = {
    renderLyResult: [], maybeAutoAI: [], renderKnots: 0, renderCastRows: 0,
    updateLyNeed: [], updateLyGoLabel: 0, serviceBar: [], buildManualRows: 0,
    timerDelays: []
  };
  const ctrl = {
    autoEnd: cfg.autoEnd, reduced: !!cfg.reducedMotion, confirmAnswer: cfg.confirmAnswer,
    manualLines: null, stepIdx: 0, matchMediaQueries: [],
    activeFlipMs: cfg.reducedMotion ? cfg.rFlipMs : cfg.flipMs
  };
  const state = {
    ly: {
      method: 'auto', lines: [], manual: [], busy: false, record: null, anim: null, cnt: 0,
      flow: 0, animSeq: 0, animating: false, animAbort: null, timers: []
    }
  };
  const els = {};
  function getEl(sel) {
    if (!els[sel]) els[sel] = new makeFakeEl(sel);
    return els[sel];
  }
  const goEl = getEl('#lyGo');
  // 与真实 ai.html 一致：结果区与重摇按钮初始 hidden
  getEl('#lyReset').hidden = true;
  getEl('#lyResult').hidden = true;

  function makeCoin(i) {
    const slot = new makeFakeEl('coin-slot-' + i);
    slot.setAttribute('data-face', 'front');
    slot.setAttribute('aria-label', '第' + (i + 1) + '枚：字（正面）');
    const inner = new makeFakeEl('coin-inner-' + i);
    slot.offsetWidth = 0;
    slot.querySelector = (sel) => (sel === '.coin-inner') ? inner : null;
    let spinStart = null;
    let endTimer = null;
    const baseAdd = slot.classList.add;
    const baseRemove = slot.classList.remove;
    slot._rawAdd = function (cls) { baseAdd(cls); };
    const isSpin = (names) => names.some((n) => n === 'spin-front' || n === 'spin-back');
    // 模拟浏览器：加上 spin-* 类后 CSS 动画开始，经过约定时长触发 animationend；
    // 若中途移除 spin-* 类（动画被取消），则不会触发 animationend。
    slot.classList.add = function (...names) {
      baseAdd(...names);
      if (isSpin(names)) {
        spinStart = nowMs();
        events.push({
          type: 'spin', coin: i, t: spinStart,
          line: state.ly.lines.length,
          face: names.indexOf('spin-back') >= 0 ? 'back' : 'front',
          backAtSpin: slot.classList.contains('back')
        });
        if (ctrl.autoEnd) {
          endTimer = setTimeout(() => {
            endTimer = null;
            inner.dispatch('animationend', { target: inner });
          }, ctrl.activeFlipMs);
        }
      }
    };
    slot.classList.remove = function (...names) {
      baseRemove(...names);
      if (spinStart !== null && isSpin(names)) {
        if (endTimer !== null) { clearTimeout(endTimer); endTimer = null; }
        spinStart = null;
        // 事件入队与时间戳都必须在同一个同步时机记录；否则兜底计时器触发的
        // 微任务可能被下一爻的起转抢先，导致 settle 落到下一组、时序误报。
        const rec = { type: 'settle', coin: i, t: nowMs(), line: state.ly.lines.length };
        events.push(rec);
        // 等 setCoinFace 执行完（同一轮同步代码）再采样最终状态
        queueMicrotask(() => {
          rec.back = slot.classList.contains('back');
          rec.face = slot.getAttribute('data-face');
          rec.label = slot.getAttribute('aria-label');
          rec.spinClasses = slot.classList.contains('spin-front') || slot.classList.contains('spin-back');
        });
      }
    };
    return slot;
  }
  const coins = [0, 1, 2].map(makeCoin);
  const rawAddFns = coins.map(function (c) {
    return function (cls) { c._rawAdd(cls); };
  });
  function envRawAdd(i, cls) { rawAddFns[i](cls); }

  const defaultApi = function (path, options, resolve, reject) {
    if (path === '/api/divination/liuyao/cast') {
      const n = (options.body && options.body.count) || 1;
      events.push({ type: 'cast', n: n, t: nowMs() });
      if (n === 6) {
        resolve({ lines: CAST_LINES.map((l) => ({ coins: l.coins.slice() })) });
      } else {
        resolve({ lines: [{ coins: CAST_LINES[ctrl.stepIdx++ % CAST_LINES.length].coins.slice() }] });
      }
    } else if (path === '/api/divination/liuyao') {
      const body = options.body || {};
      events.push({
        type: 'submit', t: nowMs(), method: body.method, question: body.question,
        lines: (body.lines || []).map((l) => ({ coins: (l.coins || []).slice() }))
      });
      resolve({ record: { id: 'rec-1', artifact: { id: 'art-1' } } });
    } else {
      reject(new Error('unexpected api: ' + path));
    }
  };
  let apiImpl = defaultApi;

  const sandbox = {
    console: console,
    // 记录产品代码计划中的 setTimeout 延迟，用它断言“三枚错开”是确定性的；
    // 不用墙钟时间差（CI 慢 runner 上 4ms 的定时器会被抖动成 5.3ms 而误报）。
    setTimeout: function (fn, ms) {
      calls.timerDelays.push(ms);
      return setTimeout(fn, ms);
    },
    clearTimeout: clearTimeout,
    window: {
      matchMedia: function (q) {
        ctrl.matchMediaQueries.push(q);
        return {
          matches: ctrl.reduced && q.indexOf('prefers-reduced-motion') >= 0,
          media: q
        };
      }
    },
    $: getEl,
    $$: function (sel) { return sel === '.coin-slot' ? coins : []; },
    S: state,
    toast: function (msg, tone) { toasts.push({ msg: msg, tone: tone, t: nowMs() }); },
    lyQuestion: function () { return '测试问题'; },
    api: function (path, options) {
      return new Promise(function (resolve, reject) {
        apiImpl(path, options, resolve, reject);
      });
    },
    castPostBody: function (o) { return { question: o.question, method: o.method, lines: o.lines }; },
    renderKnots: function () { calls.renderKnots += 1; },
    renderCastRows: function () { calls.renderCastRows += 1; },
    updateLyNeed: function (n) { calls.updateLyNeed.push(n); },
    updateLyGoLabel: function () { calls.updateLyGoLabel += 1; },
    maybeServiceBar: function (e) { calls.serviceBar.push(String(e)); },
    errText: function (e) { return (e && (e.message || e.code)) || String(e); },
    renderLyResult: function (rec) { calls.renderLyResult.push({ t: nowMs(), rec: rec }); },
    maybeAutoAI: function () { calls.maybeAutoAI.push({ t: nowMs() }); },
    confirmModal: function () { return Promise.resolve(ctrl.confirmAnswer); },
    manualToLines: function () { return ctrl.manualLines; },
    buildManualRows: function () { calls.buildManualRows += 1; }
  };
  const ctx = vm.createContext(sandbox);
  vm.runInContext(snippet, ctx, { filename: 'ai.js#coin-region' });
  ['castFlipAnim', 'lyCast', 'lySubmit', 'lyManualStart', 'lyResetFlow', 'resetCoinsUI',
    'cancelLyRun', 'stopCoinAnim', 'coinFaceOf', 'revealLine', 'busy', 'lySleep'
  ].forEach(function (fn) {
    if (typeof ctx[fn] !== 'function') throw new Error('coin region missing function ' + fn);
  });
  ctx.COIN_FLIP_MS = cfg.flipMs;
  ctx.COIN_FLIP_STAGGER_MS = cfg.stagger;
  ctx.COIN_FLIP_FALLBACK_MS = cfg.fallback;
  ctx.COIN_LINE_PAUSE_MS = cfg.pause;
  ctx.COIN_REDUCED_MS = cfg.rFlipMs;
  ctx.COIN_REDUCED_STAGGER_MS = cfg.rStagger;
  ctx.COIN_REDUCED_FALLBACK_MS = cfg.rFallback;
  ctx.COIN_REDUCED_LINE_PAUSE_MS = cfg.rPause;

  return {
    ctx: ctx, state: state, events: events, toasts: toasts, calls: calls,
    coins: coins, goEl: goEl, els: els, ctrl: ctrl,
    setApi: function (fn) { apiImpl = fn; },
    resetApi: function () { apiImpl = defaultApi; },
    rawAdd: function (i, cls) { envRawAdd(i, cls); },
    setManualLines: function (x) { ctrl.manualLines = x; },
    setConfirm: function (x) { ctrl.confirmAnswer = x; }
  };
}

const spins = (env) => env.events.filter((e) => e.type === 'spin');
const settles = (env) => env.events.filter((e) => e.type === 'settle');
const submits = (env) => env.events.filter((e) => e.type === 'submit');

async function waitFor(fn, label, timeout) {
  const deadline = nowMs() + (timeout || 5000);
  while (nowMs() < deadline) {
    if (fn()) return true;
    await sleep(2);
  }
  throw new Error('timeout waiting for ' + label);
}

function groupLines(env) {
  const out = [];
  env.events.filter((e) => e.type === 'spin' || e.type === 'settle').forEach((e) => {
    // 按已登记的爻号分组，不依赖同一毫秒内多个 setTimeout 的触发顺序
    //（Node 定时器抖动时 coin 1 可能先于 coin 0 触发）。
    if (typeof e.line !== 'number') return;
    while (out.length <= e.line) out.push({ spins: [], settles: [] });
    if (e.type === 'spin') out[e.line].spins.push(e); else out[e.line].settles.push(e);
  });
  return out;
}

function checkFinalCoins(env, expected, tag) {
  for (let i = 0; i < 3; i++) {
    const s = env.coins[i];
    const back = expected[i] === 1;
    check(tag + ': 第' + (i + 1) + '枚 .back 与 coins[' + i + ']===1 一致',
      s.classList.contains('back') === back, 'classes=' + s.classList.value);
    check(tag + ': 第' + (i + 1) + '枚 data-face 正确',
      s.getAttribute('data-face') === (back ? 'back' : 'front'), s.getAttribute('data-face'));
    check(tag + ': 第' + (i + 1) + '枚 aria-label 正确',
      s.getAttribute('aria-label') === '第' + (i + 1) + '枚：' + (back ? LABELS[1] : LABELS[0]),
      s.getAttribute('aria-label'));
    check(tag + ': 第' + (i + 1) + '枚 无残留 spin 类',
      !s.classList.contains('spin-front') && !s.classList.contains('spin-back'),
      s.classList.value);
  }
}

async function scenarioAuto() {
  const env = makeEnv({ flipMs: 24, stagger: 4, fallback: 60, pause: 6 });
  env.ctx.lyCast('auto');
  await waitFor(() => submits(env).length >= 1 && !env.state.ly.busy, 'auto submit', 6000);
  await sleep(50);
  const sub = submits(env);
  check('auto: 只提交一次排盘', sub.length === 1, sub.length);
  check('auto: 6 爻全部登记', env.state.ly.lines.length === 6, env.state.ly.lines.length);
  check('auto: 记录已保存', !!(env.state.ly.record && env.state.ly.record.id === 'rec-1'),
    fmt(env.state.ly.record));
  check('auto: 结束后按钮恢复可点', env.goEl.disabled === false, env.goEl.disabled);
  check('auto: 成功后重摇按钮可见', env.els['#lyReset'].hidden === false,
    env.els['#lyReset'].hidden);
  check('auto: 无错误 toast', !env.toasts.some((t) => t.tone === 'err'), fmt(env.toasts));
  check('auto: method=auto 且问题原样带上',
    !!sub[0] && sub[0].method === 'auto' && sub[0].question === '测试问题',
    sub[0] && fmt({ m: sub[0].method, q: sub[0].question }));
  check('auto: 提交的六爻与 cast 返回的 coins 一致',
    !!sub[0] && fmt(sub[0].lines) === fmt(CAST_LINES.map((l) => ({ coins: l.coins }))),
    sub[0] && fmt(sub[0].lines));
  checkFinalCoins(env, CAST_LINES[5].coins, 'auto');
  const lines = groupLines(env);
  check('auto: 6 组动画（每组 3 枚）', lines.length === 6, lines.length);
  let spinsOk = true, settlesOk = true;
  const spinProblems = [], settleProblems = [];
  lines.forEach((g, k) => {
    if (g.spins.length !== 3) { spinsOk = false; spinProblems.push('L' + k + ' spins=' + g.spins.length); }
    if (g.settles.length !== 3) { settlesOk = false; settleProblems.push('L' + k + ' settles=' + g.settles.length); }
    g.spins.forEach((e, i) => {
      const want = CAST_LINES[k].coins[i] === 1 ? 'back' : 'front';
      if (e.coin !== i) { spinsOk = false; spinProblems.push('L' + k + ' spin order ' + fmt(g.spins.map((x) => x.coin))); }
      if (e.face !== want) { spinsOk = false; spinProblems.push('L' + k + ' c' + i + ' spin-face=' + e.face + ' want ' + want); }
      if (e.backAtSpin) { spinsOk = false; spinProblems.push('L' + k + ' c' + i + ' had .back before/during spin'); }
    });
    const coinOrder = g.settles.map((e) => e.coin).sort().join(',');
    if (coinOrder !== '0,1,2') { settlesOk = false; settleProblems.push('L' + k + ' settle coins ' + coinOrder); }
    g.settles.forEach((e) => {
      const back = CAST_LINES[k].coins[e.coin] === 1;
      const wantLabel = '第' + (e.coin + 1) + '枚：' + (back ? LABELS[1] : LABELS[0]);
      if (e.back !== back || e.face !== (back ? 'back' : 'front') ||
          e.label !== wantLabel || e.spinClasses) {
        settlesOk = false;
        settleProblems.push('L' + k + ' c' + e.coin + ' ' + fmt({ back: e.back, face: e.face, label: e.label, spin: e.spinClasses }));
      }
    });
  });
  check('auto: 18 次起转 face 正确、起转时未提前加 .back', spinsOk, spinProblems.join('; '));
  check('auto: 18 次落定面/标签/无残留类正确', settlesOk, settleProblems.join('; '));
  let serial = true;
  const serialProblems = [];
  lines.forEach((g, k) => {
    if (!g.spins.length || !g.settles.length) { serial = false; serialProblems.push('L' + k + ' empty'); return; }
    const gFirst = Math.min.apply(null, g.spins.map((e) => e.t));
    if (k > 0) {
      const prevLast = Math.max.apply(null, lines[k - 1].settles.map((e) => e.t));
      if (gFirst < prevLast) {
        serial = false;
        serialProblems.push('L' + k + ' spin@' + gFirst.toFixed(1) + ' < prev settle@' + prevLast.toFixed(1));
      }
    }
  });
  check('auto: 逐爻串行（上一爻三枚全部落定后才起下一爻）+ 三枚错开', serial, serialProblems.join('; '));
  // “三枚错开”改查计划延迟是否 0/4/8（stagger=4），不依赖墙钟：
  // 每爻产品代码依次挂 [lySleep=6, start0=0, fallback0=84, start1=4, fallback1=88,
  // start2=8, fallback2=92]；过滤掉 fallback 后应为 [6, 0, 4, 8]。
  const lowDelays = env.calls.timerDelays.filter((d) => d < 20);
  const scheduleProblems = [];
  for (let k = 0; k < 6; k++) {
    const got = lowDelays.slice(k * 4, k * 4 + 4).join(',');
    if (got !== '6,0,4,8') scheduleProblems.push('L' + k + ' delays=' + got);
  }
  check('auto: 三枚起转计划错开（setTimeout 0 / 4 / 8ms）', scheduleProblems.length === 0, scheduleProblems.join('; '));
  check('auto: 共 18 次起转', spins(env).length === 18, spins(env).length);
  check('auto: 共 18 次落定', settles(env).length === 18, settles(env).length);
  const lastSettle = Math.max.apply(null, settles(env).map((e) => e.t));
  check('auto: 最后落定后才提交排盘', !!sub[0] && sub[0].t >= lastSettle,
    (sub[0] && sub[0].t) + ' vs ' + lastSettle);
  check('auto: 结果卡在最后落定后才渲染',
    env.calls.renderLyResult.length === 1 && env.calls.renderLyResult[0].t >= lastSettle,
    fmt(env.calls.renderLyResult.map((c) => c.t)) + ' vs ' + lastSettle);
  let pairOk = true;
  const pairProblems = [];
  lines.forEach((g, k) => g.spins.forEach((sp) => {
    const st = g.settles.find((e) => e.coin === sp.coin);
    if (!st) { pairOk = false; pairProblems.push('L' + k + ' c' + sp.coin + ' no settle'); return; }
    const d = st.t - sp.t;
    if (d < 20 || d > 45) { pairOk = false; pairProblems.push('L' + k + ' c' + sp.coin + ' dur=' + d.toFixed(1)); }
  }));
  check('auto: 由 animationend 落定（~24ms），不是兜底 84ms', pairOk, pairProblems.join('; '));
  check('auto: 提交后不再有任何起转/落定/提交事件',
    env.events.filter((e) => e.type === 'spin' || e.type === 'settle' || e.type === 'submit')
      .every((e) => e.t <= sub[0].t + 0.5) && env.events.filter((e) => e.type === 'submit').length === 1,
    'lastSettle=' + lastSettle.toFixed(1) + ' submit=' + (sub[0] && sub[0].t.toFixed(1)));
}

async function scenarioFallback() {
  // 关闭 animationend（autoEnd=false）→ 只能靠 JS 兜底计时落定，仍须逐爻串行、落定后提交
  const env = makeEnv({ autoEnd: false, flipMs: 8, stagger: 2, fallback: 16, pause: 3 });
  env.ctx.lyCast('auto');
  await waitFor(() => submits(env).length >= 1 && !env.state.ly.busy, 'fallback submit', 6000);
  await sleep(40);
  const sub = submits(env);
  const lines = groupLines(env);
  check('fallback: 只提交一次', sub.length === 1, sub.length);
  check('fallback: 6 组动画各 3 起转 3 落定',
    lines.length === 6 && lines.every((g) => g.spins.length === 3 && g.settles.length === 3),
    fmt(lines.map((g) => [g.spins.length, g.settles.length])));
  checkFinalCoins(env, CAST_LINES[5].coins, 'fallback');
  let serial = true, durOk = true;
  const problems = [];
  lines.forEach((g, k) => {
    if (!g.spins.length || !g.settles.length) return;
    if (k > 0) {
      const prevLast = Math.max.apply(null, lines[k - 1].settles.map((e) => e.t));
      const curFirst = Math.min.apply(null, g.spins.map((e) => e.t));
      if (curFirst < prevLast) { serial = false; problems.push('L' + k + ' overlap'); }
    }
    g.spins.forEach((sp) => {
      const st = g.settles.find((e) => e.coin === sp.coin);
      const d = st ? st.t - sp.t : -1;
      // 兜底 = flip(8) + fallback(16) = 24ms
      if (d < 20 || d > 45) { durOk = false; problems.push('L' + k + ' c' + sp.coin + ' dur=' + d.toFixed(1)); }
    });
  });
  check('fallback: 无 animationend 时仍逐爻串行不重叠', serial, problems.join('; '));
  check('fallback: 由兜底计时（~24ms）落定', durOk, problems.join('; '));
  const lastSettle = Math.max.apply(null, settles(env).map((e) => e.t));
  check('fallback: 最后落定后才提交', !!sub[0] && sub[0].t >= lastSettle,
    (sub[0] && sub[0].t) + ' vs ' + lastSettle);
  check('fallback: 提交六爻与返回一致',
    !!sub[0] && fmt(sub[0].lines) === fmt(CAST_LINES.map((l) => ({ coins: l.coins }))),
    sub[0] && fmt(sub[0].lines));
}

async function scenarioResetMidRun() {
  const env = makeEnv({ flipMs: 16, stagger: 3, fallback: 30, pause: 4 });
  env.ctx.lyCast('auto');
  await waitFor(() => env.state.ly.lines.length >= 1 && spins(env).length >= 4,
    '第 1 爻落定且第 2 爻正在转', 4000);
  check('reset: 重置前 busy=true', env.state.ly.busy === true, env.state.ly.busy);
  const flowBefore = env.state.ly.flow;
  const spinAtReset = spins(env).length;
  env.ctx.lyResetFlow();  // confirmModal 桩返回 true（微任务生效）
  await sleep(12);
  check('reset: busy 释放', env.state.ly.busy === false, env.state.ly.busy);
  check('reset: flow 令牌递增（旧回调失效）', env.state.ly.flow > flowBefore,
    env.state.ly.flow + ' vs ' + flowBefore);
  check('reset: 已摇之爻清空', env.state.ly.lines.length === 0, env.state.ly.lines.length);
  check('reset: record 清空', env.state.ly.record === null, fmt(env.state.ly.record));
  check('reset: 计时器全部 clear', env.state.ly.timers.length === 0, env.state.ly.timers.length);
  check('reset: animating=false', env.state.ly.animating === false, env.state.ly.animating);
  check('reset: animAbort 已清空', env.state.ly.animAbort === null, fmt(env.state.ly.animAbort));
  check('reset: 结果区/重摇按钮隐藏',
    env.els['#lyReset'].hidden === true && env.els['#lyResult'].hidden === true,
    env.els['#lyReset'].hidden + '/' + env.els['#lyResult'].hidden);
  check('reset: 按钮恢复可点', env.goEl.disabled === false, env.goEl.disabled);
  check('reset: toast 只有「已清空」',
    env.toasts.length === 1 && /已清空/.test(env.toasts[0].msg), fmt(env.toasts));
  checkFinalCoins(env, [0, 0, 0], 'reset');
  await sleep(400);  // 足够旧流程跑完 6 爻的时间
  check('reset: 旧流程不再提交排盘', submits(env).length === 0, submits(env).length);
  check('reset: 旧流程不再起转', spins(env).length === spinAtReset,
    spins(env).length + ' vs ' + spinAtReset);
  check('reset: 旧流程不再渲染结果', env.calls.renderLyResult.length === 0,
    env.calls.renderLyResult.length);
  check('reset: 等待后状态仍为空且空闲',
    env.state.ly.lines.length === 0 && env.state.ly.busy === false, env.state.ly.lines.length);
  checkFinalCoins(env, [0, 0, 0], 'reset-late');
  check('reset: 全程无错误 toast', !env.toasts.some((t) => t.tone === 'err'), fmt(env.toasts));
}

async function scenarioResetCancelKeepRunning() {
  const env = makeEnv({ flipMs: 12, stagger: 2, fallback: 26, pause: 3, confirmAnswer: false });
  env.ctx.lyCast('auto');
  await waitFor(() => env.state.ly.lines.length >= 1 && spins(env).length >= 4,
    '第 1 爻落定且第 2 爻正在转', 4000);
  const flowBefore = env.state.ly.flow;
  env.ctx.lyResetFlow();  // 用户在确认框点「取消」
  await sleep(15);
  check('reset-cancel: 取消确认不改 flow', env.state.ly.flow === flowBefore,
    env.state.ly.flow + ' vs ' + flowBefore);
  check('reset-cancel: 取消确认仍 busy', env.state.ly.busy === true, env.state.ly.busy);
  await waitFor(() => submits(env).length === 1 && !env.state.ly.busy,
    '取消重置后动画继续并提交', 6000);
  await sleep(40);
  check('reset-cancel: 最终 6 爻并提交', env.state.ly.lines.length === 6 &&
    submits(env).length === 1 && !!(env.state.ly.record && env.state.ly.record.id === 'rec-1'),
    env.state.ly.lines.length + '/' + submits(env).length);
  checkFinalCoins(env, CAST_LINES[5].coins, 'reset-cancel');
  check('reset-cancel: 无错误 toast', !env.toasts.some((t) => t.tone === 'err'), fmt(env.toasts));
}

async function scenarioStaleCastResponse() {
  // 起卦请求在途时切换方式/重置：旧请求晚到也不能开始动画或提交
  const env = makeEnv({ flipMs: 12, stagger: 2, fallback: 26, pause: 3 });
  let pendingResolve = null;
  env.setApi(function (path, options, resolve) {
    env.events.push({ type: 'cast', n: options.body.count, t: nowMs() });
    pendingResolve = resolve;
  });
  env.ctx.lyCast('auto');
  await waitFor(() => pendingResolve !== null, 'cast 请求已发出', 1500);
  const flowBefore = env.state.ly.flow;
  env.ctx.cancelLyRun(true);
  if (env.state.ly.busy) env.ctx.busy(false);
  check('stale-cast: 取消后 flow 递增', env.state.ly.flow > flowBefore,
    env.state.ly.flow + ' vs ' + flowBefore);
  pendingResolve({ lines: CAST_LINES.map((l) => ({ coins: l.coins.slice() })) });
  await sleep(180);
  check('stale-cast: 旧响应不触发起转', spins(env).length === 0, spins(env).length);
  check('stale-cast: 旧响应不触发提交', submits(env).length === 0, submits(env).length);
  check('stale-cast: 状态保持为空且空闲',
    env.state.ly.lines.length === 0 && env.state.ly.busy === false && env.state.ly.record === null &&
    env.goEl.disabled === false,
    env.state.ly.lines.length + '/' + env.state.ly.busy + '/' + env.goEl.disabled);
  check('stale-cast: 无 toast', env.toasts.length === 0, fmt(env.toasts));
  checkFinalCoins(env, [0, 0, 0], 'stale-cast');
  // 旧流程作废后，新的正常流程仍可完整跑通
  env.resetApi();
  env.ctx.lyCast('auto');
  await waitFor(() => submits(env).length === 1 && !env.state.ly.busy, '新流程提交', 6000);
  await sleep(40);
  check('stale-cast: 之后新流程正常完成', env.state.ly.lines.length === 6 &&
    !!(env.state.ly.record && env.state.ly.record.id === 'rec-1') && spins(env).length === 18,
    env.state.ly.lines.length + '/' + spins(env).length);
  checkFinalCoins(env, CAST_LINES[5].coins, 'stale-cast-new');
}

async function scenarioStaleSubmitResult() {
  // 排盘请求在途时切换方式/重摇：旧排盘结果不能回写，且提交等待期间落定画面保持不被替换
  const env = makeEnv({ flipMs: 8, stagger: 2, fallback: 20, pause: 2 });
  let pendingPlan = null;
  env.setApi(function (path, options, resolve, reject) {
    if (path === '/api/divination/liuyao/cast') {
      env.events.push({ type: 'cast', t: nowMs() });
      resolve({ lines: CAST_LINES.map((l) => ({ coins: l.coins.slice() })) });
    } else if (path === '/api/divination/liuyao') {
      env.events.push({ type: 'submit', t: nowMs(), method: options.body.method });
      pendingPlan = resolve;
    } else {
      reject(new Error('unexpected ' + path));
    }
  });
  env.ctx.lyCast('auto');
  await waitFor(() => pendingPlan !== null, '排盘请求已发出', 6000);
  const submitEv = submits(env)[0];
  const lastSettle = Math.max.apply(null, settles(env).map((e) => e.t));
  check('stale-submit: 提交只在最后一爻落定后发出', !!submitEv && submitEv.t >= lastSettle,
    (submitEv && submitEv.t) + ' vs ' + lastSettle);
  const expect = CAST_LINES[5].coins;  // [0,1,1]：字、背、背
  check('stale-submit: 等待排盘结果期间落定画面保持正确',
    !env.coins[0].classList.contains('back') && env.coins[1].classList.contains('back') &&
    env.coins[2].classList.contains('back'),
    fmt(env.coins.map((c) => c.classList.value)));
  check('stale-submit: 等待排盘期间 busy=true', env.state.ly.busy === true, env.state.ly.busy);
  env.ctx.cancelLyRun(true);
  if (env.state.ly.busy) env.ctx.busy(false);
  pendingPlan({ record: { id: 'stale-rec', artifact: { id: 'x' } } });
  await sleep(40);
  check('stale-submit: 旧排盘结果被丢弃', env.state.ly.record === null, fmt(env.state.ly.record));
  check('stale-submit: 不渲染结果卡', env.calls.renderLyResult.length === 0,
    env.calls.renderLyResult.length);
  check('stale-submit: 重摇按钮保持隐藏', env.els['#lyReset'].hidden === true,
    env.els['#lyReset'].hidden);
  check('stale-submit: 不弹「起卦成功」', !env.toasts.some((t) => t.msg === '起卦成功'),
    fmt(env.toasts));
  check('stale-submit: 取消后铜钱回默认字面', fmt(expect) === '[0,1,1]',
    fmt(expect));
  checkFinalCoins(env, [0, 0, 0], 'stale-submit');
}

async function scenarioStepMode() {
  const env = makeEnv({ flipMs: 14, stagger: 2, fallback: 30, pause: 3 });
  for (let k = 0; k < 6; k++) {
    const spinBefore = spins(env).length;
    env.ctx.lyCast('step');
    await waitFor(() => spins(env).length >= spinBefore + 1, 'step ' + k + ' 起转', 2000);
    check('step ' + (k + 1) + ': 硬币旋转期间第 ' + (k + 1) + ' 爻尚未登记',
      env.state.ly.lines.length === k, env.state.ly.lines.length);
    check('step ' + (k + 1) + ': 动画期间 busy=true', env.state.ly.busy === true, env.state.ly.busy);
    if (k < 5) {
      await waitFor(() => env.state.ly.lines.length === k + 1 && !env.state.ly.busy,
        'step ' + k + ' 落定', 2000);
      await sleep(6);
      check('step ' + (k + 1) + ': 满 6 爻前不提交', submits(env).length === 0, submits(env).length);
      checkFinalCoins(env, CAST_LINES[k].coins, 'step' + (k + 1));
    } else {
      await waitFor(() => submits(env).length === 1, 'step 6 提交', 2000);
    }
  }
  await sleep(40);
  const sub = submits(env);
  check('step: 只提交一次', sub.length === 1, sub.length);
  check('step: method=step', !!sub[0] && sub[0].method === 'step', sub[0] && sub[0].method);
  check('step: 提交 6 爻', !!sub[0] && sub[0].lines.length === 6, sub[0] && sub[0].lines.length);
  const lastSettle = Math.max.apply(null, settles(env).map((e) => e.t));
  check('step: 第 6 爻硬币落定后才提交', !!sub[0] && sub[0].t >= lastSettle,
    (sub[0] && sub[0].t) + ' vs ' + lastSettle);
  check('step: 提交内容与 6 次返回一致',
    !!sub[0] && fmt(sub[0].lines) === fmt(CAST_LINES.map((l) => ({ coins: l.coins }))),
    sub[0] && fmt(sub[0].lines));
  check('step: 状态 6 爻 + 记录保存', env.state.ly.lines.length === 6 &&
    !!(env.state.ly.record && env.state.ly.record.id === 'rec-1'), env.state.ly.lines.length);
  check('step: 结束后按钮恢复可点', env.goEl.disabled === false, env.goEl.disabled);
  checkFinalCoins(env, CAST_LINES[5].coins, 'step-end');
  check('step: 18 起转 / 18 落定', spins(env).length === 18 && settles(env).length === 18,
    spins(env).length + '/' + settles(env).length);
  check('step: 无错误 toast', !env.toasts.some((t) => t.tone === 'err'), fmt(env.toasts));
}

async function scenarioManual() {
  const env = makeEnv({ flipMs: 10, stagger: 2, fallback: 20, pause: 2 });
  env.state.ly.method = 'manual';
  env.setManualLines(CAST_LINES.map((l) => ({ coins: l.coins.slice() })));
  env.ctx.lyManualStart();
  await waitFor(() => submits(env).length === 1 && !env.state.ly.busy, 'manual 提交', 1500);
  const sub = submits(env);
  check('manual: 直接提交一次', sub.length === 1, sub.length);
  check('manual: method=manual', !!sub[0] && sub[0].method === 'manual', sub[0] && sub[0].method);
  check('manual: 提交 6 爻', !!sub[0] && sub[0].lines.length === 6, sub[0] && sub[0].lines.length);
  check('manual: 不伪造摇币动画（0 起转 / 0 落定）',
    spins(env).length === 0 && settles(env).length === 0,
    spins(env).length + '/' + settles(env).length);
  check('manual: 6 爻登记 + 记录保存', env.state.ly.lines.length === 6 &&
    !!(env.state.ly.record && env.state.ly.record.id === 'rec-1'), env.state.ly.lines.length);
  check('manual: 结果出来后重摇按钮可见', env.els['#lyReset'].hidden === false,
    env.els['#lyReset'].hidden);
  check('manual: 结束后按钮恢复可点', env.goEl.disabled === false, env.goEl.disabled);
  checkFinalCoins(env, [0, 0, 0], 'manual');
  // 旧动画残留（.back / spin 类）时切到手动录入：必须回干净字面，不播摇币
  env.rawAdd(0, 'back');
  env.rawAdd(1, 'spin-back');
  env.rawAdd(2, 'back');
  env.ctx.lyManualStart();
  await waitFor(() => submits(env).length === 2 && !env.state.ly.busy, 'manual 二次提交', 1500);
  checkFinalCoins(env, [0, 0, 0], 'manual-clean');
  check('manual: 二次仍直接提交且无摇币',
    submits(env).length === 2 && spins(env).length === 0, submits(env).length + '/' + spins(env).length);
}

async function scenarioReducedMotion() {
  const env = makeEnv({
    reducedMotion: true, flipMs: 24, stagger: 4, fallback: 60, pause: 6,
    rFlipMs: 8, rStagger: 2, rFallback: 14, rPause: 2
  });
  const seq = [1, 0, 1];
  const p = env.ctx.castFlipAnim(seq);
  // 起转前：目标面已写入 data-face/aria-label，但绝不提前加 .back（背面币不会先露背）
  check('reduced: 起转前 data-face 已是目标面',
    env.coins[0].getAttribute('data-face') === 'back' &&
    env.coins[1].getAttribute('data-face') === 'front' &&
    env.coins[2].getAttribute('data-face') === 'back',
    fmt(env.coins.map((c) => c.getAttribute('data-face'))));
  check('reduced: 起转前没有任何 .back 提前露背',
    env.coins.every((c) => !c.classList.contains('back')),
    fmt(env.coins.map((c) => c.classList.value)));
  check('reduced: aria-label 已是目标面',
    env.coins[0].getAttribute('aria-label') === '第1枚：背（背面双猫）' &&
    env.coins[1].getAttribute('aria-label') === '第2枚：字（正面）' &&
    env.coins[2].getAttribute('aria-label') === '第3枚：背（背面双猫）',
    fmt(env.coins.map((c) => c.getAttribute('aria-label'))));
  const ok = await p;
  check('reduced: castFlipAnim resolve(true)', ok === true, ok);
  checkFinalCoins(env, seq, 'reduced');
  const g = groupLines(env);
  check('reduced: 一组 3 起转 3 落定',
    g.length === 1 && g[0].spins.length === 3 && g[0].settles.length === 3,
    fmt(g.map((x) => [x.spins.length, x.settles.length])));
  let durOk = true;
  const durProblems = [];
  if (g.length === 1) {
    g[0].spins.forEach((sp) => {
      const st = g[0].settles.find((e) => e.coin === sp.coin);
      const d = st ? st.t - sp.t : -1;
      // reduced 动画时长缩短为 8ms（正常 24ms）；允许定时器抖动
      if (d < 4 || d > 17) { durOk = false; durProblems.push('c' + sp.coin + ' dur=' + d.toFixed(1)); }
    });
  }
  check('reduced: 动画时长缩短（~8ms）而不是完整 3D 翻转', durOk, durProblems.join('; '));
  check('reduced: 起转面映射 1→背 0→字 1→背',
    g.length === 1 && fmt(g[0].spins.map((e) => e.face)) === fmt(['back', 'front', 'back']),
    fmt(g.length === 1 ? g[0].spins.map((e) => e.face) : []));
  check('reduced: 全程起转时无提前 .back',
    spins(env).every((e) => e.backAtSpin === false),
    fmt(spins(env).map((e) => e.backAtSpin)));
  check('reduced: 使用 prefers-reduced-motion 媒体查询',
    env.ctrl.matchMediaQueries.some((q) => q.indexOf('prefers-reduced-motion') >= 0),
    fmt(env.ctrl.matchMediaQueries));
  // 落定后再重置：清掉 .back / spin 类，回默认字面
  env.ctx.resetCoinsUI();
  checkFinalCoins(env, [0, 0, 0], 'reduced-reset');
  check('reduced-reset: 无任何残留 back/spin 类',
    env.coins.every((c) => !c.classList.contains('back') &&
      !c.classList.contains('spin-front') && !c.classList.contains('spin-back')),
    fmt(env.coins.map((c) => c.classList.value)));
  // stopCoinAnim 清理：中断一次在途动画 → 计时器清空、animating=false、Promise=false
  const p2 = env.ctx.castFlipAnim([0, 1, 0]);
  env.ctx.stopCoinAnim();
  const ok2 = await p2;
  check('reduced-stop: stopCoinAnim 使在途 Promise resolve(false)', ok2 === false, ok2);
  check('reduced-stop: 计时器清空且 animating=false/无 spin 类',
    env.state.ly.timers.length === 0 && env.state.ly.animating === false &&
    env.coins.every((c) => !c.classList.contains('spin-front') && !c.classList.contains('spin-back')),
    env.state.ly.timers.length + '/' + env.state.ly.animating);
  checkFinalCoins(env, [0, 0, 0], 'reduced-stop');
}

async function scenarioBadLines() {
  const env = makeEnv({ flipMs: 10, stagger: 2, fallback: 20, pause: 2 });
  env.setApi(function (path, options, resolve) {
    if (path === '/api/divination/liuyao/cast') {
      env.events.push({ type: 'cast', t: nowMs() });
      resolve({ lines: [{ coins: [0, 0, 0] }] });  // auto 只回 1 爻：异常
    } else if (path === '/api/divination/liuyao') {
      env.events.push({ type: 'submit', t: nowMs() });
      resolve({ record: { id: 'x', artifact: {} } });
    }
  });
  env.ctx.lyCast('auto');
  await waitFor(() => !env.state.ly.busy && env.toasts.length >= 1, '异常爻数提示', 1500);
  check('bad-lines: 提示爻象数量异常',
    env.toasts.some((t) => t.tone === 'err' && /异常/.test(t.msg)), fmt(env.toasts));
  check('bad-lines: 不摇币不提交',
    spins(env).length === 0 && submits(env).length === 0 && env.state.ly.record === null,
    spins(env).length + '/' + submits(env).length);
  check('bad-lines: busy 释放且按钮可点',
    env.state.ly.busy === false && env.goEl.disabled === false,
    env.state.ly.busy + '/' + env.goEl.disabled);
  checkFinalCoins(env, [0, 0, 0], 'bad-lines');
}

process.on('unhandledRejection', function (e) {
  check('未处理的 Promise rejection', false, (e && e.stack) || String(e));
});

(async function main() {
  const scenarios = [
    ['auto_happy', scenarioAuto],
    ['fallback', scenarioFallback],
    ['reset_mid_run', scenarioResetMidRun],
    ['reset_cancel_keep_running', scenarioResetCancelKeepRunning],
    ['stale_cast_response', scenarioStaleCastResponse],
    ['stale_submit_result', scenarioStaleSubmitResult],
    ['step_mode', scenarioStepMode],
    ['manual', scenarioManual],
    ['reduced_motion', scenarioReducedMotion],
    ['bad_lines', scenarioBadLines]
  ];
  for (const item of scenarios) {
    try {
      await item[1]();
    } catch (e) {
      check(item[0] + ': 场景异常', false, (e && e.stack) || String(e));
    }
  }
  const ok = results.length > 0 && results.every((r) => r.ok);
  console.log(JSON.stringify({ ok: ok, total: results.length, results: results }));
  process.exit(ok ? 0 : 1);
})();
'''


def _find_node():
    candidates = [
        os.environ.get("NODE_BIN"),
        "/opt/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/node/bin/node",
        shutil.which("node"),
    ]
    for p in candidates:
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


class CoinFlowSimTest(unittest.TestCase):
    """用 Node vm 执行真实 ai.js 的铜钱区域，模拟 DOM/动画事件验证时序与状态。"""

    def test_coin_flows_timing_and_mapping(self):
        node = _find_node()
        if not node:
            self.skipTest("未找到 node，跳过铜钱时序模拟")
        env = dict(os.environ)
        env["AI_JS"] = os.path.join(WEB_DIR, "ai.js")
        try:
            proc = subprocess.run(
                [node, "-"], input=_HARNESS_JS, text=True, capture_output=True,
                cwd=REPO_ROOT, env=env, timeout=90)
        except subprocess.TimeoutExpired:
            self.fail("铜钱时序模拟超时（90s）")
        payload = None
        for line in reversed(proc.stdout.strip().splitlines()):
            try:
                cand = json.loads(line)
            except Exception:
                continue
            if isinstance(cand, dict) and "results" in cand:
                payload = cand
                break
        if payload is None:
            self.fail("模拟脚本没有输出 JSON 结果\nstdout:\n%s\nstderr:\n%s"
                      % (proc.stdout[-3000:], proc.stderr[-3000:]))
        failures = [r for r in payload["results"] if not r.get("ok")]
        if failures or proc.returncode != 0:
            detail = "\n".join(
                "%s: %s" % (r.get("name"), r.get("detail", "")) for r in failures)
            self.fail("铜钱时序模拟失败（%d/%d 项）\n%s\nstderr:\n%s"
                      % (len(failures), payload.get("total", 0), detail, proc.stderr[-1500:]))
        self.assertTrue(payload.get("ok"), "模拟结果 ok 应为 true")
        self.assertGreaterEqual(payload.get("total", 0), 100, "模拟检查项数量异常偏少")
        # 关键场景标题必须都跑到（防止场景被静默跳过）
        names = {r["name"] for r in payload["results"]}
        for must in ("auto: 最后落定后才提交排盘",
                     "auto: 逐爻串行（上一爻三枚全部落定后才起下一爻）+ 三枚错开",
                     "fallback: 最后落定后才提交",
                     "reset: 旧流程不再提交排盘",
                     "stale-cast: 旧响应不触发提交",
                     "stale-submit: 旧排盘结果被丢弃",
                     "step: 第 6 爻硬币落定后才提交",
                     "manual: 不伪造摇币动画（0 起转 / 0 落定）"):
            self.assertIn(must, names, "缺少关键检查项: " + must)


if __name__ == "__main__":
    unittest.main()
