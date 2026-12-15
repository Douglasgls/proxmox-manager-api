from unittest.mock import MagicMock, patch

from app.models.agent_config import AgentConfig
from app.models.user import User
from app.security.crypto import encrypt


def _seed_agent_config(db, host: str = "192.168.1.10", token_value: str = "super-secret-pve-token"):
    db.query(AgentConfig).delete()
    db.commit()
    config = AgentConfig(
        proxmox_host=host,
        proxmox_user="root@pam",
        proxmox_token_name="agent-token",
        proxmox_token_value=encrypt(token_value),
        proxmox_node="pve",
        default_storage="local-lvm",
        default_template="debian-12",
    )
    db.add(config)
    db.commit()
    return config


def _create_viewer_headers(db, password_manager, jwt_manager):
    viewer = User(
        username="viewer_user",
        email="viewer@example.com",
        password_hash=password_manager.hash("Secret123!"),
        is_active=True,
        role="viewer",
    )
    db.add(viewer)
    db.commit()
    db.refresh(viewer)
    token = jwt_manager.create_access_token(user_id=viewer.id, subject=viewer.email)
    return {"Authorization": f"Bearer {token}"}


def test_agent_config_and_test_connection_require_admin_role(
    client, db, password_manager, jwt_manager
):
    viewer_headers = _create_viewer_headers(db, password_manager, jwt_manager)
    payload = {
        "proxmox_host": "192.168.1.10",
        "proxmox_user": "root@pam",
        "proxmox_token_name": "agent-token",
        "proxmox_token_value": "tok",
        "proxmox_node": "pve",
    }

    with patch("app.api.agent.ProxmoxClient") as mock_pve_cls:
        resp_cfg = client.post("/api/agent/config", json=payload, headers=viewer_headers)
        resp_test = client.post("/api/agent/test-connection", json=payload, headers=viewer_headers)

    assert resp_cfg.status_code == 403
    assert resp_test.status_code == 403
    mock_pve_cls.assert_not_called()


def test_save_config_blocks_reusing_stored_token_when_host_changes(client, db, auth_headers):
    _seed_agent_config(db, host="192.168.1.10", token_value="real-stored-token")

    with patch("app.api.agent.ProxmoxClient") as mock_pve_cls:
        response = client.post(
            "/api/agent/config",
            json={
                "proxmox_host": "attacker.example.com",
                "proxmox_user": "root@pam",
                "proxmox_token_name": "agent-token",
                "proxmox_token_value": "",
                "proxmox_node": "pve",
            },
            headers=auth_headers,
        )

    assert response.status_code == 400
    assert "proxmox_token_value" in response.json()["detail"]
    mock_pve_cls.assert_not_called()


def test_save_config_allows_reusing_stored_token_when_host_is_unchanged(client, db, auth_headers):
    _seed_agent_config(db, host="192.168.1.10", token_value="real-stored-token")
    fake_pve = MagicMock()

    with patch("app.api.agent.ProxmoxClient", return_value=fake_pve) as mock_pve_cls:
        response = client.post(
            "/api/agent/config",
            json={
                "proxmox_host": "192.168.1.10",
                "proxmox_user": "root@pam",
                "proxmox_token_name": "agent-token",
                "proxmox_token_value": "",
                "proxmox_node": "pve",
                "default_storage": "nvme-lvm",
            },
            headers=auth_headers,
        )

    assert response.status_code == 200
    assert response.json()["default_storage"] == "nvme-lvm"
    mock_pve_cls.assert_called_once_with(
        host="192.168.1.10",
        user="root@pam",
        token_name="agent-token",
        token_value="real-stored-token",
        node="pve",
    )
    fake_pve.get_version.assert_called_once()


def test_save_config_allows_changing_host_with_explicit_new_token(client, db, auth_headers):
    _seed_agent_config(db, host="192.168.1.10", token_value="old-stored-token")
    fake_pve = MagicMock()

    with patch("app.api.agent.ProxmoxClient", return_value=fake_pve) as mock_pve_cls:
        response = client.post(
            "/api/agent/config",
            json={
                "proxmox_host": "192.168.1.20",
                "proxmox_user": "root@pam",
                "proxmox_token_name": "agent-token",
                "proxmox_token_value": "new-explicit-token",
                "proxmox_node": "pve2",
            },
            headers=auth_headers,
        )

    assert response.status_code == 200
    assert response.json()["proxmox_host"] == "192.168.1.20"
    mock_pve_cls.assert_called_once_with(
        host="192.168.1.20",
        user="root@pam",
        token_name="agent-token",
        token_value="new-explicit-token",
        node="pve2",
    )


def test_save_config_requires_token_on_initial_setup(client, db, auth_headers):
    db.query(AgentConfig).delete()
    db.commit()
    with patch("app.api.agent.ProxmoxClient") as mock_pve_cls:
        response = client.post(
            "/api/agent/config",
            json={
                "proxmox_host": "192.168.1.10",
                "proxmox_user": "root@pam",
                "proxmox_token_name": "agent-token",
                "proxmox_token_value": "",
                "proxmox_node": "pve",
            },
            headers=auth_headers,
        )

    assert response.status_code == 400
    mock_pve_cls.assert_not_called()
