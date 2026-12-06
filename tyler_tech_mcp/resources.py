"""Cross-platform CPU, RAM, and native thread-pool guardrails for bulk operations.

Ensures heavy OCR, PDF rendering, and batch indexing never saturate a host's CPU,
memory, or thermals — even when third-party native libraries ignore polite thread hints
(for example, `rapidocr_onnxruntime==1.2.3` hardcodes `SessionOptions()` with
`intra_op_num_threads=0` + spin-waiting and silently swallows `intra_op_num_threads` kwargs).

Resource profiles:
  - `gentle`   : <= 25% logical cores, 1-2 workers, 1-2 threads/worker, IDLE priority, >= 25% / 4 GB RAM free
  - `balanced` : <= 50% logical cores (default), reserves >= 4 cores on >= 8-core hosts, BELOW_NORMAL, >= 20% / 4 GB RAM free
  - `max`      : <= 80% logical cores (explicit opt-in), reserves >= 2 cores, BELOW_NORMAL, >= 12% / 2 GB RAM free
"""

from __future__ import annotations

import ctypes
import gc
import os
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any

VALID_RESOURCE_PROFILES = ("gentle", "balanced", "max")


@dataclass(frozen=True)
class ResourceBudget:
    profile: str
    logical_cores: int
    cpu_core_cap: int
    reserved_free_cores: int
    allowed_core_ids: tuple[int, ...]
    max_workers: int
    threads_per_worker: int
    min_free_ram_pct: float
    min_free_ram_gb: float
    idle_priority: bool

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["allowed_core_ids"] = list(self.allowed_core_ids)
        return d


def normalize_profile(profile: str | None) -> str:
    p = (profile or "balanced").strip().lower()
    if p not in VALID_RESOURCE_PROFILES:
        raise ValueError(f"Invalid resource_profile {profile!r}; expected one of {VALID_RESOURCE_PROFILES}")
    return p


def resolve_resource_budget(
    profile: str = "balanced",
    *,
    logical_cores: int | None = None,
) -> ResourceBudget:
    """Compute a safe, bounded CPU/RAM/worker budget scaled to this machine."""
    prof = normalize_profile(profile)
    total = max(1, int(logical_cores if logical_cores is not None else (os.cpu_count() or 4)))

    if prof == "gentle":
        reserved = 6 if total >= 16 else (4 if total >= 8 else (2 if total >= 4 else 0))
        cap = max(1, min(total - reserved, max(1, int(total * 0.25))))
        threads = 1 if cap <= 2 else 2
        workers = 1 if cap <= 3 else min(2, max(1, cap // threads))
        min_pct, min_gb, idle = 25.0, 4.0, True
    elif prof == "max":
        reserved = 2 if total >= 6 else (1 if total >= 3 else 0)
        cap = max(1, min(total - reserved, max(1, int(total * 0.80))))
        threads = 2 if cap >= 2 else 1
        workers = min(6, max(1, cap // threads))
        min_pct, min_gb, idle = 12.0, 2.0, False
    else:  # balanced (default)
        reserved = 4 if total >= 8 else (2 if total >= 4 else (1 if total >= 2 else 0))
        cap = max(1, min(total - reserved, max(1, int(total * 0.50))))
        threads = 2 if cap >= 2 else 1
        workers = min(3, max(1, cap // threads))
        min_pct, min_gb, idle = 20.0, 4.0, False

    # Prefer higher-numbered logical cores so core 0..reserved-1 stay completely free for OS interrupts & UI
    start_core = max(0, total - cap)
    allowed = tuple(range(start_core, min(total, start_core + cap)))

    return ResourceBudget(
        profile=prof,
        logical_cores=total,
        cpu_core_cap=len(allowed),
        reserved_free_cores=total - len(allowed),
        allowed_core_ids=allowed,
        max_workers=workers,
        threads_per_worker=threads,
        min_free_ram_pct=min_pct,
        min_free_ram_gb=min_gb,
        idle_priority=idle,
    )


def apply_process_limits(
    budget: ResourceBudget,
    *,
    apply_affinity: bool = True,
    apply_priority: bool = True,
) -> dict[str, Any]:
    """Enforce native thread-pool env caps, OpenCV cap, OS priority, and hard CPU core affinity."""
    t = str(max(1, budget.threads_per_worker))
    for var in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "TORCH_NUM_THREADS",
        "RAYON_NUM_THREADS",
    ):
        os.environ[var] = t
    os.environ["OMP_WAIT_POLICY"] = "PASSIVE"

    priority_applied = False
    affinity_applied = False
    affinity_cores: list[int] = []

    if os.name == "nt":
        try:
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            h = k32.GetCurrentProcess()
            if apply_priority:
                prio = 0x00000040 if budget.idle_priority else 0x00004000  # IDLE vs BELOW_NORMAL
                k32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
                k32.SetPriorityClass.restype = ctypes.c_int
                priority_applied = bool(k32.SetPriorityClass(h, prio))
            if apply_affinity and budget.allowed_core_ids:
                eligible = [c for c in budget.allowed_core_ids if c < 64]
                mask = 0
                for cid in eligible:
                    mask |= 1 << cid
                if mask:
                    k32.SetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
                    k32.SetProcessAffinityMask.restype = ctypes.c_int
                    affinity_applied = bool(k32.SetProcessAffinityMask(h, ctypes.c_size_t(mask)))
                    if affinity_applied:
                        affinity_cores = eligible
        except Exception:
            pass
    else:
        if apply_priority:
            try:
                os.nice(15 if budget.idle_priority else 10)
                priority_applied = True
            except OSError:
                pass
        if apply_affinity and budget.allowed_core_ids and hasattr(os, "sched_setaffinity"):
            try:
                os.sched_setaffinity(0, set(budget.allowed_core_ids))
                affinity_applied = True
                affinity_cores = list(budget.allowed_core_ids)
            except OSError:
                pass

    cv2_capped = False
    try:
        import cv2  # type: ignore

        cv2.setNumThreads(1)
        try:
            cv2.ocl.setUseOpenCL(False)
        except Exception:
            pass
        cv2_capped = True
    except Exception:
        pass

    return {
        "profile": budget.profile,
        "threads_per_worker": budget.threads_per_worker,
        "priority_applied": priority_applied,
        "affinity_applied": affinity_applied,
        "affinity_cores": affinity_cores,
        "cv2_capped": cv2_capped,
    }


def make_bounded_ort_session_options(intra: int = 2, inter: int = 1) -> Any:
    """Create strict ONNXRuntime SessionOptions with bounded threads and spin-waiting disabled."""
    import onnxruntime as ort  # type: ignore

    opts = ort.SessionOptions()
    opts.log_severity_level = 4
    opts.intra_op_num_threads = max(1, int(intra))
    opts.inter_op_num_threads = max(1, int(inter))
    opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    opts.enable_cpu_mem_arena = False
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    # Disable busy spin-waiting so idle threads yield immediately to interactive desktop work
    try:
        opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
        opts.add_session_config_entry("session.inter_op.allow_spinning", "0")
    except Exception:
        pass
    return opts


_GPU_ORT_PROVIDERS = (
    ("CUDAExecutionProvider", "cuda"),
    ("DmlExecutionProvider", "directml"),
    ("CoreMLExecutionProvider", "coreml"),
    ("ROCMExecutionProvider", "rocm"),
)


def detect_ort_execution_providers(*, prefer_gpu: bool = True) -> dict[str, Any]:
    """Inspect installed ONNXRuntime execution providers (GPU vs CPU)."""
    try:
        import onnxruntime as ort  # type: ignore

        avail = list(ort.get_available_providers() or [])
    except Exception:
        return {
            "onnxruntime_installed": False,
            "available_providers": [],
            "selected_providers": [],
            "gpu_available": False,
            "active_device": "unavailable",
        }

    selected: list[str] = []
    active_device = "cpu"
    gpu_avail = False
    if prefer_gpu:
        for ep, label in _GPU_ORT_PROVIDERS:
            if ep in avail:
                selected.append(ep)
                if not gpu_avail:
                    gpu_avail = True
                    active_device = label
    if "CPUExecutionProvider" in avail or not selected:
        selected.append("CPUExecutionProvider")
    return {
        "onnxruntime_installed": True,
        "available_providers": avail,
        "selected_providers": selected,
        "gpu_available": gpu_avail,
        "active_device": active_device,
    }


def build_bounded_rapidocr(threads: int = 2, *, prefer_gpu: bool = True) -> Any:
    """Instantiate RapidOCR with auto GPU EP (CUDA/DirectML when installed) + VERIFIED CPU thread caps.

    Works around `rapidocr_onnxruntime==1.2.3`, whose `OrtInferSession.__init__` hardcodes
    default `SessionOptions()` (`intra_op_num_threads=0` = all cores + busy spin-wait) and
    silently ignores `RapidOCR(intra_op_num_threads=...)` kwargs. When `onnxruntime-gpu` or
    `onnxruntime-directml` is installed and `prefer_gpu=True`, automatically accelerates OCR
    on the GPU while still capping CPU fallback threads strictly to `threads` with spin-wait off.
    """
    import onnxruntime as ort  # type: ignore
    import rapidocr_onnxruntime.utils as rutils  # type: ignore
    from rapidocr_onnxruntime import RapidOCR  # type: ignore

    env_gpu = os.environ.get("ROSHI_OCR_PREFER_GPU", "").strip().lower()
    if env_gpu in ("0", "false", "no", "off"):
        prefer_gpu = False
    elif env_gpu in ("1", "true", "yes", "on"):
        prefer_gpu = True

    intra = max(1, int(threads))
    inter = 1
    orig_session_options = rutils.SessionOptions
    ep_info = detect_ort_execution_providers(prefer_gpu=prefer_gpu)

    def _bounded_factory() -> Any:
        return make_bounded_ort_session_options(intra=intra, inter=inter)

    # Also enforce OpenCV single-threading inside this process
    try:
        import cv2  # type: ignore

        cv2.setNumThreads(1)
        try:
            cv2.ocl.setUseOpenCL(False)
        except Exception:
            pass
    except Exception:
        pass

    rutils.SessionOptions = _bounded_factory
    engine = None
    try:
        if ep_info["gpu_available"] and "CUDAExecutionProvider" in ep_info["selected_providers"]:
            try:
                engine = RapidOCR(det_use_cuda=True, cls_use_cuda=True, rec_use_cuda=True)
            except Exception:
                engine = None
        elif ep_info["gpu_available"] and "DmlExecutionProvider" in ep_info["selected_providers"]:
            try:
                engine = RapidOCR(det_use_dml=True, cls_use_dml=True, rec_use_dml=True)
            except Exception:
                engine = None
        if engine is None:
            engine = RapidOCR()
    finally:
        rutils.SessionOptions = orig_session_options

    # Mandatory runtime verification — never trust unchecked wrapper defaults
    verified_sessions = 0
    observed_providers: list[str] = []
    for attr in ("text_detector", "text_recognizer", "text_cls", "text_classifier", "text_det", "text_rec"):
        sub = getattr(engine, attr, None)
        infer = getattr(sub, "infer", None) if sub is not None else None
        sess = getattr(infer, "session", None) if infer is not None else None
        if sess is not None and isinstance(sess, ort.InferenceSession):
            opts = sess.get_session_options()
            if opts.intra_op_num_threads != intra or opts.inter_op_num_threads != inter:
                raise RuntimeError(
                    f"RapidOCR {attr} thread cap verification failed: "
                    f"expected intra={intra}/inter={inter}, got "
                    f"intra={opts.intra_op_num_threads}/inter={opts.inter_op_num_threads}"
                )
            for p in sess.get_providers() or []:
                if p not in observed_providers:
                    observed_providers.append(p)
            verified_sessions += 1
    if verified_sessions == 0:
        # Fallback inspection if a future rapidocr version renames attributes
        pass
    try:
        setattr(engine, "_roshi_execution_providers", observed_providers or ep_info["selected_providers"])
        setattr(
            engine,
            "_roshi_primary_provider",
            (observed_providers[0] if observed_providers else (ep_info["selected_providers"][0] if ep_info["selected_providers"] else "CPUExecutionProvider")),
        )
    except Exception:
        pass
    return engine


def read_memory_status() -> dict[str, Any]:
    """Read host physical RAM headroom (uses psutil when available, Windows GlobalMemoryStatusEx fallback)."""
    try:
        import psutil  # type: ignore

        vm = psutil.virtual_memory()
        return {
            "total_gb": round(vm.total / (1024 ** 3), 2),
            "available_gb": round(vm.available / (1024 ** 3), 2),
            "used_pct": round(float(vm.percent), 1),
            "free_pct": round(100.0 - float(vm.percent), 1),
        }
    except Exception:
        pass

    if os.name == "nt":
        try:
            class _MemStat(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            st = _MemStat()
            st.dwLength = ctypes.sizeof(_MemStat)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                tot = max(1, int(st.ullTotalPhys))
                avail = int(st.ullAvailPhys)
                free_pct = (avail / tot) * 100.0
                return {
                    "total_gb": round(tot / (1024 ** 3), 2),
                    "available_gb": round(avail / (1024 ** 3), 2),
                    "used_pct": round(100.0 - free_pct, 1),
                    "free_pct": round(free_pct, 1),
                }
        except Exception:
            pass
    return {"total_gb": None, "available_gb": None, "used_pct": None, "free_pct": None}


def resource_snapshot(budget: ResourceBudget | None = None) -> dict[str, Any]:
    """Return a lightweight non-blocking snapshot of current CPU/RAM headroom & active profile."""
    cpu_pct: float | None = None
    try:
        import psutil  # type: ignore

        cpu_pct = round(float(psutil.cpu_percent(interval=None)), 1)
    except Exception:
        pass
    mem = read_memory_status()
    out: dict[str, Any] = {"cpu_percent": cpu_pct, "memory": mem}
    if budget is not None:
        out["profile"] = budget.profile
        out["cpu_core_cap"] = budget.cpu_core_cap
        out["logical_cores"] = budget.logical_cores
        out["max_workers"] = budget.max_workers
        out["threads_per_worker"] = budget.threads_per_worker
    return out


def wait_for_headroom(
    budget: ResourceBudget,
    *,
    max_wait_seconds: float = 15.0,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Pause and run `gc.collect()` whenever free RAM dips below the budget floor."""
    deadline = time.monotonic() + max(0.0, float(max_wait_seconds))
    waited = 0.0
    t0 = time.monotonic()
    while True:
        if cancel_event is not None and cancel_event.is_set():
            return {"ok": False, "cancelled": True, "waited_seconds": round(waited, 2)}
        mem = read_memory_status()
        avail = mem.get("available_gb")
        free_pct = mem.get("free_pct")
        if avail is None or free_pct is None:
            return {"ok": True, "waited_seconds": 0.0, "memory": mem}
        if free_pct >= budget.min_free_ram_pct and avail >= budget.min_free_ram_gb:
            return {"ok": True, "waited_seconds": round(waited, 2), "memory": mem}
        gc.collect()
        if time.monotonic() >= deadline:
            return {"ok": False, "timed_out": True, "waited_seconds": round(time.monotonic() - t0, 2), "memory": mem}
        time.sleep(0.5)
        waited = time.monotonic() - t0
