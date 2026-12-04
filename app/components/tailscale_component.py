import shlex
from typing import Any
from app.components.native_component import NativeComponent
from app.core.settings import get_tailscale_version
from app.provision.plan import ProvisionPlan
from app.provision.step import ProvisionStep


class TailscaleComponent(NativeComponent):
    """Componente responsavel por instalar o Tailscale (categoria native)."""

    @property
    def name(self) -> str:
        return "Tailscale"

    @property
    def version_command(self) -> str:
        return "tailscale version"

    @property
    def package_name(self) -> str:
        return "tailscale"

    def get_plan(self) -> ProvisionPlan:
        version = get_tailscale_version()
        package_spec = shlex.quote(f"tailscale={version}")
        step = ProvisionStep(
            component_name=self.name,
            install_commands=[
                "export DEBIAN_FRONTEND=noninteractive && "
                "apt-get -o Acquire::Check-Valid-Until=false -o Acquire::Check-Date=false update && "
                "apt-get install -y --no-install-recommends ca-certificates curl gnupg && "
                "install -d -m 0755 /usr/share/keyrings && "
                "curl --retry 5 --retry-delay 2 --retry-connrefused -fsSL https://pkgs.tailscale.com/stable/debian/bookworm.noarmor.gpg "
                "-o /usr/share/keyrings/tailscale-archive-keyring.gpg && "
                "curl --retry 5 --retry-delay 2 --retry-connrefused -fsSL https://pkgs.tailscale.com/stable/debian/bookworm.tailscale-keyring.list "
                "-o /etc/apt/sources.list.d/tailscale.list && "
                "apt-get -o Acquire::Check-Valid-Until=false -o Acquire::Check-Date=false update && "
                "(apt-mark unhold tailscale 2>/dev/null || true) && "
                f"apt-get install -y --no-install-recommends --allow-downgrades {package_spec} && "
                "apt-mark hold tailscale"
            ],
            validation_commands=[
                "tailscale version"
            ],
        )
        return ProvisionPlan(
            name="Tailscale Provision Plan",
            description=f"Plano de instalação do Tailscale {version}",
            steps=[step],
        )

    def metadata(self) -> dict[str, Any]:
        return {
            "name": "Tailscale",
            "description": "Instala o Tailscale no sistema.",
            "version": "1.0.0",
        }
