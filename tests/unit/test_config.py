"""Unit tests for config loading, priority, and secure init."""

from __future__ import annotations

import json
import os
import stat

import pytest

from boomi_keyfinder.config import (
    Config,
    ConfigError,
    init_config,
    load_config,
    mask_token,
    permission_warning,
)


def test_priority_flag_beats_env_and_file(monkeypatch, tmp_path):
    monkeypatch.setenv("BOOMI_ACCOUNT_ID", "env-account")
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"account_id": "file-account"}))
    cfg = load_config(
        account_id="flag-account",
        username="admin@example.com",
        api_token="tok",
        config_path=cfg_path,
    )
    assert cfg.account_id == "flag-account"


def test_rejects_http_base_url(monkeypatch, tmp_path):
    """A cleartext http:// base URL must be rejected so the token isn't exposed (M-2)."""
    monkeypatch.setenv("BOOMI_BASE_URL", "http://evil.example/apim/api/rest/v1")
    cfg_path = tmp_path / "config.json"
    with pytest.raises(ConfigError, match="Insecure"):
        load_config(
            account_id="a",
            username="admin@example.com",
            api_token="tok",
            config_path=cfg_path,
        )


def test_accepts_https_base_url(monkeypatch, tmp_path):
    monkeypatch.setenv("BOOMI_BASE_URL", "https://api.boomi.com/apim/api/rest/v1")
    cfg_path = tmp_path / "config.json"
    cfg = load_config(
        account_id="a",
        username="admin@example.com",
        api_token="tok",
        config_path=cfg_path,
    )
    assert cfg.base_url == "https://api.boomi.com/apim/api/rest/v1"


def test_rejects_untrusted_https_host(monkeypatch, tmp_path):
    """An https host outside *.boomi.com is rejected so the token can't be redirected (P-1)."""
    monkeypatch.delenv("BOOMI_ALLOW_INSECURE_HOST", raising=False)
    monkeypatch.setenv("BOOMI_BASE_URL", "https://evil.example/apim/api/rest/v1")
    cfg_path = tmp_path / "config.json"
    with pytest.raises(ConfigError, match="untrusted host"):
        load_config(
            account_id="a",
            username="admin@example.com",
            api_token="tok",
            config_path=cfg_path,
        )


def test_rejects_host_suffix_spoof(monkeypatch, tmp_path):
    """A look-alike host ending in 'boomi.com' but not '.boomi.com' is rejected (P-1)."""
    monkeypatch.delenv("BOOMI_ALLOW_INSECURE_HOST", raising=False)
    monkeypatch.setenv("BOOMI_BASE_URL", "https://notboomi.com/apim/api/rest/v1")
    cfg_path = tmp_path / "config.json"
    with pytest.raises(ConfigError, match="untrusted host"):
        load_config(
            account_id="a",
            username="admin@example.com",
            api_token="tok",
            config_path=cfg_path,
        )


def test_insecure_host_opt_out_allows_other_https_host(monkeypatch, tmp_path):
    """The explicit opt-out env lets a non-boomi host through (still HTTPS) (P-1)."""
    monkeypatch.setenv("BOOMI_ALLOW_INSECURE_HOST", "1")
    monkeypatch.setenv("BOOMI_BASE_URL", "https://proxy.internal/apim/api/rest/v1")
    cfg_path = tmp_path / "config.json"
    cfg = load_config(
        account_id="a",
        username="admin@example.com",
        api_token="tok",
        config_path=cfg_path,
    )
    assert cfg.base_url == "https://proxy.internal/apim/api/rest/v1"


def test_priority_env_beats_file(monkeypatch, tmp_path):
    monkeypatch.setenv("BOOMI_ACCOUNT_ID", "env-account")
    monkeypatch.setenv("BOOMI_USERNAME", "admin@example.com")
    monkeypatch.setenv("BOOMI_API_TOKEN", "tok")
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"account_id": "file-account"}))
    cfg = load_config(config_path=cfg_path)
    assert cfg.account_id == "env-account"


def test_priority_file_used_when_no_flag_or_env(monkeypatch, tmp_path):
    for var in ("BOOMI_ACCOUNT_ID", "BOOMI_USERNAME", "BOOMI_API_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps(
            {"account_id": "file-account", "username": "admin@example.com", "api_token": "tok"}
        )
    )
    cfg = load_config(config_path=cfg_path)
    assert cfg.account_id == "file-account"


def test_workers_flag_beats_env(monkeypatch, tmp_path):
    monkeypatch.setenv("BOOMI_WORKERS", "8")
    cfg = load_config(
        account_id="a", username="admin@example.com", api_token="t", workers=2,
        config_path=tmp_path / "config.json",
    )
    assert cfg.workers == 2


def test_workers_env_applied(monkeypatch, tmp_path):
    monkeypatch.setenv("BOOMI_WORKERS", "8")
    cfg = load_config(
        account_id="a", username="admin@example.com", api_token="t",
        config_path=tmp_path / "config.json",
    )
    assert cfg.workers == 8


def test_workers_default(monkeypatch, tmp_path):
    monkeypatch.delenv("BOOMI_WORKERS", raising=False)
    cfg = load_config(
        account_id="a", username="admin@example.com", api_token="t",
        config_path=tmp_path / "config.json",
    )
    assert cfg.workers == 4


def test_missing_config_raises(monkeypatch, tmp_path):
    for var in ("BOOMI_ACCOUNT_ID", "BOOMI_USERNAME", "BOOMI_API_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(ConfigError) as exc:
        load_config(config_path=tmp_path / "missing.json")
    assert "Missing configuration" in str(exc.value)


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_init_applies_chmod_600(tmp_path):
    cfg_path = tmp_path / "config.json"
    init_config("a", "admin@example.com", "tok", config_path=cfg_path)
    mode = stat.S_IMODE(cfg_path.stat().st_mode)
    assert mode == 0o600


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_world_readable_config_warns(tmp_path):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text("{}")
    os.chmod(cfg_path, 0o644)
    warning = permission_warning(cfg_path)
    assert warning is not None and "chmod 600" in warning


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_locked_config_no_warning(tmp_path):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text("{}")
    os.chmod(cfg_path, 0o600)
    assert permission_warning(cfg_path) is None


def test_mask_token_never_reveals_tail():
    masked = mask_token("supersecrettoken12345")
    assert masked == "supe••••••••"
    assert "token12345" not in masked


def test_repr_masks_token():
    cfg = Config("acct", "admin@example.com", "supersecrettoken12345")
    assert "supersecrettoken12345" not in repr(cfg)
    assert "supe••••••••" in repr(cfg)
