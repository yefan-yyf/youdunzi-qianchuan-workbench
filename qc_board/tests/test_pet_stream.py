# -*- coding: utf-8 -*-
"""GET /pet.js 分块流式传输回归测试。

背景：pet.js 是 40MB 的桌宠脚本（base64 内嵌）。旧实现每次请求都
`open(...).read()` 把整个文件读进内存，并发刷新时内存会被顶高。现在改为
open→fstat→按 PET_JS_CHUNK_BYTES 分块写出，同时保持：
  · Content-Type: application/javascript; charset=utf-8
  · Content-Length 等于文件真实字节数，且发送字节数与之一致
  · Cache-Control: public, max-age=31536000, immutable
  · 公开入口仍在登录校验之前；demo 入口照常可取
  · 公开入口缺文件 404 文本 / demo 入口缺文件 404 "{}" 的旧语义不变
  · 客户端断开时静默收尾、停止读取并关闭文件；文件截短时断开 keep-alive

全部测试只使用临时目录里的合成大文件 + 假 handler，不触网、不读真实
board.json / 演示数据 / 真实 pet.js，也不启动 HTTP 服务。

运行：python3 qc_board/tests/test_pet_stream.py -v
"""
import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
BOARD_ROOT = os.path.dirname(HERE)
if BOARD_ROOT not in sys.path:
    sys.path.insert(0, BOARD_ROOT)

import board  # noqa: E402


CHUNK = board.PET_JS_CHUNK_BYTES
LARGE_SIZE = 2 * 1024 * 1024 + 4099          # 2MB 多：跨 32+ 块，末块不是整块


def _synthetic_pet_bytes(size):
    """合成 JS 样式内容，含 NUL 和全部 256 个字节值，任何文本改写/截断都会被发现。"""
    block = (b"/* pet-stream synthetic */\n" + bytes(range(256))
             + b"\n// \xe6\xb5\x8b\xe8\xaf\x95\xe5\x8a\xa8\xe7\x94\xbb\n")
    return (block * (size // len(block) + 1))[:size]


class _FakeWFile:
    """假 wfile：记录每次成功写入的块；可在第 N 次 write 时模拟客户端断开。"""

    def __init__(self, fail_after=None, exc_factory=BrokenPipeError):
        self.writes = []
        self.write_calls = 0
        self.fail_after = fail_after
        self.exc_factory = exc_factory

    def write(self, data):
        self.write_calls += 1
        if self.fail_after is not None and len(self.writes) >= self.fail_after:
            raise self.exc_factory("fake client disconnected")
        data = bytes(data)
        self.writes.append(data)
        return len(data)

    def flush(self):
        pass


class _TrackingFile:
    """包一层真实文件对象，记录 read 请求长度、close 状态，并可模拟截短/读失败。"""

    def __init__(self, f, truncate_at=None, fail_read_after=None):
        self._f = f
        self.read_sizes = []
        self.closed = False
        self.truncate_at = truncate_at
        self.fail_read_after = fail_read_after
        self._read_total = 0

    @classmethod
    def open(cls, path, **kw):
        return cls(open(path, "rb"), **kw)

    def fileno(self):
        return self._f.fileno()

    def read(self, n=-1):
        self.read_sizes.append(n)
        if self.fail_read_after is not None and len(self.read_sizes) > self.fail_read_after:
            raise OSError("fake disk read failed")
        if self.truncate_at is not None:
            left = max(0, self.truncate_at - self._read_total)
            n = left if n is None or n < 0 else min(n, left)
        data = self._f.read(n)
        self._read_total += len(data)
        return data

    def close(self):
        if not self.closed:
            self.closed = True
            self._f.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class _FakeHandler(board.Handler):
    """假 handler：复用真实 do_GET / _send / _stream_pet_js，只替换 socket 与登录态。

    故意不调用 BaseHTTPRequestHandler.__init__：不建 socket、不解析请求、不读配置。
    """

    def __init__(self, path="/pet.js", wfile=None):
        self.path = path
        self.headers = {}
        self.wfile = wfile if wfile is not None else _FakeWFile()
        self.statuses = []
        self.responses = []          # [{"status": int, "headers": [(k, v), ...]}]
        self._pending_headers = []
        self._status = None
        self._user_calls = 0
        self.close_connection = False
        self._demo_cookie = False
        self._demo_cookie_set = None

    def send_response(self, code, message=None):
        self._status = code
        self.statuses.append(code)

    def send_header(self, keyword, value):
        self._pending_headers.append((keyword, value))

    def end_headers(self):
        self.responses.append({"status": self._status,
                               "headers": list(self._pending_headers)})
        self._pending_headers = []

    def _user(self):
        # 假登录态：绝不调用真实 _conf()/cookie；同时记录公开路由是否意外走了登录校验
        self._user_calls += 1
        return None


def _header(resp, name):
    """取响应头（测试里没有重名字段）。"""
    for key, value in resp["headers"]:
        if key.lower() == name.lower():
            return value
    raise AssertionError("缺少响应头 %s: %r" % (name, resp["headers"]))


class _PetTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="qc_pet_stream_test_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.pet_path = os.path.join(self.tmp, "pet.js")
        self.expected = _synthetic_pet_bytes(LARGE_SIZE)
        with open(self.pet_path, "wb") as f:
            f.write(self.expected)

        patches = [
            mock.patch.object(board, "WEB_DIR", self.tmp),
            # 双重保险：任何路径意外读真实配置/演示数据都会立刻失败
            mock.patch.object(board, "_conf",
                              side_effect=AssertionError("测试不应读取真实配置")),
            mock.patch.object(board, "_demo_load",
                              side_effect=AssertionError("测试不应读取演示数据")),
            mock.patch.dict(os.environ, {"QC_DEMO_ENABLE": "", "QC_DEMO_KEY": ""}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _write_pet(self, data):
        with open(self.pet_path, "wb") as f:
            f.write(data)
        return data

    def _demo_env(self):
        """启用 demo 分支并注入最小假演示数据（不读仓库里的 demo_*.json）。"""
        return (mock.patch.dict(os.environ,
                                {"QC_DEMO_ENABLE": "1", "QC_DEMO_KEY": ""}),
                mock.patch.object(board, "_demo_load",
                                  side_effect=lambda name: {"accounts": []}))


class PetStreamUnitTest(_PetTestBase):
    """_stream_pet_js / _open_pet_js 的隔离单元测试。"""

    def test_streams_synthetic_large_file_in_bounded_chunks(self):
        tf = _TrackingFile.open(self.pet_path)
        h = _FakeHandler("/pet.js")
        board.Handler._stream_pet_js(h, tf, len(self.expected))

        self.assertEqual(h.statuses, [200])
        self.assertEqual(len(h.responses), 1)
        # 与旧实现一致的三个头，不多不少；Content-Length 是文件真实字节数
        self.assertEqual(h.responses[0]["headers"], [
            ("Content-Type", "application/javascript; charset=utf-8"),
            ("Content-Length", str(LARGE_SIZE)),
            ("Cache-Control", "public, max-age=31536000, immutable"),
        ])

        writes = h.wfile.writes
        self.assertGreater(len(writes), 8)
        self.assertTrue(all(0 < len(c) <= CHUNK for c in writes))
        # 除最后一块外都是整块，最后一块是 4099 字节余数
        self.assertEqual([len(c) for c in writes[:-1]], [CHUNK] * (len(writes) - 1))
        self.assertEqual(len(writes[-1]), LARGE_SIZE % CHUNK)
        self.assertEqual(sum(len(c) for c in writes), LARGE_SIZE)
        self.assertEqual(b"".join(writes), self.expected)

        # 读也必须是受限块：没有 read()/read(-1) 整文件读，读大小不超过块上限
        self.assertTrue(tf.read_sizes)
        self.assertNotIn(-1, tf.read_sizes)
        self.assertTrue(all(0 < n <= CHUNK for n in tf.read_sizes))
        self.assertEqual(len(tf.read_sizes), len(writes))
        self.assertTrue(tf.closed)
        self.assertFalse(h.close_connection)      # 正常发完保持原 keep-alive 语义

    def test_exact_chunk_boundary_and_empty_file(self):
        with self.subTest("size == 2 * chunk"):
            data = self._write_pet(_synthetic_pet_bytes(2 * CHUNK))
            tf = _TrackingFile.open(self.pet_path)
            h = _FakeHandler()
            board.Handler._stream_pet_js(h, tf, len(data))
            self.assertEqual(h.statuses, [200])
            self.assertEqual(_header(h.responses[0], "Content-Length"), str(2 * CHUNK))
            self.assertEqual([len(c) for c in h.wfile.writes], [CHUNK, CHUNK])
            self.assertEqual(b"".join(h.wfile.writes), data)
            self.assertTrue(tf.closed)

        with self.subTest("empty file"):
            self._write_pet(b"")
            tf = _TrackingFile.open(self.pet_path)
            h = _FakeHandler()
            board.Handler._stream_pet_js(h, tf, 0)
            self.assertEqual(h.statuses, [200])
            self.assertEqual(_header(h.responses[0], "Content-Length"), "0")
            self.assertEqual(h.wfile.writes, [])
            self.assertEqual(tf.read_sizes, [])
            self.assertTrue(tf.closed)
            self.assertFalse(h.close_connection)

    def test_disconnect_closes_file_and_stops_reading_without_output(self):
        for exc in (BrokenPipeError, ConnectionResetError):
            for fail_after in (0, 2):
                with self.subTest(exc=exc.__name__, fail_after=fail_after):
                    wf = _FakeWFile(fail_after=fail_after, exc_factory=exc)
                    h = _FakeHandler("/pet.js", wf)
                    tf = _TrackingFile.open(self.pet_path)
                    err = io.StringIO()
                    # 不能抛异常、不能补写 404、不能输出 traceback
                    with contextlib.redirect_stderr(err):
                        board.Handler._stream_pet_js(h, tf, len(self.expected))

                    self.assertTrue(tf.closed)
                    self.assertTrue(h.close_connection)
                    self.assertEqual(h.statuses, [200])
                    self.assertEqual(len(h.responses), 1)
                    self.assertEqual(len(wf.writes), fail_after)
                    self.assertEqual(wf.write_calls, fail_after + 1)
                    # 第 N+1 次 read 的块触发写失败，之后不再读、不再写
                    self.assertEqual(len(tf.read_sizes), fail_after + 1)
                    self.assertEqual(err.getvalue(), "")
                    self.assertEqual(b"".join(wf.writes),
                                     self.expected[:sum(len(c) for c in wf.writes)])

    def test_truncated_file_marks_close_connection(self):
        tf = _TrackingFile.open(self.pet_path, truncate_at=CHUNK + 17)
        h = _FakeHandler()
        board.Handler._stream_pet_js(h, tf, len(self.expected))

        self.assertEqual(h.statuses, [200])
        self.assertEqual(len(h.responses), 1)
        # 头里的 Content-Length 仍是 fstat 得到的大小，实际只读到了截短后的字节
        self.assertEqual(_header(h.responses[0], "Content-Length"), str(LARGE_SIZE))
        self.assertEqual(b"".join(h.wfile.writes), self.expected[:CHUNK + 17])
        self.assertTrue(h.close_connection)       # 不能继续 keep-alive 污染下一次响应
        self.assertTrue(tf.closed)

    def test_midstream_read_error_closes_file_and_marks_close(self):
        tf = _TrackingFile.open(self.pet_path, fail_read_after=1)
        h = _FakeHandler()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            board.Handler._stream_pet_js(h, tf, len(self.expected))

        self.assertEqual(h.statuses, [200])
        self.assertEqual(len(h.responses), 1)
        self.assertEqual(h.wfile.writes, [self.expected[:CHUNK]])
        self.assertTrue(h.close_connection)
        self.assertTrue(tf.closed)
        self.assertIn("[pet.js] 流式发送中断", err.getvalue())

    def test_open_succeeds_but_fstat_fails_closes_file(self):
        tf = _TrackingFile.open(self.pet_path)
        h = _FakeHandler()
        with mock.patch("builtins.open", return_value=tf), \
                mock.patch.object(board.os, "fstat",
                                  side_effect=OSError("fake fstat failed")):
            with self.assertRaises(OSError):
                board.Handler._open_pet_js(h)
        self.assertTrue(tf.closed)


class PetRouteTest(_PetTestBase):
    """do_GET 路由层：权限顺序、两条入口、缺文件旧语义、断连不泄漏。"""

    def test_public_route_streams_before_login_without_user_lookup(self):
        h = _FakeHandler("/pet.js?v=353")       # 线上真实带版本号 URL
        board.Handler.do_GET(h)

        self.assertEqual(h._user_calls, 0)      # 登录页未登录也能拉宠物
        self.assertEqual(h.statuses, [200])
        self.assertEqual(h.responses[0]["headers"], [
            ("Content-Type", "application/javascript; charset=utf-8"),
            ("Content-Length", str(LARGE_SIZE)),
            ("Cache-Control", "public, max-age=31536000, immutable"),
        ])
        self.assertGreater(len(h.wfile.writes), 8)
        self.assertTrue(all(0 < len(c) <= CHUNK for c in h.wfile.writes))
        self.assertEqual(b"".join(h.wfile.writes), self.expected)
        self.assertFalse(h.close_connection)

    def test_demo_route_streams_same_bytes(self):
        env_patch, demo_load_patch = self._demo_env()
        with env_patch, demo_load_patch:
            h = _FakeHandler("/pet.js?demo=1")
            board.Handler.do_GET(h)

        # _demo 内部会查一次 _user() 决定是否显示「退出演示」按钮；假 _user 不读真实配置
        self.assertEqual(h._user_calls, 1)
        self.assertEqual(h.statuses, [200])
        self.assertEqual(_header(h.responses[0], "Content-Type"),
                         "application/javascript; charset=utf-8")
        self.assertEqual(_header(h.responses[0], "Content-Length"), str(LARGE_SIZE))
        self.assertEqual(_header(h.responses[0], "Cache-Control"),
                         "public, max-age=31536000, immutable")
        self.assertGreater(len(h.wfile.writes), 8)
        self.assertEqual(b"".join(h.wfile.writes), self.expected)

    def test_public_missing_pet_keeps_text_404_and_does_not_require_login(self):
        os.remove(self.pet_path)
        h = _FakeHandler("/pet.js")
        board.Handler.do_GET(h)

        self.assertEqual(h._user_calls, 0)
        self.assertEqual(h.statuses, [404])
        self.assertEqual(len(h.responses), 1)
        body = b"".join(h.wfile.writes)
        text = body.decode("utf-8")
        self.assertTrue(text.startswith("pet.js 缺失："), text)
        self.assertIn("pet.js", text)
        self.assertEqual(_header(h.responses[0], "Content-Type"),
                         "text/plain; charset=utf-8")
        self.assertEqual(_header(h.responses[0], "Content-Length"), str(len(body)))
        self.assertEqual(_header(h.responses[0], "Cache-Control"), "no-store")
        self.assertEqual(len(h.wfile.writes), 1)
        self.assertFalse(h.close_connection)

    def test_demo_missing_pet_keeps_json_404(self):
        env_patch, demo_load_patch = self._demo_env()
        os.remove(self.pet_path)
        with env_patch, demo_load_patch:
            h = _FakeHandler("/pet.js?demo=1")
            board.Handler.do_GET(h)

        self.assertEqual(h.statuses, [404])
        self.assertEqual(len(h.responses), 1)
        self.assertEqual(h.wfile.writes, [b"{}"])
        self.assertEqual(_header(h.responses[0], "Content-Type"),
                         "application/json; charset=utf-8")
        self.assertEqual(_header(h.responses[0], "Content-Length"), "2")
        self.assertEqual(_header(h.responses[0], "Cache-Control"), "no-store")

    def test_other_paths_still_require_login(self):
        h = _FakeHandler("/")
        board.Handler.do_GET(h)
        self.assertEqual(h._user_calls, 1)
        self.assertEqual(h.statuses, [302])
        self.assertEqual(_header(h.responses[0], "Location"), "/login")
        self.assertEqual(h.wfile.writes, [])

    def test_route_disconnect_closes_file_and_stops_without_error(self):
        wf = _FakeWFile(fail_after=2)
        h = _FakeHandler("/pet.js", wf)
        opened = []
        real_open = board.Handler._open_pet_js

        def tracked_open(handler):
            f, size = real_open(handler)
            tf = _TrackingFile(f)
            opened.append(tf)
            return tf, size

        err = io.StringIO()
        with mock.patch.object(board.Handler, "_open_pet_js", tracked_open), \
                contextlib.redirect_stderr(err):
            board.Handler.do_GET(h)

        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0].closed)       # 路由层断连也不泄漏文件句柄
        self.assertTrue(h.close_connection)
        self.assertEqual(h.statuses, [200])
        self.assertEqual(len(h.responses), 1)
        self.assertEqual(len(wf.writes), 2)
        self.assertEqual(wf.write_calls, 3)
        self.assertEqual(err.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
