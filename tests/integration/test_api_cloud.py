import pytest
from unittest.mock import AsyncMock, PropertyMock, patch
from app.cloud.manager import cloud_manager
from app.cloud.models import AgentSettings
from app.cloud import crypto


@pytest.mark.parametrize(
    "method,path,payload",
    [
        ("GET", "/api/cloud/status", None),
        ("GET", "/api/cloud/details", None),
        ("POST", "/api/cloud/register", {"environment_token": "tok"}),
        ("POST", "/api/cloud/reconnect", None),
        ("POST", "/api/cloud/sync", None),
        ("DELETE", "/api/cloud/unlink", None),
        ("GET", "/api/agent/config", None),
        ("POST", "/api/agent/config", {}),
        ("POST", "/api/agent/test-connection", {}),
        ("GET", "/api/agent/status", None),
        ("GET", "/api/proxmox/templates/available", None),
        ("GET", "/api/proxmox/templates/installed", None),
        ("POST", "/api/proxmox/templates/download", {"storage": "local", "template": "debian"}),
        ("DELETE", "/api/proxmox/templates/local:vztmpl/debian.tar.zst", None),
    ],
)
def test_admin_routes_require_authentication(client, method, path, payload):
    response = client.request(method, path, json=payload)
    assert response.status_code == 401


def test_cloud_status_unregistered(client, auth_headers):
    response = client.get("/api/cloud/status", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert data["registered"] is False
    assert data["connected"] is False
    assert "not registered" in data["message"].lower()


def test_cloud_register_success(client, db, auth_headers):
    with patch.object(cloud_manager.connection_manager, "notify_registration", new_callable=AsyncMock) as mock_notify:
        response = client.post(
            "/api/cloud/register",
            json={"environment_token": "env_token_secret_test_123"},
            headers=auth_headers,
        )
        assert response.status_code == 200
        assert response.json()["status"] == "registered"
        mock_notify.assert_awaited_once()

    # Verifica no banco que foi salvo e criptografado
    settings = db.query(AgentSettings).first()
    assert settings is not None
    assert settings.environment_token_encrypted is not None
    assert crypto.decrypt(settings.environment_token_encrypted) == "env_token_secret_test_123"


def test_cloud_status_registered_and_connected(client, db, auth_headers):
    # Insere settings com token criptografado
    settings = AgentSettings(
        environment_token_encrypted=crypto.encrypt("token-valido-123"),
        cloud_environment_id="env_abc_999",
    )
    db.add(settings)
    db.commit()

    # Simula status de conectado no WebSocket utilizando PropertyMock
    with patch("app.cloud.websocket_client.CloudWebSocketClient.is_connected", new_callable=PropertyMock, return_value=True):
        response = client.get("/api/cloud/status", headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        assert data["registered"] is True
        assert data["connected"] is True
        assert data["cloud_environment_id"] == "env_abc_999"
