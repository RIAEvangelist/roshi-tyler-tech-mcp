"""100% Local Calibrated Decisions-Style Search over Converted Court Filings.

Two-stage (or three-stage) purely local, zero-cloud, zero-API-fee architecture:
  1. Stage 1 — Fast SQLite FTS5 + docket metadata candidate retrieval across indexed
     court document pages (`document_pages` / `document_pages_fts`), filterable by
     case number, order status (`Complete`, `Partially Rejected`, `Rejected by Court`),
     category (`returned` vs `your_files`), per-document status (`Accepted` / `Rejected`),
     and filing date range.
  2. Stage 2 — Calibrated **open-weight, self-hosted local decision model** scoring
     (discovers models via **Roshi Model Manager** `https://roshi.models.local`,
     **Roshi Environment MCP** `https://roshi.env.local`, local **llama.cpp**
     (`http://127.0.0.1:8080`), **vLLM / vLLM Semantic Router** (`http://127.0.0.1:8000`),
     **Ollama** (`http://127.0.0.1:11434`), optional local **THX-01** Python encoder, or
     a caller-supplied `base_url`):
       - **Open Jev-Compatible Local API (`POST /v1/systemone`)**: NOT a paid remote API!
         Implemented natively in open-source local runtimes (`llama.cpp` `llama-server`
         PR #29818, `vLLM Semantic Router`, and `Ollama >= 0.35.0`) for self-hosted
         open-weight decision models such as **Karpo Decision 31B**, **Mammoth-1 (27B)**,
         **Elephant-1 (9B)**, **Clef / Clef-flash (27B Apache 2.0 multimodal)**,
         **vLLM-SR d3 family** (`d3-27B-Artemis`, `d3-ultra`, `d3-flash`),
         **Decider 4B**, **Winnow 12B**, **Nimble 9B**, **Laya/Von 400M**, and **Tev1**.
       - **Local Encoder Decision Model (`thx01`)**: Optional `doofz/THX-01` (322M, Apache 2.0,
         ~10 ms single-pass inference supporting yes/no, choices, numbers, scores, excerpts,
         and evidence citations — ideal ultra-fast pre-filter over thousands of pages).
       - **Structured JSON Local LLM Scoring (`/v1/chat/completions` or `/api/chat`)**:
         Works on ANY local llama.cpp / vLLM / Ollama / LM Studio model (`qwen3`, `gemma3`,
         `llama3.1`, `qwen3-vl`, `mistral`, etc.) with `temperature: 0`, returning choice,
         probability, confidence, verbatim evidence quote, and line hint.
       - **Zero-Model FTS5 BM25 Fallback**: When no local model is running/pulled yet,
         returns ranked BM25 page matches with court stamp metadata, checked form boxes,
         snippets, and curated local open-weight setup suggestions.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import time
import urllib.request
from typing import Any

from .roshi_ecosystem import ENVIRONMENT_URL, MODEL_MANAGER_URL, get_local_opener

DEFAULT_OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
if not DEFAULT_OLLAMA_URL.startswith(("http://", "https://")):
    DEFAULT_OLLAMA_URL = f"http://{DEFAULT_OLLAMA_URL}"
DEFAULT_LLAMACPP_URL = os.environ.get("ROSHI_LLAMACPP_URL", "http://127.0.0.1:8080").rstrip("/")
DEFAULT_VLLM_URL = os.environ.get("ROSHI_VLLM_URL", "http://127.0.0.1:8000").rstrip("/")

# Self-hosted open-weight local decision models compatible with `/v1/systemone` or local runners
SYSTEMONE_DECISION_MODELS = (
    "karpo",
    "mammoth",
    "elephant",
    "clef",
    "d3-",
    "artemis",
    "thx-01",
    "thx01",
    "decider",
    "winnow",
    "nimble",
    "tev1",
    "laya",
    "von",
    "jev",
    "luna",
)

MULTIMODAL_DECISION_MODELS = ("clef", "d3-")

GENERAL_LOCAL_LLM_PREFS = (
    "qwen3.8",
    "qwen3.6",
    "qwen3.5",
    "qwen3",
    "gemma4",
    "gemma-4",
    "gemma3",
    "gemma-3",
    "llama3.3",
    "llama3.1",
    "ministral",
    "mistral",
    "phi4",
    "deepseek-r1",
)

_NON_TEXT_MODEL_PATTERNS = (
    "codec",
    "vocoder",
    "tokenizer",
    "nemo_nano",
    "decoder.f16",
    "embed",
    "rerank",
    "diarization",
    "whisper",
    "parakeet",
    "kokoro",
    "magpie_tts",
    "qwen3-tts",
    "voices-v",
    "ocr",
)

# Built-in zero-model fuzzy concept groups for family-law & litigation queries
_FUZZY_CONCEPT_GROUPS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        ("broke", "poor", "penniless", "indigent", "destitute", "afford", "money", "bankrupt", "finances", "financial", "hardship", "unemployed", "jobless", "poverty", "insolvent"),
        ("indigent", "broke", "income", "waiver", "hardship", "unemployed", "afford", "expenses", "bank", "assets", "debt", "rent", "poverty", "funds", "savings", "zero", "financial"),
    ),
    (
        ("lie", "lies", "lied", "lying", "lieing", "false", "untrue", "fake", "fabricat", "perjury", "dishonest", "contradict", "inconsistent", "misrepresent", "deceiv", "decept", "mislead", "discrepancy", "fraud"),
        ("false", "untrue", "perjury", "inconsistent", "contradict", "contrary", "misrepresent", "fabricated", "denied", "previously", "discrepancy", "testified", "claimed", "alleged", "refuted", "incorrect", "statement"),
    ),
    (
        ("knew", "know", "knows", "known", "knowing", "aware", "admit", "admitted", "acknowledg", "told", "informed", "notice", "notified", "confess", "said", "stated", "wrote", "texted", "emailed"),
        ("knew", "aware", "knowledge", "admitted", "acknowledged", "informed", "notified", "notice", "stated", "wrote", "email", "message", "text", "told", "confirmed"),
    ),
    (
        ("travel", "passport", "japan", "flight", "abduct", "abduction", "international", "overseas", "country", "airport", "leave", "leaving", "trip", "vacation", "relocat", "move"),
        ("travel", "passport", "japan", "international", "abduction", "united states", "flight", "country", "departure", "itinerary", "consent", "move", "relocate"),
    ),
    (
        ("custody", "visitation", "visit", "parenting", "exchange", "supervised", "pickup", "dropoff", "school", "child", "daughter", "son", "juliet", "withhold", "withheld", "alienat"),
        ("custody", "visitation", "parenting", "supervised", "exchange", "withheld", "access", "minor", "child", "schedule", "school"),
    ),
    (
        ("abuse", "threat", "threaten", "harass", "stalk", "violence", "violent", "assault", "hurt", "fear", "police", "officer", "fbi", "cps", "restrain", "tro", "dvt", "violat", "safety", "danger"),
        ("harass", "threat", "police", "officer", "restraining", "domestic", "violence", "report", "incident", "violation", "safety", "emergency", "fbi"),
    ),
    (
        ("support", "alimony", "spousal", "childsupport", "arrears", "garnish", "payment", "pay", "paid", "owed", "owe", "fee", "fees", "attorney"),
        ("support", "spousal", "arrears", "payment", "owed", "monthly", "wages", "salary", "attorney", "fees", "cost"),
    ),
    (
        ("clerk", "reject", "rejected", "rejection", "efm", "comment", "note", "unsigned", "signature", "caption", "refile"),
        ("reject", "reason", "clerk", "comment", "fee waiver", "resubmit", "signature", "caption", "proposed order"),
    ),
)

_THX01_INSTANCE: Any = None


def _is_non_text_model_name(name: str, modality: str = "") -> bool:
    """Filter out audio codecs, ASR/TTS/diarization, embeddings & OCR-only weights from LLM pools."""
    mod = (modality or "").strip().lower()
    if mod in ("asr", "tts", "diarization", "audio", "codec", "embedding", "embeddings", "reranker", "image", "video", "music"):
        return True
    low = (name or "").strip().lower()
    return any(p in low for p in _NON_TEXT_MODEL_PATTERNS)


def is_open_weight_decision_model(name: str, modality: str = "") -> bool:
    """Return True if a model name or registry modality matches a dedicated local decision model."""
    if (modality or "").strip().lower() in ("decision", "decisions", "eval", "router"):
        return True
    low = (name or "").strip().lower()
    if not low:
        return False
    for pat in SYSTEMONE_DECISION_MODELS:
        if pat == "von":
            if re.search(r"(^|[-_/: ])von($|[-_/: .0-9])", low):
                return True
        elif pat in low:
            return True
    return False


def _extract_base_url(item: dict[str, Any]) -> str:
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


def _ollama_supports_systemone(ver: str) -> bool:
    m = re.match(r"(\d+)\.(\d+)", (ver or "").strip())
    if not m:
        return False
    return (int(m.group(1)), int(m.group(2))) >= (0, 35)


def discover_local_decision_models(
    ollama_url: str = DEFAULT_OLLAMA_URL,
    *,
    base_url: str = "",
    llamacpp_url: str = DEFAULT_LLAMACPP_URL,
    vllm_url: str = DEFAULT_VLLM_URL,
) -> dict[str, Any]:
    """Discover 100% local open-weight decision models & LLMs across Roshi & open-source runtimes."""
    opener = get_local_opener()
    decision_models: list[dict[str, Any]] = []
    general_models: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    sources_online: list[str] = []
    ollama_version = ""
    ollama_online = False
    systemone_endpoints: list[str] = []

    def _push(target: list[dict[str, Any]], entry: dict[str, Any]) -> None:
        key = (
            str(entry.get("name") or "").lower(),
            str(entry.get("backend") or ""),
            str(entry.get("base_url") or ""),
        )
        if key[0] and key not in seen:
            seen.add(key)
            target.append(entry)

    # 1a. Roshi Model Manager live running instances (canonical https://roshi.models.local, silent loopback fallback)
    for url in (f"{MODEL_MANAGER_URL}/api/v1/instances", "http://127.0.0.1:8780/api/v1/instances"):
        try:
            with opener.open(url, timeout=0.6) as resp:
                if 200 <= resp.status < 300:
                    if "roshi-model-manager" not in sources_online:
                        sources_online.append("roshi-model-manager")
                    data = json.loads(resp.read().decode("utf-8"))
                    for inst in (data.get("instances") if isinstance(data, dict) else data) or []:
                        if not isinstance(inst, dict):
                            continue
                        status = str(inst.get("status") or inst.get("state") or "").lower()
                        if status and status not in ("running", "ready", "loaded", "healthy", "active"):
                            continue
                        name = str(inst.get("model_name") or inst.get("display_name") or inst.get("model_id") or "")
                        mod = str(inst.get("modality") or "").lower()
                        runner = str(inst.get("runner") or "").lower()
                        inst_url = _extract_base_url(inst)
                        if not name:
                            continue
                        if is_open_weight_decision_model(name, mod):
                            if inst_url and inst_url not in systemone_endpoints:
                                systemone_endpoints.append(inst_url)
                            _push(
                                decision_models,
                                {
                                    "name": name,
                                    "source": "roshi-model-manager",
                                    "runner": runner or "llama.cpp",
                                    "backend": "systemone",
                                    "base_url": inst_url,
                                    "running": bool(inst_url),
                                    "multimodal": any(p in name.lower() for p in MULTIMODAL_DECISION_MODELS),
                                },
                            )
                        elif mod in ("llm", "vlm") and inst_url and not _is_non_text_model_name(name, mod):
                            _push(
                                general_models,
                                {
                                    "name": name,
                                    "source": "roshi-model-manager",
                                    "runner": runner or "openai",
                                    "backend": "chat_json",
                                    "protocol": "ollama_chat" if runner == "ollama" else "openai_chat",
                                    "base_url": inst_url,
                                    "running": True,
                                },
                            )
                    break
        except Exception:
            continue

    # 1b. Roshi Model Manager & Environment MCP catalog
    mm_ok = False
    for url in (f"{MODEL_MANAGER_URL}/api/v1/models", "http://127.0.0.1:8780/api/v1/models"):
        try:
            with opener.open(url, timeout=0.6) as resp:
                if 200 <= resp.status < 300:
                    mm_ok = True
                    if "roshi-model-manager" not in sources_online:
                        sources_online.append("roshi-model-manager")
                    data = json.loads(resp.read().decode("utf-8"))
                    for m in (data.get("models") if isinstance(data, dict) else data) or []:
                        if not isinstance(m, dict):
                            continue
                        mod = str(m.get("modality") or "").lower()
                        name = str(m.get("display_name") or m.get("model_id") or "")
                        runner = str(m.get("preferred_runner") or "").lower()
                        m_url = _extract_base_url(m)
                        if not name:
                            continue
                        if is_open_weight_decision_model(name, mod):
                            _push(
                                decision_models,
                                {
                                    "name": name,
                                    "source": "roshi-model-manager",
                                    "runner": runner,
                                    "backend": "systemone",
                                    "base_url": m_url,
                                    "running": bool(m_url),
                                    "multimodal": any(p in name.lower() for p in MULTIMODAL_DECISION_MODELS),
                                },
                            )
                        elif mod in ("llm", "vlm") and not _is_non_text_model_name(name, mod):
                            _push(
                                general_models,
                                {
                                    "name": name,
                                    "source": "roshi-model-manager",
                                    "runner": runner,
                                    "backend": "chat_json",
                                    "protocol": "ollama_chat" if runner == "ollama" else "openai_chat",
                                    "base_url": m_url,
                                    "running": bool(m_url),
                                },
                            )
                    break
        except Exception:
            continue

    if not mm_ok:
        for url in (f"{ENVIRONMENT_URL}/api/v1/models", "http://127.0.0.1:8795/api/v1/models"):
            try:
                with opener.open(url, timeout=0.6) as resp:
                    if 200 <= resp.status < 300:
                        sources_online.append("roshi-environment-mcp")
                        data = json.loads(resp.read().decode("utf-8"))
                        for m in (data.get("models") if isinstance(data, dict) else data) or []:
                            if not isinstance(m, dict):
                                continue
                            mod = str(m.get("modality") or "").lower()
                            name = str(m.get("display_name") or m.get("model_id") or "")
                            m_url = _extract_base_url(m)
                            if name and is_open_weight_decision_model(name, mod):
                                _push(
                                    decision_models,
                                    {
                                        "name": name,
                                        "source": "roshi-environment-mcp",
                                        "runner": str(m.get("preferred_runner") or ""),
                                        "backend": "systemone",
                                        "base_url": m_url,
                                        "running": bool(m_url),
                                        "multimodal": any(p in name.lower() for p in MULTIMODAL_DECISION_MODELS),
                                    },
                                )
                        break
            except Exception:
                continue

    # 2. Local OpenAI / SystemOne-compatible servers (caller base_url, llama.cpp :8080, vLLM / vLLM-SR :8000)
    probe_servers: list[tuple[str, str]] = []
    if base_url.strip():
        probe_servers.append(("custom_local", re.sub(r"/v1/?$", "", base_url.strip().rstrip("/"))))
    probe_servers.append(("llama.cpp", llamacpp_url.strip().rstrip("/")))
    probe_servers.append(("vllm", vllm_url.strip().rstrip("/")))

    probed_urls: set[str] = set()
    for label, s_url in probe_servers:
        if not s_url or s_url in probed_urls or s_url == ollama_url.rstrip("/"):
            continue
        probed_urls.add(s_url)
        try:
            with opener.open(f"{s_url}/v1/models", timeout=0.5) as resp:
                if 200 <= resp.status < 300:
                    if label not in sources_online:
                        sources_online.append(label)
                    if s_url not in systemone_endpoints:
                        systemone_endpoints.append(s_url)
                    data = json.loads(resp.read().decode("utf-8"))
                    for m in (data.get("data") if isinstance(data, dict) else []) or []:
                        mid = str((m or {}).get("id") or "")
                        if not mid:
                            continue
                        low = mid.lower()
                        if is_open_weight_decision_model(mid):
                            _push(
                                decision_models,
                                {
                                    "name": mid,
                                    "source": label,
                                    "runner": label,
                                    "backend": "systemone",
                                    "protocol": "systemone",
                                    "base_url": s_url,
                                    "running": True,
                                    "multimodal": any(p in low for p in MULTIMODAL_DECISION_MODELS),
                                },
                            )
                        elif not _is_non_text_model_name(mid):
                            _push(
                                general_models,
                                {
                                    "name": mid,
                                    "source": label,
                                    "runner": label,
                                    "backend": "chat_json",
                                    "protocol": "openai_chat",
                                    "base_url": s_url,
                                    "running": True,
                                },
                            )
        except Exception:
            continue

    # 3. Local Ollama
    try:
        with opener.open(f"{ollama_url}/api/version", timeout=0.6) as resp:
            if 200 <= resp.status < 300:
                ollama_online = True
                ollama_version = str(json.loads(resp.read().decode("utf-8")).get("version") or "")
                if "ollama" not in sources_online:
                    sources_online.append("ollama")
                if _ollama_supports_systemone(ollama_version):
                    systemone_endpoints.append(ollama_url)
    except Exception:
        pass

    try:
        with opener.open(f"{ollama_url}/api/tags", timeout=0.8) as resp:
            if 200 <= resp.status < 300:
                ollama_online = True
                if "ollama" not in sources_online:
                    sources_online.append("ollama")
                data = json.loads(resp.read().decode("utf-8"))
                for m in data.get("models") or []:
                    mname = str(m.get("name") or m.get("model") or "")
                    if not mname:
                        continue
                    low = mname.lower()
                    if is_open_weight_decision_model(mname):
                        _push(
                            decision_models,
                            {
                                "name": mname,
                                "source": "ollama",
                                "runner": "ollama",
                                "backend": "systemone" if _ollama_supports_systemone(ollama_version) else "chat_json",
                                "protocol": "systemone" if _ollama_supports_systemone(ollama_version) else "ollama_chat",
                                "base_url": ollama_url,
                                "running": True,
                                "size_bytes": m.get("size", 0),
                                "multimodal": any(p in low for p in MULTIMODAL_DECISION_MODELS),
                            },
                        )
                    elif not _is_non_text_model_name(mname):
                        _push(
                            general_models,
                            {
                                "name": mname,
                                "source": "ollama",
                                "runner": "ollama",
                                "backend": "chat_json",
                                "protocol": "ollama_chat",
                                "base_url": ollama_url,
                                "running": True,
                                "size_bytes": m.get("size", 0),
                            },
                        )
    except Exception:
        pass

    # 4. Optional local THX-01 Python package (322M Apache 2.0 single-pass encoder, ~10ms/page)
    thx01_installed = importlib.util.find_spec("thx01") is not None
    if thx01_installed:
        sources_online.append("thx01")
        _push(
            decision_models,
            {
                "name": "doofz/THX-01",
                "source": "thx01-python",
                "runner": "thx01",
                "backend": "thx01",
                "base_url": "local://thx01",
                "running": True,
                "license": "Apache-2.0",
                "multimodal": False,
            },
        )

    def _dec_rank(item: dict[str, Any]) -> tuple[int, int, str]:
        run_pen = 0 if item.get("running") else 1
        low = str(item.get("name") or "").lower()
        for i, pref in enumerate(SYSTEMONE_DECISION_MODELS):
            if pref in low:
                return (run_pen, i, low)
        return (run_pen, len(SYSTEMONE_DECISION_MODELS), low)

    def _gen_rank(item: dict[str, Any]) -> tuple[int, int, str]:
        run_pen = 0 if item.get("running") else 1
        low = str(item.get("name") or "").lower()
        for i, pref in enumerate(GENERAL_LOCAL_LLM_PREFS):
            if pref in low:
                return (run_pen, i, low)
        return (run_pen, len(GENERAL_LOCAL_LLM_PREFS), low)

    decision_models.sort(key=_dec_rank)
    general_models.sort(key=_gen_rank)

    callable_dec = [m for m in decision_models if m.get("running") and m.get("base_url")]
    callable_gen = [m for m in general_models if m.get("running") and m.get("base_url")]
    recommended = (
        callable_dec[0]
        if callable_dec
        else (callable_gen[0] if callable_gen else (decision_models[0] if decision_models else (general_models[0] if general_models else None)))
    )
    return {
        "ollama_online": ollama_online,
        "ollama_version": ollama_version,
        "systemone_supported": bool(systemone_endpoints) or _ollama_supports_systemone(ollama_version),
        "systemone_endpoints": systemone_endpoints,
        "systemone_note": (
            "POST /v1/systemone is the open, free, Jev-compatible LOCAL HTTP specification implemented "
            "natively in llama.cpp (PR #29818), vLLM Semantic Router, and Ollama >= 0.35.0 — no paid remote API is used."
        ),
        "thx01_installed": thx01_installed,
        "sources_online": sources_online,
        "decision_models": decision_models,
        "general_models": general_models,
        "recommended": recommended,
        "recommended_setup": [
            {
                "tier": "Best Simultaneous Paired Stack (24 GB GPU — both fit together in VRAM!)",
                "models": [
                    "Decision filter: doofz/THX-01 (322M, Apache 2.0, ~10 ms/page, ~1 GB VRAM)",
                    "Deep LLM analyst: Qwen3.8-27B Q4_K_M (~16 GB VRAM) OR Gemma 4 26B-A4B MoE (Apache 2.0, multimodal)",
                ],
                "runtime": "Orchestrated via Roshi Environment MCP (https://roshi.env.local/) & Model Manager (https://roshi.models.local/)",
            },
            {
                "tier": "Max-Accuracy Swapped Decision Judges (24 GB GPU, Q4_K_M ~16–19 GB VRAM)",
                "models": [
                    "Karpo Decision 31B (Decision Index 0.4 #1: 73.86)",
                    "Mammoth-1 (27B, Qwen3.5-27B; DI 71.24)",
                    "vLLM-SR d3-27B-Artemis (routing / long-document decisions)",
                ],
                "runtime": "llama.cpp (/v1/systemone), vLLM Semantic Router, or Ollama >= 0.35.0",
            },
            {
                "tier": "Single Multimodal Text+Image Decision Model (Apache 2.0, ~16 GB VRAM Q4_K_M)",
                "models": ["Clef (27B, Qwen3.8-27B)", "Clef-flash"],
                "runtime": "Jev-compatible local /v1/systemone API (judges text, JSON, rendered page PNGs, or video)",
            },
            {
                "tier": "Compact / Fast Low-VRAM Pair (~3–7 GB VRAM)",
                "models": ["Elephant-1 (9B)", "Nimble (9B)", "Winnow (12B)", "Decider (4B)", "Laya / Von (400M)"],
                "runtime": "llama.cpp, vLLM SR, or Ollama (check model-specific licenses before commercial use)",
            },
        ],
    }


def _score_via_systemone(
    *,
    model: str,
    state_text: str,
    questions: dict[str, dict[str, Any]],
    base_url: str = "",
    ollama_url: str = DEFAULT_OLLAMA_URL,
    timeout: float = 45.0,
) -> tuple[dict[str, Any] | None, str | None]:
    """Call local open Jev-compatible `POST /v1/systemone` endpoint (llama.cpp, vLLM SR, or Ollama >= 0.35)."""
    target = re.sub(r"/v1/?$", "", (base_url or ollama_url).strip().rstrip("/"))
    payload: dict[str, Any] = {
        "model": model,
        "state": state_text[:14000],
        "questions": questions,
    }
    if target == ollama_url.rstrip("/") or ":11434" in target:
        payload["keep_alive"] = "5m"
    req = urllib.request.Request(
        f"{target}/v1/systemone",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with get_local_opener().open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            answers = data.get("answers") if isinstance(data, dict) else None
            if answers is None and isinstance(data, dict) and ("primary" in data or "results" in data):
                answers = data.get("results") if isinstance(data.get("results"), dict) else data
            return answers or {}, None
    except Exception as exc:
        return None, str(exc)


def _score_via_thx01(
    *,
    state_text: str,
    question: str,
    criteria: dict[str, str],
) -> tuple[dict[str, Any] | None, str | None]:
    """Run local `doofz/THX-01` (322M Apache 2.0) single-pass encoder when installed."""
    global _THX01_INSTANCE
    try:
        import thx01  # type: ignore

        if _THX01_INSTANCE is None:
            cls = getattr(thx01, "THX01", None) or getattr(thx01, "DecisionModel", None)
            if cls is None:
                return None, "thx01 package found but missing THX01/DecisionModel entrypoint"
            _THX01_INSTANCE = cls()
        choices = list(criteria.keys())
        is_yn = set(c.lower() for c in choices) == {"yes", "no"}
        if hasattr(_THX01_INSTANCE, "decide"):
            res = _THX01_INSTANCE.decide(
                state_text[:12000],
                question,
                choices=None if is_yn else choices,
            )
        elif hasattr(_THX01_INSTANCE, "ask"):
            res = _THX01_INSTANCE.ask(state_text[:12000], question, choices=choices)
        else:
            return None, "Unsupported thx01 Python API (expected .decide or .ask)"
        if isinstance(res, dict):
            choice = str(res.get("choice") or res.get("answer") or choices[0])
            probs = res.get("probabilities") or {}
            prob = float(res.get("probability", res.get("score", probs.get(choice, 0.5))))
            conf = float(res.get("confidence", abs(prob - 0.5) * 2.0))
            quote = str(res.get("excerpt") or res.get("quote") or "")[:260]
        else:
            choice = str(getattr(res, "choice", getattr(res, "answer", choices[0])))
            probs = dict(getattr(res, "probabilities", {}) or {})
            prob = float(getattr(res, "probability", getattr(res, "score", 0.5)))
            conf = float(getattr(res, "confidence", abs(prob - 0.5) * 2.0))
            quote = str(getattr(res, "excerpt", getattr(res, "quote", "")) or "")[:260]
        prob = max(0.0, min(1.0, prob))
        if not probs:
            probs = {choice: round(prob, 4)}
            if len(choices) == 2:
                other = [c for c in choices if c.lower() != choice.lower()]
                if other:
                    probs[other[0]] = round(1.0 - prob, 4)
        return {
            "choice": choice,
            "probabilities": probs,
            "probability": round(prob, 4),
            "confidence": round(max(0.0, min(1.0, conf)), 4),
            "quote": quote,
            "line_hint": "",
            "rationale": "THX-01 single-pass encoder score",
        }, None
    except Exception as exc:
        return None, str(exc)


def _parse_chat_decision_json(raw_content: str, choices: list[str]) -> dict[str, Any]:
    txt = (raw_content or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.DOTALL).strip()
    parsed = json.loads(txt)
    choice = str(parsed.get("choice") or choices[0])
    if choice not in choices:
        choice = choices[0]
    prob = max(0.0, min(1.0, float(parsed.get("probability", 0.5))))
    conf = max(0.0, min(1.0, float(parsed.get("confidence", abs(prob - 0.5) * 2.0))))
    probs = {choice: round(prob, 4)}
    if len(choices) == 2:
        other = [c for c in choices if c != choice][0]
        probs[other] = round(1.0 - prob, 4)
    return {
        "choice": choice,
        "probabilities": probs,
        "probability": round(prob, 4),
        "confidence": round(conf, 4),
        "quote": str(parsed.get("quote") or "")[:260],
        "line_hint": str(parsed.get("line_hint") or "")[:64],
        "rationale": str(parsed.get("rationale") or "")[:360],
    }


def _build_chat_messages(state_text: str, question: str, criteria: dict[str, str]) -> tuple[list[dict[str, str]], dict[str, Any]]:
    choices = list(criteria.keys())
    criteria_lines = "\n".join(f"- `{k}`: {v}" for k, v in criteria.items())
    schema = {
        "type": "object",
        "properties": {
            "choice": {"type": "string", "enum": choices},
            "probability": {"type": "number"},
            "confidence": {"type": "number"},
            "quote": {"type": "string"},
            "line_hint": {"type": "string"},
            "rationale": {"type": "string"},
        },
        "required": ["choice", "probability", "confidence", "quote", "rationale"],
    }
    sys_msg = (
        "You are a calibrated legal document decision evaluator. Judge ONLY based on the exact "
        "court document page excerpt provided — never guess or assume facts outside the text. "
        "Return strict JSON matching keys: choice, probability, confidence, quote, line_hint, rationale. "
        "Keep `probability` (0.0 to 1.0) well-calibrated: "
        "0.95+ only for explicit verbatim support, ~0.50 when ambiguous/borderline, <0.10 when clearly absent. "
        "`quote` must be a short verbatim excerpt (<= 220 chars) from the text supporting your choice, or empty string if absent."
    )
    user_msg = (
        f"QUESTION: {question}\n\n"
        f"VALID CHOICES:\n{criteria_lines}\n\n"
        f"COURT DOCUMENT EXCERPT:\n{state_text[:10000]}"
    )
    return [{"role": "system", "content": sys_msg}, {"role": "user", "content": user_msg}], schema


def _score_via_openai_chat(
    *,
    model: str,
    state_text: str,
    question: str,
    criteria: dict[str, str],
    base_url: str,
    timeout: float = 45.0,
) -> tuple[dict[str, Any] | None, str | None]:
    """Structured JSON calibrated scorer via local OpenAI-compatible `/v1/chat/completions` (llama.cpp / vLLM)."""
    choices = list(criteria.keys())
    messages, _ = _build_chat_messages(state_text, question, criteria)
    root = base_url.strip().rstrip("/")
    endpoint = f"{root}/chat/completions" if root.endswith("/v1") else f"{root}/v1/chat/completions"
    payload = {
        "model": model,
        "temperature": 0.0,
        "response_format": {"type": "json_object"},
        "messages": messages,
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with get_local_opener().open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            raw = str((((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or "").strip()
            return _parse_chat_decision_json(raw, choices), None
    except Exception as exc:
        return None, str(exc)


def _score_via_ollama_chat(
    *,
    model: str,
    state_text: str,
    question: str,
    criteria: dict[str, str],
    ollama_url: str = DEFAULT_OLLAMA_URL,
    timeout: float = 45.0,
) -> tuple[dict[str, Any] | None, str | None]:
    """Fallback calibrated structured JSON scorer via Ollama `/api/chat`."""
    choices = list(criteria.keys())
    messages, schema = _build_chat_messages(state_text, question, criteria)
    payload = {
        "model": model,
        "stream": False,
        "format": schema,
        "keep_alive": "5m",
        "options": {"temperature": 0.0, "num_ctx": 8192},
        "messages": messages,
    }
    req = urllib.request.Request(
        f"{ollama_url}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with get_local_opener().open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            raw_content = str((data.get("message") or {}).get("content") or "").strip()
            return _parse_chat_decision_json(raw_content, choices), None
    except Exception as exc:
        return None, str(exc)


def _extract_auto_keywords(question: str) -> str:
    stop = {
        "does", "this", "that", "these", "those", "with", "from", "into", "about",
        "have", "has", "had", "were", "was", "are", "is", "the", "and", "for", "not",
        "any", "all", "page", "document", "filing", "order", "show", "mention",
        "state", "contain", "whether", "what", "when", "where", "which", "who",
        "did", "will", "would", "could", "should", "can", "may", "been", "being",
        "she", "her", "him", "his", "they", "them", "their", "you", "your", "clear",
        "really", "very", "just", "also", "like", "saying", "find", "places", "times",
    }
    words = [w.lower() for w in re.findall(r"[A-Za-z0-9-]{3,}", question or "")]
    kept = [w for w in words if w not in stop]
    uniq = list(dict.fromkeys(kept))[:6]
    return " OR ".join(f'"{w}"' if "-" in w else w for w in uniq)


def expand_fuzzy_query(
    question: str,
    *,
    llm_model: str = "",
    llm_url: str = "",
    llm_protocol: str = "ollama_chat",
    max_terms: int = 16,
) -> dict[str, Any]:
    """Expand a colloquial/fuzzy legal question into formal & informal search terms.

    Always runs instant built-in family-law/litigation concept expansion; when a live
    local LLM is provided, also asks it for additional legal phrasing & contradiction cues.
    """
    q = (question or "").strip()
    low = q.lower()
    raw_tokens = [w for w in re.findall(r"[a-z0-9-]{3,}", low)]
    stop = {
        "does", "this", "that", "these", "those", "with", "from", "into", "about",
        "have", "has", "had", "were", "was", "are", "is", "the", "and", "for", "not",
        "any", "all", "page", "document", "filing", "order", "show", "mention",
        "state", "contain", "whether", "what", "when", "where", "which", "who",
        "did", "will", "would", "could", "should", "can", "may", "been", "being",
        "she", "her", "him", "his", "they", "them", "their", "you", "your", "clear",
        "really", "very", "just", "also", "like", "saying", "find", "ever", "there",
    }
    base_terms: list[str] = [t for t in dict.fromkeys(raw_tokens) if t not in stop]
    matched_groups: list[str] = []
    group_buckets: list[list[str]] = []
    for triggers, synonyms in _FUZZY_CONCEPT_GROUPS:
        if any(
            (trig in raw_tokens or any(tok.startswith(trig) for tok in raw_tokens) or (len(trig) >= 4 and trig in low))
            for trig in triggers
        ):
            matched_groups.append(triggers[0])
            group_buckets.append([syn for syn in synonyms if syn not in base_terms])

    # Round-robin across matched concept groups so multi-concept queries ("broke AND knew it") stay balanced
    concept_terms: list[str] = []
    if group_buckets:
        max_len = max(len(b) for b in group_buckets)
        for i in range(max_len):
            for b in group_buckets:
                if i < len(b) and b[i] not in concept_terms:
                    concept_terms.append(b[i])

    llm_terms: list[str] = []
    source = "fuzzy_lexicon" if concept_terms else "keywords"
    if llm_model and llm_url:
        try:
            prompt = (
                "Convert this plain-English question about California family-law court filings into "
                "8 to 12 concise search keywords or 2-word phrases that could appear in formal court "
                "declarations, forms, texts, emails, or clerk notes (include legal synonyms, financial "
                "terms, and contradiction cues — e.g. 'broke' -> indigent, fee waiver, unable to pay, "
                "zero income, unemployed, hardship). Return strict JSON: {\"terms\": [\"...\"]}.\n\n"
                f"QUESTION: {q}"
            )
            opener = get_local_opener()
            if llm_protocol == "openai_chat":
                root = llm_url.rstrip("/")
                ep = f"{root}/chat/completions" if root.endswith("/v1") else f"{root}/v1/chat/completions"
                payload: dict[str, Any] = {
                    "model": llm_model,
                    "temperature": 0.1,
                    "response_format": {"type": "json_object"},
                    "messages": [{"role": "user", "content": prompt}],
                }
            else:
                ep = f"{llm_url.rstrip('/')}/api/chat"
                payload = {
                    "model": llm_model,
                    "stream": False,
                    "format": "json",
                    "keep_alive": "5m",
                    "options": {"temperature": 0.1, "num_ctx": 4096},
                    "messages": [{"role": "user", "content": prompt}],
                }
            req = urllib.request.Request(
                ep,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(req, timeout=18.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                raw_c = (
                    str((((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or "")
                    if llm_protocol == "openai_chat"
                    else str((data.get("message") or {}).get("content") or "")
                )
                raw_c = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_c.strip(), flags=re.DOTALL).strip()
                parsed = json.loads(raw_c)
                for item in parsed.get("terms") or []:
                    clean = re.sub(r"[^a-zA-Z0-9 -]+", "", str(item)).strip().lower()
                    if 2 <= len(clean) <= 32 and clean not in base_terms and clean not in llm_terms:
                        llm_terms.append(clean)
                if llm_terms:
                    source = f"llm:{llm_model}"
        except Exception:
            pass

    combined: list[str] = []
    for bucket in (base_terms[:5], llm_terms[:8], concept_terms[:12]):
        for t in bucket:
            if t not in combined:
                combined.append(t)
            if len(combined) >= max_terms:
                break
        if len(combined) >= max_terms:
            break

    fts_query = " OR ".join(f'"{t}"' if (" " in t or "-" in t) else t for t in combined)
    is_contradiction_query = any(
        w in low for w in ("lie", "lies", "lied", "lying", "lieing", "contradict", "inconsistent", "false", "perjury", "untrue", "story changed", "misrepresent")
    )
    return {
        "terms": combined,
        "base_terms": base_terms[:6],
        "expanded_terms": [t for t in combined if t not in base_terms],
        "matched_concepts": matched_groups,
        "fts_query": fts_query,
        "source": source,
        "is_contradiction_query": is_contradiction_query,
    }


def _synthesize_hits_with_llm(
    *,
    question: str,
    hits: list[dict[str, Any]],
    model: str,
    base_url: str,
    protocol: str = "ollama_chat",
    is_contradiction: bool = False,
    timeout: float = 75.0,
) -> tuple[dict[str, Any] | None, str | None]:
    """Stage-3 deep local LLM synthesis across top scored pages (verbatim quotes + contradictions)."""
    if not hits or not model or not base_url:
        return None, None
    top = hits[:8]
    blocks: list[str] = []
    for idx, h in enumerate(top, 1):
        blocks.append(
            f"[HIT {idx}] Order #{h['order_id']} ({h.get('filed_at') or ''}) · Doc {h['doc_id']} "
            f"\"{h.get('doc_title')}\" [{h.get('category')}] · Page {h['page_number']} · "
            f"Decision score: {h.get('score')}\n"
            + (f"Stamp: {h['stamp_text']}\n" if h.get("stamp_text") else "")
            + (f"Quote: {h['quote']}\n" if h.get("quote") else "")
            + f"Excerpt: {str(h.get('_excerpt') or h.get('snippet') or '')[:1400]}"
        )
    extra_rule = (
        "Pay special attention to conflicting dates, amounts, admissions, or stories across different "
        "filings/pages, and list any concrete factual contradictions strictly supported by the quotes. "
        if is_contradiction
        else ""
    )
    sys_msg = (
        "You are a rigorous legal evidence analyst reviewing converted California court filing pages. "
        "Never invent facts or extrapolate beyond the verbatim excerpts. " + extra_rule +
        "Return strict JSON: {\"summary\": \"2-4 sentence direct answer\", "
        "\"key_findings\": [{\"order_id\": \"...\", \"doc_id\": \"...\", \"page\": 1, \"claim\": \"...\", \"quote\": \"exact short quote\"}], "
        "\"contradictions\": [\"...\"], \"caveats\": \"...\"}."
    )
    user_msg = f"USER QUESTION: {question}\n\nTOP CANDIDATE PAGES:\n\n" + "\n\n".join(blocks)
    opener = get_local_opener()
    if protocol == "openai_chat":
        root = base_url.rstrip("/")
        ep = f"{root}/chat/completions" if root.endswith("/v1") else f"{root}/v1/chat/completions"
        payload: dict[str, Any] = {
            "model": model,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": sys_msg}, {"role": "user", "content": user_msg}],
        }
    else:
        ep = f"{base_url.rstrip('/')}/api/chat"
        payload = {
            "model": model,
            "stream": False,
            "format": "json",
            "keep_alive": "5m",
            "options": {"temperature": 0.0, "num_ctx": 16384},
            "messages": [{"role": "system", "content": sys_msg}, {"role": "user", "content": user_msg}],
        }
    req = urllib.request.Request(
        ep,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            raw_c = (
                str((((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or "")
                if protocol == "openai_chat"
                else str((data.get("message") or {}).get("content") or "")
            )
            raw_c = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_c.strip(), flags=re.DOTALL).strip()
            parsed = json.loads(raw_c)
            if isinstance(parsed, dict):
                parsed["model"] = model
                return parsed, None
            return None, "Unexpected synthesis JSON shape"
    except Exception as exc:
        return None, str(exc)


def stream_decisions_search_documents(
    vault: Any,
    question: str,
    *,
    keyword_query: str = "",
    criteria: dict[str, str] | None = None,
    extra_questions: dict[str, dict[str, Any]] | None = None,
    case_number: str = "",
    order_id: str = "",
    order_status: str = "",
    category: str = "",
    doc_status: str = "",
    model: str = "",
    llm_model: str = "",
    backend: str = "auto",
    base_url: str = "",
    fuzzy_expand: bool = True,
    synthesize: bool = True,
    threshold: float = 0.5,
    uncertain_low: float = 0.35,
    uncertain_high: float = 0.65,
    max_candidates: int = 30,
    include_negative: bool = False,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    cancel_event: Any = None,
):
    """Generator yielding real-time NDJSON/SSE search events across Stages 1, 2, and 3."""
    t0 = time.perf_counter()
    q_text = (question or "").strip()
    if not q_text and not extra_questions:
        yield {"type": "error", "error": "question (or extra_questions) is required"}
        return

    eff_criteria = criteria or {
        "yes": f"The excerpt explicitly or implicitly supports, evidences, or relates to: {q_text}",
        "no": f"The excerpt does NOT support or address: {q_text}",
    }
    is_yes_no = set(k.lower() for k in eff_criteria.keys()) == {"yes", "no"}

    yield {"type": "stage", "stage": "discover", "message": "Discovering local decision models & LLMs..."}
    disc = discover_local_decision_models(ollama_url=ollama_url, base_url=base_url)

    gen_running = [m for m in (disc.get("general_models") or []) if m.get("running") and m.get("base_url")]
    eff_llm = (llm_model or "").strip()
    eff_llm_url = ""
    eff_llm_proto = "ollama_chat"
    if eff_llm:
        hit = next((m for m in gen_running if str(m.get("name") or "").lower() == eff_llm.lower()), None)
        eff_llm_url = str(hit["base_url"]) if hit else (base_url.strip().rstrip("/") or ollama_url)
        eff_llm_proto = str(hit.get("protocol") or ("openai_chat" if ":11434" not in eff_llm_url else "ollama_chat")) if hit else ("openai_chat" if ":11434" not in eff_llm_url else "ollama_chat")
    elif gen_running:
        eff_llm = str(gen_running[0]["name"])
        eff_llm_url = str(gen_running[0]["base_url"])
        eff_llm_proto = str(gen_running[0].get("protocol") or "ollama_chat")

    exp_info: dict[str, Any] = {
        "terms": [],
        "base_terms": [],
        "expanded_terms": [],
        "matched_concepts": [],
        "fts_query": "",
        "source": "explicit_query",
        "is_contradiction_query": False,
    }
    if (keyword_query or "").strip():
        fts_q = keyword_query.strip()
        exp_info["fts_query"] = fts_q
        exp_info["terms"] = [w.strip() for w in re.split(r"\s+OR\s+", fts_q) if w.strip()]
    elif fuzzy_expand and q_text:
        yield {
            "type": "stage",
            "stage": "expand",
            "message": f"Expanding fuzzy concepts via {eff_llm}..." if eff_llm else "Expanding colloquial & legal search concepts...",
        }
        exp_info = expand_fuzzy_query(
            q_text,
            llm_model=eff_llm,
            llm_url=eff_llm_url,
            llm_protocol=eff_llm_proto,
        )
        fts_q = exp_info["fts_query"] or _extract_auto_keywords(q_text)
    else:
        fts_q = _extract_auto_keywords(q_text)
        exp_info["fts_query"] = fts_q

    yield {"type": "expansion", "expansion": exp_info}
    yield {"type": "stage", "stage": "retrieve", "message": "Retrieving candidate pages across SQLite FTS5 index..."}

    lim = max(1, min(200, int(max_candidates)))
    candidates: list[dict[str, Any]] = []
    seen_pages: set[tuple[str, str, str, int]] = set()
    queries_to_run: list[str] = []
    base_q = _extract_auto_keywords(q_text)
    if (keyword_query or "").strip():
        queries_to_run.append(keyword_query.strip())
    else:
        if base_q:
            queries_to_run.append(base_q)
        if fts_q and fts_q != base_q:
            queries_to_run.append(fts_q)

    for q_part in queries_to_run:
        rows = vault.search_document_pages(
            query=q_part,
            case_number=case_number,
            order_id=order_id,
            order_status=order_status,
            category=category,
            doc_status=doc_status,
            limit=lim,
        )
        for r in rows:
            pk = (str(r["order_id"]), str(r["doc_id"]), str(r["category"]), int(r["page_number"]))
            if pk not in seen_pages:
                seen_pages.add(pk)
                candidates.append(r)
            if len(candidates) >= lim:
                break
        if len(candidates) >= lim:
            break

    retrieval_mode = "fuzzy_fts5_union" if (fuzzy_expand and exp_info.get("expanded_terms")) else "fts5_bm25"
    if not candidates and not (keyword_query or "").strip():
        candidates = vault.search_document_pages(
            query="",
            case_number=case_number,
            order_id=order_id,
            order_status=order_status,
            category=category,
            doc_status=doc_status,
            limit=min(50, lim),
        )
        retrieval_mode = "metadata_broad_scan"

    eff_backend = backend
    eff_model = (model or "").strip()
    eff_url = (base_url or "").strip().rstrip("/")
    eff_protocol = "openai_chat" if (eff_url and eff_url != ollama_url.rstrip("/") and ":11434" not in eff_url) else "ollama_chat"
    all_discovered = [*(disc.get("decision_models") or []), *(disc.get("general_models") or [])]
    matched_entry = next(
        (m for m in all_discovered if eff_model and str(m.get("name") or "").lower() == eff_model.lower()),
        None,
    )
    if matched_entry and not eff_url:
        eff_url = str(matched_entry.get("base_url") or "")
        if matched_entry.get("protocol"):
            eff_protocol = str(matched_entry["protocol"])

    if eff_backend == "auto":
        if eff_model:
            if "thx-01" in eff_model.lower() or "thx01" in eff_model.lower():
                eff_backend = "thx01" if disc.get("thx01_installed") else "chat_json"
            elif is_open_weight_decision_model(eff_model) and (eff_url in (disc.get("systemone_endpoints") or []) or disc.get("systemone_supported")):
                eff_backend = "systemone"
            else:
                eff_backend = "chat_json"
        elif disc.get("recommended") and (disc["recommended"].get("running") and disc["recommended"].get("base_url")):
            rec = disc["recommended"]
            eff_model = str(rec["name"])
            eff_url = str(rec.get("base_url") or eff_url)
            eff_backend = str(rec.get("backend") or "chat_json")
            if rec.get("protocol"):
                eff_protocol = str(rec["protocol"])
        else:
            eff_backend = "fts_only"

    if not eff_url and eff_backend in ("systemone", "chat_json"):
        eff_url = disc["systemone_endpoints"][0] if (eff_backend == "systemone" and disc.get("systemone_endpoints")) else ollama_url

    total_indexed = vault.count_indexed_pages()
    yield {
        "type": "candidates",
        "total_candidates": len(candidates),
        "indexed_pages_total": total_indexed,
        "retrieval_mode": retrieval_mode,
        "backend_used": eff_backend,
        "model_used": eff_model or ("doofz/THX-01" if eff_backend == "thx01" else None),
        "llm_analyst_model": eff_llm or None,
    }

    scored_hits: list[dict[str, Any]] = []
    uncertain_hits: list[dict[str, Any]] = []
    scoring_errors: list[str] = []
    strong_count = 0
    cancelled = False

    for idx, cand in enumerate(candidates, 1):
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break
        page_ctx_parts = [
            f"Case: {cand.get('case_number') or 'unknown'} | Order #{cand['order_id']} ({cand.get('order_status') or ''})",
            f"Document: {cand.get('doc_title') or ''} [{cand.get('category')}] (Doc status: {cand.get('doc_status') or ''})",
            f"Filed: {cand.get('filed_at') or ''} | Outcome: {cand.get('outcome_date') or ''} | Page {cand['page_number']}",
        ]
        if cand.get("stamp_text"):
            page_ctx_parts.append(f"Court Stamp: {cand['stamp_text']}")
        checked_lbls = [
            cb.get("label") for cb in (cand.get("checkboxes") or []) if cb.get("checked") and cb.get("label")
        ]
        if checked_lbls:
            page_ctx_parts.append("Checked Form Boxes: " + " ; ".join(checked_lbls[:15]))
        raw_page_txt = str(cand.get("text") or "")
        page_ctx_parts.append("\n" + raw_page_txt)
        state_text = "\n".join(page_ctx_parts)

        low_pg = raw_page_txt.lower()
        matched_terms = [t for t in (exp_info.get("terms") or []) if t.lower() in low_pg][:8]

        base_hit: dict[str, Any] = {
            "order_id": cand["order_id"],
            "product_id": cand.get("product_id") or "",
            "doc_id": cand["doc_id"],
            "category": cand["category"],
            "case_number": cand.get("case_number") or "",
            "order_status": cand.get("order_status") or "",
            "doc_status": cand.get("doc_status") or "",
            "doc_title": cand.get("doc_title") or "",
            "filed_at": cand.get("filed_at") or "",
            "outcome_date": cand.get("outcome_date") or "",
            "page_number": cand["page_number"],
            "is_pleading_layout": bool(cand.get("is_pleading_layout")),
            "stamp_text": cand.get("stamp_text") or "",
            "checked_boxes": checked_lbls[:10],
            "matched_terms": matched_terms,
            "snippet": cand.get("snippet") or raw_page_txt[:340],
            "pdf_path": cand.get("local_path") or "",
            "markdown_path": cand.get("markdown_path") or "",
            "rendered_png_path": cand.get("rendered_png_path") or "",
            "bm25_rank": cand.get("bm25_rank"),
        }

        emit_hit = False
        if eff_backend == "fts_only" or (eff_backend != "thx01" and not eff_model):
            base_hit["decision"] = "candidate_unscored"
            base_hit["score"] = None
            scored_hits.append(base_hit)
            emit_hit = True
        elif eff_backend == "systemone":
            q_map = dict(extra_questions or {})
            if q_text and "primary" not in q_map:
                q_map["primary"] = {"type": "choice", "instructions": q_text, "criteria": eff_criteria}
            ans, err = _score_via_systemone(model=eff_model, state_text=state_text, questions=q_map, base_url=eff_url, ollama_url=ollama_url)
            if err or ans is None:
                scoring_errors.append(f"doc {cand['doc_id']} p.{cand['page_number']}: {err}")
                base_hit["decision"] = "scoring_error"
                scored_hits.append(base_hit)
                emit_hit = True
            else:
                primary = ans.get("primary") or next(iter(ans.values()), {})
                probs = primary.get("probabilities") or {}
                choice = str(primary.get("choice") or "")
                p_yes = float(probs.get("yes", probs.get("Yes", probs.get(choice, 0.5))))
                conf = float(primary.get("confidence", 0.0))
                base_hit["choice"] = choice
                base_hit["probabilities"] = probs
                base_hit["score"] = round(p_yes, 4)
                base_hit["confidence"] = round(conf, 4)
                if primary.get("excerpt") or primary.get("quote"):
                    base_hit["quote"] = str(primary.get("excerpt") or primary.get("quote") or "")[:260]
                if len(ans) > 1:
                    base_hit["answers"] = ans
                if is_yes_no:
                    if uncertain_low <= p_yes <= uncertain_high:
                        base_hit["decision"] = "uncertain"
                        uncertain_hits.append(base_hit)
                    elif p_yes >= threshold:
                        base_hit["decision"] = "yes"
                        strong_count += 1
                    else:
                        base_hit["decision"] = "no"
                    if include_negative or base_hit["decision"] in ("yes", "uncertain"):
                        scored_hits.append(base_hit)
                        emit_hit = True
                else:
                    base_hit["decision"] = choice
                    scored_hits.append(base_hit)
                    emit_hit = True
        elif eff_backend == "thx01":
            ans, err = _score_via_thx01(state_text=state_text, question=q_text, criteria=eff_criteria)
            if err or ans is None:
                scoring_errors.append(f"doc {cand['doc_id']} p.{cand['page_number']}: {err}")
                base_hit["decision"] = "scoring_error"
                scored_hits.append(base_hit)
                emit_hit = True
            else:
                probs = ans.get("probabilities") or {}
                choice = ans["choice"]
                p_yes = float(probs.get("yes", probs.get("Yes", ans["probability"] if choice.lower() == "yes" else 1.0 - ans["probability"]))) if is_yes_no else float(ans["probability"])
                base_hit["choice"] = choice
                base_hit["probabilities"] = probs
                base_hit["score"] = round(p_yes, 4)
                base_hit["confidence"] = ans["confidence"]
                base_hit["quote"] = ans.get("quote") or ""
                base_hit["rationale"] = ans.get("rationale") or ""
                if is_yes_no:
                    if uncertain_low <= p_yes <= uncertain_high:
                        base_hit["decision"] = "uncertain"
                        uncertain_hits.append(base_hit)
                    elif p_yes >= threshold:
                        base_hit["decision"] = "yes"
                        strong_count += 1
                    else:
                        base_hit["decision"] = "no"
                    if include_negative or base_hit["decision"] in ("yes", "uncertain"):
                        scored_hits.append(base_hit)
                        emit_hit = True
                else:
                    base_hit["decision"] = choice
                    scored_hits.append(base_hit)
                    emit_hit = True
        else:
            if eff_protocol == "openai_chat" and eff_url:
                ans, err = _score_via_openai_chat(model=eff_model, state_text=state_text, question=q_text, criteria=eff_criteria, base_url=eff_url)
            else:
                ans, err = _score_via_ollama_chat(model=eff_model, state_text=state_text, question=q_text, criteria=eff_criteria, ollama_url=eff_url or ollama_url)
            if err or ans is None:
                scoring_errors.append(f"doc {cand['doc_id']} p.{cand['page_number']}: {err}")
                base_hit["decision"] = "scoring_error"
                scored_hits.append(base_hit)
                emit_hit = True
            else:
                probs = ans.get("probabilities") or {}
                choice = ans["choice"]
                p_yes = float(probs.get("yes", probs.get("Yes", ans["probability"] if choice.lower() == "yes" else 1.0 - ans["probability"]))) if is_yes_no else float(ans["probability"])
                base_hit["choice"] = choice
                base_hit["probabilities"] = probs
                base_hit["score"] = round(p_yes, 4)
                base_hit["confidence"] = ans["confidence"]
                base_hit["quote"] = ans.get("quote") or ""
                base_hit["line_hint"] = ans.get("line_hint") or ""
                base_hit["rationale"] = ans.get("rationale") or ""
                if is_yes_no:
                    if uncertain_low <= p_yes <= uncertain_high:
                        base_hit["decision"] = "uncertain"
                        uncertain_hits.append(base_hit)
                    elif p_yes >= threshold:
                        base_hit["decision"] = "yes"
                        strong_count += 1
                    else:
                        base_hit["decision"] = "no"
                    if include_negative or base_hit["decision"] in ("yes", "uncertain"):
                        scored_hits.append(base_hit)
                        emit_hit = True
                else:
                    base_hit["decision"] = choice
                    scored_hits.append(base_hit)
                    emit_hit = True

        if emit_hit:
            base_hit["_excerpt"] = raw_page_txt[:1500]
            pub = {k: v for k, v in base_hit.items() if k != "_excerpt"}
            yield {"type": "hit", "hit": pub, "evaluated": idx, "total": len(candidates)}

        if eff_backend != "fts_only" or idx % 5 == 0 or idx == len(candidates):
            yield {
                "type": "progress",
                "evaluated": idx,
                "total": len(candidates),
                "matches": len(scored_hits),
                "strong": strong_count,
                "uncertain": len(uncertain_hits),
                "current_doc": f"{cand.get('doc_title') or ''} p.{cand['page_number']}",
            }

    if eff_backend != "fts_only":
        scored_hits.sort(key=lambda h: (h.get("score") is not None, h.get("score") or 0.0), reverse=True)

    synthesis: dict[str, Any] | None = None
    if synthesize and not cancelled and eff_llm and eff_llm_url and scored_hits:
        top_for_llm = [h for h in scored_hits if h.get("decision") in ("yes", "uncertain", "candidate_unscored") or (h.get("score") or 0) >= 0.35][:8]
        if top_for_llm:
            yield {
                "type": "stage",
                "stage": "synthesize",
                "message": f"Deep analysis & cross-document synthesis via {eff_llm} ({len(top_for_llm)} top pages)...",
            }
            syn, syn_err = _synthesize_hits_with_llm(
                question=q_text,
                hits=top_for_llm,
                model=eff_llm,
                base_url=eff_llm_url,
                protocol=eff_llm_proto,
                is_contradiction=bool(exp_info.get("is_contradiction_query")),
            )
            if syn:
                synthesis = syn
                yield {"type": "synthesis", "synthesis": syn}
            elif syn_err:
                scoring_errors.append(f"synthesis: {syn_err}")

    clean_hits = [{k: v for k, v in h.items() if k != "_excerpt"} for h in scored_hits]
    yield {
        "type": "done",
        "cancelled": cancelled,
        "result": {
            "question": q_text,
            "fts_query_used": fts_q,
            "expansion": exp_info,
            "retrieval_mode": retrieval_mode,
            "backend_used": eff_backend,
            "model_used": (eff_model or ("doofz/THX-01" if eff_backend == "thx01" else None)),
            "llm_analyst_model": eff_llm or None,
            "endpoint_used": eff_url or None,
            "threshold": threshold,
            "uncertain_band": [uncertain_low, uncertain_high],
            "candidates_evaluated": len(candidates),
            "matches_returned": len(clean_hits),
            "uncertain_count": len(uncertain_hits),
            "indexed_pages_total": total_indexed,
            "synthesis": synthesis,
            "hits": clean_hits,
            "scoring_errors": scoring_errors[:10],
            "local_models": disc,
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
        },
    }


def decisions_search_documents(
    vault: Any,
    question: str,
    *,
    keyword_query: str = "",
    criteria: dict[str, str] | None = None,
    extra_questions: dict[str, dict[str, Any]] | None = None,
    case_number: str = "",
    order_id: str = "",
    order_status: str = "",
    category: str = "",
    doc_status: str = "",
    model: str = "",
    llm_model: str = "",
    backend: str = "auto",  # "auto" | "systemone" | "thx01" | "chat_json" | "fts_only"
    base_url: str = "",
    fuzzy_expand: bool = True,
    synthesize: bool = True,
    threshold: float = 0.5,
    uncertain_low: float = 0.35,
    uncertain_high: float = 0.65,
    max_candidates: int = 25,
    include_negative: bool = False,
    ollama_url: str = DEFAULT_OLLAMA_URL,
) -> dict[str, Any]:
    """Run 100% local calibrated Decisions-style fuzzy search over indexed court filing pages."""
    q_text = (question or "").strip()
    if not q_text and not extra_questions:
        raise ValueError("question (or extra_questions) is required")
    final_res: dict[str, Any] | None = None
    for ev in stream_decisions_search_documents(
        vault,
        q_text,
        keyword_query=keyword_query,
        criteria=criteria,
        extra_questions=extra_questions,
        case_number=case_number,
        order_id=order_id,
        order_status=order_status,
        category=category,
        doc_status=doc_status,
        model=model,
        llm_model=llm_model,
        backend=backend,
        base_url=base_url,
        fuzzy_expand=fuzzy_expand,
        synthesize=synthesize,
        threshold=threshold,
        uncertain_low=uncertain_low,
        uncertain_high=uncertain_high,
        max_candidates=max_candidates,
        include_negative=include_negative,
        ollama_url=ollama_url,
    ):
        if ev.get("type") == "done":
            final_res = ev.get("result")
        elif ev.get("type") == "error":
            raise ValueError(str(ev.get("error") or "decisions search failed"))
    assert final_res is not None
    return final_res
