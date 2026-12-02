from unittest.mock import MagicMock

import pytest

from program.apis.tvdb_api import TVDBApi, TVDBApiError


def test_get_series_uses_direct_generated_response_model():
    api = TVDBApi.__new__(TVDBApi)
    api.session = MagicMock()
    api.session.get.return_value = MagicMock(
        ok=True,
        json=lambda: {
            "data": {
                "id": 42,
                "name": "Example Series",
                "status": {"id": 1, "name": "Continuing", "keepUpdated": True},
            },
            "status": "success",
        },
    )
    api._get_headers = MagicMock(return_value={})

    series = api.get_series("42")

    assert series is not None
    assert series.id == 42
    assert series.name == "Example Series"


def test_tvdb_api_startup_non_fatal_on_outage_and_lazy_token_recovery(
    tmp_path, monkeypatch
):
    """C1: TVDBApi must not exit(0) on startup outage and must cache lazy token recovery."""
    token_file = tmp_path / "tvdb_token.json"
    monkeypatch.setattr(TVDBApi, "TOKEN_FILE", token_file)

    mock_session = MagicMock()
    mock_session.post.side_effect = ConnectionError("TVDB temporarily unreachable")
    monkeypatch.setattr("program.apis.tvdb_api.SmartSession", lambda **kw: mock_session)

    # Must not raise SystemExit(0) or propagate ConnectionError during startup
    now = 100.0
    monkeypatch.setattr("program.apis.tvdb_api.time.monotonic", lambda: now)
    api = TVDBApi()
    assert api.token is None

    # During outage cooldown, repeat calls fail fast without hammering login
    assert api.get_series("42") is None
    assert mock_session.post.call_count == 1

    # HTTP 503 during startup is also non-fatal and raises TVDBApiError only on demand
    mock_session.post.side_effect = None
    mock_session.post.return_value = MagicMock(ok=False, status_code=503)
    api_503 = TVDBApi()
    assert api_503.token is None
    assert api_503.get_series("42") is None
    with pytest.raises(TVDBApiError):
        api_503._get_headers()

    # After cooldown expires, demand recovers lazily and caches self.token
    now += api._AUTH_FAILURE_COOLDOWN_SECONDS + 1.0
    mock_session.post.reset_mock()
    mock_session.post.return_value = MagicMock(
        ok=True,
        status_code=200,
        json=lambda: {"data": {"token": "lazy-tvdb-token-123"}},
    )
    headers_first = api._get_headers()
    headers_second = api._get_headers()

    assert headers_first["Authorization"] == "Bearer lazy-tvdb-token-123"
    assert headers_second["Authorization"] == "Bearer lazy-tvdb-token-123"
    assert api.token is not None
    assert api.token.token == "lazy-tvdb-token-123"
    assert token_file.exists()
    assert mock_session.post.call_count == 1
