# -*- coding: utf-8 -*-
"""单模型速度体检：区分「量化导致反量化变慢」与「复读导致生成停不下来」。

用法：python probe_speed.py <模型路径> [--backends vulkan,cpu] [--n 3]
输出：每个后端的 prompt tok/s、生成 tok/s、生成 token 数、是否复读。
"""
import argparse
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import local_llm  # noqa: E402

INSTALLED = Path(r"C:\Users\Laptop\Apps\TeamsSub\local_llm")
SERVER = INSTALLED / "bin" / "llama-server.exe"
PORT = 18441

PROMPT = "会议实时口译：把下面这句译成简体中文，只输出译文。\nSonos is hanging, check the CAS and IP next."

BACKENDS = {
    # 与生产一致：自动选卡
    "auto": None,
    # 强制全量 GPU
    "vulkan": ["-ngl", "99"],
    # 强制纯 CPU
    "cpu": ["-ngl", "0", "-t", "8"],
}


def wait_ready(proc, timeout=240):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("llama-server 退出")
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{PORT}/health")
            with urllib.request.urlopen(req, timeout=1) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.5)
    raise RuntimeError("启动超时")


def completion(n_predict):
    body = json.dumps({"prompt": PROMPT, "n_predict": n_predict,
                       "temperature": 0, "top_k": 1,
                       "cache_prompt": False}).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/completion", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read().decode())


def run(path, backend, n):
    dev = BACKENDS[backend]
    if dev is None:
        dev = local_llm._pick_device_args(SERVER)
    cmd = [str(SERVER), "-m", str(path), "--host", "127.0.0.1", "--port", str(PORT),
           "-c", "2048", "-np", "1", "--reasoning-budget", "0", "--no-webui"] + dev
    proc = subprocess.Popen(cmd, cwd=str(SERVER.parent),
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        t0 = time.time()
        wait_ready(proc)
        load_s = time.time() - t0
        completion(16)  # 预热，排除首次 kernel 编译
        rows = []
        for _ in range(n):
            d = completion(96)
            tm = d.get("timings", {})
            txt = (d.get("content") or "").strip()
            rows.append({
                "prompt_tps": round(tm.get("prompt_per_second") or 0, 1),
                "gen_tps": round(tm.get("predicted_per_second") or 0, 1),
                "gen_n": tm.get("predicted_n"),
                "text": txt,
            })
        return {"backend": backend, "flags": dev, "load_s": round(load_s, 1), "runs": rows}
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()


def looks_repetitive(t):
    if len(t) < 12:
        return False
    for n in (8, 6, 4):
        if len(t) >= n * 3:
            seen = {}
            for i in range(len(t) - n + 1):
                g = t[i:i + n]
                seen[g] = seen.get(g, 0) + 1
                if seen[g] >= 3:
                    return True
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model")
    ap.add_argument("--backends", default="auto,vulkan,cpu")
    ap.add_argument("--n", type=int, default=3)
    args = ap.parse_args()

    path = Path(args.model)
    if not path.is_file():
        sys.exit(f"缺少模型：{path}")
    print(f"模型 {path.name} {path.stat().st_size/1e6:.0f} MB\n")

    for backend in args.backends.split(","):
        try:
            r = run(path, backend, args.n)
        except Exception as exc:
            print(f"[{backend}] 失败：{type(exc).__name__}: {exc}\n")
            continue
        tps = [x["gen_tps"] for x in r["runs"]]
        avg = round(sum(tps) / len(tps), 1) if tps else 0
        rep = any(looks_repetitive(x["text"]) for x in r["runs"])
        print(f"[{backend}] flags={r['flags']}  加载 {r['load_s']}s  "
              f"生成 {avg} tok/s  复读={'是' if rep else '否'}")
        for i, x in enumerate(r["runs"], 1):
            head = x["text"].replace("\n", " ")[:110]
            print(f"   #{i} {x['gen_n']} tok @ {x['gen_tps']} tok/s | {head}")
        print()


if __name__ == "__main__":
    main()
