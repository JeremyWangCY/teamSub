# -*- coding: utf-8 -*-
"""性能与成本优化回归测试：按需术语过滤、高频口语直译、会话短句缓存与流式输出。"""
import http.server
import json
import threading
import time
import unittest

import translator as TR


class SmartGlossaryTests(unittest.TestCase):
    def test_filters_only_matching_terms_with_word_boundary(self):
        pairs = [("IP", "仪表板"), ("CAS", "概念A面"), ("door trim", "门板"), ("BSO", "侧围外板")]
        # "ship" 和 "clip" 不应误触发短缩写 "IP"
        self.assertEqual(TR._filter_glossary(pairs, ["Please ship the clip today."]), [])
        matched = TR._filter_glossary(pairs, ["Upload CAS data for IP and door trim."])
        self.assertEqual(matched, [("IP", "仪表板"), ("CAS", "概念A面"), ("door trim", "门板")])

    def test_prefix_cache_host_keeps_full_glossary(self):
        self.assertTrue(TR._supports_prefix_cache("https://api.deepseek.com/v1"))
        self.assertFalse(TR._supports_prefix_cache("https://api.siliconflow.cn/v1"))


class FastPhraseAndCacheTests(unittest.TestCase):
    def test_fast_phrase_hits_without_api_call(self):
        results = []
        cfg = TR.Config(base_url="https://example.test/v1", model="m", api_key="k", mode="zh")
        svc = TR.TranslationService(cfg, lambda rid, tr, meta: results.append((rid, tr, meta)))
        svc.submit(1, "OK.")
        svc.submit(2, "Thank you!")
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0][1], "好的。")
        self.assertEqual(results[0][2]["engine"], "fast")
        self.assertEqual(results[1][1], "谢谢。")
        self.assertEqual(svc.calls, 0)

    def test_short_utterance_lru_cache_and_force_bypass(self):
        calls = []

        def fake_post(self, url, payload, headers, timeout):
            calls.append(payload)
            return {"choices": [{"message": {"content": "你能听到我吗？"}}]}

        orig = TR.OpenAICompatProvider._post
        TR.OpenAICompatProvider._post = fake_post
        try:
            done = threading.Event()
            got = []

            def on_res(rid, tr, meta):
                got.append((rid, tr, meta))
                if meta.get("status") == "ok":
                    done.set()

            cfg = TR.Config(base_url="https://example.test/v1", model="m", api_key="k",
                            mode="zh", batch_window_ms=10, min_interval_ms=0, concurrency=1)
            svc = TR.TranslationService(cfg, on_res)
            svc.start()
            try:
                svc.submit(1, "Can you hear me?")
                self.assertTrue(done.wait(3))
                self.assertEqual(len(calls), 1)

                # 第二次相同短句直接命中内存缓存，不发请求
                svc.submit(2, "Can you hear me?")
                self.assertEqual(len(got), 2)
                self.assertEqual(got[1][2].get("engine"), "cache")
                self.assertEqual(len(calls), 1)

                # force=True 强制重译绕过缓存
                done.clear()
                svc.submit(3, "Can you hear me?", force=True)
                self.assertTrue(done.wait(3))
                self.assertEqual(len(calls), 2)
            finally:
                svc.stop()
        finally:
            TR.OpenAICompatProvider._post = orig


class StreamAndKeepAliveTests(unittest.TestCase):
    def test_sse_streaming_emits_partials_and_usage(self):
        conns = set()

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                conns.add(self.client_address)
                n = int(self.headers.get("Content-Length", 0))
                req = json.loads(self.rfile.read(n).decode("utf-8"))
                if not req.get("stream"):
                    self.send_response(400)
                    self.end_headers()
                    return
                chunks = [
                    'data: {"choices":[{"delta":{"content":"请今天"}}]}\n\n',
                    'data: {"choices":[{"delta":{"content":"上传数据。"}}]}\n\n',
                    'data: {"choices":[],"usage":{"prompt_tokens":100,"completion_tokens":10}}\n\n',
                    'data: [DONE]\n\n',
                ]
                body = "".join(chunks).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            cfg = TR.Config(base_url=f"http://127.0.0.1:{port}/v1", model="m", api_key="k", reasoning="off")
            p = TR.OpenAICompatProvider(cfg)
            partials = []
            out = p.translate(["Please upload data today."], "en", "zh", on_partial=partials.append)
            self.assertEqual(out, ["请今天上传数据。"])
            self.assertTrue(len(partials) >= 1)
            self.assertEqual(p.usage["input_tokens"], 100)
            self.assertEqual(p.usage["output_tokens"], 10)
            # 第二次复用同一 Keep-Alive 连接
            out2 = p.translate(["Please upload data today."], "en", "zh", on_partial=partials.append)
            self.assertEqual(out2, ["请今天上传数据。"])
            self.assertEqual(len(conns), 1)
        finally:
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()
