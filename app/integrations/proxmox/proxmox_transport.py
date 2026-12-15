import json
import os
import re
from time import sleep
from typing import Any

from proxmoxer import ProxmoxAPI
from proxmoxer.core import ResourceException

from app.integrations.proxmox.exceptions import (
    ContainerNotFoundError,
    ProxmoxAPIError,
    ProxmoxConnectionError,
    ProxmoxPermissionError,
    ShellExecutionError,
)
from app.integrations.proxmox.models import NetworkBridge
from app.integrations.proxmox.shell_executor import ShellExecutor


class ProxmoxTransport:
    """Camada de transporte, tradução de erros e consultas de nó/storage/rede do Proxmox VE."""

    def __init__(
        self,
        host: str | None = None,
        user: str | None = None,
        token_name: str | None = None,
        token_value: str | None = None,
        node: str | None = None,
        verify_ssl: bool = False,
        shell_executor: ShellExecutor | None = None,
    ):
        self.host = host
        self.user = user
        self.token_name = token_name
        self.token_value = token_value
        self.node = node
        self.verify_ssl = verify_ssl
        self.shell_executor = shell_executor or ShellExecutor()
        self._client = None

    def connect(self):
        if self._client is not None:
            return self._client

        missing = [
            name for name, value in {
                "PROXMOX_HOST": self.host,
                "PROXMOX_USER": self.user,
                "PROXMOX_TOKEN_NAME": self.token_name,
                "PROXMOX_TOKEN_VALUE": self.token_value,
                "PROXMOX_NODE": self.node,
            }.items()
            if not value
        ]

        if missing:
            raise ProxmoxConnectionError(
                f"Missing Proxmox environment variables: {', '.join(missing)}"
            )

        try:
            self._client = ProxmoxAPI(
                self.host,
                user=self.user,
                token_name=self.token_name,
                token_value=self.token_value,
                verify_ssl=self.verify_ssl,
            )
            self._client.version.get()
        except Exception as exc:
            self._client = None
            raise ProxmoxConnectionError(
                "Could not connect to Proxmox API"
            ) from exc

        return self._client

    def node_api(self):
        return self.connect().nodes(self.node)

    def lxc_api(self, container_id: int):
        return self.node_api().lxc(container_id)

    def get_version(self) -> dict[str, Any]:
        try:
            return self.connect().version.get()
        except ResourceException as exc:
            raise self.api_error(exc) from exc
        except Exception as exc:
            raise ProxmoxConnectionError("Could not get Proxmox version") from exc

    def get_node_status(self) -> dict[str, Any]:
        """Return the current node status directly from the Proxmox API."""
        try:
            return self.node_api().status.get()
        except ResourceException as exc:
            raise self.api_error(exc) from exc
        except Exception as exc:
            raise ProxmoxConnectionError("Could not get Proxmox node status") from exc

    def list_nodes(self) -> list[dict[str, Any]]:
        try:
            return self.connect().nodes.get()
        except ResourceException as exc:
            raise self.api_error(exc) from exc
        except Exception as exc:
            raise ProxmoxConnectionError("Could not list Proxmox nodes") from exc

    def list_storage(self) -> list[dict[str, Any]]:
        try:
            return self.node_api().storage.get()
        except ResourceException as exc:
            raise self.api_error(exc) from exc
        except Exception as exc:
            raise ProxmoxConnectionError("Could not list Proxmox storage") from exc

    def list_storage_content(
        self,
        content: str | None = None,
        storages: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """List content from every storage configured on the selected node."""
        items: list[dict[str, Any]] = []

        try:
            storage_list = storages if storages is not None else self.list_storage()
            for storage in storage_list:
                storage_name = storage.get("storage")
                if not storage_name:
                    continue

                params = {"content": content} if content else {}
                items.extend(
                    self.node_api().storage(storage_name).content.get(**params)
                )
            return items
        except ResourceException as exc:
            raise self.api_error(exc) from exc
        except Exception as exc:
            raise ProxmoxConnectionError(
                "Could not list Proxmox storage content"
            ) from exc

    def list_networks(self) -> list[NetworkBridge]:
        try:
            networks = self.node_api().network.get(type="bridge")
            return [
                self.network_bridge_from_data(network)
                for network in networks
                if self.is_bridge_network(network)
            ]
        except ResourceException as exc:
            if self.can_fallback(exc):
                return self.list_networks_shell()
            raise self.api_error(exc) from exc
        except ShellExecutionError:
            raise
        except Exception as exc:
            raise ProxmoxConnectionError("Could not list Proxmox networks") from exc

    def list_networks_shell(self) -> list[NetworkBridge]:
        result = self.shell_executor.pvesh(
            "get",
            f"/nodes/{self.node}/network",
            "--type",
            "bridge",
            "--output-format",
            "json",
        )
        networks = json.loads(result.stdout)

        return [
            self.network_bridge_from_data(network)
            for network in networks
            if self.is_bridge_network(network)
        ]

    def list_network_interfaces(self) -> list[dict[str, Any]]:
        """List all node network interfaces, including bridges."""
        try:
            return self.node_api().network.get()
        except ResourceException as exc:
            raise self.api_error(exc) from exc
        except Exception as exc:
            raise ProxmoxConnectionError(
                "Could not list Proxmox network interfaces"
            ) from exc

    def list_container_runtime_data(self) -> list[dict[str, Any]]:
        """Return the live LXC summary supplied by Proxmox for this node."""
        try:
            return self.node_api().lxc.get()
        except ResourceException as exc:
            raise self.api_error(exc) from exc
        except Exception as exc:
            raise ProxmoxConnectionError(
                "Could not list Proxmox container runtime data"
            ) from exc

    def get_container_runtime_data(self, container_id: int) -> dict[str, Any]:
        """Return the current runtime data for one LXC container."""
        try:
            return self.lxc_api(container_id).status.current.get()
        except ResourceException as exc:
            if self.is_not_found(exc):
                raise ContainerNotFoundError(
                    f"Container {container_id} not found"
                ) from exc
            raise self.api_error(exc) from exc
        except Exception as exc:
            raise ProxmoxConnectionError(
                "Could not get Proxmox container runtime data"
            ) from exc

    def next_container_id(self) -> int:
        try:
            return int(self.connect().cluster.nextid.get())
        except ResourceException as exc:
            raise self.api_error(exc) from exc

    def first_storage_id(self, storages: list[dict[str, Any]] | None = None) -> str:
        storage_list = storages if storages is not None else self.list_storage()

        # Prioritize storages supporting container rootdirs
        for storage in storage_list:
            storage_id = storage.get("storage")
            if storage_id and self.storage_supports_containers(storage):
                return storage_id

        # Fallback to the first storage ID if none explicitly say they support rootdir
        for storage in storage_list:
            storage_id = storage.get("storage")
            if storage_id:
                return storage_id

        raise ProxmoxAPIError("No Proxmox storage found for container creation")

    def template_storages(self, storages: list[dict[str, Any]] | None = None) -> list[str]:
        storage_list = storages if storages is not None else self.list_storage()
        return [
            storage["storage"]
            for storage in storage_list
            if storage.get("storage") and self.storage_supports_templates(storage)
        ]

    @staticmethod
    def storage_supports_templates(storage: dict[str, Any]) -> bool:
        content = storage.get("content")
        if not content:
            return True
        return "vztmpl" in str(content).split(",")

    @staticmethod
    def storage_supports_containers(storage: dict[str, Any]) -> bool:
        content = storage.get("content")
        if not content:
            return True
        return "rootdir" in str(content).split(",")

    def wait_for_task(self, task_id, timeout_seconds: int = 600):
        if not task_id:
            return

        for _ in range(timeout_seconds):
            status = self.node_api().tasks(str(task_id)).status.get()

            if status.get("status") == "stopped":
                if status.get("exitstatus") not in {None, "OK"}:
                    raise ProxmoxAPIError(
                        f"Proxmox task failed: {status.get('exitstatus')}"
                    )
                return

            sleep(1)

        raise ProxmoxAPIError("Timed out waiting for Proxmox task")

    @staticmethod
    def api_error(exc: ResourceException) -> ProxmoxAPIError:
        status_code = getattr(exc, "status_code", None)
        msg = str(exc)

        if status_code == 403 or "Permission check failed" in msg or "403 Forbidden" in msg:
            match = re.search(r"Permission check failed \(([^,]+),\s*([^)]+)\)", msg)
            path = match.group(1).strip() if match else None
            perm = match.group(2).strip() if match else None
            return ProxmoxPermissionError(
                message=msg,
                required_permission=perm,
                path=path,
            )

        return ProxmoxAPIError(message=msg, status_code=status_code)

    @staticmethod
    def is_not_found(exc: ResourceException) -> bool:
        return getattr(exc, "status_code", None) == 404

    @staticmethod
    def can_fallback(exc: ResourceException) -> bool:
        return getattr(exc, "status_code", None) in {400, 404, 501, 595}

    @classmethod
    def network_bridge_from_data(cls, data: dict[str, Any]) -> NetworkBridge:
        return NetworkBridge(
            name=data.get("iface") or data.get("name"),
            active=cls.proxmox_bool(data.get("active")),
        )

    @staticmethod
    def is_bridge_network(data: dict[str, Any]) -> bool:
        network_type = data.get("type")
        return bool(data.get("iface") or data.get("name")) and network_type in {
            None,
            "bridge",
            "OVSBridge",
        }

    @staticmethod
    def proxmox_bool(value) -> bool:
        if isinstance(value, str):
            return value.lower() in {"1", "true", "yes", "on"}
        return bool(value)

    @staticmethod
    def bytes_to_mb(value) -> int:
        if value is None:
            return 0
        return int(int(value) / 1024 / 1024)

    @staticmethod
    def bytes_to_gb(value) -> int | None:
        if value is None:
            return None
        return int(int(value) / 1024 / 1024 / 1024)

    @staticmethod
    def int_or_none(value) -> int | None:
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @classmethod
    def size_to_bytes(cls, value: str) -> int | None:
        normalized = value.strip().upper()
        multipliers = {
            "K": 1024,
            "KB": 1024,
            "M": 1024 ** 2,
            "MB": 1024 ** 2,
            "G": 1024 ** 3,
            "GB": 1024 ** 3,
        }

        for suffix, multiplier in multipliers.items():
            if normalized.endswith(suffix):
                number = normalized.removesuffix(suffix)
                return int(float(number) * multiplier)

        return cls.int_or_none(normalized)

    @staticmethod
    def cpu_percent(value) -> float | None:
        if value is None:
            return None
        return round(float(value) * 100, 2)

    @staticmethod
    def env_bool(name: str, default: bool) -> bool:
        value = os.getenv(name)
        if value is None:
            return default
        return value.lower() in {"1", "true", "yes", "on"}

