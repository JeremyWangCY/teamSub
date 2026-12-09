# -*- coding: utf-8 -*-
"""异机模拟：把便携包当作在另一台电脑上解压，验证模型发现、引擎拉起、翻译链路。

A. 内置 Q4_K_M 原样 —— 应直接可用
B. 把模型改名成用户自己的文件名 —— 应同样可用（导入即用）
"""
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(os.environ["TEMP"]) / "portable_verify" / "TeamSub-Portable-v0.3.1"
os.environ["TEAMSUB_DATA_DIR"] = str(ROOT)          # 便携模式：数据目录跟随解压位置
sys.path.insert(0, r"C:\Users\Laptop\Documents\工作\teamSub")
import local_llm                                    # noqa: E402
import translator as TR                             # noqa: E402

SENTENCES = ["Welcome everyone, let us start.", "The door trim is not aligned."]


def probe(port, label, cfg_model):
    url = f"http://127.0.0.1:{port}/v1"
    st = local_llm.model_status("hy-mt2-1.8b-q4")
    name = st["path"].name if st["path"] else None
    print(f"[{label}] ready={st['ready']} builtin={st['builtin']} "
          f"alias={st['alias']} file={name} size={st['size_mb']}MB")
    if not st["ready"]:
        print(f"[{label}] 未就绪，跳过")
        return False
    ok = local_llm.ensure_started(url, "hy-mt2-1.8b-q4", wait_s=180)
    print(f"[{label}] ensure_started={ok}  (请求 model 字段={cfg_model!r})")
    if not ok:
        return False
    cfg = TR.Config()
    cfg.engine, cfg.base_url, cfg.model = "openai", url, cfg_model
    cfg.api_key, cfg.reasoning, cfg.context_n = "local", "off", 0
    provider = TR.OpenAICompatProvider(cfg)
    for s in SENTENCES:
        t0 = time.perf_counter()
        try:
            out = provider.translate([s], "en", "zh")
            ms = (time.perf_counter() - t0) * 1000
            print(f"   {s!r} -> {out[0]!r}  {ms:.0f}ms")
        except Exception as exc:
            print(f"   {s!r} -> FAIL {type(exc).__name__}: {str(exc)[:100]}")
    local_llm.stop()
    time.sleep(1)
    return True


models = ROOT / "local_llm" / "models"
builtin = models / "Hy-MT2-1.8B-Q4_K_M.gguf"
renamed = models / "MyOwn-MT-Q4.gguf"

print("== A 内置模型，配置原样 ==")
a_ok = probe(18440, "A", "hy-mt2-1.8b")

print("\n== B 用户导入：仅改文件名，配置不动 ==")
if builtin.is_file():
    if renamed.exists():
        renamed.unlink()
    shutil.move(str(builtin), str(renamed))
    print(f"   已把 {builtin.name} 改名为 {renamed.name}")
b_ok = probe(18441, "B", "hy-mt2-1.8b")

# 复原，保持包干净
if renamed.is_file() and not builtin.exists():
    shutil.move(str(renamed), str(builtin))

print("\n结论: A=%s B=%s" % ("可用" if a_ok else "失败", "可用" if b_ok else "失败"))
