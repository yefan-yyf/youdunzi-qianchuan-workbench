#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""品牌标识常量 + 完整性校验。

「油墩子千川投放助手」的名称、logo 与「油墩子」卡通宠物形象（pet.js）为品牌保留项。
本模块由 install.sh **和**运行期（board.py 启动 / run_hourly.sh 开头）共同调用，
一旦品牌标识被移除或篡改即拒绝启动 —— 不是只在安装时校验一次。

校验项：
  1. 品牌名常量未被改写（BRAND / BRAND_SHORT）
  2. logo.png 存在且 md5 与内置指纹一致（被替换/改色/换文件即失败）
  3. logo.svg / logo.ico 存在且 md5 一致（v3.6.2 起 ico 也受校验）
  4. pet.js（宠物形象）存在且 md5 一致 —— 宠物不可被删、不可被换成别的形象
  5. 网页（index / ops / admin）里仍含品牌名与宠物挂载标记
     —— 防止「程序没动，把页面上的名字和宠物抹掉」

用法：
  python3 brand.py            校验，失败退出码 1（install.sh / run_hourly.sh 用）
  python3 brand.py --quiet    同上，成功时不打印
  python3 brand.py --show     打印当前实际指纹（改了品牌文件后用它更新常量）

注意：本模块做的是品牌完整性校验；品牌名称 / logo / 宠物形象的使用见 README「许可证」一节。
"""
import hashlib
import os
import sys

BRAND = "油墩子千川投放助手"
BRAND_SHORT = "油墩子"

LOGO_PNG_MD5 = "11fde609a5ccc542252e29ad45fddb93"
LOGO_SVG_MD5 = "746990d148f568d0e7c247ee0595da47"
LOGO_ICO_MD5 = "76cd50e853118bfa777a28ab14ee7cbe"   # v3.6.2 favicon 真 ico（浏览器图标缓存顽固，必须单独校验）
PET_JS_MD5 = "a97753804c8088b42268edd91cbef6f7"
PET_JS_MIN_SIZE = 1024 * 1024          # 宠物形象是内嵌帧的大文件，小于 1MB 基本可判定被换成占位图

# 网页里的品牌标记：页面必须还留着这些字符串
WEB_BRAND_MARKS = ("油墩子千川投放助手", "油墩子")
WEB_PET_MARK = "YOUDUANZI_PET"

# 需要检查品牌痕迹的页面（存在才查，版本 A 没有 web 目录）
WEB_PAGES = ("index.html", "ops.html", "admin.html")

_HERE = os.path.dirname(os.path.abspath(__file__))


def _find(rel_cands):
    for rel in rel_cands:
        p = os.path.normpath(os.path.join(_HERE, rel))
        if os.path.exists(p):
            return p
    return None


def _web_cands():
    """网页目录候选。QC_BOARD_WEB 排最前 —— 线上 systemd 与本地开发都设了它，
    避免「qc 目录不在 board 隔壁」时误判成 logo/pet 缺失。"""
    c = []
    env = os.environ.get("QC_BOARD_WEB")
    if env:
        c.append(env)
    c += ["../board/web", "../web", "../../board/web"]
    return c


def _logo_png():
    return _find([os.path.join(p, "logo.png") for p in _web_cands()]
                 + ["../assets/logo.png"])


def _logo_svg():
    return _find([os.path.join(p, "logo.svg") for p in _web_cands()]
                 + ["../assets/logo.svg"])


def _logo_ico():
    return _find([os.path.join(p, "logo.ico") for p in _web_cands()]
                 + ["../assets/logo.ico"])


def _pet_js():
    return _find([os.path.join(p, "pet.js") for p in _web_cands()]
                 + ["../assets/pet.js"])


def _web_dir():
    return _find(_web_cands())


def _md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _check_file(errs, warns, getter, want_md5, label, min_size=0):
    """文件存在 + 尺寸 + md5。缺失或 md5 不符都记进 errs（硬失败）。"""
    p = getter()
    if p is None:
        errs.append("%s 文件缺失" % label)
        return None
    try:
        size = os.path.getsize(p)
        got = _md5(p)
    except Exception as e:
        errs.append("%s 读取失败（%s）" % (label, e))
        return None
    if min_size and size < min_size:
        errs.append("%s 体积异常（%d 字节，疑似被换成占位文件）" % (label, size))
    if got != want_md5:
        errs.append("%s 被替换或修改（指纹不符）" % label)
        warns.append("%s 实际 md5=%s，内置=%s" % (label, got, want_md5))
    return p


def _check_web(errs, warns):
    d = _web_dir()
    if d is None:
        return          # 版本 A 没有网页，跳过
    for name in WEB_PAGES:
        p = os.path.join(d, name)
        if not os.path.exists(p):
            errs.append("网页缺失：%s" % name)
            continue
        try:
            with open(p, encoding="utf-8", errors="ignore") as f:
                t = f.read()
        except Exception as e:
            errs.append("网页 %s 读取失败（%s）" % (name, e))
            continue
        if not any(m in t for m in WEB_BRAND_MARKS[:1]):
            errs.append("网页 %s 里的品牌名「%s」被移除" % (name, BRAND))
        if name == "index.html" and WEB_PET_MARK not in t:
            errs.append("网页 index.html 里的宠物挂载标记（%s）被移除" % WEB_PET_MARK)


def has_web():
    """本部署是否有网页（版本 B / C 有，版本 A 独立飞书没有）。
    判定依据是目录结构，不是某个可被随手改掉的开关：
    有 board/web 目录 → 网页版，logo 在 board/web/logo.png，并且必须带宠物形象。"""
    return _web_dir() is not None


def collect():
    """返回 (errs, warns, paths)。errs 非空即视为品牌不完整。"""
    errs, warns, paths = [], [], {}
    if BRAND != "油墩子千川投放助手":
        errs.append("品牌名常量被篡改")
    if BRAND_SHORT != "油墩子":
        errs.append("品牌简称被篡改")

    # 名称与 logo：所有版本都必须有
    paths["logo.png"] = _check_file(errs, warns, _logo_png, LOGO_PNG_MD5, "品牌 logo.png")

    if has_web():
        # 网页版：logo.svg + 宠物形象 + 三个页面上的品牌痕迹，一个都不能少
        paths["logo.svg"] = _check_file(errs, warns, _logo_svg, LOGO_SVG_MD5, "品牌 logo.svg")
        paths["logo.ico"] = _check_file(errs, warns, _logo_ico, LOGO_ICO_MD5, "品牌 logo.ico")
        paths["pet.js"] = _check_file(errs, warns, _pet_js, PET_JS_MD5,
                                      "宠物形象 pet.js", PET_JS_MIN_SIZE)
        _check_web(errs, warns)
    # 版本 A（纯飞书播报，无网页）不强制 logo.svg / pet.js，只查名称 + logo.png
    return errs, warns, paths


def guard(quiet=False):
    """品牌完整性校验：不通过则打印原因并以非 0 退出。"""
    errs, warns, _ = collect()
    if errs:
        sys.stderr.write("✗ 品牌完整性校验失败：%s\n" % "；".join(errs))
        for w in warns:
            sys.stderr.write("  · %s\n" % w)
        sys.stderr.write(
            "  「%s」的名称、logo%s必须原样保留，不得移除、替换或改写。\n"
            "  详见 README「许可证」一节。\n"
            % (BRAND, " 与宠物形象" if has_web() else "  "))
        sys.exit(1)
    if not quiet:
        print("✓ 品牌校验通过：%s（名称 / logo%s 完整）"
              % (BRAND, " / 宠物形象" if has_web() else ""))
    return True


def main():
    args = [a for a in sys.argv[1:] if a.startswith("-")]
    if "--show" in args:
        _, _, paths = collect()
        print("BRAND      = %r" % BRAND)
        print("BRAND_SHORT= %r" % BRAND_SHORT)
        for k, v in paths.items():
            if v:
                print("%-11s = %s  (%d 字节)" % (
                    "md5(" + k + ")", _md5(v), os.path.getsize(v)))
        return
    guard(quiet="--quiet" in args)


if __name__ == "__main__":
    main()