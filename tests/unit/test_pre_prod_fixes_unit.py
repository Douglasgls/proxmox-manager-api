from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.cloud import crypto
from app.cloud.connection_manager import CloudConnectionManager
from app.cloud.container_provision_service import ContainerProvisionService
from app.cloud.dto import ContainerProvisionPayloadDTO
from app.cloud.manager import cloud_manager
from app.cloud.models import AgentSettings
from app.integrations.proxmox.shell_executor import ShellExecutor
from app.services.cloud_unlink_service import CloudUnlinkService


def test_shell_executor_pveam_delegates_to_run():
    executor = ShellExecutor()
    with patch.object(executor, "run", return_value=MagicMock(success=True)) as mock_run:
        executor.pveam("download", "local", "debian-12.tar.zst", timeout=600)

    mock_run.assert_called_once_with(
        ["pveam", "download", "local", "debian-12.tar.zst"],
        timeout=600,
        raise_on_error=True,
    )


@pytest.mark.asyncio
async def test_notify_registration_reactivates_manager_after_stop():
    ws_client = MagicMock()
    ws_client.is_connected = False
    ws_client.close = AsyncMock()

    manager = CloudConnectionManager(MagicMock(), ws_client, MagicMock())
    await manager.stop()
    assert manager._running is False

    fake_settings = MagicMock(environment_token_encrypted="enc_tok")
    manager._load_settings = MagicMock(return_value=fake_settings)
    manager._connect_with_auth = AsyncMock()

    await manager.notify_registration()

    assert manager._running is True
    manager._connect_with_auth.assert_awaited_once_with(fake_settings)


@pytest.mark.asyncio
async def test_unlink_uses_single_api_prefix_and_restores_connection_on_failure():
    fake_settings = MagicMock(environment_token_encrypted="enc", jwt="jwt-123")
    mock_repo = MagicMock()
    mock_repo.get.return_value = fake_settings

    mock_session = MagicMock()
    mock_session.__enter__.return_value = MagicMock()
    mock_session.__exit__.return_value = None

    fake_response = MagicMock(status_code=500, text="Internal Server Error")
    fake_http_client = MagicMock()
    fake_http_client.__aenter__ = AsyncMock(return_value=fake_http_client)
    fake_http_client.__aexit__ = AsyncMock(return_value=None)
    fake_http_client.delete = AsyncMock(return_value=fake_response)

    with (
        patch.dict("os.environ", {"CLOUD_URL": "https://douglaspaz.site/api"}),
        patch("app.services.cloud_unlink_service.SessionLocal", return_value=mock_session),
        patch("app.services.cloud_unlink_service.AgentSettingsRepository", return_value=mock_repo),
        patch("app.services.cloud_unlink_service.httpx.AsyncClient", return_value=fake_http_client),
        patch.object(cloud_manager.connection_manager, "stop", new_callable=AsyncMock) as mock_stop,
        patch.object(cloud_manager.connection_manager, "start", new_callable=AsyncMock) as mock_start,
    ):
        result = await CloudUnlinkService.unlink(force=False)

    assert result["status"] == "error"
    mock_stop.assert_awaited_once()
    mock_start.assert_awaited_once()
    called_url = fake_http_client.delete.await_args.args[0]
    assert called_url == "https://douglaspaz.site/api/agent/unregister"
    assert "/api/api/" not in called_url


def test_re_register_clears_previous_jwt_and_forces_reconnect(client, db, auth_headers):
    existing = AgentSettings(
        environment_token_encrypted=crypto.encrypt("old-token"),
        jwt="old-jwt",
        jwt_expires_at=datetime.now(timezone.utc),
        cloud_environment_id="old-env-id",
    )
    db.add(existing)
    db.commit()

    with patch.object(
        cloud_manager.connection_manager,
        "notify_registration",
        new_callable=AsyncMock,
    ) as mock_notify:
        response = client.post(
            "/api/cloud/register",
            json={"environment_token": "new-token-456"},
            headers=auth_headers,
        )

    assert response.status_code == 200
    mock_notify.assert_awaited_once_with(force_reconnect=True)

    db.expire_all()
    updated = db.query(AgentSettings).first()
    assert crypto.decrypt(updated.environment_token_encrypted) == "new-token-456"
    assert updated.jwt is None
    assert updated.jwt_expires_at is None
    assert updated.cloud_environment_id is None


@pytest.mark.asyncio
async def test_container_provision_opens_isolated_db_session_in_worker_thread():
    main_db = MagicMock()
    thread_db = MagicMock()
    thread_session_cm = MagicMock()
    thread_session_cm.__enter__.return_value = thread_db
    thread_session_cm.__exit__.return_value = None

    fake_container = MagicMock(
        id="c-1",
        container_number=105,
        name="web-app",
        status="running",
        tailscale_node=MagicMock(),
    )

    payload = ContainerProvisionPayloadDTO(
        request_id="req-1",
        container_id="c-1",
        login_server="https://hs.example.com",
        auth_key="tskey-auth-123",
        hostname="web-app",
    )

    with (
        patch("app.cloud.container_provision_service.ContainerRepository") as mock_repo_cls,
        patch("app.cloud.container_provision_service.SessionLocal", return_value=thread_session_cm),
        patch("app.cloud.container_provision_service.TailscaleProvisionService") as mock_ts_cls,
        patch("app.cloud.container_provision_service.internal_event_bus"),
    ):
        mock_repo_cls.return_value.get.return_value = fake_container
        service = ContainerProvisionService(main_db)
        await service.provision_container(payload)

    # Verify TailscaleProvisionService in the worker thread received thread_db (not main_db)
    assert any(call.args == (thread_db,) for call in mock_ts_cls.call_args_list)
    mock_ts_cls.return_value.provision.assert_called_once()
