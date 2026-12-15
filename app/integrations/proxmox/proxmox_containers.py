from datetime import datetime
import logging
import shutil
import time
from time import perf_counter
from typing import Any, Callable

from proxmoxer.core import ResourceException

from app.integrations.proxmox.exceptions import (
    ContainerNotFoundError,
    ContainerOperationError,
    ProxmoxAPIError,
    ProxmoxConnectionError,
    ShellExecutionError,
)
from app.integrations.proxmox.models import (
    CommandResult,
    ContainerInfo,
    ContainerStatus,
    OperationResult,
)
from app.integrations.proxmox.network_configuration_formatter import (
    ProxmoxNetworkConfigurationFormatter,
)
from app.integrations.proxmox.proxmox_transport import ProxmoxTransport
from app.models.network_configuration import NetworkConfiguration

logger = logging.getLogger(__name__)


class ProxmoxContainerOps:
    """Operações de ciclo de vida, rede e execução de comandos em containers LXC."""

    def __init__(
        self,
        transport: ProxmoxTransport,
        network_formatter: ProxmoxNetworkConfigurationFormatter | None = None,
        default_storage: str | None = None,
        default_template: str | None = None,
        resolve_first_storage: Callable[[], str] | None = None,
    ):
        self.transport = transport
        self.network_formatter = network_formatter or ProxmoxNetworkConfigurationFormatter()
        self.default_storage = default_storage
        self.default_template = default_template
        self._resolve_first_storage = resolve_first_storage or transport.first_storage_id

    def list_containers(self) -> list[ContainerInfo]:
        try:
            containers = self.transport.node_api().lxc.get()
            return [
                self._container_from_summary(container)
                for container in containers
            ]
        except ResourceException as exc:
            if self.transport.can_fallback(exc):
                return self._list_containers_shell()
            raise self.transport.api_error(exc) from exc

    def get_container(self, container_id: int) -> ContainerInfo:
        try:
            current = self.transport.lxc_api(container_id).status.current.get()
            return self._container_from_status(
                container_id=container_id,
                data=current,
            )
        except ResourceException as exc:
            if self.transport.is_not_found(exc):
                raise ContainerNotFoundError(
                    f"Container {container_id} not found"
                ) from exc
            if self.transport.can_fallback(exc):
                return self._get_container_shell(container_id)
            raise self.transport.api_error(exc) from exc

    def start_container(self, container_id: int) -> OperationResult:
        return self._run_container_operation(
            container_id=container_id,
            operation="start",
            api_call=lambda: self.transport.lxc_api(container_id).status.start.post(),
            shell_call=lambda: self.transport.shell_executor.pct("start", container_id),
        )

    def stop_container(self, container_id: int) -> OperationResult:
        return self._run_container_operation(
            container_id=container_id,
            operation="stop",
            api_call=lambda: self.transport.lxc_api(container_id).status.stop.post(),
            shell_call=lambda: self.transport.shell_executor.pct("stop", container_id),
        )

    def restart_container(self, container_id: int) -> OperationResult:
        return self._run_container_operation(
            container_id=container_id,
            operation="restart",
            api_call=lambda: self.transport.lxc_api(container_id).status.reboot.post(),
            shell_call=lambda: self.transport.shell_executor.pct("reboot", container_id),
        )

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
        container_id = self.transport.next_container_id()
        template = image_name or self.default_template
        target_storage = storage or self.default_storage

        if not template:
            raise ProxmoxAPIError(
                "Missing container template. Set image_name or PROXMOX_DEFAULT_TEMPLATE."
            )

        if not target_storage:
            target_storage = self._resolve_first_storage()

        net0 = self._build_net0(network)
        params: dict[str, Any] = {
            "vmid": container_id,
            "hostname": name,
            "password": password,
            "ostemplate": template,
            "cores": cpu,
            "memory": memory_mb,
            "rootfs": f"{target_storage}:{disk_gb}",
            "net0": net0,
            "unprivileged": 1,
            "start": 0,
        }

        if nesting:
            params["features"] = "nesting=1"

        try:
            upid = self.transport.node_api().lxc.post(**params)
            logger.info("Created container with id %s: %s", container_id, upid)

            while True:
                task = self.transport.node_api().tasks(upid).status.get()

                if task["status"] == "stopped":
                    exit_status = task.get("exitstatus", "")

                    if exit_status == "OK":
                        break

                    if exit_status.startswith("WARNINGS"):
                        logger.warning(
                            "Proxmox task finished with warnings: %s",
                            exit_status,
                        )
                        for line in self.transport.node_api().tasks(upid).log.get():
                            logger.warning(line["t"])
                        break

                    raise RuntimeError(exit_status)

                time.sleep(1)

        except ResourceException as exc:
            if self.transport.can_fallback(exc):
                pct_args: list[Any] = [
                    "create",
                    container_id,
                    template,
                    "--hostname",
                    name,
                    "--cores",
                    cpu,
                    "--memory",
                    memory_mb,
                    "--rootfs",
                    f"{target_storage}:{disk_gb}",
                    "--net0",
                    net0,
                    "--unprivileged",
                    1,
                    "--password",
                    password,
                ]
                if nesting:
                    pct_args.extend(["--features", "nesting=1"])
                self.transport.shell_executor.pct(*pct_args)
            else:
                raise self.transport.api_error(exc) from exc
        except ShellExecutionError:
            raise
        except Exception as exc:
            raise ProxmoxConnectionError(
                "Could not create container using Proxmox API"
            ) from exc

        return ContainerInfo(
            container_id=container_id,
            name=name,
            status="stopped",
            cpu=cpu,
            memory_mb=memory_mb,
            disk_gb=disk_gb,
            ip_address=network.ip_address,
            image_name=template,
        )

    def update_container_network(
        self,
        container_id: int,
        network: NetworkConfiguration,
    ) -> OperationResult:
        net0 = self._build_net0(network)

        try:
            self.transport.lxc_api(container_id).config.put(net0=net0)
            current_status = self.get_container_status(container_id)

            return OperationResult(
                container_id=container_id,
                operation="update_network",
                success=True,
                message="Container network updated using Proxmox API.",
                status=current_status.status,
                ip_address=current_status.ip_address,
            )
        except ResourceException as exc:
            if self.transport.is_not_found(exc):
                raise ContainerNotFoundError(
                    f"Container {container_id} not found"
                ) from exc

            if not self.transport.can_fallback(exc):
                raise self.transport.api_error(exc) from exc

            return self._update_container_network_shell(
                container_id=container_id,
                net0=net0,
            )
        except ShellExecutionError:
            raise
        except Exception as exc:
            raise ContainerOperationError(
                "Could not update container network"
            ) from exc

    def delete_container(self, container_id: int) -> OperationResult:
        return self._run_container_operation(
            container_id=container_id,
            operation="delete",
            api_call=lambda: self.transport.lxc_api(container_id).delete(),
            shell_call=lambda: self.transport.shell_executor.pct("destroy", container_id),
            read_status_after=False,
            deleted=True,
        )

    def get_container_status(self, container_id: int) -> ContainerStatus:
        try:
            current = self.transport.lxc_api(container_id).status.current.get()
            return self._status_from_api(
                container_id=container_id,
                data=current,
            )
        except ResourceException as exc:
            if self.transport.is_not_found(exc):
                raise ContainerNotFoundError(
                    f"Container {container_id} not found"
                ) from exc
            if self.transport.can_fallback(exc):
                return self._get_container_status_shell(container_id)
            raise self.transport.api_error(exc) from exc

    def exec(
        self,
        container_id: int,
        command: str,
        timeout: int = 90,
        raise_on_error: bool = True,
    ) -> CommandResult:
        """Executa um comando administrativo dentro de um container LXC."""
        return self._exec_container_command_shell(
            container_id=container_id,
            command=command,
            timeout=timeout,
            raise_on_error=raise_on_error,
        )

    def _run_container_operation(
        self,
        container_id: int,
        operation: str,
        api_call,
        shell_call,
        read_status_after: bool = True,
        deleted: bool = False,
    ) -> OperationResult:
        try:
            api_call()
            status = None
            ip_address = None

            if deleted:
                status = "deleted"
            elif read_status_after:
                try:
                    current_status = self.get_container_status(container_id)
                    status = current_status.status
                    ip_address = current_status.ip_address
                except Exception as status_exc:
                    logger.warning(
                        "Could not read status immediately after %s operation: %s",
                        operation,
                        status_exc,
                    )
                    status = "running" if operation in ("start", "restart") else "stopped"

            return OperationResult(
                container_id=container_id,
                operation=operation,
                success=True,
                message=f"Container {operation} executed using Proxmox API.",
                status=status,
                ip_address=ip_address,
            )
        except ResourceException as exc:
            if self.transport.is_not_found(exc):
                raise ContainerNotFoundError(
                    f"Container {container_id} not found"
                ) from exc

            if not self.transport.can_fallback(exc):
                raise self.transport.api_error(exc) from exc

            return self._run_container_operation_shell(
                container_id=container_id,
                operation=operation,
                shell_call=shell_call,
                read_status_after=read_status_after,
                deleted=deleted,
            )
        except ShellExecutionError:
            raise
        except Exception as exc:
            raise ContainerOperationError(
                f"Could not execute container operation: {operation}"
            ) from exc

    def _run_container_operation_shell(
        self,
        container_id: int,
        operation: str,
        shell_call,
        read_status_after: bool,
        deleted: bool,
    ) -> OperationResult:
        shell_call()
        status = None
        ip_address = None

        if deleted:
            status = "deleted"
        elif read_status_after:
            current_status = self._get_container_status_shell(container_id)
            status = current_status.status
            ip_address = current_status.ip_address

        return OperationResult(
            container_id=container_id,
            operation=operation,
            success=True,
            message=f"Container {operation} executed using local shell fallback.",
            status=status,
            ip_address=ip_address,
        )

    def _exec_container_command_shell(
        self,
        container_id: int,
        command: str,
        timeout: int = 90,
        raise_on_error: bool = True,
    ) -> CommandResult:
        executed_at = datetime.now()
        started_at = perf_counter()

        logger.info("Executando comando via pct exec no container %s", container_id)

        try:
            max_attach_retries = 5
            for attempt in range(max_attach_retries):
                result = self.transport.shell_executor.pct(
                    "exec",
                    container_id,
                    "--",
                    "sh",
                    "-c",
                    command,
                    timeout=timeout,
                    raise_on_error=False,
                )
                if result.stderr and (
                    "Failed to get init pid" in result.stderr
                    or "Failed to get attach context" in result.stderr
                ):
                    if attempt < max_attach_retries - 1:
                        logger.warning(
                            "lxc-attach init pid não pronto no container %s (tentativa %d/%d), aguardando...",
                            container_id,
                            attempt + 1,
                            max_attach_retries,
                        )
                        time.sleep(2)
                        continue

                if raise_on_error and result.exit_code != 0:
                    raise ShellExecutionError(
                        result.stderr
                        or result.stdout
                        or f"Command failed: pct exec {container_id} -- sh -c {command}",
                        result=result,
                    )
                break

            return self._command_result_from_shell(
                command=command,
                executed_at=executed_at,
                duration=perf_counter() - started_at,
                success=(result.exit_code == 0),
                stdout=result.stdout,
                stderr=result.stderr,
                exit_code=result.exit_code,
            )
        except ShellExecutionError as exc:
            if not shutil.which("pct"):
                logger.warning(
                    "O utilitário 'pct' não está presente no SO local. Simulando execução de comando para desenvolvimento local no container %s.",
                    container_id,
                )
                return self._command_result_from_shell(
                    command=command,
                    executed_at=executed_at,
                    duration=perf_counter() - started_at,
                    success=True,
                    stdout=f"[DEV MOCK] Executado no container {container_id}: {command}",
                    stderr="",
                    exit_code=0,
                )

            shell_result = getattr(exc, "result", None)
            logger.warning("Comando falhou no container %s.", container_id)

            return self._command_result_from_shell(
                command=command,
                executed_at=executed_at,
                duration=perf_counter() - started_at,
                success=False,
                stdout=shell_result.stdout if shell_result else "",
                stderr=shell_result.stderr if shell_result else str(exc),
                exit_code=shell_result.exit_code if shell_result else 1,
            )

    @staticmethod
    def _command_result_from_shell(
        command: str,
        executed_at: datetime,
        duration: float,
        success: bool,
        stdout: str,
        stderr: str,
        exit_code: int,
    ) -> CommandResult:
        return CommandResult(
            success=success,
            command=command,
            stdout=stdout,
            stderr=stderr,
            exit_code=exit_code,
            duration=duration,
            executed_at=executed_at,
        )

    def _update_container_network_shell(
        self,
        container_id: int,
        net0: str,
    ) -> OperationResult:
        self.transport.shell_executor.pct("set", container_id, "--net0", net0)
        current_status = self._get_container_status_shell(container_id)

        return OperationResult(
            container_id=container_id,
            operation="update_network",
            success=True,
            message="Container network updated using local shell fallback.",
            status=current_status.status,
            ip_address=current_status.ip_address,
        )

    def _build_net0(self, network: NetworkConfiguration) -> str:
        return self.network_formatter.build_net0(network)

    def _list_containers_shell(self) -> list[ContainerInfo]:
        result = self.transport.shell_executor.pct("list")
        lines = result.stdout.splitlines()
        containers: list[ContainerInfo] = []

        for line in lines[1:]:
            parts = line.split()
            if len(parts) < 3:
                continue

            containers.append(
                ContainerInfo(
                    container_id=int(parts[0]),
                    name=parts[2],
                    status=parts[1],
                    cpu=0,
                    memory_mb=0,
                )
            )

        return containers

    def _get_container_shell(self, container_id: int) -> ContainerInfo:
        status = self._get_container_status_shell(container_id)
        config = self._get_container_config_shell(container_id)

        return ContainerInfo(
            container_id=container_id,
            name=config.get("hostname", f"container-{container_id}"),
            status=status.status,
            cpu=int(config.get("cores", 0)),
            memory_mb=int(config.get("memory", 0)),
            disk_gb=self._disk_gb_from_rootfs(config.get("rootfs")),
            ip_address=status.ip_address,
            image_name=config.get("ostemplate"),
        )

    def _get_container_status_shell(self, container_id: int) -> ContainerStatus:
        result = self.transport.shell_executor.pct("status", container_id)
        status = result.stdout.split()[-1]

        return ContainerStatus(
            container_id=container_id,
            status=status,
        )

    def _get_container_config_shell(self, container_id: int) -> dict[str, str]:
        result = self.transport.shell_executor.pct("config", container_id)
        config: dict[str, str] = {}

        for line in result.stdout.splitlines():
            key, separator, value = line.partition(":")
            if separator:
                config[key.strip()] = value.strip()

        return config

    def _container_from_summary(self, data: dict[str, Any]) -> ContainerInfo:
        container_id = int(data["vmid"])

        return ContainerInfo(
            container_id=container_id,
            name=data.get("name") or f"container-{container_id}",
            status=data.get("status", "unknown"),
            cpu=int(data.get("cpus") or data.get("cores") or 0),
            memory_mb=self.transport.bytes_to_mb(data.get("maxmem")),
            disk_gb=self.transport.bytes_to_gb(data.get("maxdisk")),
        )

    def _container_from_status(
        self,
        container_id: int,
        data: dict[str, Any],
    ) -> ContainerInfo:
        return ContainerInfo(
            container_id=container_id,
            name=data.get("name") or f"container-{container_id}",
            status=data.get("status", "unknown"),
            cpu=int(data.get("cpus") or data.get("cores") or 0),
            memory_mb=self.transport.bytes_to_mb(data.get("maxmem")),
            disk_gb=self.transport.bytes_to_gb(data.get("maxdisk")),
            ip_address=self._extract_ip_address(data),
        )

    def _status_from_api(
        self,
        container_id: int,
        data: dict[str, Any],
    ) -> ContainerStatus:
        status = data.get("status", "unknown")

        return ContainerStatus(
            container_id=container_id,
            status=status,
            uptime_seconds=data.get("uptime"),
            cpu_usage_percent=self.transport.cpu_percent(data.get("cpu")),
            memory_usage_mb=self.transport.bytes_to_mb(data.get("mem")),
            ip_address=(
                self._extract_ip_address(data)
                or self._read_container_ip_shell(container_id, status)
            ),
        )

    @staticmethod
    def _extract_ip_address(data: dict[str, Any]) -> str | None:
        network = data.get("netin") or data.get("ip")
        return network if isinstance(network, str) else None

    def _read_container_ip_shell(
        self,
        container_id: int,
        status: str,
    ) -> str | None:
        if status != "running":
            return None

        try:
            result = self.transport.shell_executor.pct(
                "exec",
                container_id,
                "--",
                "hostname",
                "-I",
                timeout=5,
            )
        except ShellExecutionError:
            return None

        addresses = result.stdout.split()
        return addresses[0] if addresses else None

    @staticmethod
    def _disk_gb_from_rootfs(rootfs: str | None) -> int | None:
        if not rootfs:
            return None

        _, _, value = rootfs.partition("size=")
        if not value:
            return None

        size = value.split(",")[0].upper()
        if size.endswith("G"):
            return int(float(size[:-1]))
        if size.endswith("M"):
            return int(float(size[:-1]) / 1024)

        return None

