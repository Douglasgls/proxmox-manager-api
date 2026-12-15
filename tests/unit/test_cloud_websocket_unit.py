from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.frames import Close
from websockets.http11 import Headers, Response

from app.cloud.connection_manager import CloudConnectionManager
from app.cloud.websocket_client import CloudWebSocketClient


@pytest.mark.asyncio
async def test_connect_sends_bearer_token_in_authorization_header_without_query_param():
    client = CloudWebSocketClient()
    fake_conn = MagicMock()

    with patch(
        "app.cloud.websocket_client.websockets.connect",
        new_callable=AsyncMock,
        return_value=fake_conn,
    ) as mock_connect:
        await client.connect("wss://cloud.example.com/ws/agent", "jwt-secret-token")

    mock_connect.assert_awaited_once_with(
        "wss://cloud.example.com/ws/agent",
        additional_headers={"Authorization": "Bearer jwt-secret-token"},
        open_timeout=15,
        close_timeout=10,
    )
    called_url = mock_connect.await_args.args[0]
    assert "?token=" not in called_url
    assert "jwt-secret-token" not in called_url


@pytest.mark.asyncio
async def test_connect_rejects_empty_token():
    client = CloudWebSocketClient()

    with patch(
        "app.cloud.websocket_client.websockets.connect",
        new_callable=AsyncMock,
    ) as mock_connect:
        with pytest.raises(ValueError, match="Missing JWT token"):
            await client.connect("wss://cloud.example.com/ws/agent", "")

    mock_connect.assert_not_awaited()


def test_is_auth_rejection_detects_1008_and_http_401_403():
    close_1008 = ConnectionClosed(rcvd=Close(1008, "Invalid token"), sent=None)
    close_1006 = ConnectionClosed(rcvd=Close(1006, "Abnormal"), sent=None)
    status_401 = InvalidStatus(Response(401, "Unauthorized", Headers()))
    status_403 = InvalidStatus(Response(403, "Forbidden", Headers()))
    status_502 = InvalidStatus(Response(502, "Bad Gateway", Headers()))

    assert CloudConnectionManager._is_auth_rejection(close_1008) is True
    assert CloudConnectionManager._is_auth_rejection(close_1006) is False
    assert CloudConnectionManager._is_auth_rejection(status_401) is True
    assert CloudConnectionManager._is_auth_rejection(status_403) is True
    assert CloudConnectionManager._is_auth_rejection(status_502) is False
    assert CloudConnectionManager._is_auth_rejection(RuntimeError("network error")) is False


@pytest.mark.asyncio
async def test_listen_loop_forces_jwt_refresh_on_1008_close():
    auth_service = MagicMock()
    ws_client = MagicMock()
    ws_client.receive = AsyncMock(
        side_effect=ConnectionClosed(rcvd=Close(1008, "Policy Violation"), sent=None)
    )
    dispatcher = MagicMock()

    manager = CloudConnectionManager(auth_service, ws_client, dispatcher)
    manager._running = True
    manager._reconnect = AsyncMock()

    await manager._listen_loop()

    manager._reconnect.assert_awaited_once_with(force_refresh=True)


@pytest.mark.asyncio
async def test_ensure_jwt_renews_when_force_refresh_is_true():
    auth_service = MagicMock()
    auth_service.is_jwt_expired.return_value = False
    auth_service.renew_jwt = AsyncMock(return_value=("new-jwt", None, "env-123"))

    manager = CloudConnectionManager(auth_service, MagicMock(), MagicMock())
    settings = MagicMock()
    settings.jwt = "old-jwt"
    settings.jwt_expires_at = None

    mock_repo = MagicMock()
    mock_repo.get.return_value = settings
    mock_session = MagicMock()
    mock_session.__enter__.return_value = MagicMock()
    mock_session.__exit__.return_value = None

    with (
        patch("app.cloud.connection_manager.SessionLocal", return_value=mock_session),
        patch("app.cloud.connection_manager.AgentSettingsRepository", return_value=mock_repo),
    ):
        updated = await manager._ensure_jwt(
            settings,
            "https://cloud.example.com",
            force_refresh=True,
        )

    auth_service.renew_jwt.assert_awaited_once_with(settings, "https://cloud.example.com")
    assert updated.jwt == "new-jwt"

