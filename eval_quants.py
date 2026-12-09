# -*- coding: utf-8 -*-
"""量化档位对照：同一批真实会议句子，跑各个 GGUF，输出延迟与译文对照。

用法：python eval_quants.py <记录.md> [--n 30] [--models Q4,Q6,Q8]
产物：.models-eval/report.json 与 .models-eval/report.md
"""
import argparse
import json
import re
import statistics
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import local_llm  # noqa: E402
import translator as TR  # noqa: E402

EVAL_DIR = ROOT / ".models-eval"
INSTALLED = Path(r"C:\Users\Laptop\Apps\TeamsSub\local_llm")
PORT = 18440
MODELS = {
    # 基线：已在用的 Q4_K_M
    "Q4": INSTALLED / "models" / "Hy-MT2-1.8B-Q4_K_M.gguf",
    # 只比 Q4_K_M 更小的档位
    "B1.25": EVAL_DIR / "Hy-MT2-1.8B-1.25Bit.gguf",
    "B2": EVAL_DIR / "Hy-MT2-1.8B-2Bit.gguf",
    "IQ2_M": EVAL_DIR / "Hy-MT2-1.8B-UD-IQ2_M.gguf",
}


def parse_entries(md_path):
    """记录格式：**[HH:MM:SS] 说话人**，其后第一行为正文，条目间空行分隔。"""
    text = Path(md_path).read_text(encoding="utf-8")
    out = []
    for m in re.finditer(r"^\*\*\[(\d{2}:\d{2}:\d{2})\]\s*(.+?)\*\*[ \t]*\n+(.+?)[ \t]*\n", text, re.M):
        body = m.group(3).strip()
        if body and not body.startswith("#"):
            out.append(body)
    return out


def pick_sample(entries, n):
    """按长度分层抽样，保证短句/中句/长句都有，且覆盖数字与人名句。"""
    short = [e for e in entries if len(e.split()) <= 5]
    mid = [e for e in entries if 6 <= len(e.split()) <= 14]
    long_ = [e for e in entries if len(e.split()) >= 15]
    picks = []
    for group, quota in ((short, n // 3), (mid, n // 3), (long_, n - 2 * (n // 3))):
        step = max(1, len(group) // max(1, quota))
        picks += group[::step][:quota]
    # 去重并保序
    seen, uniq = set(), []
    for p in picks:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq[:n]


def quality_flags(src, tr):
    """把低比特量化最常见的三种退化显式标出来：复读、未译、膨胀。"""
    flags = []
    t = (tr or "").strip()
    if not t:
        return ["空"]
    # 复读：同一片段反复出现（IQ2_M 上次就是这种崩法）
    from collections import Counter
    for n in (8, 6, 4):
        if len(t) >= n * 3:
            grams = Counter(t[i:i + n] for i in range(len(t) - n + 1))
            top = grams.most_common(1)[0]
            if top[1] >= 3:
                flags.append(f"复读×{top[1]}")
                break
    # 未译：输出仍以拉丁字母为主
    letters = sum(1 for ch in t if ch.isascii() and ch.isalpha())
    if letters / len(t) > 0.6:
        flags.append("未译")
    # 膨胀：中文译文长度远超原文合理范围
    if len(t) > max(80, len(src) * 4):
        flags.append(f"膨胀{len(t)}字")
    return flags


def start_server(model_path):
    exe = INSTALLED / "bin" / "llama-server.exe"
    dev = local_llm._pick_device_args(exe)
    cmd = [str(exe), "-m", str(model_path), "--host", "127.0.0.1", "--port", str(PORT),
           "-c", "2048", "-np", "1", "--reasoning-budget", "0",
           "--alias", "eval", "--no-webui"] + dev
    proc = subprocess.Popen(cmd, cwd=str(exe.parent),
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    deadline = time.time() + 180
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("llama-server 启动失败")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=1) as r:
                if r.status == 200:
                    break
        except Exception:
            time.sleep(0.5)
    else:
        raise RuntimeError("llama-server 启动超时")
    # 预热：完成 shader 编译与首 token
    time.sleep(1.0)
    _raw_call("warm up")
    return proc


def _raw_call(prompt):
    body = json.dumps({"model": "eval", "max_tokens": 8, "temperature": 0,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/v1/chat/completions",
                                 data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        r.read()


def run_model(key, model_path, sentences):
    proc = start_server(model_path)
    cfg = TR.Config()
    cfg.engine = "openai"
    cfg.base_url = f"http://127.0.0.1:{PORT}/v1"
    cfg.model = "eval"
    cfg.api_key = "local"
    cfg.reasoning = "off"
    cfg.context_n = 0                      # 对照只看模型本身，不掺上下文
    provider = TR.OpenAICompatProvider(cfg)
    rows, times = [], []
    try:
        for s in sentences:
            t0 = time.perf_counter()
            try:
                out = provider.translate([s], "en", "zh")
                tr = out[0] if out else ""
                err = ""
            except Exception as exc:
                tr, err = "", f"{type(exc).__name__}: {exc}"[:120]
            times.append((time.perf_counter() - t0) * 1000)
            rows.append({"src": s, "tr": tr, "err": err,
                         "flags": quality_flags(s, tr) if not err else ["失败"]})
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
    ok = [t for t, r in zip(times, rows) if not r["err"]]
    bad = sum(1 for r in rows if r["flags"])
    return {
        "model": key,
        "size_mb": round(model_path.stat().st_size / 1e6),
        "median_ms": round(statistics.median(ok)) if ok else None,
        "p95_ms": round(sorted(ok)[int(len(ok) * 0.95) - 1]) if ok else None,
        "errors": sum(1 for r in rows if r["err"]),
        "bad": bad,
        "rows": rows,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("record")
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--models", default="Q4,IQ2_M")
    args = ap.parse_args()

    entries = parse_entries(args.record)
    # 裸碎片本身没有可译内容，会被前置跳过，不参与质量对比
    usable = [e for e in entries if len(e.split()) >= 2 and not TR.is_bare_fragment(e)]
    sample = pick_sample(usable, args.n)
    print(f"记录条目 {len(entries)}，可用 {len(usable)}，抽样 {len(sample)} 条")

    results = []
    for key in args.models.split(","):
        path = MODELS[key.strip()]
        if not path.is_file():
            print(f"跳过 {key}：缺少 {path.name}")
            continue
        print(f"跑 {key} ({path.stat().st_size/1e6:.0f} MB) ...", flush=True)
        results.append(run_model(key, path, sample))

    EVAL_DIR.mkdir(exist_ok=True)
    (EVAL_DIR / "report.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = ["# 量化档位对照", ""]
    lines.append("| 档位 | 体积 | 中位延迟 | P95 | 请求失败 | 质量缺陷 |")
    lines.append("| :-- | --: | --: | --: | --: | --: |")
    for r in results:
        lines.append(f"| {r['model']} | {r['size_mb']} MB | {r['median_ms']} ms | "
                     f"{r['p95_ms']} ms | {r['errors']} | {r['bad']}/{len(sample)} |")
    lines.append("")
    lines.append("## 逐句对照")
    for i, sentence in enumerate(sample):
        lines.append(f"### {i+1}. {sentence}")
        for r in results:
            cell = r["rows"][i]
            mark = f"  ⚠ {'/'.join(cell['flags'])}" if cell["flags"] else ""
            lines.append(f"- **{r['model']}**: {cell['tr'] or '—'}" + mark
                         + (f"  `{cell['err']}`" if cell["err"] else ""))
        lines.append("")
    (EVAL_DIR / "report.md").write_text("\n".join(lines), encoding="utf-8")
    for r in results:
        print(f"{r['model']}: 中位 {r['median_ms']} ms / P95 {r['p95_ms']} ms / "
              f"失败 {r['errors']} / 缺陷 {r['bad']}")
    print("报告：", EVAL_DIR / "report.md")


if __name__ == "__main__":
    main()
