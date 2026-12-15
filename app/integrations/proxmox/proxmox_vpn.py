import os
import tempfile
import time
from typing import Callable

from app.integrations.proxmox.models import ConfigureVpnResult, ContainerStatus, OperationResult
from app.integrations.proxmox.shell_executor import ShellExecutor


class ProxmoxVpnConfigurator:
    """Configura arquivos /etc/pve/lxc/{id}.conf para suporte a VPNs (TUN + keyctl/nesting)."""

    REQ_CGROUP = "lxc.cgroup2.devices.allow: c 10:200 rwm"
    REQ_MOUNT = "lxc.mount.entry: /dev/net/tun dev/net/tun none bind,create=file"
    REQUIRED_FEATURES = {"keyctl=1", "nesting=1"}

    def __init__(
        self,
        shell_executor: ShellExecutor,
        get_container_status: Callable[[int], ContainerStatus],
        restart_container: Callable[[int], OperationResult],
    ):
        self.shell_executor = shell_executor
        self._get_container_status = get_container_status
        self._restart_container = restart_container

    def configure_container_for_vpn(self, container_id: int) -> ConfigureVpnResult:
        """
        Configura um container LXC para suportar VPNs (Tailscale, WireGuard, etc.).
        Verifica a configuracao, torna a operacao idempotente e reinicia se necessario.
        """
        messages = ["Preparing container", "Checking LXC configuration"]
        conf_path = f"/etc/pve/lxc/{container_id}.conf"

        read_result = self.shell_executor.run(["cat", conf_path])
        lines = read_result.stdout.splitlines()

        has_cgroup = False
        has_mount = False
        features_idx = -1
        features_line = ""

        for i, line in enumerate(lines):
            clean_line = line.strip()
            if clean_line == self.REQ_CGROUP:
                has_cgroup = True
            elif clean_line == self.REQ_MOUNT:
                has_mount = True
            elif clean_line.startswith("features:"):
                features_idx = i
                features_line = clean_line

        changed = False

        if not has_cgroup:
            lines.append(self.REQ_CGROUP)
            changed = True

        if not has_mount:
            lines.append(self.REQ_MOUNT)
            changed = True

        if features_idx != -1:
            parts = features_line.split(":", 1)
            current_features_str = parts[1].strip() if len(parts) > 1 else ""
            current_features = {
                f.strip() for f in current_features_str.split(",") if f.strip()
            }

            missing_features = self.REQUIRED_FEATURES - current_features
            if missing_features:
                current_features.update(missing_features)
                lines[features_idx] = f"features: {','.join(current_features)}"
                changed = True
        else:
            lines.append(f"features: {','.join(self.REQUIRED_FEATURES)}")
            changed = True

        restarted = False

        if changed:
            messages.append("Enabling VPN support")
            new_content = "\n".join(lines) + "\n"

            with tempfile.NamedTemporaryFile("w", delete=False) as f:
                f.write(new_content)
                temp_path = f.name

            try:
                self.shell_executor.run(["cp", temp_path, conf_path])
            finally:
                os.remove(temp_path)

            status = self._get_container_status(container_id)
            if status.status == "running":
                messages.append("Restarting container")
                self._restart_container(container_id)
                restarted = True

                for _ in range(30):
                    current = self._get_container_status(container_id)
                    if current.status == "running":
                        break
                    time.sleep(1)

                # Aguarda 3 segundos adicionais para a pilha de rede e DNS do container inicializarem
                time.sleep(3)

        messages.append("Container ready")

        return ConfigureVpnResult(
            changed=changed,
            restarted=restarted,
            messages=messages,
        )

