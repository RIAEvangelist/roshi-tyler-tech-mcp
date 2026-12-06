"""Tests for Local-Only vs Opt-In Intranet (LAN) hosting security contract."""

from __future__ import annotations

from pathlib import Path

import pytest

from tyler_tech_mcp.hosting import (
    get_hosting_info,
    handle_hosting_action,
    reveal_bearer_token,
    verify_bearer_token,
)


def test_hosting_defaults_local_only_and_never_leaks_token(tmp_path: Path) -> None:
    info = get_hosting_info(state_dir=tmp_path, port=8798)
    assert info["mode"] == "local_only"
    assert info["intranet_enabled"] is False
    assert info["bind_host"] == "127.0.0.1"
    assert info["canonical_url"] == "https://roshi.tyler.local/"
    assert "bearer_token" not in info

    lan = handle_hosting_action("enable_intranet", state_dir=tmp_path, port=8798, sync_server_manager=False)
    assert lan["mode"] == "intranet"
    assert lan["intranet_enabled"] is True
    assert lan["auth_required"] is True
    assert lan["token_configured"] is True
    assert lan["token_preview"].startswith("rsh_")
    assert "bearer_token" not in lan

    revealed = reveal_bearer_token(state_dir=tmp_path, client_ip="127.0.0.1", port=8798)
    tok = revealed["bearer_token"]
    assert tok.startswith("rsh_")
    assert verify_bearer_token(f"Bearer {tok}", tok) is True
    assert verify_bearer_token("Bearer wrong", tok) is False

    with pytest.raises(PermissionError):
        reveal_bearer_token(state_dir=tmp_path, client_ip="192.168.1.50", port=8798)

    rot = handle_hosting_action("rotate_token", state_dir=tmp_path, port=8798, sync_server_manager=False)
    tok2 = reveal_bearer_token(state_dir=tmp_path, client_ip="127.0.0.1", port=8798)["bearer_token"]
    assert tok2 != tok
    assert rot["token_preview"] != lan["token_preview"]

    off = handle_hosting_action("disable_intranet", state_dir=tmp_path, port=8798, sync_server_manager=False)
    assert off["mode"] == "local_only"
    assert off["intranet_enabled"] is False
