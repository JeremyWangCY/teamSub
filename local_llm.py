# -*- coding: utf-8 -*-
"""
TeamSub 本地离线模型（llama-server）下载与生命周期管理
=====================================================
当引擎选择「本地离线」（engine="local"）或 base_url 指向本机回环地址时，
按需静默拉起 ``local_llm/bin/llama-server.exe`` 并在程序退出时自动清理；
同时提供内置一键下载器（支持断点续传、取消、国内源优先回退）。
"""
from __future__ import annotations

import atexit
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

_LOCK = threading.Lock()
_PROC: subprocess.Popen | None = None
_ACTIVE_KEY: tuple[str, int] | None = None

DEFAULT_LOCAL_PORT = 18432
DEFAULT_LOCAL_BASE_URL = f"http://127.0.0.1:{DEFAULT_LOCAL_PORT}/v1"

_DISCRETE_GPU_HINTS = ("nvidia", "geforce", "rtx", "gtx", "quadro", "radeon rx", "arc ")

DEFAULT_MODEL_KEY = "hy-mt2-1.8b-q4"
# 低于此体积的 gguf 视为未下载完成，避免把下载中的半成品当可用模型。
MIN_MODEL_BYTES = 100 * 1024 * 1024
LOCAL_MODELS = {
    "hy-mt2-1.8b-q4": {
        "label": "Hy-MT2-1.8B (Q4_K_M · 1.08GB)",
        "filename": "Hy-MT2-1.8B-Q4_K_M.gguf",
        "alias": "hy-mt2-1.8b",
        "size_mb": 1081,
        "urls": [
            ("https://modelscope.cn/models/Tencent-Hunyuan/Hy-MT2-1.8B-GGUF/resolve/master/Hy-MT2-1.8B-Q4_K_M.gguf", False),
            ("https://hf-mirror.com/tencent/Hy-MT2-1.8B-GGUF/resolve/main/Hy-MT2-1.8B-Q4_K_M.gguf", False),
            ("https://huggingface.co/tencent/Hy-MT2-1.8B-GGUF/resolve/main/Hy-MT2-1.8B-Q4_K_M.gguf", True),
        ],
    },
}

LLAMA_SERVER_URLS = [
    ("https://github.com/ggml-org/llama.cpp/releases/download/b13097/llama-b13097-bin-win-vulkan-x64.zip", True),
    ("https://gh-proxy.com/https://github.com/ggml-org/llama.cpp/releases/download/b13097/llama-b13097-bin-win-vulkan-x64.zip", False),
]


def _app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(os.environ.get("TEAMSUB_DATA_DIR") or Path(__file__).resolve().parent)


def _local_root() -> Path:
    env_dir = os.environ.get("TEAMSUB_DATA_DIR")
    if env_dir:
        return Path(env_dir) / "local_llm"
    return _app_dir() / "local_llm"


def resolve_model_key(model_name: str = "") -> str:
    low = (model_name or "").strip().lower()
    if low in LOCAL_MODELS:
        return low
    for key, info in LOCAL_MODELS.items():
        if low in (info["alias"].lower(), info["filename"].lower(), Path(info["filename"]).stem.lower(), info["label"].lower()):
            return key
    return DEFAULT_MODEL_KEY


def model_info(model_key: str = "") -> dict:
    return LOCAL_MODELS[resolve_model_key(model_key)]


def model_status(model_key: str = "") -> dict:
    key = resolve_model_key(model_key)
    info = LOCAL_MODELS[key]
    root = _local_root()
    server_exe = root / "bin" / "llama-server.exe"
    # 优先匹配内置文件名；用户把任意 gguf 放进 models 目录时同样认，不必改名。
    found = _find_model_file(key)
    server_ok = server_exe.is_file()
    model_ok = bool(found and found.is_file() and found.stat().st_size > MIN_MODEL_BYTES)
    builtin = bool(found and found.name == info["filename"])
    alias = info["alias"] if (builtin or found is None) else found.stem
    size_mb = round(found.stat().st_size / 1024 / 1024, 1) if model_ok else 0.0
    return {
        "key": key,
        "label": info["label"] if builtin else (found.stem if found else info["label"]),
        "alias": alias,
        "ready": server_ok and model_ok,
        "server_ok": server_ok,
        "model_ok": model_ok,
        "builtin": builtin,
        "size_mb": size_mb,
        "expected_mb": info["size_mb"],
        "path": found,
    }


def is_local_url(base_url: str) -> bool:
    host = (urllib.parse.urlparse(base_url or "").hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1")


def _find_model_file(model_name: str) -> Path | None:
    models_dir = _local_root() / "models"
    if not models_dir.is_dir():
        return None
    target = (model_name or "").strip().lower()
    # 先按内置目录精准匹配
    info = LOCAL_MODELS.get(resolve_model_key(model_name))
    if info:
        exact = models_dir / info["filename"]
        if exact.is_file():
            return exact
    ggufs = sorted(models_dir.glob("*.gguf"))
    if not ggufs:
        return None
    if target:
        for p in ggufs:
            if p.name.lower() == target or p.stem.lower() == target:
                return p
        for p in ggufs:
            if target in p.stem.lower():
                return p
    return ggufs[0]


def _pick_device_args(server_exe: Path) -> list[str]:
    """自动选卡：有独立显卡走 Vulkan 加速（~180ms/句），无独显直接走纯 CPU 避免核显拖慢。"""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        out = subprocess.check_output(
            [str(server_exe), "--list-devices"],
            cwd=str(server_exe.parent),
            stderr=subprocess.STDOUT,
            timeout=5,
            creationflags=flags,
        ).decode("utf-8", "replace")
        for line in out.splitlines():
            m = re.match(r"^\s*(Vulkan\d+)\s*:\s*(.+)$", line)
            if m and any(h in m.group(2).lower() for h in _DISCRETE_GPU_HINTS):
                return ["-ngl", "99", "--device", m.group(1)]
    except Exception:
        pass
    threads = max(2, min(8, (os.cpu_count() or 4) // 2))
    return ["-ngl", "0", "--device", "none", "-t", str(threads)]


def _health_ok(host: str, port: int, timeout: float = 0.5) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://{host}:{port}/health", timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def _warmup_async(host: str, port: int, model_name: str):
    """后台预热 1 个 token，提前完成首次 Vulkan shader 编译，让第一句字幕直接百毫秒出字。"""
    def _run():
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            body = json.dumps({
                "model": model_name or "local",
                "max_tokens": 1,
                "temperature": 0,
                "messages": [{"role": "user", "content": "hi"}],
            }).encode("utf-8")
            req = urllib.request.Request(
                f"http://{host}:{port}/v1/chat/completions",
                data=body,
                headers={"Content-Type": "application/json"},
            )
            with opener.open(req, timeout=20):
                pass
        except Exception:
            pass
    threading.Thread(target=_run, daemon=True, name="local-llm-shader-warmup").start()


def ensure_started(base_url: str, model_name: str = "", *, wait_s: float = 20.0) -> bool:
    """若 base_url 是本机地址且未监听，则尝试启动内置 llama-server。返回是否已就绪。"""
    global _PROC, _ACTIVE_KEY
    if not is_local_url(base_url):
        return False
    parsed = urllib.parse.urlparse(base_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or DEFAULT_LOCAL_PORT

    if _health_ok(host, port):
        return True

    server_exe = _local_root() / "bin" / "llama-server.exe"
    model_file = _find_model_file(model_name)
    if not server_exe.is_file() or model_file is None:
        return False

    started_fresh = False
    with _LOCK:
        if _health_ok(host, port):
            return True
        if _PROC is not None and _PROC.poll() is None:
            if _ACTIVE_KEY != (str(model_file), port):
                stop()
        if _PROC is None or _PROC.poll() is not None:
            dev_args = _pick_device_args(server_exe)
            info = LOCAL_MODELS.get(resolve_model_key(model_name))
            alias = info["alias"] if (info and model_file.name == info["filename"]) else (model_name or model_file.stem)
            cmd = [
                str(server_exe),
                "-m", str(model_file),
                "--host", host,
                "--port", str(port),
                "-c", "2048",
                "-np", "2",
                "--reasoning-budget", "0",
                "--alias", alias,
                "--no-webui",
            ] + dev_args
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            _PROC = subprocess.Popen(
                cmd,
                cwd=str(server_exe.parent),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
            _ACTIVE_KEY = (str(model_file), port)
            started_fresh = True

    deadline = time.monotonic() + max(1.0, wait_s)
    while time.monotonic() < deadline:
        if _PROC is not None and _PROC.poll() is not None:
            return False
        if _health_ok(host, port, timeout=0.6):
            if started_fresh:
                _warmup_async(host, port, model_name or model_file.stem)
            return True
        time.sleep(0.2)
    return _health_ok(host, port, timeout=0.6)


def stop() -> None:
    """关闭由当前进程拉起的本地 llama-server。"""
    global _PROC, _ACTIVE_KEY
    with _LOCK:
        proc = _PROC
        _PROC = None
        _ACTIVE_KEY = None
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=3.0)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


# ---------------------------------------------------------------- 下载与管理
class DownloadCancelled(Exception):
    pass


def _make_opener(use_proxy: bool):
    if use_proxy:
        return urllib.request.build_opener()
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _download_runtime(bin_dir: Path, on_progress=None, cancel_evt=None):
    """下载并解压 llama-server.exe 与必需 DLL 到 local_llm/bin。"""
    bin_dir.mkdir(parents=True, exist_ok=True)
    last_err = None
    for url, use_proxy in LLAMA_SERVER_URLS:
        if cancel_evt and cancel_evt.is_set():
            raise DownloadCancelled("已取消下载")
        opener = _make_opener(use_proxy)
        fd, tmp_zip = tempfile.mkstemp(prefix="llama_", suffix=".zip", dir=str(bin_dir))
        os.close(fd)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "TeamSub"})
            with opener.open(req, timeout=30) as resp, open(tmp_zip, "wb") as f:
                total = int(resp.headers.get("Content-Length") or 0)
                done = 0
                while True:
                    if cancel_evt and cancel_evt.is_set():
                        raise DownloadCancelled("已取消下载")
                    buf = resp.read(262144)
                    if not buf:
                        break
                    f.write(buf)
                    done += len(buf)
                    if on_progress:
                        on_progress("runtime", done, total)
            with zipfile.ZipFile(tmp_zip, "r") as zf:
                for member in zf.infolist():
                    name = Path(member.filename).name
                    if not name:
                        continue
                    if name.lower() == "llama-server.exe" or name.lower().endswith(".dll"):
                        with zf.open(member) as src, open(bin_dir / name, "wb") as dst:
                            shutil.copyfileobj(src, dst)
            if (bin_dir / "llama-server.exe").is_file():
                return
            last_err = RuntimeError("压缩包中未找到 llama-server.exe")
        except DownloadCancelled:
            raise
        except Exception as exc:
            last_err = exc
        finally:
            try:
                os.unlink(tmp_zip)
            except OSError:
                pass
    raise RuntimeError(f"推理引擎下载失败：{last_err}")


def _download_gguf(urls, out_path: Path, on_progress=None, cancel_evt=None):
    """4 线程断点续传下载 GGUF，自动按源优先级回退。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    last_err = None
    for url, use_proxy in urls:
        if cancel_evt and cancel_evt.is_set():
            raise DownloadCancelled("已取消下载")
        opener = _make_opener(use_proxy)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "TeamSub", "Range": "bytes=0-0"})
            with opener.open(req, timeout=20) as r:
                final_url = r.geturl()
                cr = r.headers.get("Content-Range", "")
                total = int(cr.split("/")[-1]) if "/" in cr else int(r.headers.get("Content-Length") or 0)
            if total <= 0:
                raise RuntimeError("无法获取模型大小")

            n_parts = 4
            chunk = (total + n_parts - 1) // n_parts
            part_files = [Path(f"{out_path}.part{i}") for i in range(n_parts)]
            prog_lock = threading.Lock()
            part_done = [p.stat().st_size if p.exists() else 0 for p in part_files]
            if on_progress:
                on_progress("model", sum(part_done), total)

            def dl_part(idx):
                start = idx * chunk
                end = min(total - 1, start + chunk - 1)
                need = end - start + 1
                pf = part_files[idx]
                for attempt in range(5):
                    if cancel_evt and cancel_evt.is_set():
                        raise DownloadCancelled("已取消下载")
                    have = pf.stat().st_size if pf.exists() else 0
                    if have >= need:
                        return
                    try:
                        r = urllib.request.Request(
                            final_url,
                            headers={"User-Agent": "TeamSub", "Range": f"bytes={start + have}-{end}"},
                        )
                        with opener.open(r, timeout=45) as resp, open(pf, "ab") as f:
                            while True:
                                if cancel_evt and cancel_evt.is_set():
                                    raise DownloadCancelled("已取消下载")
                                buf = resp.read(262144)
                                if not buf:
                                    break
                                f.write(buf)
                                with prog_lock:
                                    part_done[idx] += len(buf)
                                    cur = sum(part_done)
                                if on_progress:
                                    on_progress("model", cur, total)
                        if pf.stat().st_size >= need:
                            return
                    except DownloadCancelled:
                        raise
                    except Exception:
                        if attempt == 4:
                            raise
                        time.sleep(1.5)

            with concurrent.futures.ThreadPoolExecutor(max_workers=n_parts) as ex:
                futs = [ex.submit(dl_part, i) for i in range(n_parts)]
                for fut in futs:
                    fut.result()

            tmp_out = Path(f"{out_path}.merging")
            with open(tmp_out, "wb") as out:
                for pf in part_files:
                    with open(pf, "rb") as f:
                        shutil.copyfileobj(f, out, 4 * 1024 * 1024)
            os.replace(tmp_out, out_path)
            for pf in part_files:
                try:
                    pf.unlink()
                except OSError:
                    pass
            return
        except DownloadCancelled:
            raise
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"模型下载失败：{last_err}")


def download_model(model_key: str = "", *, on_progress=None, cancel_evt=None) -> dict:
    """一键下载本地推理引擎（如缺失）与指定量化模型，支持断点续传与取消。"""
    key = resolve_model_key(model_key)
    info = LOCAL_MODELS[key]
    root = _local_root()
    bin_dir = root / "bin"
    model_path = root / "models" / info["filename"]

    if not (bin_dir / "llama-server.exe").is_file():
        _download_runtime(bin_dir, on_progress=on_progress, cancel_evt=cancel_evt)
    if not (model_path.is_file() and model_path.stat().st_size > MIN_MODEL_BYTES):
        _download_gguf(info["urls"], model_path, on_progress=on_progress, cancel_evt=cancel_evt)
    return model_status(key)


def delete_model(model_key: str = "") -> None:
    """删除已下载的本地模型文件（并停止占用的 llama-server）。"""
    stop()
    key = resolve_model_key(model_key)
    info = LOCAL_MODELS[key]
    models_dir = _local_root() / "models"
    target = models_dir / info["filename"]
    for p in [target] + list(models_dir.glob(f"{info['filename']}.part*")):
        try:
            if p.exists():
                p.unlink()
        except OSError:
            pass


atexit.register(stop)
