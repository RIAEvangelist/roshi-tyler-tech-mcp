"""100% Local, Cross-Platform Auditable Court-Filing PDF → Markdown Converter.

Works wholly outside Antigravity on Windows, macOS, and Linux (callable via MCP,
standalone CLI, dashboard daemon, Hermes, Codex, Claude Code, VS Code, or scripts).

Key capabilities (benchmarked against real Monterey County Superior Court filings):
  1. Complete page rendering (`_rendered_pages/<stem>--<cache16>/page-0001.png`) so
     every annotation, rubber stamp, checkbox, seal, and signature stays visible.
  2. Deterministic interactive AcroForm + flattened California Judicial Council
     (`18x9 pt` 2:1 boxes) & standard square (`6-14 pt`) vector/pixel checkbox
     extraction — injects `[X]` and `[ ]` **directly inline** at exact reading-order
     positions and emits a structured checked-items summary!
  3. California 28-line pleading-paper margin line-number reconstruction (`  1  text` ..
     ` 28  text`) when printed margin numbers are genuinely present (never invented on
     official forms, minute orders, or e-filing confirmation notices).
  4. Anti-aliased high-DPI court filing stamp & image-overlay OCR (detects embedded
     image XObjects such as top-right `ELECTRONICALLY FILED` / `FILED` clerk stamps,
     strips stray box border lines, smooths jagged 1-bit bitmap stairs, saves cropped
     `stamp-p0001-01.png`, and runs RapidOCR PP-OCRv4 ONNX with exact second timestamps).
  5. Scanned-page & full-page positional OCR + native PDF text-layer similarity
     comparison and quality warnings (`cid:N`, replacement chars, spaced-letter runs,
     discontinuous line sequences, OCR/text-layer mismatch).
  6. Optional / automatic local GPU VLM upgrade (`glm-ocr`, `qwen3-vl`, `qwen2.5vl`,
     `deepseek-ocr`, `olmocr2`, `gemma3`, `minicpm-v`) discovered via **Roshi Model
     Manager (`https://roshi.models.local`)** or **Ollama (`http://127.0.0.1:11434`)**.
  7. Atomic two-artifact publication with SHA-256 content+config cache keys,
     per-document `manifest.json`, direct-PDF read-only corpus verification, and
     SQLite FTS5 page-level indexing for Decisions-style local model search.
"""

from __future__ import annotations

import base64
import dataclasses
import datetime as dt
import difflib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import statistics
import threading
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
import unicodedata
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from .resources import (
    apply_process_limits,
    build_bounded_rapidocr,
    detect_ort_execution_providers,
    resolve_resource_budget,
    resource_snapshot,
    wait_for_headroom,
)
from .roshi_ecosystem import ENVIRONMENT_URL, MODEL_MANAGER_URL, get_local_opener

CONVERTER_VERSION = "2.1.0"
MANIFEST_SCHEMA_VERSION = 2
MARKER_PREFIX = "roshi-tyler-tech-markdown manifest:"
NO_TEXT_MARKER = "[No text was produced. Inspect the linked rendered page image or source PDF.]"

DEFAULT_OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
if not DEFAULT_OLLAMA_URL.startswith(("http://", "https://")):
    DEFAULT_OLLAMA_URL = f"http://{DEFAULT_OLLAMA_URL}"
DEFAULT_LLAMACPP_URL = os.environ.get("ROSHI_LLAMACPP_URL", "http://127.0.0.1:8080").rstrip("/")
DEFAULT_VLLM_URL = os.environ.get("ROSHI_VLLM_URL", "http://127.0.0.1:8000").rstrip("/")

PREFERRED_VLM_PATTERNS = (
    "glm-ocr",
    "olmocr",
    "deepseek-ocr",
    "qwen3-vl",
    "qwen2.5vl",
    "qwen2.5-vl",
    "clef",
    "minicpm-v",
    "gemma3",
    "ministral-3",
    "llama3.2-vision",
    "llava",
)

_OCR_SINGLETON_LOCK = threading.Lock()
_OCR_SINGLETON: Any = None
_OCR_INIT_ERROR: str | None = None
_OCR_CACHE_DB = Path.home() / ".cache" / "roshi-tyler-tech-mcp" / "ocr_page_cache.sqlite"
_OCR_CACHE_LOCK = threading.Lock()


def _ocr_cache_get(img_hash: str) -> dict[str, Any] | None:
    try:
        if not _OCR_CACHE_DB.is_file():
            return None
        with _OCR_CACHE_LOCK:
            conn = sqlite3.connect(str(_OCR_CACHE_DB), timeout=15.0)
            try:
                row = conn.execute("SELECT payload_json FROM ocr_cache WHERE key = ?", (img_hash,)).fetchone()
                return json.loads(row[0]) if row else None
            finally:
                conn.close()
    except Exception:
        return None


def _ocr_cache_put(img_hash: str, payload: dict[str, Any]) -> None:
    try:
        _OCR_CACHE_DB.parent.mkdir(parents=True, exist_ok=True)
        with _OCR_CACHE_LOCK:
            conn = sqlite3.connect(str(_OCR_CACHE_DB), timeout=15.0)
            try:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("CREATE TABLE IF NOT EXISTS ocr_cache (key TEXT PRIMARY KEY, payload_json TEXT NOT NULL)")
                conn.execute(
                    "INSERT OR REPLACE INTO ocr_cache (key, payload_json) VALUES (?, ?)",
                    (img_hash, json.dumps(payload, ensure_ascii=False)),
                )
                conn.commit()
            finally:
                conn.close()
    except Exception:
        pass


@dataclass(frozen=True)
class ConversionConfig:
    render_dpi: int = 200
    checkbox_dpi: int = 250
    stamp_dpi: int = 300
    engine: str = "hybrid"  # "hybrid" | "deterministic" | "vlm"
    vlm_model: str = ""
    ocr_all_pages: bool = False
    save_rendered_pages: bool = True
    save_stamp_crops: bool = True
    checkbox_dark_threshold: float = 0.055
    converter_version: str = CONVERTER_VERSION

    def cache_dict(self) -> dict[str, Any]:
        return asdict(self)


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def clean_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u00a0", " ")
    text = text.replace("\ufb00", "ff").replace("\ufb01", "fi").replace("\ufb02", "fl")
    text = text.replace("\u2010", "-").replace("\u2011", "-").replace("\u2012", "-")
    text = text.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    text = text.replace("\u2018", "'").replace("\u2019", "'")
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    text = text.replace("\u2022", "-")
    lines = [re.sub(r"[ \t]+$", "", ln) for ln in text.split("\n")]
    return re.sub(r"\n{4,}", "\n\n\n", "\n".join(lines).strip())


def safe_stem(name: str, max_length: int = 84) -> str:
    stem = unicodedata.normalize("NFKC", name or "")
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem)
    stem = re.sub(r"\s+", " ", stem).strip(" .") or "document"
    return stem[:max_length].rstrip(" .") or "document"


def nonspace_len(text: str) -> int:
    return sum(1 for ch in (text or "") if not ch.isspace())


def normalize_for_compare(text: str) -> str:
    t = clean_text(text).lower()
    t = re.sub(r"\[[ xX]\]", " ", t)
    t = re.sub(r"(?m)^\s*\d{1,3}\s+", " ", t)
    return " ".join(re.findall(r"[a-z0-9]+", t))


def text_quality_warnings(text: str) -> list[str]:
    warnings: list[str] = []
    if not text:
        return warnings
    repl = text.count("\ufffd")
    ctrl = sum(1 for ch in text if unicodedata.category(ch)[0] == "C" and ch not in "\n\t")
    cids = len(re.findall(r"\(cid:\d+\)", text))
    spaced = len(re.findall(r"\b(?:[A-Za-z]\s+){4,}[A-Za-z]\b", text))
    if repl:
        warnings.append(f"{repl} replacement character(s)")
    if ctrl:
        warnings.append(f"{ctrl} control/private character(s)")
    if cids:
        warnings.append(f"{cids} unresolved cid:N glyph token(s)")
    if spaced:
        warnings.append(f"{spaced} spaced-letter OCR/font run(s)")
    return warnings


def hash_pdf_and_config(pdf_path: Path, config: ConversionConfig) -> tuple[str, str]:
    pdf_h = hashlib.sha256()
    cache_h = hashlib.sha256()
    with pdf_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            pdf_h.update(chunk)
            cache_h.update(chunk)
    cache_h.update(b"\x00roshi-tyler-tech-pdf-md-v2\x00")
    cache_h.update(json.dumps(config.cache_dict(), sort_keys=True, separators=(",", ":")).encode("utf-8"))
    return pdf_h.hexdigest(), cache_h.hexdigest()


def _get_rapidocr() -> tuple[Any | None, str | None]:
    global _OCR_SINGLETON, _OCR_INIT_ERROR
    if _OCR_SINGLETON is not None:
        return _OCR_SINGLETON, None
    with _OCR_SINGLETON_LOCK:
        if _OCR_SINGLETON is not None:
            return _OCR_SINGLETON, None
        try:
            threads = max(1, min(4, int(os.environ.get("ROSHI_OCR_THREADS", "2"))))
            _OCR_SINGLETON = build_bounded_rapidocr(threads=threads)
            _OCR_INIT_ERROR = None
            return _OCR_SINGLETON, None
        except Exception as exc:
            _OCR_INIT_ERROR = str(exc)
            return None, _OCR_INIT_ERROR


def _is_vlm_name(name: str, modality: str = "") -> bool:
    mod = (modality or "").strip().lower()
    if mod in ("vlm", "ocr", "vision", "multimodal"):
        return True
    low = (name or "").strip().lower()
    return any(p in low for p in PREFERRED_VLM_PATTERNS) or "vl" in low or "ocr" in low or "vision" in low


def _extract_instance_base_url(item: dict[str, Any]) -> str:
    for key in ("base_url", "openai_base_url", "endpoint", "url"):
        val = str(item.get(key) or "").strip().rstrip("/")
        if val.startswith(("http://", "https://")):
            return re.sub(r"/v1/?$", "", val)
    port = item.get("port")
    if isinstance(port, int) and port > 0:
        host = str(item.get("host") or "127.0.0.1").strip()
        if host in ("0.0.0.0", "::"):
            host = "127.0.0.1"
        return f"http://{host}:{port}"
    return ""


def discover_local_vlm_models(
    ollama_url: str = DEFAULT_OLLAMA_URL,
    *,
    llamacpp_url: str = DEFAULT_LLAMACPP_URL,
    vllm_url: str = DEFAULT_VLLM_URL,
) -> dict[str, Any]:
    """Discover local vision/OCR models across Model Manager, Environment MCP, llama.cpp, vLLM, and Ollama."""
    opener = get_local_opener()
    found: list[dict[str, Any]] = []
    sources: list[str] = []
    seen_keys: set[tuple[str, str, str]] = set()

    def _add(entry: dict[str, Any]) -> None:
        key = (
            str(entry.get("name") or "").lower(),
            str(entry.get("protocol") or ""),
            str(entry.get("base_url") or ""),
        )
        if key[0] and key not in seen_keys:
            seen_keys.add(key)
            found.append(entry)

    # 1a. Roshi Model Manager live running instances (https://roshi.models.local with silent loopback fallback)
    for url in (f"{MODEL_MANAGER_URL}/api/v1/instances", "http://127.0.0.1:8780/api/v1/instances"):
        try:
            with opener.open(url, timeout=0.6) as resp:
                if 200 <= resp.status < 300:
                    data = json.loads(resp.read().decode("utf-8"))
                    items = data.get("instances") if isinstance(data, dict) else data
                    if isinstance(items, list):
                        sources.append("roshi-model-manager")
                        for inst in items:
                            if not isinstance(inst, dict):
                                continue
                            status = str(inst.get("status") or inst.get("state") or "").lower()
                            if status and status not in ("running", "ready", "loaded", "healthy", "active"):
                                continue
                            name = str(inst.get("model_name") or inst.get("display_name") or inst.get("model_id") or "")
                            mod = str(inst.get("modality") or "")
                            base = _extract_instance_base_url(inst)
                            runner = str(inst.get("runner") or "").lower()
                            if name and base and _is_vlm_name(name, mod):
                                _add(
                                    {
                                        "name": name,
                                        "source": "roshi-model-manager",
                                        "runner": runner or "openai",
                                        "protocol": "ollama_generate" if runner == "ollama" else "openai_chat",
                                        "base_url": base,
                                        "running": True,
                                        "size_bytes": inst.get("size_bytes") or 0,
                                    }
                                )
                    break
        except Exception:
            continue

    # 1b. Roshi Model Manager & Environment MCP catalog entries
    mm_catalog_ok = False
    for url in (f"{MODEL_MANAGER_URL}/api/v1/models", "http://127.0.0.1:8780/api/v1/models"):
        try:
            with opener.open(url, timeout=0.6) as resp:
                if 200 <= resp.status < 300:
                    mm_catalog_ok = True
                    data = json.loads(resp.read().decode("utf-8"))
                    models = data.get("models") if isinstance(data, dict) else data
                    if isinstance(models, list):
                        sources.append("roshi-model-manager")
                        for m in models:
                            if not isinstance(m, dict):
                                continue
                            mod = str(m.get("modality") or "").lower()
                            name = str(m.get("display_name") or m.get("model_id") or "")
                            runner = str(m.get("preferred_runner") or "").lower()
                            base = _extract_instance_base_url(m)
                            if name and _is_vlm_name(name, mod):
                                _add(
                                    {
                                        "name": name,
                                        "source": "roshi-model-manager",
                                        "runner": runner,
                                        "protocol": "ollama_generate" if runner == "ollama" else "openai_chat",
                                        "base_url": base or (ollama_url if runner == "ollama" else ""),
                                        "running": bool(base),
                                        "size_bytes": m.get("size_bytes") or 0,
                                    }
                                )
                    break
        except Exception:
            continue

    if not mm_catalog_ok:
        for url in (f"{ENVIRONMENT_URL}/api/v1/models", "http://127.0.0.1:8795/api/v1/models"):
            try:
                with opener.open(url, timeout=0.6) as resp:
                    if 200 <= resp.status < 300:
                        data = json.loads(resp.read().decode("utf-8"))
                        models = data.get("models") if isinstance(data, dict) else data
                        if isinstance(models, list):
                            sources.append("roshi-environment-mcp")
                            for m in models:
                                if not isinstance(m, dict):
                                    continue
                                name = str(m.get("display_name") or m.get("model_id") or "")
                                mod = str(m.get("modality") or "")
                                runner = str(m.get("preferred_runner") or "").lower()
                                base = _extract_instance_base_url(m)
                                if name and _is_vlm_name(name, mod):
                                    _add(
                                        {
                                            "name": name,
                                            "source": "roshi-environment-mcp",
                                            "runner": runner,
                                            "protocol": "ollama_generate" if runner == "ollama" else "openai_chat",
                                            "base_url": base,
                                            "running": bool(base),
                                            "size_bytes": m.get("size_bytes") or 0,
                                        }
                                    )
                        break
            except Exception:
                continue

    # 2. Local OpenAI-compatible GPU servers (llama.cpp server & vLLM)
    openai_servers_online: list[str] = []
    for label, base in (("llama.cpp", llamacpp_url), ("vllm", vllm_url)):
        b = (base or "").strip().rstrip("/")
        if not b:
            continue
        try:
            with opener.open(f"{b}/v1/models", timeout=0.5) as resp:
                if 200 <= resp.status < 300:
                    openai_servers_online.append(label)
                    sources.append(label)
                    data = json.loads(resp.read().decode("utf-8"))
                    for m in (data.get("data") if isinstance(data, dict) else []) or []:
                        mid = str((m or {}).get("id") or "")
                        if mid and _is_vlm_name(mid):
                            _add(
                                {
                                    "name": mid,
                                    "source": label,
                                    "runner": label,
                                    "protocol": "openai_chat",
                                    "base_url": b,
                                    "running": True,
                                    "size_bytes": 0,
                                }
                            )
        except Exception:
            continue

    # 3. Local Ollama API tags
    ollama_online = False
    ollama_models: list[str] = []
    try:
        with opener.open(f"{ollama_url}/api/tags", timeout=0.8) as resp:
            if 200 <= resp.status < 300:
                ollama_online = True
                sources.append("ollama")
                data = json.loads(resp.read().decode("utf-8"))
                for m in data.get("models") or []:
                    mname = str(m.get("name") or m.get("model") or "")
                    if not mname:
                        continue
                    ollama_models.append(mname)
                    if _is_vlm_name(mname):
                        _add(
                            {
                                "name": mname,
                                "source": "ollama",
                                "runner": "ollama",
                                "protocol": "ollama_generate",
                                "base_url": ollama_url,
                                "running": True,
                                "size_bytes": m.get("size") or 0,
                            }
                        )
    except Exception:
        pass

    # Rank: immediately callable local servers first, then PREFERRED_VLM_PATTERNS order
    def _rank(item: dict[str, Any]) -> tuple[int, int, str]:
        callable_pen = 0 if (item.get("running") and item.get("base_url")) else 1
        low = str(item.get("name") or "").lower()
        for idx, pat in enumerate(PREFERRED_VLM_PATTERNS):
            if pat in low:
                return (callable_pen, idx, low)
        return (callable_pen, len(PREFERRED_VLM_PATTERNS), low)

    found.sort(key=_rank)
    callable_entries = [x for x in found if x.get("base_url")]
    rec_entry = callable_entries[0] if callable_entries else (found[0] if found else None)
    recommended = rec_entry["name"] if rec_entry else ""
    return {
        "available": bool(found),
        "recommended_vlm": recommended,
        "recommended_entry": rec_entry,
        "vlm_models": found,
        "ollama_online": ollama_online,
        "ollama_all_models": ollama_models,
        "openai_servers_online": openai_servers_online,
        "sources_checked": sorted(set(sources)),
        "install_suggestions": [
            {"model": "glm-ocr", "size": "~2.7 GB", "role": "Ultra-fast MIT 0.9B court stamp & document OCR VLM (Ollama or llama.cpp)"},
            {"model": "qwen3-vl:8b", "size": "~6.1 GB", "role": "High-accuracy multimodal VLM for handwriting, strikeouts, curved seals & photo exhibits"},
            {"model": "clef (27B Q4_K_M)", "size": "~16 GB", "role": "Cloudflare Apache 2.0 multimodal (text+image) decision + visual document model"},
        ],
    }


def _call_openai_vlm(
    image_bytes: bytes,
    prompt: str,
    model: str,
    *,
    base_url: str,
    timeout: float = 90.0,
) -> tuple[str, str | None]:
    """Run a local OpenAI-compatible vision/OCR model (`llama.cpp`, `vLLM`, Model Manager instance)."""
    b64 = base64.b64encode(image_bytes).decode("ascii")
    payload = {
        "model": model,
        "temperature": 0.0,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                ],
            }
        ],
    }
    root = base_url.rstrip("/")
    endpoint = f"{root}/chat/completions" if root.endswith("/v1") else f"{root}/v1/chat/completions"
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with get_local_opener().open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            choices = data.get("choices") or []
            msg = (choices[0].get("message") or {}) if choices else {}
            content = msg.get("content")
            if isinstance(content, list):
                txt = "\n".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
            else:
                txt = str(content or "")
            return clean_text(txt), None
    except Exception as exc:
        return "", str(exc)


def _call_ollama_vlm(
    image_bytes: bytes,
    prompt: str,
    model: str,
    *,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    timeout: float = 90.0,
) -> tuple[str, str | None]:
    """Run a local Ollama vision/OCR model on PNG image bytes (uses /api/generate for glm-ocr compatibility)."""
    b64 = base64.b64encode(image_bytes).decode("ascii")
    payload = {
        "model": model,
        "prompt": prompt,
        "images": [b64],
        "stream": False,
        "options": {"temperature": 0.0, "num_ctx": 10240},
    }
    req = urllib.request.Request(
        f"{ollama_url}/api/generate",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with get_local_opener().open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            txt = clean_text(str(data.get("response") or ""))
            return txt, None
    except Exception as exc:
        return "", str(exc)


def _call_local_vlm(
    image_bytes: bytes,
    prompt: str,
    model: str,
    *,
    base_url: str = "",
    protocol: str = "ollama_generate",
    ollama_url: str = DEFAULT_OLLAMA_URL,
    timeout: float = 90.0,
) -> tuple[str, str | None]:
    """Dispatch vision OCR request to either OpenAI-compatible local server or Ollama /api/generate."""
    if protocol == "openai_chat" and base_url:
        return _call_openai_vlm(image_bytes, prompt, model, base_url=base_url, timeout=timeout)
    return _call_ollama_vlm(image_bytes, prompt, model, ollama_url=base_url or ollama_url, timeout=timeout)


def converter_doctor() -> dict[str, Any]:
    """Report readiness of local PDF rendering, checkbox detection, CPU/GPU OCR, and optional VLM engines."""
    pymupdf_ver = ""
    try:
        import pymupdf  # type: ignore

        pymupdf_ver = getattr(pymupdf, "__version__", "installed")
    except Exception:
        pass
    cv2_ver = ""
    try:
        import cv2  # type: ignore

        cv2_ver = getattr(cv2, "__version__", "installed")
    except Exception:
        pass
    rapid_ok = False
    try:
        import rapidocr_onnxruntime  # noqa: F401

        rapid_ok = True
    except Exception:
        pass
    ort_info = detect_ort_execution_providers(prefer_gpu=True)
    primary_ep = (
        getattr(_OCR_SINGLETON, "_roshi_primary_provider", None)
        if _OCR_SINGLETON is not None
        else (ort_info["selected_providers"][0] if ort_info["selected_providers"] else None)
    )
    vlm_info = discover_local_vlm_models()
    return {
        "converter_version": CONVERTER_VERSION,
        "ready_deterministic": bool(pymupdf_ver),
        "ready_ocr": bool(pymupdf_ver and rapid_ok),
        "ready_checkbox_vision": bool(pymupdf_ver and cv2_ver),
        "pymupdf": pymupdf_ver or None,
        "opencv": cv2_ver or None,
        "rapidocr_onnxruntime": rapid_ok,
        "ocr_execution_provider": primary_ep,
        "gpu_ocr_ready": bool(ort_info["gpu_available"] or vlm_info.get("available")),
        "onnxruntime": ort_info,
        "pdftoppm_fallback": shutil.which("pdftoppm") or shutil.which("pdftoppm.exe"),
        "vlm": vlm_info,
    }


def _normalize_margin_line_number(token: str) -> int | None:
    folded = (token or "").strip().lower()
    if not folded:
        return None
    if re.fullmatch(r"\d{1,2}", folded):
        val = int(folded)
        if 1 <= val <= 80:
            return val
    return None


def _is_dark_color(col: Any, opacity: Any = None, *, lum_cutoff: float = 0.72) -> bool:
    """Return True when a PyMuPDF stroke/fill color represents visible dark ink (rejects white/pale fills)."""
    if col is None:
        return False
    if opacity is not None:
        try:
            if float(opacity) <= 0.05:
                return False
        except (TypeError, ValueError):
            pass
    try:
        if isinstance(col, (int, float)):
            lum = float(col)
        elif isinstance(col, (tuple, list)):
            if len(col) == 1:
                lum = float(col[0])
            elif len(col) >= 3 and len(col) != 4:
                lum = 0.299 * float(col[0]) + 0.587 * float(col[1]) + 0.114 * float(col[2])
            elif len(col) == 4:
                cc, mm, yy, kk = float(col[0]), float(col[1]), float(col[2]), float(col[3])
                lum = (1.0 - kk) * (1.0 - min(1.0, 0.299 * cc + 0.587 * mm + 0.114 * yy))
            else:
                return False
        else:
            return False
    except (TypeError, ValueError):
        return False
    if lum > 1.0:
        lum /= 255.0
    return lum < lum_cutoff


def _detect_checkboxes_on_page(
    page: Any,
    *,
    dpi: int = 250,
    dark_threshold: float = 0.055,
) -> list[dict[str, Any]]:
    """Detect interactive AcroForm + flattened vector checkboxes (both 2:1 Judicial Council 18x9pt & square 6-14pt)."""
    import numpy as np  # type: ignore

    boxes: list[dict[str, Any]] = []
    seen_rects: list[tuple[float, float, float, float]] = []

    def _overlaps_seen(x0: float, y0: float, x1: float, y1: float) -> bool:
        """Deduplicate interactive AcroForm widgets & slightly offset underlying vector borders (per-axis tolerance)."""
        cx = (x0 + x1) / 2.0
        cy = (y0 + y1) / 2.0
        w = max(1.0, x1 - x0)
        h = max(1.0, y1 - y0)
        for ex0, ey0, ex1, ey1 in seen_rects:
            ecx = (ex0 + ex1) / 2.0
            ecy = (ey0 + ey1) / 2.0
            ew = max(1.0, ex1 - ex0)
            eh = max(1.0, ey1 - ey0)
            if abs(cx - ecx) <= max(w, ew) * 0.65 and abs(cy - ecy) <= max(h, eh) * 0.65:
                return True
        return False

    # 1. Interactive AcroForm PDF checkbox widgets (100% deterministic when present; recorded first)
    try:
        import pymupdf  # type: ignore

        for w in page.widgets() or []:
            if getattr(w, "field_type", None) == pymupdf.PDF_WIDGET_TYPE_CHECKBOX:
                r = w.rect
                fx0, fy0, fx1, fy1 = float(r.x0), float(r.y0), float(r.x1), float(r.y1)
                if _overlaps_seen(fx0, fy0, fx1, fy1):
                    continue
                seen_rects.append((fx0, fy0, fx1, fy1))
                val = w.field_value
                checked = val not in (None, "", "Off", "off", False, 0, "0", "No")
                boxes.append(
                    {
                        "x0": fx0,
                        "y0": fy0,
                        "x1": fx1,
                        "y1": fy1,
                        "cx": (fx0 + fx1) / 2.0,
                        "cy": (fy0 + fy1) / 2.0,
                        "checked": bool(checked),
                        "source": "acroform_widget",
                        "field_name": str(getattr(w, "field_name", "") or ""),
                        "inner_strokes": 0,
                        "dark_ratio": 1.0 if checked else 0.0,
                    }
                )
    except Exception:
        pass

    # 2. Flattened vector checkbox frames (`re` or 4-segment `l` boxes) + dark interior stroke / pixel check
    try:
        drawings = page.get_drawings() or []
    except Exception:
        drawings = []

    vector_frames: list[Any] = []
    # Tuple of (rect, is_single_rect, has_dark_fill)
    inner_strokes_items: list[tuple[Any, bool, bool]] = []
    for d in drawings:
        r = d.get("rect")
        if r is None:
            continue
        its = d.get("items") or []
        w_pt = float(r.width)
        h_pt = float(r.height)
        dark_stroke = _is_dark_color(d.get("color"), d.get("stroke_opacity"))
        dark_fill = _is_dark_color(d.get("fill"), d.get("fill_opacity"))
        is_box_dim = (
            dark_stroke
            and 5.5 <= h_pt <= 14.5
            and 5.5 <= w_pt <= 24.5
            and w_pt >= h_pt * 0.78
            and w_pt <= h_pt * 2.7
        )
        if is_box_dim:
            is_rect_box = (len(its) == 1 and its[0][0] == "re") or (
                len(its) == 4 and all(it[0] == "l" for it in its)
            )
            if is_rect_box:
                fx0, fy0, fx1, fy1 = float(r.x0), float(r.y0), float(r.x1), float(r.y1)
                if not _overlaps_seen(fx0, fy0, fx1, fy1):
                    seen_rects.append((fx0, fy0, fx1, fy1))
                    vector_frames.append(r)
                continue
        # Only visible dark-ink drawings count as checkmarks/crosses (rejects white `(1,1,1)` box background fills!)
        if (dark_stroke or dark_fill) and w_pt <= 24.5 and h_pt <= 24.5 and max(w_pt, h_pt) >= 2.0:
            is_single_re = len(its) == 1 and its[0][0] == "re"
            inner_strokes_items.append((r, is_single_re, dark_fill))

    if vector_frames:
        pix = page.get_pixmap(dpi=dpi, alpha=False)
        rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
        gray = (0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]).astype(np.uint8)
        sc = dpi / 72.0
        for r in vector_frames:
            strokes = 0
            for sr, is_single_re, has_dark_fill in inner_strokes_items:
                if not (
                    sr.x0 >= r.x0 - 1.2
                    and sr.x1 <= r.x1 + 1.2
                    and sr.y0 >= r.y0 - 1.2
                    and sr.y1 <= r.y1 + 1.2
                    and max(sr.width, sr.height) >= r.height * 0.35
                ):
                    continue
                # Reject identical/full-size outer `'re'` border/background rectangles unless solidly dark-filled
                if is_single_re and not has_dark_fill and sr.width >= r.width * 0.90 and sr.height >= r.height * 0.90:
                    continue
                strokes += 1
            inset_px = max(2, int(round(0.18 * float(r.height) * sc)))
            x0 = max(0, int(round(r.x0 * sc)) + inset_px)
            x1 = min(gray.shape[1], int(round(r.x1 * sc)) - inset_px)
            y0 = max(0, int(round(r.y0 * sc)) + inset_px)
            y1 = min(gray.shape[0], int(round(r.y1 * sc)) - inset_px)
            dark = float((gray[y0:y1, x0:x1] < 190).mean()) if (x1 > x0 and y1 > y0) else 0.0
            # Require actual visible ink inside the rendered interior even when an inner stroke overlaps
            checked = (strokes >= 1 and dark >= 0.025) or (dark >= dark_threshold)
            boxes.append(
                {
                    "x0": float(r.x0),
                    "y0": float(r.y0),
                    "x1": float(r.x1),
                    "y1": float(r.y1),
                    "cx": float((r.x0 + r.x1) / 2.0),
                    "cy": float((r.y0 + r.y1) / 2.0),
                    "checked": bool(checked),
                    "source": "vector_stroke" if (strokes >= 1 and checked) else "vector_frame_pixel",
                    "field_name": "",
                    "inner_strokes": int(strokes),
                    "dark_ratio": round(dark, 4),
                }
            )

    # Sort top-to-bottom, left-to-right and attach right-side label snippet
    import pymupdf  # type: ignore

    boxes.sort(key=lambda b: (round(b["cy"] / 4.0), b["x0"]))
    pw = float(page.rect.width)
    for b in boxes:
        clip = pymupdf.Rect(
            min(pw, b["x1"] + 1.0),
            max(0.0, b["y0"] - 0.5),
            min(pw, b["x1"] + 210.0),
            min(float(page.rect.height), b["y1"] + 0.5),
        )
        # Filter to words whose vertical center actually aligns with this checkbox row
        c_words = [
            w for w in (page.get_text("words", clip=clip) or [])
            if abs(((float(w[1]) + float(w[3])) / 2.0) - b["cy"]) <= max(4.5, (b["y1"] - b["y0"]) * 0.72)
            and str(w[4] or "").strip().lower() not in ("x", "✓", "✔", "□", "☐", "☑", "☒")
        ]
        # Deduplicate fake-bold doubled glyphs
        dedup_lbl: list[str] = []
        seen_lbl: set[tuple[str, int]] = set()
        for w in sorted(c_words, key=lambda x: float(x[0])):
            wt = str(w[4] or "").strip()
            lk = (wt, round(float(w[0]) / 2.5))
            if lk in seen_lbl:
                continue
            seen_lbl.add(lk)
            dedup_lbl.append(wt)
        b["label"] = " ".join(dedup_lbl)[:120]
    return boxes


def _cluster_tokens_into_rows(tokens: list[dict[str, Any]], row_tol: float | None = None) -> list[list[dict[str, Any]]]:
    if not tokens:
        return []
    heights = [t["y1"] - t["y0"] for t in tokens if (t["y1"] - t["y0"]) > 1.0]
    med_h = statistics.median(heights) if heights else 10.0
    base_tol = row_tol if row_tol is not None else max(3.0, min(14.0, med_h * 0.50))
    rows: list[dict[str, Any]] = []
    for tok in sorted(tokens, key=lambda t: (t["cy"], t["x0"])):
        tok_h = max(1.0, tok["y1"] - tok["y0"])
        best_i: int | None = None
        best_d = base_tol + 1.0
        start = max(0, len(rows) - 8)
        for i in range(start, len(rows)):
            r = rows[i]
            eff_tol = base_tol if row_tol is not None else min(base_tol, max(2.0, min(tok_h, r["med_h"]) * 0.52))
            d = abs(r["cy"] - tok["cy"])
            if d <= eff_tol and d < best_d:
                best_i = i
                best_d = d
        if best_i is None:
            rows.append({"cy": tok["cy"], "med_h": tok_h, "items": [tok]})
        else:
            r = rows[best_i]
            r["items"].append(tok)
            r["cy"] = statistics.fmean(it["cy"] for it in r["items"])
            r["med_h"] = statistics.median(max(1.0, it["y1"] - it["y0"]) for it in r["items"])
    rows.sort(key=lambda r: r["cy"])
    return [sorted(r["items"], key=lambda it: it["x0"]) for r in rows]


def _render_rows_with_pleading_detection(
    rows: list[list[dict[str, Any]]],
    page_width: float,
    *,
    preserve_column_gaps: bool = True,
) -> tuple[str, bool, list[int]]:
    """Format clustered word rows into clean text, preserving printed 1..28 pleading line numbers when genuinely present."""
    left_cutoff = page_width * 0.19

    def _split_margin_num(row: list[dict[str, Any]]) -> tuple[int | None, list[dict[str, Any]]]:
        if not row:
            return None, row
        first = row[0]
        if first.get("is_checkbox"):
            return None, row
        num = _normalize_margin_line_number(first["text"])
        if num is not None and first["x0"] <= left_cutoff:
            # Guard against form item numbers followed immediately by '.' (already filtered by regex)
            # and ensure a real gap exists if there is content to the right
            if len(row) == 1 or (row[1]["x0"] - first["x1"]) >= 6.0:
                return num, row[1:]
        return None, row

    nums_found: list[int] = []
    for row in rows:
        n, _ = _split_margin_num(row)
        if n is not None:
            nums_found.append(n)

    inc_pairs = sum(1 for a, b in zip(nums_found, nums_found[1:]) if b == a + 1)
    is_pleading = len(nums_found) >= 8 and max(nums_found, default=0) >= 12 and inc_pairs >= 5

    def _join_row(items: list[dict[str, Any]]) -> str:
        if not items:
            return ""
        parts = [items[0]["text"]]
        for prev, cur in zip(items, items[1:]):
            gap = cur["x0"] - prev["x1"]
            if preserve_column_gaps and gap >= 26.0:
                spaces = min(14, max(2, int(round(gap / 6.5))))
                parts.append(" " * spaces + cur["text"])
            else:
                parts.append(" " + cur["text"])
        return "".join(parts).rstrip()

    out_lines: list[str] = []
    recorded_nums: list[int] = []
    prev_cy: float | None = None
    heights = [it["y1"] - it["y0"] for r in rows for it in r if (it["y1"] - it["y0"]) > 1.0]
    med_h = statistics.median(heights) if heights else 10.0

    for row in rows:
        cy = statistics.fmean(it["cy"] for it in row)
        if prev_cy is not None and not is_pleading and (cy - prev_cy) > med_h * 2.1:
            out_lines.append("")
        prev_cy = cy
        if is_pleading:
            n, rest = _split_margin_num(row)
            body = _join_row(rest)
            if n is not None:
                recorded_nums.append(n)
                out_lines.append(f"{n:>3}  {body}".rstrip())
            elif body:
                out_lines.append(f"     {body}".rstrip())
        else:
            line_txt = _join_row(row)
            if line_txt:
                out_lines.append(line_txt)

    return clean_text("\n".join(out_lines)), is_pleading, recorded_nums


def _build_native_transcription_with_checkboxes(
    page: Any,
    checkboxes: list[dict[str, Any]],
) -> tuple[str, bool, list[int]]:
    """Extract native PDF word stream and inject `[X]` / `[ ]` inline at exact checkbox coordinates."""
    raw_words = page.get_text("words") or []
    # Deduplicate full duplicate form-field lines emitted by PDF flatteners in different fonts
    # (e.g. an invisible 10pt layer plus a slightly narrower 8.5pt stamped appearance layer at the same y).
    line_groups: dict[tuple[int, int], list[tuple[Any, ...]]] = {}
    for w in raw_words:
        line_groups.setdefault((int(w[5]), int(w[6])), []).append(w)
    kept_line_keys: list[tuple[str, float, float, float, float]] = []
    filtered_words: list[tuple[Any, ...]] = []
    for _lk, lwords in line_groups.items():
        lwords_s = sorted(lwords, key=lambda x: float(x[0]))
        ltxt = " ".join(str(x[4] or "").strip() for x in lwords_s if str(x[4] or "").strip())
        if not ltxt:
            continue
        lx0 = min(float(x[0]) for x in lwords_s)
        ly0 = min(float(x[1]) for x in lwords_s)
        lx1 = max(float(x[2]) for x in lwords_s)
        ly1 = max(float(x[3]) for x in lwords_s)
        lh = max(1.0, ly1 - ly0)
        lw = max(1.0, lx1 - lx0)
        dup_line = False
        if len(ltxt) >= 3:
            for pt, px0, py0, px1, py1 in kept_line_keys:
                if pt == ltxt:
                    y_ov = min(ly1, py1) - max(ly0, py0)
                    x_ov = min(lx1, px1) - max(lx0, px0)
                    if y_ov >= 0.45 * min(lh, max(1.0, py1 - py0)) and (x_ov > 0 or abs(lx0 - px0) <= 6.0):
                        dup_line = True
                        break
        if dup_line:
            continue
        kept_line_keys.append((ltxt, lx0, ly0, lx1, ly1))
        filtered_words.extend(lwords_s)

    tokens: list[dict[str, Any]] = []
    seen_by_word: dict[str, list[tuple[float, float, float, float]]] = {}
    for w in filtered_words:
        x0, y0, x1, y1, word = float(w[0]), float(w[1]), float(w[2]), float(w[3]), str(w[4] or "").strip()
        if not word:
            continue
        # Deduplicate overlapping doubled words emitted by PDF form flatteners / fake-bold / invisible OCR layers
        prev_rects = seen_by_word.get(word)
        if prev_rects:
            ww = max(0.5, x1 - x0)
            wh = max(0.5, y1 - y0)
            is_dup = False
            for px0, py0, px1, py1 in prev_rects:
                x_ov = min(x1, px1) - max(x0, px0)
                y_ov = min(y1, py1) - max(y0, py0)
                if x_ov >= 0.45 * min(ww, max(0.5, px1 - px0)) and y_ov >= 0.45 * min(wh, max(0.5, py1 - py0)):
                    is_dup = True
                    break
            if is_dup:
                continue
        seen_by_word.setdefault(word, []).append((x0, y0, x1, y1))
        # Drop lone glyph 'x'/'X'/'✓' sitting directly inside a detected checkbox frame (avoid `[X] x`)
        if word.lower() in ("x", "✓", "✔", "✕", "✖", "□", "☐", "☑", "☒"):
            wcx = (x0 + x1) / 2.0
            wcy = (y0 + y1) / 2.0
            if any(
                (cb["x0"] - 2.0 <= wcx <= cb["x1"] + 2.0 and cb["y0"] - 2.0 <= wcy <= cb["y1"] + 2.0)
                for cb in checkboxes
            ):
                continue
        # Normalize standalone Unicode box glyphs outside vector frames to [ ] / [X]
        if word == "□":
            word = "[ ]"
        else:
            word = word.replace("☑", "[X]").replace("☒", "[X]").replace("☐", "[ ]")
        tokens.append(
            {
                "x0": x0,
                "y0": y0,
                "x1": x1,
                "y1": y1,
                "cx": (x0 + x1) / 2.0,
                "cy": (y0 + y1) / 2.0,
                "text": word,
                "is_checkbox": False,
            }
        )

    for cb in checkboxes:
        tokens.append(
            {
                "x0": cb["x0"],
                "y0": cb["y0"],
                "x1": cb["x1"],
                "y1": cb["y1"],
                "cx": cb["cx"],
                "cy": cb["cy"],
                "text": "[X]" if cb["checked"] else "[ ]",
                "is_checkbox": True,
            }
        )

    rows = _cluster_tokens_into_rows(tokens)
    return _render_rows_with_pleading_detection(rows, float(page.rect.width))


def _ocr_stamp_crop(
    page: Any,
    rect: Any,
    *,
    dpi: int = 300,
    save_path: Path | None = None,
    vlm_model: str = "",
    vlm_base_url: str = "",
    vlm_protocol: str = "ollama_generate",
) -> dict[str, Any]:
    """Crop, border-clean, anti-alias, pad, and OCR an embedded court stamp / seal / signature overlay."""
    import numpy as np  # type: ignore
    import pymupdf  # type: ignore

    clip = pymupdf.Rect(
        max(0.0, float(rect.x0) - 2.0),
        max(0.0, float(rect.y0) - 2.0),
        min(float(page.rect.width), float(rect.x1) + 2.0),
        min(float(page.rect.height), float(rect.y1) + 2.0),
    )
    pix = page.get_pixmap(clip=clip, dpi=dpi, alpha=False)
    png_bytes = pix.tobytes("png")
    if save_path is not None:
        save_path.parent.mkdir(parents=True, exist_ok=True)
        save_path.write_bytes(png_bytes)

    # Try local VLM first when configured (crispest on 1-bit pixel clerk stamps & handwriting!)
    if vlm_model:
        vlm_txt, vlm_err = _call_local_vlm(
            png_bytes,
            (
                "Transcribe every line of text visible in this court filing stamp, seal, or signature block "
                "EXACTLY as printed (preserve exact dates, times with seconds, spelling of clerk names, and "
                "note '[handwritten signature]' if a signature appears). Output only the lines, separated by newlines."
            ),
            vlm_model,
            base_url=vlm_base_url,
            protocol=vlm_protocol,
            timeout=45.0,
        )
        if vlm_txt and not vlm_err:
            tag = "openai-vlm" if vlm_protocol == "openai_chat" else "ollama-vlm"
            return {
                "rect": [round(clip.x0, 1), round(clip.y0, 1), round(clip.x1, 1), round(clip.y1, 1)],
                "lines": [ln.strip() for ln in vlm_txt.splitlines() if ln.strip()],
                "text": " | ".join(ln.strip() for ln in vlm_txt.splitlines() if ln.strip()),
                "engine": f"{tag}:{vlm_model}",
                "avg_confidence": None,
                "crop_file": save_path.name if save_path else "",
            }

    ocr_engine, err = _get_rapidocr()
    if ocr_engine is None:
        return {
            "rect": [round(clip.x0, 1), round(clip.y0, 1), round(clip.x1, 1), round(clip.y1, 1)],
            "lines": [],
            "text": "",
            "engine": "unavailable",
            "error": err,
            "crop_file": save_path.name if save_path else "",
        }

    rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    cache_key = "stamp:" + hashlib.sha256(pix.samples).hexdigest()
    cached = _ocr_cache_get(cache_key)
    if cached is not None:
        return {
            "rect": [round(clip.x0, 1), round(clip.y0, 1), round(clip.x1, 1), round(clip.y1, 1)],
            "lines": cached.get("lines") or [],
            "text": cached.get("text") or "",
            "engine": "rapidocr-onnxruntime",
            "avg_confidence": cached.get("avg_confidence"),
            "crop_file": save_path.name if save_path else "",
        }
    try:
        import cv2  # type: ignore

        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        h, w = gray.shape
        # Strip stray vertical box border lines along outer left/right edge
        for x in range(min(18, w)):
            if (gray[:, x] < 128).mean() > 0.72:
                gray[:, max(0, x - 1) : min(w, x + 2)] = 255
        for x in range(max(0, w - 18), w):
            if (gray[:, x] < 128).mean() > 0.72:
                gray[:, max(0, x - 1) : min(w, x + 2)] = 255
        # Smooth blocky 1-bit pixel staircase edges while keeping max side bounded for fast CPU OCR
        max_side = max(w, h, 1)
        scale_fit = 420.0 / float(max_side)
        if w >= h * 1.4:
            # Horizontal stamp banner (e.g. Monterey 175x75): favor crisp width ~440px
            tw = max(320, min(460, int(w * 0.6))) if w > 460 else max(340, w)
            th = max(36, min(360, int(round(h * tw / max(1, w)))))
        else:
            tw = max(80, int(round(w * scale_fit)))
            th = max(80, int(round(h * scale_fit)))
        sm = cv2.resize(gray, (tw, th), interpolation=cv2.INTER_AREA if tw < w else cv2.INTER_CUBIC)
        sm = cv2.GaussianBlur(sm, (3, 3), 0.65)
        up = 1.35 if max(tw, th) <= 460 else 1.0
        sm = cv2.resize(sm, (int(tw * up), int(th * up)), interpolation=cv2.INTER_CUBIC)
        padded = cv2.copyMakeBorder(sm, 36, 36, 36, 36, cv2.BORDER_CONSTANT, value=255)
        bgr = cv2.cvtColor(padded, cv2.COLOR_GRAY2BGR)
    except Exception:
        bgr = rgb[:, :, ::-1]

    res, _ = ocr_engine(bgr)
    lines: list[str] = []
    scores: list[float] = []
    for item in res or []:
        if len(item) >= 3:
            t = clean_text(str(item[1] or ""))
            t = re.sub(r"(?<=\d)\s*:\s*(?=\d)", ":", t)
            if t:
                lines.append(t)
                try:
                    scores.append(float(item[2]))
                except Exception:
                    pass
    avg_c = round(statistics.fmean(scores), 3) if scores else None
    joined = " | ".join(lines)
    _ocr_cache_put(cache_key, {"lines": lines, "text": joined, "avg_confidence": avg_c})
    return {
        "rect": [round(clip.x0, 1), round(clip.y0, 1), round(clip.x1, 1), round(clip.y1, 1)],
        "lines": lines,
        "text": joined,
        "engine": "rapidocr-onnxruntime",
        "avg_confidence": avg_c,
        "crop_file": save_path.name if save_path else "",
    }


def _ocr_full_page_positioned(page_rgb: Any, page_width_px: int) -> tuple[str, bool, list[int], float | None, str | None]:
    """Run full-page positional RapidOCR (cached by page-image SHA-256 & capped to 1400px max side for speed)."""
    img_hash = "page1400:" + hashlib.sha256(page_rgb.tobytes()).hexdigest()
    cached = _ocr_cache_get(img_hash)
    if cached is not None:
        return (
            str(cached.get("text") or ""),
            bool(cached.get("is_pleading")),
            list(cached.get("line_numbers") or []),
            cached.get("avg_confidence"),
            None,
        )
    # Skip full-bleed color photographs with negligible light document background (prevents slow garbage OCR on photo exhibits)
    try:
        sample = page_rgb[::8, ::8]
        bright = (sample[:, :, 0] > 180) & (sample[:, :, 1] > 180) & (sample[:, :, 2] > 180)
        sat = (sample.max(axis=2).astype(int) - sample.min(axis=2).astype(int)) > 45
        if float(bright.mean()) < 0.22 and float(sat.mean()) > 0.35:
            note = "[Full-bleed photographic exhibit image — inspect rendered page image or run local VLM for visual description.]"
            _ocr_cache_put(img_hash, {"text": note, "is_pleading": False, "line_numbers": [], "avg_confidence": None})
            return note, False, [], None, None
    except Exception:
        pass
    ocr_engine, err = _get_rapidocr()
    if ocr_engine is None:
        return "", False, [], None, err
    bgr = page_rgb[:, :, ::-1]
    h_px, w_px = bgr.shape[:2]
    eff_w = page_width_px
    if max(h_px, w_px) > 1400:
        try:
            import cv2  # type: ignore

            sc = 1400.0 / float(max(h_px, w_px))
            nw = max(64, int(round(w_px * sc)))
            nh = max(64, int(round(h_px * sc)))
            bgr = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_AREA)
            eff_w = nw
        except Exception:
            pass
    res, _ = ocr_engine(bgr)
    if not res:
        _ocr_cache_put(img_hash, {"text": "", "is_pleading": False, "line_numbers": [], "avg_confidence": None})
        return "", False, [], None, None
    tokens: list[dict[str, Any]] = []
    scores: list[float] = []
    for item in res:
        if len(item) < 3:
            continue
        quad, raw_txt, sc = item[0], item[1], item[2]
        t = clean_text(str(raw_txt or ""))
        if not t:
            continue
        try:
            scores.append(float(sc))
        except Exception:
            pass
        xs = [float(pt[0]) for pt in quad]
        ys = [float(pt[1]) for pt in quad]
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        tokens.append(
            {
                "x0": x0,
                "y0": y0,
                "x1": x1,
                "y1": y1,
                "cx": (x0 + x1) / 2.0,
                "cy": (y0 + y1) / 2.0,
                "text": t,
                "is_checkbox": False,
            }
        )
    # Cluster with scaled pixel tolerance
    heights = [t["y1"] - t["y0"] for t in tokens if (t["y1"] - t["y0"]) > 2.0]
    med_h = statistics.median(heights) if heights else 24.0
    rows = _cluster_tokens_into_rows(tokens, row_tol=max(8.0, min(32.0, med_h * 0.65)))
    txt, is_plead, lnums = _render_rows_with_pleading_detection(rows, float(eff_w), preserve_column_gaps=False)
    avg_sc = round(statistics.fmean(scores), 3) if scores else None
    _ocr_cache_put(img_hash, {"text": txt, "is_pleading": is_plead, "line_numbers": lnums, "avg_confidence": avg_sc})
    return txt, is_plead, lnums, avg_sc, None


def _rel_md_link(from_dir: Path, target: Path) -> str:
    try:
        rel = os.path.relpath(str(target), str(from_dir)).replace("\\", "/")
    except ValueError:
        rel = target.as_uri()
    return f"<{rel}>" if (" " in rel or "(" in rel or ")" in rel or "[" in rel or "]" in rel) else rel


def _is_stamp_like_text(text: str) -> bool:
    low = (text or "").lower()
    return any(
        k in low
        for k in (
            "filed",
            "electronically",
            "superior court",
            "deputy clerk",
            "received",
            "conformed",
            "clerk of the court",
            "endorsed",
            "eureka",
            "county of",
            "lodged",
            "certified",
            "copy",
        )
    )


def convert_pdf_to_markdown(
    pdf_path: str | Path,
    output_dir: str | Path,
    *,
    output_filename: str = "",
    config: ConversionConfig | None = None,
    metadata: dict[str, Any] | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Convert a single court PDF into an auditable, page-linked Markdown derivative + manifest.

    Returns a summary dict including `markdown_path`, `manifest_path`, `pages` (structured per-page
    records ready for SQLite FTS5 indexing), `source_sha256`, `cache_key`, `stamp_summary`,
    `checkbox_count`, `checked_count`, `warnings`, and `skipped_cached`.
    """
    import numpy as np  # type: ignore
    import pymupdf  # type: ignore

    t0 = time.perf_counter()
    src = Path(pdf_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"PDF not found: {src}")
    raw_head = src.read_bytes()[:8]
    if not raw_head.startswith(b"%PDF"):
        raise ValueError(f"File is not a valid PDF (header={raw_head!r}): {src}")

    out_dir = Path(output_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    cfg = config or ConversionConfig()
    # Resolve optional local VLM when engine is hybrid/vlm
    active_vlm = cfg.vlm_model.strip()
    active_vlm_url = ""
    active_vlm_proto = "ollama_generate"
    if cfg.engine in ("hybrid", "vlm"):
        disc = discover_local_vlm_models()
        if not active_vlm:
            rec_e = disc.get("recommended_entry") or {}
            if rec_e.get("name") and rec_e.get("base_url"):
                active_vlm = str(rec_e["name"])
                active_vlm_url = str(rec_e.get("base_url") or "")
                active_vlm_proto = str(rec_e.get("protocol") or "ollama_generate")
        else:
            for m in disc.get("vlm_models") or []:
                if str(m.get("name") or "").lower() == active_vlm.lower() and m.get("base_url"):
                    active_vlm_url = str(m.get("base_url") or "")
                    active_vlm_proto = str(m.get("protocol") or "ollama_generate")
                    break
    if cfg.engine == "deterministic":
        active_vlm = ""
        active_vlm_url = ""
    eff_cfg = dataclasses.replace(cfg, vlm_model=active_vlm)

    source_sha256, cache_key = hash_pdf_and_config(src, eff_cfg)
    cache_prefix = cache_key[:16]

    md_name = output_filename.strip() if output_filename else f"{src.stem}.md"
    if not md_name.lower().endswith(".md"):
        md_name += ".md"
    md_path = out_dir / md_name
    stem_slug = safe_stem(Path(md_name).stem)
    render_root = out_dir / "_rendered_pages"
    pages_dir = render_root / f"{stem_slug}--{cache_prefix}"
    manifest_path = pages_dir / "manifest.json"

    # Cache hit check — skip unchanged PDF + identical config unless overwrite=True
    if not overwrite and md_path.is_file() and manifest_path.is_file():
        try:
            old_man = json.loads(manifest_path.read_text(encoding="utf-8"))
            if old_man.get("cache_key") == cache_key and old_man.get("source_sha256") == source_sha256:
                return {
                    "status": "cached",
                    "skipped_cached": True,
                    "source_pdf": str(src),
                    "source_sha256": source_sha256,
                    "cache_key": cache_key,
                    "markdown_path": str(md_path),
                    "markdown_sha256": hashlib.sha256(md_path.read_bytes()).hexdigest(),
                    "manifest_path": str(manifest_path),
                    "pages_dir": str(pages_dir),
                    "page_count": int(old_man.get("page_count") or 0),
                    "stamp_summary": str(old_man.get("stamp_summary") or ""),
                    "checkbox_count": int(old_man.get("checkbox_count") or 0),
                    "checked_count": int(old_man.get("checked_count") or 0),
                    "scanned_pages": int(old_man.get("scanned_pages") or 0),
                    "pleading_pages": int(old_man.get("pleading_pages") or 0),
                    "engine_used": str(old_man.get("engine_used") or eff_cfg.engine),
                    "vlm_model": str(old_man.get("vlm_model") or ""),
                    "warnings": old_man.get("warnings") or [],
                    "pages": old_man.get("pages") or [],
                    "elapsed_seconds": round(time.perf_counter() - t0, 2),
                }
        except Exception:
            pass

    meta = metadata or {}
    stage_dir = render_root / f".staging-{stem_slug}-{cache_prefix}-{os.getpid()}"
    if stage_dir.exists():
        shutil.rmtree(stage_dir, ignore_errors=True)
    stage_dir.mkdir(parents=True, exist_ok=True)

    page_records: list[dict[str, Any]] = []
    all_warnings: list[str] = []
    total_checkboxes = 0
    total_checked = 0
    scanned_pages = 0
    pleading_pages = 0
    first_stamp_summary = ""
    all_checked_highlights: list[str] = []

    try:
        try:
            pymupdf.TOOLS.mupdf_display_errors(False)
        except Exception:
            pass
        doc = pymupdf.open(str(src))
        total_pages = len(doc)
        for p_idx in range(total_pages):
            p_num = p_idx + 1
            pg = doc[p_idx]
            pw = float(pg.rect.width)
            ph = float(pg.rect.height)
            page_area = max(1.0, pw * ph)

            # 1. Full-page render (preserves all annotations, overlays, stamps, signatures)
            pix = pg.get_pixmap(dpi=eff_cfg.render_dpi, alpha=False)
            png_name = f"page-{p_num:04d}.png"
            png_stage = stage_dir / png_name
            png_final = pages_dir / png_name
            png_bytes = pix.tobytes("png")
            if eff_cfg.save_rendered_pages:
                png_stage.write_bytes(png_bytes)
            page_rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)

            # 2. Exact checkbox extraction (AcroForm + flattened 2:1 Judicial Council + square vector/pixel)
            checkboxes = _detect_checkboxes_on_page(
                pg,
                dpi=eff_cfg.checkbox_dpi,
                dark_threshold=eff_cfg.checkbox_dark_threshold,
            )
            checked_boxes = [b for b in checkboxes if b["checked"]]
            total_checkboxes += len(checkboxes)
            total_checked += len(checked_boxes)
            for cb in checked_boxes:
                lbl = cb.get("label") or cb.get("field_name") or "(marked checkbox)"
                if len(all_checked_highlights) < 40:
                    all_checked_highlights.append(f"p.{p_num}: [X] {lbl}")

            # 3. Native PDF text layer with inline [X]/[ ] + 28-line pleading-paper reconstruction
            native_text, is_pleading, line_numbers = _build_native_transcription_with_checkboxes(pg, checkboxes)
            native_len = nonspace_len(native_text)

            # 4. Classify embedded images: full-page scan vs court filing stamp / seal / signature overlay
            img_infos = pg.get_images(full=True) or []
            seen_rects: list[tuple[int, int, int, int]] = []
            has_fullpage_img = False
            overlay_rects: list[Any] = []
            for im in img_infos:
                try:
                    rects = pg.get_image_rects(im[0]) or []
                except Exception:
                    rects = []
                for r in rects:
                    area_ratio = (float(r.width) * float(r.height)) / page_area
                    if area_ratio >= 0.45:
                        has_fullpage_img = True
                        continue
                    if r.width < 28 or r.height < 14:
                        continue
                    rk = (round(r.x0), round(r.y0), round(r.x1), round(r.y1))
                    if rk in seen_rects:
                        continue
                    seen_rects.append(rk)
                    overlay_rects.append(r)

            is_scanned = (native_len < 65) or (has_fullpage_img and native_len < 120)
            if is_scanned:
                scanned_pages += 1

            # 5. OCR targeted court filing stamps, clerk seals, and signature overlays ONLY
            # (skips hundreds of embedded exhibit photos/screenshots inside large attachment packets
            # so multi-hundred-page filings stay fast and never saturate CPU).
            is_multi_image_sheet = len(overlay_rects) >= 4
            if is_multi_image_sheet and native_len < 120:
                is_scanned = True
                scanned_pages += 1
            stamps: list[dict[str, Any]] = []
            stamp_texts: list[str] = []
            ocr_overlay_targets: list[Any] = []
            if not is_multi_image_sheet and not is_scanned:
                for sr in overlay_rects:
                    sw, sh = float(sr.width), float(sr.height)
                    in_top_stamp_zone = sr.y0 <= ph * 0.36 and sw >= 65 and sh >= 24 and sw <= 320 and sh <= 180
                    in_sig_zone = (p_num <= 3 or p_num == total_pages) and sr.y0 >= ph * 0.58 and sw >= 55 and sh <= 140
                    if in_top_stamp_zone or in_sig_zone:
                        ocr_overlay_targets.append(sr)
                    if len(ocr_overlay_targets) >= 3:
                        break
            for s_idx, sr in enumerate(ocr_overlay_targets, start=1):
                # Focus on plausible stamps/seals/headers (skip tiny decorative icons)
                crop_path = (stage_dir / f"stamp-p{p_num:04d}-{s_idx:02d}.png") if eff_cfg.save_stamp_crops else None
                st_res = _ocr_stamp_crop(
                    pg,
                    sr,
                    dpi=eff_cfg.stamp_dpi,
                    save_path=crop_path,
                    vlm_model=active_vlm if eff_cfg.engine in ("hybrid", "vlm") else "",
                    vlm_base_url=active_vlm_url,
                    vlm_protocol=active_vlm_proto,
                )
                txt_st = st_res.get("text") or ""
                if txt_st:
                    # Only treat as "absent from native PDF text layer" if not already duplicated verbatim
                    norm_st = normalize_for_compare(txt_st)
                    norm_nat = normalize_for_compare(native_text)
                    is_novel = bool(norm_st) and (norm_st not in norm_nat)
                    if is_novel or _is_stamp_like_text(txt_st):
                        stamps.append(st_res)
                        stamp_texts.append(txt_st)
                        if not first_stamp_summary and _is_stamp_like_text(txt_st):
                            first_stamp_summary = txt_st
                    elif crop_path is not None and crop_path.exists():
                        crop_path.unlink(missing_ok=True)
                else:
                    # Retain note if signature-sized image near bottom third of page
                    if sr.y0 >= ph * 0.55 and sr.width >= 55:
                        st_res["kind"] = "visual_signature_or_mark"
                        st_res["text"] = "[Visual signature / handwritten mark image — inspect linked page/crop]"
                        stamps.append(st_res)
                    elif crop_path is not None and crop_path.exists():
                        crop_path.unlink(missing_ok=True)

            # 6. Full-page OCR or VLM transcription when scanned, engine=="vlm", or ocr_all_pages==True
            page_warnings: list[str] = []
            ocr_text = ""
            ocr_conf: float | None = None
            vlm_used_page = ""
            similarity: float | None = None
            selected_text = native_text
            text_source = "native_pdf_with_inline_checkboxes" if checkboxes else "native_pdf_layout"

            if eff_cfg.engine == "vlm" and active_vlm:
                v_prompt = (
                    "Transcribe this court document page verbatim into clean plain text in exact reading order. "
                    "Preserve printed left-margin pleading line numbers if present (do NOT invent them on forms). "
                    "Mark every checked checkbox as [X] and every unchecked checkbox as [ ]. "
                    "Transcribe any court filing stamp verbatim at its position prefixed with [Filing stamp:]. "
                    "Preserve typos verbatim without silently altering them. Note handwritten signatures or strikeouts explicitly."
                )
                v_txt, v_err = _call_local_vlm(
                    png_bytes,
                    v_prompt,
                    active_vlm,
                    base_url=active_vlm_url,
                    protocol=active_vlm_proto,
                )
                if v_txt and not v_err:
                    ocr_text = v_txt
                    vlm_used_page = active_vlm
                    selected_text = v_txt
                    text_source = f"local_vlm:{active_vlm}"
                elif v_err:
                    page_warnings.append(f"Local VLM error ({active_vlm}): {v_err}")

            elif is_scanned or eff_cfg.ocr_all_pages:
                if is_scanned and active_vlm and eff_cfg.engine == "hybrid":
                    v_txt, v_err = _call_local_vlm(
                        png_bytes,
                        (
                            "Transcribe this scanned court document page verbatim in reading order. "
                            "Mark checked checkboxes as [X] and unchecked checkboxes as [ ]. "
                            "Include any court stamps, seals, dates, handwritten notes, or signatures."
                        ),
                        active_vlm,
                        base_url=active_vlm_url,
                        protocol=active_vlm_proto,
                    )
                    if v_txt and not v_err:
                        ocr_text = v_txt
                        vlm_used_page = active_vlm
                        selected_text = v_txt
                        text_source = f"local_vlm_scanned:{active_vlm}"
                if not ocr_text:
                    o_txt, o_plead, o_lnums, ocr_conf, o_err = _ocr_full_page_positioned(page_rgb, pix.width)
                    if o_err:
                        page_warnings.append(f"OCR unavailable: {o_err}")
                    ocr_text = o_txt
                    if is_scanned and nonspace_len(ocr_text) > native_len:
                        selected_text = ocr_text
                        text_source = "rapidocr_positional_scanned"
                        if o_plead:
                            is_pleading = True
                            line_numbers = o_lnums
                    elif ocr_text and native_text:
                        text_source = f"{text_source}_compared_with_rapidocr"

            if ocr_text and native_text:
                n1 = normalize_for_compare(ocr_text)[:12000]
                n2 = normalize_for_compare(native_text)[:12000]
                if n1 and n2:
                    similarity = round(difflib.SequenceMatcher(None, n1, n2).ratio(), 4)
                    if similarity < 0.65 and min(nonspace_len(ocr_text), native_len) > 150:
                        page_warnings.append(
                            f"Low OCR/text-layer similarity ({similarity:.2f}); inspect rendered page image."
                        )

            if is_pleading:
                pleading_pages += 1
                # Flag large gaps in printed 1..28 pleading line numbers
                if line_numbers:
                    missing = [
                        n for n in range(min(line_numbers), min(28, max(line_numbers)) + 1) if n not in set(line_numbers)
                    ]
                    if len(missing) >= 6:
                        page_warnings.append(f"Pleading margin lines missing in sequence: {missing[:10]}")

            q_warns = text_quality_warnings(selected_text)
            page_warnings.extend(q_warns)

            if not nonspace_len(selected_text):
                if stamp_texts:
                    selected_text = "\n".join(stamp_texts)
                    text_source = "stamp_overlay_ocr_only"
                else:
                    selected_text = NO_TEXT_MARKER
                    page_warnings.append("No text extracted from page; inspect rendered image.")

            for w in page_warnings:
                all_warnings.append(f"p.{p_num}: {w}")

            page_records.append(
                {
                    "page_number": p_num,
                    "width_pt": round(pw, 1),
                    "height_pt": round(ph, 1),
                    "rendered_png": png_name if eff_cfg.save_rendered_pages else "",
                    "rendered_png_path": str(png_final) if eff_cfg.save_rendered_pages else "",
                    "text_source": text_source,
                    "is_pleading_layout": is_pleading,
                    "line_numbers_count": len(line_numbers),
                    "is_scanned": is_scanned,
                    "native_nonspace": native_len,
                    "ocr_nonspace": nonspace_len(ocr_text),
                    "ocr_confidence": ocr_conf,
                    "similarity": similarity,
                    "vlm_model": vlm_used_page or (active_vlm if stamps and any("-vlm:" in (s.get("engine") or "") for s in stamps) else ""),
                    "checkbox_count": len(checkboxes),
                    "checked_count": len(checked_boxes),
                    "checkboxes": [
                        {
                            "checked": b["checked"],
                            "label": b["label"],
                            "field_name": b["field_name"],
                            "source": b["source"],
                        }
                        for b in checkboxes
                    ],
                    "stamps": stamps,
                    "stamp_text": "\n".join(s["text"] for s in stamps if s.get("text")),
                    "warnings": page_warnings,
                    "text": selected_text,
                    "ocr_text": ocr_text if (ocr_text and ocr_text != selected_text) else "",
                }
            )
            # Release per-page pixel arrays immediately so large exhibit PDFs stay flat in RAM
            del page_rgb, png_bytes, pix
        doc.close()

        # 7. Assemble auditable Markdown file
        title = str(meta.get("title") or Path(md_name).stem)
        src_link = _rel_md_link(out_dir, src)
        man_link = _rel_md_link(out_dir, manifest_path)
        manifest_rel_posix = os.path.relpath(str(manifest_path), str(out_dir)).replace("\\", "/")
        engine_used = f"{eff_cfg.engine}" + (f" ({active_vlm})" if active_vlm else " (pymupdf+rapidocr)")

        md_lines: list[str] = [
            f"<!-- {MARKER_PREFIX} {manifest_rel_posix} -->",
            f"# {title}",
            "",
            f"- **Source PDF:** [{src.name}]({src_link})",
            f"- **Source SHA-256:** `{source_sha256}`",
            f"- **Conversion cache key:** `{cache_key}`",
            f"- **Provenance manifest:** [manifest.json]({man_link})",
            f"- **Physical pages:** {total_pages} (pleading-numbered: {pleading_pages}, scanned/OCR: {scanned_pages})",
        ]
        # Portal / court docket metadata when available
        portal_parts = []
        if meta.get("order_id"):
            portal_parts.append(f"Order `#{meta['order_id']}`")
        if meta.get("product_id"):
            portal_parts.append(f"Product `{meta['product_id']}`")
        if meta.get("doc_id"):
            portal_parts.append(f"Doc `{meta['doc_id']}`")
        if meta.get("court_transaction_number"):
            portal_parts.append(f"Court Tx `{meta['court_transaction_number']}`")
        if meta.get("case_number"):
            portal_parts.append(f"Case `{meta['case_number']}`")
        if portal_parts:
            md_lines.append(f"- **Portal / IDs:** Tyler Tech | {' | '.join(portal_parts)}")
        if meta.get("court"):
            md_lines.append(f"- **Court:** {meta['court']}")
        if meta.get("order_status") or meta.get("doc_status") or meta.get("category"):
            st_bits = [
                f"Category: `{meta['category']}`" if meta.get("category") else "",
                f"Order status: **{meta['order_status']}**" if meta.get("order_status") else "",
                f"Document status: **{meta['doc_status']}**" if meta.get("doc_status") else "",
            ]
            md_lines.append(f"- **Recorded status:** {' · '.join(b for b in st_bits if b)}")
        if meta.get("filed_at") or meta.get("outcome_date"):
            dt_bits = [
                f"Filed: `{meta['filed_at']}`" if meta.get("filed_at") else "",
                f"{meta.get('outcome_label') or 'Outcome'}: `{meta['outcome_date']}`" if meta.get("outcome_date") else "",
            ]
            md_lines.append(f"- **Dates:** {' · '.join(b for b in dt_bits if b)}")
        if first_stamp_summary:
            md_lines.append(f"- **Detected court stamp:** {first_stamp_summary}")
        if total_checkboxes:
            md_lines.append(f"- **Form checkboxes:** {total_checked} checked (`[X]`) / {total_checkboxes} total (`[ ]` = unchecked)")
        md_lines.append(f"- **Converter:** `roshi-tyler-tech-mcp v{CONVERTER_VERSION}` · engine `{engine_used}` · {eff_cfg.render_dpi} DPI renders")
        md_lines.append(f"- **Generated:** {_now_iso()}")
        md_lines.append(
            "- **Reliability note:** Automated local derivative for search, review, and calibrated decision workflows — "
            "NOT an official certified copy. The source PDF and linked rendered page images govern exact wording, "
            "filing stamps, checkboxes, handwriting, and signatures."
        )

        if all_checked_highlights:
            md_lines.extend(["", "## Checked Form Items Summary", ""])
            for hl in all_checked_highlights:
                md_lines.append(f"- {hl}")

        for pr in page_records:
            p_num = pr["page_number"]
            md_lines.extend(["", "---", "", f"## Page {p_num}", ""])
            src_pg_link = _rel_md_link(out_dir, src)
            if src_pg_link.startswith("<") and src_pg_link.endswith(">"):
                src_pg_target = f"<{src_pg_link[1:-1]}#page={p_num}>"
            else:
                src_pg_target = f"{src_pg_link}#page={p_num}"
            link_parts = [f"[Source PDF page {p_num}]({src_pg_target})"]
            if pr["rendered_png"]:
                img_link = _rel_md_link(out_dir, pages_dir / pr["rendered_png"])
                link_parts.append(f"[Rendered page {p_num}]({img_link})")
            md_lines.append(" · ".join(link_parts))
            md_lines.append("")
            meta_tags = [f"`{pr['text_source']}`"]
            if pr["is_pleading_layout"]:
                meta_tags.append(f"pleading-numbered ({pr['line_numbers_count']} lines)")
            if pr["checkbox_count"]:
                meta_tags.append(f"checkboxes: {pr['checked_count']}/{pr['checkbox_count']} checked")
            if pr["similarity"] is not None:
                meta_tags.append(f"OCR/layer similarity: {pr['similarity']:.2f}")
            md_lines.append(f"_Text source: {' · '.join(meta_tags)}_")

            for st in pr["stamps"]:
                crop_note = ""
                if st.get("crop_file"):
                    c_link = _rel_md_link(out_dir, pages_dir / st["crop_file"])
                    crop_note = f" ([stamp image]({c_link}))"
                eng_note = f" _via `{st.get('engine')}`_" if st.get("engine") else ""
                md_lines.append("")
                md_lines.append(f"**Court stamp / visual overlay (not in native PDF text layer):** {st['text']}{crop_note}{eng_note}")

            for w in pr["warnings"]:
                md_lines.append("")
                md_lines.append(f"_Review note: {w}_")

            md_lines.extend(["", "### Complete searchable transcription", "", "```text", pr["text"], "```"])
            if pr["ocr_text"]:
                md_lines.extend(["", "### Positional OCR comparison text", "", "```text", pr["ocr_text"], "```"])

        md_content = "\n".join(md_lines) + "\n"
        md_bytes = md_content.encode("utf-8")
        md_sha256 = hashlib.sha256(md_bytes).hexdigest()

        # Write manifest inside staging folder
        manifest = {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "converter_version": CONVERTER_VERSION,
            "generated_at": _now_iso(),
            "source_pdf": src.name,
            "source_sha256": source_sha256,
            "cache_key": cache_key,
            "config": eff_cfg.cache_dict(),
            "engine_used": engine_used,
            "vlm_model": active_vlm,
            "markdown_file": md_name,
            "markdown_sha256": md_sha256,
            "page_count": total_pages,
            "pleading_pages": pleading_pages,
            "scanned_pages": scanned_pages,
            "checkbox_count": total_checkboxes,
            "checked_count": total_checked,
            "stamp_summary": first_stamp_summary,
            "metadata": meta,
            "warnings": all_warnings,
            "pages": [
                {k: v for k, v in pr.items() if k not in ("text", "ocr_text")}
                for pr in page_records
            ],
        }
        (stage_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
        )

        # 8. Two-artifact atomic swap (pages_dir + md_path)
        stage_md = out_dir / f".{md_name}.staging-{os.getpid()}"
        stage_md.write_bytes(md_bytes)
        backup_dir: Path | None = None
        if pages_dir.exists():
            backup_dir = render_root / f".backup-{stem_slug}-{os.getpid()}"
            if backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)
            os.replace(str(pages_dir), str(backup_dir))
        try:
            os.replace(str(stage_dir), str(pages_dir))
            os.replace(str(stage_md), str(md_path))
        except Exception:
            if stage_md.exists():
                stage_md.unlink(missing_ok=True)
            if pages_dir.exists():
                shutil.rmtree(pages_dir, ignore_errors=True)
            if backup_dir and backup_dir.exists():
                os.replace(str(backup_dir), str(pages_dir))
            raise
        finally:
            if backup_dir and backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)

        # Prune older cache-key sibling directories referencing this exact same markdown_file
        if render_root.is_dir():
            prefix = f"{stem_slug}--"
            for cand in render_root.iterdir():
                if not cand.is_dir() or cand == pages_dir or not cand.name.startswith(prefix):
                    continue
                old_m = cand / "manifest.json"
                if old_m.is_file():
                    try:
                        om = json.loads(old_m.read_text(encoding="utf-8"))
                        if om.get("markdown_file") == md_name:
                            shutil.rmtree(cand, ignore_errors=True)
                    except Exception:
                        pass

        return {
            "status": "converted",
            "skipped_cached": False,
            "source_pdf": str(src),
            "source_sha256": source_sha256,
            "cache_key": cache_key,
            "markdown_path": str(md_path),
            "markdown_sha256": md_sha256,
            "manifest_path": str(manifest_path),
            "pages_dir": str(pages_dir),
            "page_count": total_pages,
            "stamp_summary": first_stamp_summary,
            "checkbox_count": total_checkboxes,
            "checked_count": total_checked,
            "scanned_pages": scanned_pages,
            "pleading_pages": pleading_pages,
            "engine_used": engine_used,
            "vlm_model": active_vlm,
            "warnings": all_warnings,
            "pages": page_records,
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
        }
    finally:
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)


def verify_single_conversion(pdf_path: str | Path, markdown_path: str | Path) -> dict[str, Any]:
    """Read-only direct-PDF verification against published Markdown, manifest, and page PNGs."""
    import pymupdf  # type: ignore

    pdf = Path(pdf_path)
    md = Path(markdown_path)
    issues: list[str] = []
    if not pdf.is_file():
        return {"ok": False, "pdf": str(pdf), "markdown": str(md), "issues": ["Source PDF missing"]}
    if not md.is_file():
        return {"ok": False, "pdf": str(pdf), "markdown": str(md), "issues": ["Markdown file missing"]}

    sha = hashlib.sha256(pdf.read_bytes()).hexdigest()
    try:
        doc = pymupdf.open(str(pdf))
        page_count = len(doc)
        doc.close()
    except Exception as exc:
        return {"ok": False, "pdf": str(pdf), "markdown": str(md), "issues": [f"PDF unreadable: {exc}"]}

    md_text = md.read_text(encoding="utf-8", errors="replace")
    m = re.search(rf"<!--\s*{re.escape(MARKER_PREFIX)}\s*(.+?)\s*-->", md_text)
    if not m:
        issues.append("Missing manifest header marker comment")
        manifest_path = None
    else:
        manifest_path = (md.parent / m.group(1).strip()).resolve()
        if not manifest_path.is_file():
            issues.append(f"Referenced manifest missing: {manifest_path.name}")
        else:
            try:
                man = json.loads(manifest_path.read_text(encoding="utf-8"))
                if man.get("source_sha256") != sha:
                    issues.append("Stale SHA-256 (source PDF changed since conversion)")
                if int(man.get("page_count") or -1) != page_count:
                    issues.append(f"Page count mismatch: PDF={page_count}, manifest={man.get('page_count')}")
                save_pngs = bool((man.get("config") or {}).get("save_rendered_pages", True))
                if save_pngs:
                    pdir = manifest_path.parent
                    for pn in range(1, page_count + 1):
                        if not (pdir / f"page-{pn:04d}.png").is_file():
                            issues.append(f"Missing rendered page image page-{pn:04d}.png")
            except Exception as exc:
                issues.append(f"Corrupt manifest JSON: {exc}")

    for pn in range(1, page_count + 1):
        if f"## Page {pn}" not in md_text:
            issues.append(f"Missing '## Page {pn}' heading")

    return {
        "ok": len(issues) == 0,
        "pdf": str(pdf),
        "markdown": str(md),
        "page_count": page_count,
        "source_sha256": sha,
        "issues": issues,
    }


def download_and_convert_vault_documents(
    client: Any | None,
    vault: Any,
    policy_store: Any | None = None,
    *,
    include_filed: bool = True,
    include_returned: bool = True,
    download_missing: bool = True,
    convert_to_markdown: bool = True,
    case_number: str = "",
    order_ids: list[str] | None = None,
    engine: str = "hybrid",
    vlm_model: str = "",
    render_dpi: int = 160,
    ocr_all_pages: bool = False,
    save_rendered_pages: bool = True,
    overwrite: bool = False,
    limit_docs: int = 0,
    resource_profile: str = "balanced",
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Crash-safe bulk downloader and local PDF→Markdown processor for all vault documents.

    Respects `resource_profile` (`gentle` | `balanced` [default: <=50% cores, >=20% / 4 GB free RAM] | `max`)
    and checks `cancel_event` + RAM headroom before every document.
    """
    t0 = time.perf_counter()
    budget = resolve_resource_budget(resource_profile)
    os.environ["ROSHI_OCR_THREADS"] = str(budget.threads_per_worker)
    apply_process_limits(budget, apply_affinity=False, apply_priority=True)
    policy = policy_store.load() if policy_store is not None else None
    cats: list[str] = []
    if include_returned:
        cats.append("returned")
    if include_filed:
        cats.append("your_files")
    if not cats:
        return {"status": "ok", "message": "Nothing selected (both include_filed and include_returned are False)."}

    docs = vault.list_documents_for_processing(
        categories=cats,
        case_number=case_number,
        order_ids=order_ids,
        limit=limit_docs,
    )
    total = len(docs)
    cfg = ConversionConfig(
        render_dpi=int(render_dpi),
        engine=engine,
        vlm_model=vlm_model,
        ocr_all_pages=bool(ocr_all_pages),
        save_rendered_pages=bool(save_rendered_pages),
    )

    stats: dict[str, Any] = {
        "status": "running",
        "resource_profile": budget.profile,
        "resources": resource_snapshot(budget),
        "total_target_docs": total,
        "processed": 0,
        "downloaded_now": 0,
        "already_downloaded": 0,
        "non_pdf_skipped": 0,
        "download_errors": 0,
        "converted_now": 0,
        "already_converted": 0,
        "conversion_errors": 0,
        "total_pages_indexed": 0,
        "total_checkboxes": 0,
        "total_checked": 0,
        "stamps_extracted": 0,
        "skipped_by_policy": 0,
        "current_doc": "",
        "errors": [],
    }
    if progress_cb:
        progress_cb(dict(stats))

    cancelled = False
    for row in docs:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break
        hr = wait_for_headroom(budget, max_wait_seconds=12.0, cancel_event=cancel_event)
        if hr.get("cancelled"):
            cancelled = True
            break
        stats["resources"] = resource_snapshot(budget)
        oid = str(row["order_id"])
        did = str(row["doc_id"])
        cat = str(row["category"])
        cno = str(row.get("case_number") or "")
        title = str(row.get("title") or row.get("filename") or f"doc_{did}")
        stats["current_doc"] = f"#{oid} · {cat} · {title[:55]}"

        if policy is not None and policy.is_ignored(
            account=str(row.get("account_alias") or "default"),
            portal=str(row.get("portal_code") or ""),
            case_number=cno,
            envelope_id=oid,
        ):
            stats["skipped_by_policy"] += 1
            stats["processed"] += 1
            continue

        local_path = str(row.get("local_path") or "")
        pdf_file = Path(local_path) if local_path else None
        have_file = bool(pdf_file and pdf_file.is_file() and pdf_file.stat().st_size > 0)

        # Verify previously saved file wasn't a stale HTML redirect page
        if have_file and pdf_file is not None and pdf_file.suffix.lower() == ".pdf":
            if not pdf_file.read_bytes()[:5].startswith(b"%PDF"):
                have_file = False

        if have_file:
            stats["already_downloaded"] += 1
        elif download_missing and client is not None:
            subdir = "returned" if cat != "your_files" else "filed"
            dest_dir = vault.order_storage_dir(cno, oid, subdir)
            suggested = safe_stem(row.get("filename") or f"{title}_{did}", max_length=76)
            if not suggested.lower().endswith(".pdf"):
                suggested += ".pdf"
            try:
                dl = client.download_document(did, dest_dir, suggested_name=suggested)
                dl_path = Path(dl["path"])
                ctype = str(dl.get("content_type") or "").lower()
                head = dl_path.read_bytes()[:16] if dl_path.is_file() else b""
                if not head.startswith(b"%PDF") and ("text/html" in ctype or head.lstrip().startswith((b"<!DOCTYPE", b"<html", b"<HTML"))):
                    dl_path.unlink(missing_ok=True)
                    stats["download_errors"] += 1
                    if len(stats["errors"]) < 50:
                        stats["errors"].append(f"order #{oid} doc {did} ({title}): Tyler Tech returned HTML instead of document bytes")
                    stats["processed"] += 1
                    if progress_cb and stats["processed"] % 5 == 0:
                        progress_cb(dict(stats))
                    continue
                vault.record_document(
                    order_id=oid,
                    doc_id=did,
                    category=cat,
                    title=str(row.get("title") or ""),
                    filename=dl["filename"],
                    doc_status=str(row.get("doc_status") or ""),
                    local_path=dl["path"],
                    sha256=dl["sha256"],
                    size_bytes=dl["size_bytes"],
                    content_type=dl["content_type"],
                    downloaded_at=dl["downloaded_at"],
                )
                pdf_file = dl_path
                have_file = True
                stats["downloaded_now"] += 1
            except Exception as exc:
                stats["download_errors"] += 1
                if len(stats["errors"]) < 50:
                    stats["errors"].append(f"order #{oid} doc {did} ({title}): download failed: {exc}")
                stats["processed"] += 1
                if progress_cb and stats["processed"] % 5 == 0:
                    progress_cb(dict(stats))
                continue

        if convert_to_markdown and have_file and pdf_file is not None:
            head = pdf_file.read_bytes()[:5]
            if not head.startswith(b"%PDF"):
                stats["non_pdf_skipped"] += 1
            else:
                md_dir = vault.order_storage_dir(cno, oid, "markdown")
                cat_tag = "returned" if cat != "your_files" else "filed"
                out_md_name = f"{cat_tag}__{did}__{safe_stem(pdf_file.stem, max_length=60)}.md"
                doc_meta = {
                    "title": f"{title} ({cat_tag}, Order #{oid}, Doc {did})",
                    "order_id": oid,
                    "product_id": str(row.get("product_id") or ""),
                    "doc_id": did,
                    "category": cat_tag,
                    "case_number": cno,
                    "case_title": str(row.get("case_title") or ""),
                    "court": str(row.get("court") or ""),
                    "court_transaction_number": str(row.get("court_transaction_number") or ""),
                    "order_status": str(row.get("order_status") or ""),
                    "doc_status": str(row.get("doc_status") or ""),
                    "filed_at": str(row.get("filed_at") or ""),
                    "outcome_date": str(row.get("outcome_date") or ""),
                    "outcome_label": str(row.get("outcome_label") or ""),
                }
                try:
                    conv = convert_pdf_to_markdown(
                        pdf_file,
                        md_dir,
                        output_filename=out_md_name,
                        config=cfg,
                        metadata=doc_meta,
                        overwrite=overwrite,
                    )
                    vault.record_document_markdown(
                        order_id=oid,
                        doc_id=did,
                        category=cat,
                        markdown_path=conv["markdown_path"],
                        manifest_path=conv["manifest_path"],
                        markdown_sha256=conv["markdown_sha256"],
                        page_count=conv["page_count"],
                        stamp_summary=conv["stamp_summary"],
                        checkbox_count=conv["checkbox_count"],
                        checked_count=conv["checked_count"],
                        converter_engine=conv["engine_used"],
                        converted_at=_now_iso(),
                    )
                    # Index page-level text if freshly converted or if pages aren't in DB yet
                    pages_payload = conv.get("pages") or []
                    if pages_payload and any("text" in p for p in pages_payload):
                        vault.record_document_pages(
                            order_id=oid,
                            doc_id=did,
                            category=cat,
                            case_number=cno,
                            doc_title=title,
                            markdown_path=conv["markdown_path"],
                            pages=pages_payload,
                        )
                        stats["total_pages_indexed"] += len(pages_payload)
                    elif conv.get("skipped_cached"):
                        stats["total_pages_indexed"] += int(conv.get("page_count") or 0)

                    stats["total_checkboxes"] += int(conv.get("checkbox_count") or 0)
                    stats["total_checked"] += int(conv.get("checked_count") or 0)
                    if conv.get("stamp_summary"):
                        stats["stamps_extracted"] += 1
                    if conv.get("skipped_cached"):
                        stats["already_converted"] += 1
                    else:
                        stats["converted_now"] += 1
                except Exception as exc:
                    stats["conversion_errors"] += 1
                    if len(stats["errors"]) < 50:
                        stats["errors"].append(f"order #{oid} doc {did} ({title}): convert failed: {exc}")

        stats["processed"] += 1
        if progress_cb and (stats["processed"] % 3 == 0 or stats["processed"] == total):
            progress_cb(dict(stats))

    stats["status"] = "cancelled" if cancelled else "completed"
    stats["current_doc"] = ""
    if convert_to_markdown and stats.get("converted_now", 0) > 0:
        try:
            from .enrichment import enrich_vault_orders_and_docs

            stats["enrichment"] = enrich_vault_orders_and_docs(vault)
        except Exception:
            pass
    stats["resources"] = resource_snapshot(budget)
    stats["elapsed_seconds"] = round(time.perf_counter() - t0, 2)
    if progress_cb:
        progress_cb(dict(stats))
    return stats


def verify_vault_markdown(vault: Any, *, case_number: str = "", limit: int = 0) -> dict[str, Any]:
    """Read-only direct-PDF verifier across all converted documents in the Tyler Tech vault."""
    rows = vault.list_documents_for_processing(
        categories=["returned", "your_files"],
        case_number=case_number,
        limit=limit,
    )
    checked = 0
    passed = 0
    missing_pdf = 0
    missing_md = 0
    failures: list[dict[str, Any]] = []
    for r in rows:
        lp = str(r.get("local_path") or "")
        mp = str(r.get("markdown_path") or "")
        if not lp or not Path(lp).is_file():
            missing_pdf += 1
            continue
        if not Path(lp).read_bytes()[:5].startswith(b"%PDF"):
            continue
        if not mp or not Path(mp).is_file():
            missing_md += 1
            failures.append({"order_id": r["order_id"], "doc_id": r["doc_id"], "issues": ["Markdown not yet generated"]})
            continue
        checked += 1
        v = verify_single_conversion(lp, mp)
        if v["ok"]:
            passed += 1
        else:
            failures.append({"order_id": r["order_id"], "doc_id": r["doc_id"], "issues": v["issues"]})
    return {
        "ok": len(failures) == 0 and missing_pdf == 0 and missing_md == 0,
        "total_docs_in_vault": len(rows),
        "verified_ok": passed,
        "checked_pdfs": checked,
        "missing_pdf": missing_pdf,
        "missing_markdown": missing_md,
        "failure_count": len(failures),
        "failures": failures[:50],
    }
