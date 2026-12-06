"""Configuration, canonical paths, and multi-state Tyler Technologies OfsEfsp portal constants."""

from __future__ import annotations

import os
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import CANONICAL_HOSTNAME, DEFAULT_DASHBOARD_PORT


@dataclass(frozen=True)
class TylerPortalPreset:
    code: str
    name: str
    state: str
    origin: str
    efsp_path: str = "/OfsEfsp"
    idp_origin: str = ""
    research_url: str = ""
    notes: str = ""

    @property
    def base_url(self) -> str:
        return f"{self.origin.rstrip('/')}{self.efsp_path}"

    @property
    def api_base(self) -> str:
        return f"{self.base_url}/api"

    @property
    def landing_url(self) -> str:
        return f"{self.base_url}/ui/landing"

    @property
    def dashboard_url(self) -> str:
        return f"{self.base_url}/ui/dashboard"

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "name": self.name,
            "state": self.state,
            "origin": self.origin,
            "base_url": self.base_url,
            "api_base": self.api_base,
            "landing_url": self.landing_url,
            "dashboard_url": self.dashboard_url,
            "idp_origin": self.idp_origin,
            "research_url": self.research_url,
            "notes": self.notes,
        }


# Verified Tyler Technologies Odyssey File & Serve (OfsEfsp / tylertech.cloud) state portals
TYLER_PORTALS: dict[str, TylerPortalPreset] = {
    "california": TylerPortalPreset(
        code="california",
        name="eFile California (Odyssey File & Serve)",
        state="CA",
        origin="https://california.tylertech.cloud",
        idp_origin="https://california-efm.tylertech.cloud",
        research_url="https://researchca.tylerhost.net",
        notes="Live-verified Angular 20 + Tyler Forge OfsEfsp portal (228+ court locations).",
    ),
    "texas": TylerPortalPreset(
        code="texas",
        name="eFileTexas (Odyssey File & Serve)",
        state="TX",
        origin="https://efiletx.tylertech.cloud",
        idp_origin="https://texas-efm.tylertech.cloud",
        research_url="https://research.txcourts.gov",
        notes="Texas statewide Odyssey eFile & Serve portal.",
    ),
    "illinois": TylerPortalPreset(
        code="illinois",
        name="eFileIL (Odyssey File & Serve)",
        state="IL",
        origin="https://efileil.tylertech.cloud",
        idp_origin="https://illinois-efm.tylertech.cloud",
        research_url="https://researchil.tylerhost.net",
        notes="Illinois statewide OfsEfsp portal.",
    ),
    "georgia": TylerPortalPreset(
        code="georgia",
        name="eFileGA (Odyssey File & Serve)",
        state="GA",
        origin="https://georgia.tylertech.cloud",
        idp_origin="https://georgia-efm.tylertech.cloud",
        research_url="https://researchga.tylerhost.net",
    ),
    "indiana": TylerPortalPreset(
        code="indiana",
        name="eFileIN / Indiana Courts",
        state="IN",
        origin="https://efilein.tylertech.cloud",
        idp_origin="https://indiana-efm.tylertech.cloud",
    ),
    "nevada": TylerPortalPreset(
        code="nevada",
        name="eFileNV (Odyssey File & Serve)",
        state="NV",
        origin="https://nevada.tylertech.cloud",
        idp_origin="https://nevada-efm.tylertech.cloud",
        research_url="https://researchnv.tylerhost.net",
    ),
    "washington": TylerPortalPreset(
        code="washington",
        name="eFileWA (Odyssey File & Serve)",
        state="WA",
        origin="https://efilewa.tylertech.cloud",
        idp_origin="https://washington-efm.tylertech.cloud",
    ),
    "north_carolina": TylerPortalPreset(
        code="north_carolina",
        name="eFileNC (Odyssey File & Serve)",
        state="NC",
        origin="https://efilenc.tylertech.cloud",
        idp_origin="https://northcarolina-efm.tylertech.cloud",
    ),
    "maryland": TylerPortalPreset(
        code="maryland",
        name="Maryland MDEC (Odyssey File & Serve)",
        state="MD",
        origin="https://maryland.tylertech.cloud",
        idp_origin="https://maryland-efm.tylertech.cloud",
    ),
    "minnesota": TylerPortalPreset(
        code="minnesota",
        name="Minnesota eFS (Odyssey File & Serve)",
        state="MN",
        origin="https://minnesota.tylertech.cloud",
        idp_origin="https://minnesota-efm.tylertech.cloud",
    ),
    "maine": TylerPortalPreset(
        code="maine",
        name="eFileME (Odyssey File & Serve)",
        state="ME",
        origin="https://efileme.tylertech.cloud",
        idp_origin="https://maine-efm.tylertech.cloud",
    ),
    "massachusetts": TylerPortalPreset(
        code="massachusetts",
        name="eFileMA (Odyssey File & Serve)",
        state="MA",
        origin="https://efilema.tylertech.cloud",
        idp_origin="https://massachusetts-efm.tylertech.cloud",
    ),
    "michigan": TylerPortalPreset(
        code="michigan",
        name="MiFILE / Michigan (Odyssey File & Serve)",
        state="MI",
        origin="https://michigan.tylertech.cloud",
        idp_origin="https://michigan-efm.tylertech.cloud",
    ),
    "missouri": TylerPortalPreset(
        code="missouri",
        name="Missouri (Odyssey File & Serve)",
        state="MO",
        origin="https://missouri.tylertech.cloud",
        idp_origin="https://missouri-efm.tylertech.cloud",
    ),
    "dc": TylerPortalPreset(
        code="dc",
        name="eFileDC (District of Columbia)",
        state="DC",
        origin="https://efiledc.tylertech.cloud",
        idp_origin="https://dc-efm.tylertech.cloud",
    ),
    "north_dakota": TylerPortalPreset(
        code="north_dakota",
        name="North Dakota Odyssey File & Serve",
        state="ND",
        origin="https://northdakota.tylertech.cloud",
        idp_origin="https://northdakota-efm.tylertech.cloud",
    ),
    "south_dakota": TylerPortalPreset(
        code="south_dakota",
        name="South Dakota eFileSD",
        state="SD",
        origin="https://efilesd.tylertech.cloud",
        idp_origin="https://southdakota-efm.tylertech.cloud",
    ),
    "vermont": TylerPortalPreset(
        code="vermont",
        name="Vermont Odyssey File & Serve",
        state="VT",
        origin="https://vermont.tylertech.cloud",
        idp_origin="https://vermont-efm.tylertech.cloud",
    ),
    "pennsylvania": TylerPortalPreset(
        code="pennsylvania",
        name="Pennsylvania Odyssey File & Serve",
        state="PA",
        origin="https://pennsylvania.tylertech.cloud",
        idp_origin="https://pennsylvania-efm.tylertech.cloud",
    ),
    "alaska": TylerPortalPreset(
        code="alaska",
        name="Alaska Odyssey File & Serve",
        state="AK",
        origin="https://alaska.tylertech.cloud",
        idp_origin="https://alaska-efm.tylertech.cloud",
    ),
    "idaho": TylerPortalPreset(
        code="idaho",
        name="Idaho eFileID (Odyssey File & Serve)",
        state="ID",
        origin="https://efileid.tylertech.cloud",
        idp_origin="https://idaho-efm.tylertech.cloud",
    ),
}

_PORTAL_ALIASES: dict[str, str] = {
    "ca": "california",
    "efileca": "california",
    "tx": "texas",
    "efiletx": "texas",
    "efiletexas": "texas",
    "il": "illinois",
    "efileil": "illinois",
    "ga": "georgia",
    "efilega": "georgia",
    "in": "indiana",
    "efilein": "indiana",
    "nv": "nevada",
    "efilenv": "nevada",
    "wa": "washington",
    "efilewa": "washington",
    "nc": "north_carolina",
    "efilenc": "north_carolina",
    "md": "maryland",
    "mdec": "maryland",
    "mn": "minnesota",
    "me": "maine",
    "efileme": "maine",
    "ma": "massachusetts",
    "efilema": "massachusetts",
    "mi": "michigan",
    "mifile": "michigan",
    "mo": "missouri",
    "efiledc": "dc",
    "nd": "north_dakota",
    "sd": "south_dakota",
    "efilesd": "south_dakota",
    "vt": "vermont",
    "pa": "pennsylvania",
    "ak": "alaska",
    "id": "idaho",
    "efileid": "idaho",
}

DEFAULT_PORTAL_CODE = os.environ.get("TYLER_TECH_DEFAULT_PORTAL", "california").strip().lower() or "california"


def resolve_portal(portal: str = "", custom_url: str = "") -> TylerPortalPreset:
    """Resolve a state code, alias, preset name, or custom portal URL into a TylerPortalPreset."""
    raw_custom = (custom_url or "").strip()
    raw_portal = (portal or "").strip()

    if raw_portal.startswith(("http://", "https://")) and not raw_custom:
        raw_custom = raw_portal
        raw_portal = ""

    if raw_custom:
        parsed = urllib.parse.urlparse(raw_custom)
        if not parsed.scheme or not parsed.netloc:
            raise ValueError(f"Invalid custom Tyler Tech portal URL: {raw_custom!r}")
        origin = f"{parsed.scheme}://{parsed.netloc}"
        path = parsed.path.rstrip("/")
        if "/ui/" in path:
            path = path.split("/ui/", 1)[0]
        if "/api/" in path:
            path = path.split("/api/", 1)[0]
        if not path:
            path = "/OfsEfsp"
        slug = (parsed.hostname or "custom").split(".")[0].lower()
        return TylerPortalPreset(
            code=raw_portal.lower() or slug,
            name=f"Custom Tyler Portal ({parsed.netloc})",
            state="CUSTOM",
            origin=origin,
            efsp_path=path,
            notes="Custom user-supplied Tyler Technologies OfsEfsp URL.",
        )

    key = (raw_portal or DEFAULT_PORTAL_CODE).strip().lower().replace("-", "_").replace(" ", "_")
    key = _PORTAL_ALIASES.get(key, key)
    if key in TYLER_PORTALS:
        return TYLER_PORTALS[key]
    raise ValueError(
        f"Unknown Tyler Tech portal {portal!r}. Use a preset ({', '.join(sorted(TYLER_PORTALS))}) "
        "or pass a full portal URL like 'https://california.tylertech.cloud/OfsEfsp'."
    )


DEFAULT_CONFIG_DIR = Path(
    os.environ.get("TYLER_TECH_MCP_CONFIG_DIR") or (Path.home() / ".roshi-tyler-tech-mcp")
)
DEFAULT_VAULT_DIR = Path(
    os.environ.get("TYLER_TECH_MCP_VAULT_DIR") or (Path.home() / "RoshiTylerTech")
)
DEFAULT_EXPORTS_DIR = Path(
    os.environ.get("TYLER_TECH_MCP_EXPORTS_DIR") or (Path.home() / "TylerTechExports")
)

DEFAULT_PORT = int(os.environ.get("TYLER_TECH_MCP_PORT") or DEFAULT_DASHBOARD_PORT)
DEFAULT_HOST = os.environ.get("TYLER_TECH_MCP_HOST") or "127.0.0.1"
LOCAL_HOSTNAME = CANONICAL_HOSTNAME

# Default limits verified from live /api/envelope/getLocationPolicy/{location}
DEFAULT_MAX_ATTACHMENT_BYTES = 26_214_400  # 25 MB
DEFAULT_MAX_ENVELOPE_BYTES = 36_700_160  # 35 MB

FILING_TYPES = (
    "eFile Only",
    "eFile and Serve",
    "Service Only",
)

# Verified from live Tyler OfsEfsp Reports/Filters status enum
ENVELOPE_STATUSES = (
    "Draft",
    "Submitted",
    "Under Review",
    "Reviewed",
    "Accepted",
    "Receipted",
    "Served",
    "Rejected",
    "Returned For Correction",
    "Cancelled",
    "Submission Failed",
)

URGENT_STATUSES = frozenset(
    {
        "Rejected",
        "Returned For Correction",
        "Returned To Filer",
        "Submission Failed",
        "EFM Exception",
        "Unexpected Error",
        "Denied",
        "Error",
    }
)

COMPLETED_STATUSES = frozenset(
    {
        "Accepted",
        "Manually Accepted",
        "Receipted",
        "Served",
        "Reviewed",
        "Deferred",
        "Granted",
        "Moot",
    }
)


def ensure_private_dir(path: Path) -> Path:
    """Create a directory and tighten permissions on POSIX systems."""
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


def tighten_file_permissions(path: Path) -> None:
    """Restrict secret file permissions to owner read/write on POSIX."""
    if os.name != "nt" and path.exists():
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
