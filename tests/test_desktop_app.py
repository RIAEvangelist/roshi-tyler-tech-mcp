"""Tests for Roshi's Tyler Tech MCP native desktop app & PWA install state."""

from __future__ import annotations

from pathlib import Path

import pytest

from tyler_tech_mcp.desktop_app import (
    APP_CANONICAL_HOSTNAME,
    APP_CANONICAL_URL,
    dismiss_app_install_prompt,
    get_app_status,
)


def test_desktop_app_canonical_origin_and_dismiss(tmp_path: Path) -> None:
    assert APP_CANONICAL_HOSTNAME == "roshi.tyler.local"
    assert APP_CANONICAL_URL == "https://roshi.tyler.local/"

    st = get_app_status(state_dir=tmp_path)
    assert st["canonical_url"] == "https://roshi.tyler.local/"
    assert st["dismissed"] is False

    after = dismiss_app_install_prompt(state_dir=tmp_path)
    assert after["dismissed"] is True


def test_desktop_app_preopen_viability_gate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from tyler_tech_mcp import desktop_app

    monkeypatch.setattr(
        desktop_app,
        "ensure_canonical_hostname_viable",
        lambda **kwargs: {"viable": False, "dns_ok": False, "https_ok": False, "hostname": "roshi.tyler.local"},
    )
    res_open = desktop_app.open_dashboard_window(
        state_dir=tmp_path,
        ensure_running_fn=lambda: True,
    )
    assert res_open["opened"] is False
    assert res_open["status"] == "hostname_not_viable"
    assert res_open["canonical_url"] == "https://roshi.tyler.local/"

    res_inst = desktop_app.install_local_desktop_app(state_dir=tmp_path)
    assert res_inst["installed"] is False
    assert res_inst["status"] == "hostname_not_viable"


def test_readme_and_site_rule11_compliance() -> None:
    root = Path(__file__).resolve().parent.parent
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert readme.startswith("<!-- mcp-name: io.github.RIAEvangelist/roshi-tyler-tech-mcp -->")
    assert "glama.ai/mcp/servers/@RIAEvangelist/roshi-tyler-tech-mcp/badge" in readme
    assert "pypi.org/project/roshi-tyler-tech-mcp" in readme
    assert "registry.modelcontextprotocol.io" in readme
    assert "100% Local-First Software" in readme
    assert "Hermes" in readme

    for page in ("index.html", "filing.html", "monitoring.html", "tools.html", "cli.html", "security.html"):
        html_txt = (root / "site" / page).read_text(encoding="utf-8")
        assert "https://github.com/RIAEvangelist/roshi-tyler-tech-mcp" in html_txt
        assert "glama.ai/mcp/servers/@RIAEvangelist/roshi-tyler-tech-mcp" in html_txt
        assert "Local-First" in html_txt
