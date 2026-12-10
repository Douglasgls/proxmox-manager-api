import os
import unittest
from unittest.mock import MagicMock, patch

from app.components.tailscale_component import TailscaleComponent
from app.components.registry import ComponentRegistry
from app.components.definition import ComponentDefinition
from app.core.settings import DEFAULT_TAILSCALE_VERSION, get_tailscale_version
from app.tailscale.manager import TailscaleManager


class TestTailscaleComponentLifecycle(unittest.TestCase):

    def test_tailscale_component_has_install_and_validate(self):
        comp = TailscaleComponent()
        self.assertTrue(hasattr(comp, "install"))
        self.assertTrue(hasattr(comp, "validate"))

        mock_session = MagicMock()
        mock_res = MagicMock(exit_code=0, stdout="ok", stderr="")
        mock_session.exec.return_value = mock_res

        install_output = comp.install(mock_session)
        self.assertIn("comandos de instalação executados com sucesso", install_output)

        validate_output = comp.validate(mock_session)
        self.assertIn("comandos de validação executados com sucesso", validate_output)

    def test_registry_get_tailscale_supports_install_and_validate(self):
        comp_def = ComponentDefinition(name="tailscale")
        comp = ComponentRegistry.get(comp_def)
        
        mock_session = MagicMock()
        mock_res = MagicMock(exit_code=0, stdout="ok", stderr="")
        mock_session.exec.return_value = mock_res

        install_output = comp.install(mock_session)
        validate_output = comp.validate(mock_session)

        self.assertIn("instalação", install_output)
        self.assertIn("validação", validate_output)

    @patch.dict(os.environ, {"TAILSCALE_VERSION": "1.106.4"}, clear=False)
    def test_tailscale_plan_pins_version_and_holds_package(self):
        comp = TailscaleComponent()
        plan = comp.get_plan()
        cmd = plan.steps[0].install_commands[0]
        self.assertIn("--allow-downgrades", cmd)
        self.assertIn("tailscale=1.106.4", cmd)
        self.assertIn("apt-mark hold tailscale", cmd)
        self.assertIn("apt-mark unhold tailscale", cmd)

    @patch.dict(os.environ, {"TAILSCALE_VERSION": "1.98.9"}, clear=False)
    def test_tailscale_plan_respects_custom_env_version(self):
        comp = TailscaleComponent()
        plan = comp.get_plan()
        cmd = plan.steps[0].install_commands[0]
        self.assertIn("tailscale=1.98.9", cmd)

    @patch.dict(os.environ, {"TAILSCALE_VERSION": "1.106.4; rm -rf /"}, clear=False)
    def test_invalid_tailscale_version_raises_error(self):
        with self.assertRaises(RuntimeError):
            get_tailscale_version()

    @patch.dict(os.environ, {"TAILSCALE_VERSION": "1.106.4"}, clear=False)
    @patch("app.tailscale.manager.ComponentRegistry.get")
    def test_manager_aligns_mismatched_tailscale_version(self, mock_registry_get):
        job_service = MagicMock()
        container_session = MagicMock()
        container_session.proxmox_client.configure_container_for_vpn.return_value = MagicMock(messages=[])

        ts_service = MagicMock()
        ts_service.is_installed.return_value = True
        ts_service.get_version.side_effect = ["1.98.9", "1.106.4"]
        ts_service.start_service.return_value = MagicMock(stdout="")
        ts_service.is_service_running.return_value = True
        ts_service.get_machine_id.return_value = "mid"
        ts_service.get_node_key.return_value = "nk"
        ts_service.get_ip.return_value = "100.64.0.1"
        ts_service.get_status_json.return_value = {}

        repo = MagicMock()
        repo.get_by_container_id.return_value = None

        mock_comp = MagicMock()
        mock_comp.install.return_value = "installed"
        mock_comp.validate.return_value = "validated"
        mock_registry_get.return_value = mock_comp

        manager = TailscaleManager(job_service, container_session, ts_service, repo)
        manager.setup(job_id=1, container_id="c1", proxmox_container_id=100)

        mock_comp.install.assert_called_once_with(container_session)
        mock_comp.validate.assert_called_once_with(container_session)
        job_service.finish.assert_called_once()

    @patch.dict(os.environ, {"TAILSCALE_VERSION": DEFAULT_TAILSCALE_VERSION}, clear=False)
    @patch("app.tailscale.manager.ComponentRegistry.get")
    def test_manager_skips_install_when_version_matches(self, mock_registry_get):
        job_service = MagicMock()
        container_session = MagicMock()
        container_session.proxmox_client.configure_container_for_vpn.return_value = MagicMock(messages=[])

        ts_service = MagicMock()
        ts_service.is_installed.return_value = True
        ts_service.get_version.return_value = DEFAULT_TAILSCALE_VERSION
        ts_service.start_service.return_value = MagicMock(stdout="")
        ts_service.is_service_running.return_value = True
        ts_service.get_machine_id.return_value = "mid"
        ts_service.get_node_key.return_value = "nk"
        ts_service.get_ip.return_value = "100.64.0.1"
        ts_service.get_status_json.return_value = {}

        repo = MagicMock()
        repo.get_by_container_id.return_value = None

        manager = TailscaleManager(job_service, container_session, ts_service, repo)
        manager.setup(job_id=1, container_id="c1", proxmox_container_id=100)

        mock_registry_get.assert_not_called()
        job_service.finish.assert_called_once()


if __name__ == "__main__":
    unittest.main()
