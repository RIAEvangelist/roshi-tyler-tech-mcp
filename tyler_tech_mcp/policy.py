"""Lockable filing safety, financial guardrails, sealed-case ignore lists, and redaction policy.

Stored outside source repositories at `~/.roshi-tyler-tech-mcp/policy.json`.
When locked from the CLI (`roshi-tyler-tech-cli policy lock`), no AI agent can weaken
`draft_only_mode`, raise `max_envelope_fee_usd`, or remove sealed cases from the ignore list.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import DEFAULT_CONFIG_DIR, ensure_private_dir, tighten_file_permissions


class PolicyLockedError(PermissionError):
    """Raised when an MCP tool attempts to modify a CLI-locked policy."""


class PolicyViolationError(PermissionError):
    """Raised when an operation is blocked by the Tyler Tech safety or privacy policy."""


@dataclass
class TylerTechPolicy:
    locked: bool = False
    draft_only_mode: bool = False
    max_envelope_fee_usd: float = 500.0
    ignored_accounts: list[str] = field(default_factory=list)
    ignored_portals: list[str] = field(default_factory=list)
    ignored_case_numbers: list[str] = field(default_factory=list)
    ignored_envelope_ids: list[str] = field(default_factory=list)
    redaction_patterns: list[dict[str, str]] = field(
        default_factory=lambda: [
            {"name": "ssn", "pattern": r"\b\d{3}-\d{2}-\d{4}\b", "replacement": "[REDACTED-SSN]"},
            {"name": "card_number", "pattern": r"\b(?:\d[ -]*?){13,16}\b", "replacement": "[REDACTED-CARD]"},
        ]
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "locked": self.locked,
            "draft_only_mode": self.draft_only_mode,
            "max_envelope_fee_usd": self.max_envelope_fee_usd,
            "ignored_accounts": list(self.ignored_accounts),
            "ignored_portals": list(self.ignored_portals),
            "ignored_case_numbers": list(self.ignored_case_numbers),
            "ignored_envelope_ids": list(self.ignored_envelope_ids),
            "redaction_patterns": list(self.redaction_patterns),
        }

    def is_ignored(
        self,
        *,
        account: str = "",
        portal: str = "",
        case_number: str = "",
        envelope_id: str = "",
    ) -> bool:
        if account and account.lower() in {a.lower() for a in self.ignored_accounts}:
            return True
        if portal and portal.lower() in {p.lower() for p in self.ignored_portals}:
            return True
        if case_number and case_number.lower() in {c.lower() for c in self.ignored_case_numbers}:
            return True
        if envelope_id and str(envelope_id) in {str(e) for e in self.ignored_envelope_ids}:
            return True
        return False

    def assert_allowed(
        self,
        *,
        account: str = "",
        portal: str = "",
        case_number: str = "",
        envelope_id: str = "",
    ) -> None:
        if self.is_ignored(
            account=account,
            portal=portal,
            case_number=case_number,
            envelope_id=envelope_id,
        ):
            raise PolicyViolationError(
                "Access blocked by local Tyler Tech privacy/sealed-case ignore policy."
            )

    def assert_can_submit(self, estimated_fee_usd: float | None = None) -> None:
        if self.draft_only_mode:
            raise PolicyViolationError(
                "Live Tyler Tech envelope submission is disabled by policy (`draft_only_mode=True`). "
                "Use `mode='save_draft'` so a human can review and submit in Tyler Tech."
            )
        if (
            estimated_fee_usd is not None
            and self.max_envelope_fee_usd > 0
            and estimated_fee_usd > self.max_envelope_fee_usd
        ):
            raise PolicyViolationError(
                f"Estimated envelope total (${estimated_fee_usd:.2f}) exceeds policy cap "
                f"(${self.max_envelope_fee_usd:.2f}). Save as draft or raise the cap via CLI."
            )

    def redact_text(self, text: str) -> str:
        if not text:
            return text
        out = text
        for rule in self.redaction_patterns:
            pat = rule.get("pattern")
            repl = rule.get("replacement", "[REDACTED]")
            if not pat:
                continue
            try:
                out = re.sub(pat, repl, out)
            except re.error:
                continue
        return out

    def redact_obj(self, obj: Any) -> Any:
        if isinstance(obj, str):
            return self.redact_text(obj)
        if isinstance(obj, list):
            return [self.redact_obj(x) for x in obj]
        if isinstance(obj, dict):
            return {k: self.redact_obj(v) for k, v in obj.items()}
        return obj


class PolicyStore:
    def __init__(self, config_dir: Path | None = None) -> None:
        self.config_dir = Path(config_dir or DEFAULT_CONFIG_DIR)
        self.path = self.config_dir / "policy.json"

    def load(self) -> TylerTechPolicy:
        if not self.path.exists():
            return TylerTechPolicy()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return TylerTechPolicy(
                locked=bool(data.get("locked", False)),
                draft_only_mode=bool(data.get("draft_only_mode", False)),
                max_envelope_fee_usd=float(data.get("max_envelope_fee_usd", 500.0)),
                ignored_accounts=list(data.get("ignored_accounts", [])),
                ignored_portals=list(data.get("ignored_portals", [])),
                ignored_case_numbers=list(data.get("ignored_case_numbers", [])),
                ignored_envelope_ids=list(data.get("ignored_envelope_ids", [])),
                redaction_patterns=list(
                    data.get("redaction_patterns", TylerTechPolicy().redaction_patterns)
                ),
            )
        except Exception:
            return TylerTechPolicy()

    def save(self, policy: TylerTechPolicy, *, from_cli: bool = False) -> TylerTechPolicy:
        current = self.load()
        if current.locked and not from_cli:
            raise PolicyLockedError(
                "Tyler Tech safety policy is locked via CLI. Unlock it locally with "
                "`roshi-tyler-tech-cli policy unlock` before modifying."
            )
        ensure_private_dir(self.config_dir)
        self.path.write_text(json.dumps(policy.to_dict(), indent=2) + "\n", encoding="utf-8")
        tighten_file_permissions(self.path)
        return policy
