"""Pure-stdlib, Zero-PII delta probing, Emissary cadence registration, and Antigravity
conversation auto-star helpers for Roshi's Tyler Tech MCP.

Design invariants:
- Strictly read-only: never submits, saves, modifies, or deletes any court filing or envelope.
- Computes deterministic SHA-256 hashes over lightweight envelope summary tuples (`envelope_id`,
  `status`, `updated_at`, `case_number`, `doc_count`, `notification_count`, `filing_count`,
  `is_copy_enabled`, `details_hash`, `reject_digest`) so unchanged envelopes skip expensive
  `POST /api/envelope/details` fetches and file-stamped PDF downloads.
- Persists snapshots atomically (`*.tmp` + `os.replace`, `0600` on POSIX) outside source repos.
- Optionally registers adaptive burst channels with `roshi-emissary-mcp`
  (`https://roshi.emissary.local/api/v1/cadence/channel`) and optionally stars the owning
  Antigravity conversation (`ConversationService/UpdateConversation`). Both degrade gracefully
  when offline or running outside Antigravity.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any, Callable

from .roshi_ecosystem import register_emissary_cadence_channel

SERVICE_ID = "roshi-tyler-tech-mcp"
SERVICE_CHANNEL = "tylertech"
SERVICE_LABEL = "Tyler Tech"
CLI_MODULE = "tyler_tech_mcp.cli"

DEFAULT_COURT_BASELINE_SECONDS: int = 1800
DEFAULT_COURT_BURST_OFFSETS: list[int] = [300, 600, 900, 1800, 3600]
DEFAULT_MIN_DELAY_SECONDS: int = 60
DEFAULT_PROBE_TIMEOUT_SECONDS: int = 90


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def read_json_file(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def atomic_write_json(
    path: Path,
    data: Any,
    *,
    indent: int = 2,
    ensure_ascii: bool = False,
    mode: int = 0o600,
) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=indent, ensure_ascii=ensure_ascii) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    if os.name != "nt":
        try:
            os.chmod(path, mode)
        except OSError:
            pass
    return path


def _safe_slug(val: str, fallback: str = "default") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (val or "").strip()).strip("_")
    return cleaned or fallback


def default_delta_snapshot_path(config_dir: Path | str, account: str = "default", portal: str = "") -> Path:
    acct = _safe_slug(account, "default")
    if portal:
        return Path(config_dir).expanduser() / f"delta_snapshots_{acct}_{_safe_slug(portal)}.json"
    return Path(config_dir).expanduser() / f"delta_snapshots_{acct}.json"


def load_delta_snapshots(path: Path | str) -> dict[str, dict[str, Any]]:
    p = Path(path)
    if not p.is_file():
        return {}
    try:
        raw = read_json_file(p)
        if isinstance(raw, dict) and isinstance(raw.get("items"), dict):
            return {str(k): dict(v) for k, v in raw["items"].items() if isinstance(v, dict)}
        if isinstance(raw, dict):
            return {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}
    except Exception:
        pass
    return {}


def save_delta_snapshots(
    path: Path | str,
    snapshots: dict[str, dict[str, Any]],
    *,
    account: str = "",
    portal: str = "",
) -> Path:
    payload = {
        "version": 1,
        "updated_at": now_iso(),
        "account": account,
        "portal": portal,
        "items": snapshots,
    }
    return atomic_write_json(Path(path), payload, indent=2, ensure_ascii=False, mode=0o600)


def normalize_scalar(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    return re.sub(r"\s+", " ", str(value)).strip()


def extract_count(
    mapping: dict[str, Any],
    keys: tuple[str, ...],
    raw_keys: tuple[str, ...] = (),
    *,
    default: int = 0,
) -> int:
    sources: list[tuple[dict[str, Any], tuple[str, ...]]] = [(mapping, keys)]
    raw_obj = mapping.get("raw")
    if isinstance(raw_obj, dict) and raw_keys:
        sources.append((raw_obj, raw_keys))
    for src, candidates in sources:
        for k in candidates:
            if k not in src or src[k] is None or src[k] == "":
                continue
            val = src[k]
            if isinstance(val, (list, tuple, set)):
                return len(val)
            if isinstance(val, bool):
                return 1 if val else 0
            try:
                return max(0, int(val))
            except (TypeError, ValueError):
                continue
    return max(0, int(default))


def build_envelope_summary_tuple(envelope: dict[str, Any]) -> tuple[str, ...]:
    """Extract the lightweight Tyler Tech envelope summary tuple for SHA-256 delta hashing."""
    eid = normalize_scalar(envelope.get("envelope_id"))
    status = normalize_scalar(envelope.get("status"))
    filings = envelope.get("filings") if isinstance(envelope.get("filings"), list) else []
    latest_filing_ts = ""
    filing_docs = 0
    for f in filings:
        if not isinstance(f, dict):
            continue
        docs = f.get("documents")
        if isinstance(docs, list):
            filing_docs += len(docs)
        ts = normalize_scalar(f.get("review_date") or f.get("submitted_date"))
        if ts and ts > latest_filing_ts:
            latest_filing_ts = ts
    updated_at = normalize_scalar(
        latest_filing_ts
        or envelope.get("submission_date")
        or envelope.get("created_at")
    )
    case_number = normalize_scalar(envelope.get("case_number"))
    doc_count = extract_count(
        envelope,
        ("doc_count", "document_count"),
        ("documentCount", "documentsCount"),
        default=filing_docs,
    )
    notification_count = extract_count(
        envelope,
        ("notification_count", "eserve_count", "service_recipients"),
        ("notificationCount", "serviceRecipientCount"),
        default=0,
    )
    filing_count = extract_count(envelope, ("filing_count",), default=len(filings))
    details_hash = normalize_scalar(envelope.get("details_hash"))
    is_copy_enabled = bool(envelope.get("is_copy_enabled"))
    reject_reason = normalize_scalar(envelope.get("reject_reason"))
    reject_digest = hashlib.sha256(reject_reason.encode("utf-8", errors="ignore")).hexdigest()[:12] if reject_reason else ""
    return (
        eid,
        status,
        updated_at,
        case_number,
        str(doc_count),
        str(notification_count),
        str(filing_count),
        normalize_scalar(is_copy_enabled),
        details_hash,
        reject_digest,
    )


def compute_item_delta_hash(summary: tuple[Any, ...] | list[Any] | dict[str, Any]) -> str:
    """Compute a stable 16-hex SHA-256 digest over a normalized summary tuple or dict."""
    if isinstance(summary, dict):
        canonical = json.dumps(
            {str(k): normalize_scalar(v) for k, v in sorted(summary.items())},
            sort_keys=True,
            separators=(",", ":"),
        )
    else:
        canonical = json.dumps([normalize_scalar(x) for x in summary], separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8", errors="ignore")).hexdigest()[:16]


def diff_delta_snapshots(
    prev_snapshots: dict[str, dict[str, Any]],
    current_items: list[dict[str, Any]],
    *,
    key_fn: Callable[[dict[str, Any]], str],
    hash_fn: Callable[[dict[str, Any]], str],
    status_fn: Callable[[dict[str, Any]], str] = lambda x: normalize_scalar(x.get("status")),
    updated_at_fn: Callable[[dict[str, Any]], str] = lambda x: "",
    force_all: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, Any]]:
    """Diff current lightweight list items against persisted SHA-256 delta snapshots.

    Unchanged items are placed in `skipped_items` so callers avoid expensive detail fetches
    and document downloads. Prior entries for IDs absent from a partial page remain cached.
    """
    next_snapshots: dict[str, dict[str, Any]] = {
        str(k): dict(v) for k, v in (prev_snapshots or {}).items() if isinstance(v, dict)
    }
    changed_items: list[dict[str, Any]] = []
    skipped_items: list[dict[str, Any]] = []
    checked_ids: list[str] = []
    seen_ts = now_iso()

    for item in current_items:
        item_id = normalize_scalar(key_fn(item))
        if not item_id:
            continue
        checked_ids.append(item_id)
        item_hash = hash_fn(item)
        status_now = status_fn(item)
        updated_now = updated_at_fn(item)
        prev = prev_snapshots.get(item_id) if isinstance(prev_snapshots, dict) else None
        prev_hash = str((prev or {}).get("hash") or "")
        prev_status = str((prev or {}).get("status") or "")

        next_snapshots[item_id] = {
            "hash": item_hash,
            "status": status_now,
            "updated_at": updated_now,
            "seen_at": seen_ts,
        }

        if not force_all and prev_hash and prev_hash == item_hash:
            skipped_items.append(dict(item))
            continue

        reason = "forced" if (force_all and prev_hash == item_hash) else ("new" if not prev_hash else "changed")
        copy = dict(item)
        copy["_delta_id"] = item_id
        copy["_delta_hash"] = item_hash
        copy["_delta_reason"] = reason
        copy["_previous_status"] = prev_status
        changed_items.append(copy)

    meta = {
        "checked_ids": checked_ids,
        "changed_ids": [str(x["_delta_id"]) for x in changed_items],
        "skipped_ids": [normalize_scalar(key_fn(x)) for x in skipped_items],
        "full_sweep": bool(force_all),
    }
    return changed_items, skipped_items, next_snapshots, meta


def rollback_failed_snapshot_ids(
    prev_snapshots: dict[str, dict[str, Any]],
    next_snapshots: dict[str, dict[str, Any]],
    failed_ids: list[str],
) -> dict[str, dict[str, Any]]:
    """Restore prior snapshot hashes for items whose follow-up fetch failed so next tick retries."""
    out = dict(next_snapshots)
    for fid in failed_ids:
        if fid in prev_snapshots:
            out[fid] = dict(prev_snapshots[fid])
        else:
            out.pop(fid, None)
    return out


def build_default_probe_command(*, account: str = "", portal: str = "", case_number: str = "") -> list[str]:
    cmd = [sys.executable, "-m", CLI_MODULE, "watch", "probe"]
    if account:
        cmd.extend(["--account", str(account).strip()])
    if portal:
        cmd.extend(["--portal", str(portal).strip()])
    if case_number:
        cmd.extend(["--case", str(case_number).strip()])
    return cmd


def maybe_register_emissary_cadence(
    cadence_spec: bool | dict[str, Any] | None,
    *,
    account: str = "",
    portal: str = "",
    case_number: str = "",
    rule_name: str = "",
) -> dict[str, Any]:
    """Optionally register an adaptive burst channel in `roshi-emissary-mcp` for a watch rule."""
    if not cadence_spec:
        return {"requested": False, "registered": False}

    cfg: dict[str, Any] = dict(cadence_spec) if isinstance(cadence_spec, dict) else {}
    channel = str(cfg.get("channel") or SERVICE_CHANNEL).strip().lower() or SERVICE_CHANNEL
    label = str(cfg.get("label") or (f"{SERVICE_LABEL} ({rule_name})" if rule_name else SERVICE_LABEL)).strip()
    offsets = cfg.get("burst_offsets")
    if offsets is None:
        burst_offsets = list(DEFAULT_COURT_BURST_OFFSETS)
    else:
        burst_offsets = [int(x) for x in offsets if int(x) > 0]
    baseline_seconds = int(cfg.get("baseline_seconds") or DEFAULT_COURT_BASELINE_SECONDS)
    min_delay_seconds = int(cfg.get("min_delay_seconds") or DEFAULT_MIN_DELAY_SECONDS)
    probe_timeout_seconds = (
        int(cfg["probe_timeout_seconds"])
        if cfg.get("probe_timeout_seconds") is not None
        else DEFAULT_PROBE_TIMEOUT_SECONDS
    )
    probe_command = cfg.get("probe_command")
    if probe_command is None:
        probe_command = build_default_probe_command(account=account, portal=portal, case_number=case_number)
    elif isinstance(probe_command, list):
        probe_command = [str(x) for x in probe_command if str(x).strip()]
    else:
        probe_command = []

    res = register_emissary_cadence_channel(
        channel=channel,
        label=label,
        account=str(account or cfg.get("account") or ""),
        burst_offsets=burst_offsets,
        baseline_seconds=baseline_seconds,
        min_delay_seconds=min_delay_seconds,
        enabled=bool(cfg.get("enabled", True)),
        probe_command=probe_command,
        probe_timeout_seconds=probe_timeout_seconds,
    )
    return {
        "requested": True,
        "channel": channel,
        "baseline_seconds": baseline_seconds,
        "burst_offsets": burst_offsets,
        "min_delay_seconds": min_delay_seconds,
        "probe_command": probe_command,
        **res,
    }


def _call_conversation_service(
    method: str,
    payload: dict[str, Any],
    *,
    ls_address: str = "",
    csrf_token: str = "",
) -> dict[str, Any] | None:
    addr = (ls_address or os.environ.get("ANTIGRAVITY_LS_ADDRESS") or "").strip()
    csrf = (csrf_token or os.environ.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
    if not addr or not csrf:
        return None
    host = addr.split(":", 1)[0].strip().lower()
    if host not in ("127.0.0.1", "localhost", "::1", "[::1]"):
        return None
    url = f"http://{addr}/product.v1.ConversationService/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=5.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def maybe_star_conversation(
    conversation_id: str | None = None,
    *,
    starred: bool = True,
    ls_address: str = "",
    csrf_token: str = "",
) -> dict[str, Any]:
    """Star or unstar an Antigravity conversation via `ConversationService/UpdateConversation`.

    Degrades gracefully outside Antigravity (`status='skipped'`). Preserves `was_already_starred`
    so disabling or deleting a watch rule never clobbers a user-set star.
    """
    cid = str(conversation_id or os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
    if not cid:
        return {"status": "skipped", "reason": "missing_conversation_id"}
    try:
        if starred:
            current = _call_conversation_service(
                "GetConversation",
                {"conversationId": cid},
                ls_address=ls_address,
                csrf_token=csrf_token,
            )
            if current is None:
                return {"status": "skipped", "reason": "no_ls_env", "conversation_id": cid}
            was_starred = bool((current.get("annotations") or {}).get("starred"))
            if not was_starred:
                _call_conversation_service(
                    "UpdateConversation",
                    {"conversationId": cid, "annotations": {"starred": True}},
                    ls_address=ls_address,
                    csrf_token=csrf_token,
                )
            return {
                "status": "starred",
                "conversation_id": cid,
                "was_already_starred": was_starred,
                "changed": not was_starred,
            }

        res = _call_conversation_service(
            "UpdateConversation",
            {"conversationId": cid, "annotations": {"starred": False}},
            ls_address=ls_address,
            csrf_token=csrf_token,
        )
        if res is None:
            return {"status": "skipped", "reason": "no_ls_env", "conversation_id": cid}
        return {"status": "unstarred", "conversation_id": cid, "changed": True}
    except Exception as exc:
        return {"status": "error", "conversation_id": cid, "error": str(exc)}


def _extract_rule_id(rule: Any) -> str:
    if isinstance(rule, dict):
        return str(rule.get("rule_id") or rule.get("id") or "")
    return str(getattr(rule, "rule_id", "") or getattr(rule, "id", ""))


def _extract_rule_enabled(rule: Any) -> bool:
    if isinstance(rule, dict):
        return bool(rule.get("enabled", True))
    return bool(getattr(rule, "enabled", True))


def _extract_auto_star(rule: Any) -> dict[str, Any]:
    if isinstance(rule, dict):
        val = rule.get("autoStar") if isinstance(rule.get("autoStar"), dict) else rule.get("auto_star")
        return dict(val) if isinstance(val, dict) else {}
    val = getattr(rule, "auto_star", None)
    return dict(val) if isinstance(val, dict) else {}


def should_unstar_for_rule(rules: list[Any], target: Any) -> str:
    """Return `conversationId` only when `target` owns the sole active auto-star."""
    meta = _extract_auto_star(target)
    if not meta.get("enabled") or not meta.get("autoStarred") or meta.get("wasAlreadyStarred"):
        return ""
    cid = str(meta.get("conversationId") or "").strip()
    if not cid:
        return ""
    target_id = _extract_rule_id(target)
    for other in rules:
        if _extract_rule_id(other) == target_id:
            continue
        if not _extract_rule_enabled(other):
            continue
        ometa = _extract_auto_star(other)
        if ometa.get("enabled") and str(ometa.get("conversationId") or "").strip() == cid:
            return ""
    return cid


def build_probe_response(
    *,
    account: str,
    elapsed_seconds: float,
    checked_ids: list[str],
    skipped_ids: list[str],
    changed_ids: list[str],
    unseen_incoming: list[dict[str, Any]],
    unseen_ids: list[str],
    full_sweep: bool,
    snapshot_path: Path | str,
    errors: list[str],
    portal: str = "",
) -> dict[str, Any]:
    """Build an Emissary-compatible delta probe response payload."""
    if errors and not checked_ids:
        status = "error"
    elif errors:
        status = "partial"
    else:
        status = "ok"
    return {
        "status": status,
        "service": SERVICE_ID,
        "checked_at": now_iso(),
        "elapsed_seconds": round(max(0.0, float(elapsed_seconds)), 3),
        "account": account,
        "portal": portal,
        "full_sweep": bool(full_sweep),
        "checked_items": list(checked_ids),
        "skipped_items": list(skipped_ids),
        "changed_items": list(changed_ids),
        "checked_count": len(checked_ids),
        "skipped_count": len(skipped_ids),
        "changed_count": len(changed_ids),
        "unseen_incoming": list(unseen_incoming),
        "unseen_ids": list(unseen_ids),
        "any_changed": bool(changed_ids or unseen_incoming),
        "new_activity": bool(changed_ids or unseen_incoming),
        "snapshot_path": str(snapshot_path),
        "errors": list(errors),
    }
