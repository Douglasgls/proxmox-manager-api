from typing import Any

from dotenv import load_dotenv
from proxmoxer.core import ResourceException

from app.integrations.proxmox.exceptions import ProxmoxAPIError
from app.integrations.proxmox.models import (
    CommandResult,
    ConfigureVpnResult,
    ContainerInfo,
    ContainerStatus,
    NetworkBridge,
    OperationResult,
    TemplateOperationResult,
)
from app.integrations.proxmox.network_configuration_formatter import (
    ProxmoxNetworkConfigurationFormatter,
)
from app.integrations.proxmox.proxmox_containers import ProxmoxContainerOps
from app.integrations.proxmox.proxmox_templates import ProxmoxTemplateOps
from app.integrations.proxmox.proxmox_transport import ProxmoxTransport
from app.integrations.proxmox.proxmox_vpn import ProxmoxVpnConfigurator
from app.integrations.proxmox.shell_executor import ShellExecutor
from app.models.network_configuration import NetworkConfiguration
from app.models.os_template import OsTemplate


class ProxmoxClient:
    """Fachada compatível para operações do Proxmox VE.

    Delega responsabilidades para módulos especializados:
    - ProxmoxTransport (conexão, erros, nó/storage/rede)
    - ProxmoxContainerOps (ciclo de vida, rede e exec em LXC)
    - ProxmoxTemplateOps (listagem, download e remoção de templates)
    - ProxmoxVpnConfigurator (configuração /etc/pve/lxc/{id}.conf para VPN)
    """

    def __init__(
        self,
        host: str | None = None,
        user: str | None = None,
        token_name: str | None = None,
        token_value: str | None = None,
        node: str | None = None,
        default_storage: str | None = None,
        default_template: str | None = None,
        shell_executor: ShellExecutor | None = None,
        network_formatter: ProxmoxNetworkConfigurationFormatter | None = None,
    ):
        self.host = host
        self.user = user
        self.token_name = token_name
        self.token_value = token_value
        self.node = node
        self.verify_ssl = False
        self.default_storage = default_storage
        self.default_template = default_template
        self.shell_executor = shell_executor or ShellExecutor()
        self.network_formatter = (
            network_formatter or ProxmoxNetworkConfigurationFormatter()
        )

        self.transport = ProxmoxTransport(
            host=host,
            user=user,
            token_name=token_name,
            token_value=token_value,
            node=node,
            verify_ssl=self.verify_ssl,
            shell_executor=self.shell_executor,
        )
        self.containers = ProxmoxContainerOps(
            transport=self.transport,
            network_formatter=self.network_formatter,
            default_storage=default_storage,
            default_template=default_template,
            resolve_first_storage=self._first_storage_id,
        )
        self.templates = ProxmoxTemplateOps(transport=self.transport)
        self.vpn = ProxmoxVpnConfigurator(
            shell_executor=self.shell_executor,
            get_container_status=self.get_container_status,
            restart_container=self.restart_container,
        )

    @property
    def _client(self):
        return self.transport._client

    @_client.setter
    def _client(self, value):
        self.transport._client = value

    # --- Transporte / Nó / Storage / Rede ---

    def connect(self):
        self.transport.host = self.host
        self.transport.user = self.user
        self.transport.token_name = self.token_name
        self.transport.token_value = self.token_value
        self.transport.node = self.node
        self.transport.verify_ssl = self.verify_ssl
        return self.transport.connect()

    def get_version(self) -> dict[str, Any]:
        return self.transport.get_version()

    def get_node_status(self) -> dict[str, Any]:
        return self.transport.get_node_status()

    def list_nodes(self) -> list[dict[str, Any]]:
        return self.transport.list_nodes()

    def list_storage(self) -> list[dict[str, Any]]:
        return self.transport.list_storage()

    def list_storage_content(
        self,
        content: str | None = None,
    ) -> list[dict[str, Any]]:
        return self.transport.list_storage_content(
            content=content,
            storages=self.list_storage(),
        )

    def list_networks(self) -> list[NetworkBridge]:
        return self.transport.list_networks()

    def list_network_interfaces(self) -> list[dict[str, Any]]:
        return self.transport.list_network_interfaces()

    def list_container_runtime_data(self) -> list[dict[str, Any]]:
        return self.transport.list_container_runtime_data()

    def get_container_runtime_data(self, container_id: int) -> dict[str, Any]:
        return self.transport.get_container_runtime_data(container_id)

    # --- Containers LXC ---

    def list_containers(self) -> list[ContainerInfo]:
        return self.containers.list_containers()

    def get_container(self, container_id: int) -> ContainerInfo:
        return self.containers.get_container(container_id)

    def start_container(self, container_id: int) -> OperationResult:
        return self.containers.start_container(container_id)

    def stop_container(self, container_id: int) -> OperationResult:
        return self.containers.stop_container(container_id)

    def restart_container(self, container_id: int) -> OperationResult:
        return self.containers.restart_container(container_id)

    def create_container(
        self,
        name: str,
        cpu: int,
        memory_mb: int,
        network: NetworkConfiguration,
        disk_gb: int = 2,
        image_name: str | None = None,
        storage: str | None = None,
        password: str | None = None,
        nesting: bool = False,
    ) -> ContainerInfo:
        return self.containers.create_container(
            name=name,
            cpu=cpu,
            memory_mb=memory_mb,
            network=network,
            disk_gb=disk_gb,
            image_name=image_name,
            storage=storage,
            password=password,
            nesting=nesting,
        )

    def update_container_network(
        self,
        container_id: int,
        network: NetworkConfiguration,
    ) -> OperationResult:
        return self.containers.update_container_network(container_id, network)

    def delete_container(self, container_id: int) -> OperationResult:
        return self.containers.delete_container(container_id)

    def get_container_status(self, container_id: int) -> ContainerStatus:
        return self.containers.get_container_status(container_id)

    def exec(
        self,
        container_id: int,
        command: str,
        timeout: int = 90,
        raise_on_error: bool = True,
    ) -> CommandResult:
        return self.containers.exec(
            container_id=container_id,
            command=command,
            timeout=timeout,
            raise_on_error=raise_on_error,
        )

    # --- Templates ---

    def list_available_templates(self) -> list[OsTemplate]:
        return self.templates.list_available_templates()

    def list_installed_templates(self) -> list[OsTemplate]:
        return self.templates.list_installed_templates(
            storages=self.transport.template_storages(storages=self.list_storage())
        )

    def download_template(
        self,
        storage: str,
        template: str,
    ) -> TemplateOperationResult:
        return self.templates.download_template(storage=storage, template=template)

    def delete_template(self, template: str) -> TemplateOperationResult:
        return self.templates.delete_template(template=template)

    # --- VPN ---

    def configure_container_for_vpn(self, container_id: int) -> ConfigureVpnResult:
        return self.vpn.configure_container_for_vpn(container_id)

    # --- Helpers de compatibilidade (mantidos para testes e extensões internas) ---

    def _first_storage_id(self) -> str:
        return self.transport.first_storage_id(storages=self.list_storage())

    def _storage_supports_containers(self, storage: dict[str, Any]) -> bool:
        return self.transport.storage_supports_containers(storage)

    def _storage_supports_templates(self, storage: dict[str, Any]) -> bool:
        return self.transport.storage_supports_templates(storage)

    def _api_error(self, exc: ResourceException) -> ProxmoxAPIError:
        return self.transport.api_error(exc)

    def _is_not_found(self, exc: ResourceException) -> bool:
        return self.transport.is_not_found(exc)

    def _can_fallback(self, exc: ResourceException) -> bool:
        return self.transport.can_fallback(exc)


__all__ = ["ProxmoxClient", "load_dotenv", "ShellExecutor"]
