import ipaddress
import re
import shlex
from abc import ABC, abstractmethod
from typing import Any
from app.components.base_components import BaseComponent
from app.models.component import ComponentCategory
from app.provision.plan import ProvisionPlan
from app.provision.step import ProvisionStep

_SAFE_CONTAINER_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")
_SAFE_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class DockerApplicationComponent(BaseComponent, ABC):
    """Classe base para componentes executados como aplicação Docker no container LXC."""

    def __init__(self, config: dict[str, Any] | None = None):
        self.config = config or {}

    @property
    def category(self) -> str:
        return ComponentCategory.DOCKER_APPS.value

    @property
    @abstractmethod
    def image(self) -> str:
        """Imagem Docker a ser executada."""

    @property
    def default_container_name(self) -> str:
        """Nome padrão do container Docker para esta aplicação."""
        return f"{self.slug}-app"

    @property
    def container_name(self) -> str:
        """Nome do container Docker (customizado via config ou o padrão da aplicação)."""
        user_val = self.config.get("container_name")
        if user_val and str(user_val).strip():
            name = str(user_val).strip()
        else:
            name = self.default_container_name

        if not _SAFE_CONTAINER_NAME_RE.fullmatch(name):
            raise ValueError(
                f"Nome de container Docker inválido: '{name}'. Use apenas letras, números, '.', '_' e '-'."
            )
        return name

    @property
    @abstractmethod
    def default_container_port(self) -> int:
        """Porta interna padrão exposta pela aplicação no container Docker."""

    @property
    def default_host_port(self) -> int:
        return self.default_container_port

    @property
    def default_host(self) -> str:
        return "0.0.0.0"

    @property
    def default_restart_policy(self) -> str:
        return "unless-stopped"

    @property
    def container_port(self) -> int:
        user_val = self.config.get("container_port")
        if user_val is not None:
            try:
                port = int(user_val)
                if 1 <= port <= 65535:
                    return port
            except (ValueError, TypeError):
                pass
            raise ValueError(
                f"A porta interna do container (container_port={user_val}) é inválida. Deve ser um número inteiro entre 1 e 65535."
            )

        try:
            default_port = self.default_container_port
            if default_port is not None:
                port = int(default_port)
                if 1 <= port <= 65535:
                    return port
        except (ValueError, TypeError, NotImplementedError):
            pass

        raise ValueError(
            f"Porta interna do container (container_port) não definida para a aplicação '{getattr(self, 'name', 'desconhecida')}'."
        )

    @property
    def host_port(self) -> int:
        val = self.config.get("host_port", self.default_host_port)
        try:
            port = int(val)
            if 1 <= port <= 65535:
                return port
        except (ValueError, TypeError):
            pass
        raise ValueError(
            f"A porta publicada no host (host_port={val}) é inválida. Deve ser um número inteiro entre 1 e 65535."
        )

    @property
    def host(self) -> str:
        val = str(self.config.get("host", self.default_host)).strip()
        try:
            ipaddress.ip_address(val)
        except ValueError as exc:
            raise ValueError(
                f"Endereço de host inválido: '{val}'. Informe um IP IPv4 ou IPv6 válido."
            ) from exc
        return val

    @property
    def restart_policy(self) -> str:
        val = str(self.config.get("restart_policy", self.default_restart_policy))
        if val not in ("always", "unless-stopped", "on-failure", "no"):
            raise ValueError(f"Política de restart inválida: '{val}'. Valores permitidos: always, unless-stopped, on-failure, no.")
        return val

    @property
    def is_web_app(self) -> bool:
        """Indica se a aplicação possui interface Web (HTTP)."""
        return True

    @property
    def protocol(self) -> str:
        """Protocolo principal da aplicação ('http' ou 'tcp')."""
        return "http"

    @property
    def website_url(self) -> str | None:
        return None

    @property
    def documentation_url(self) -> str | None:
        return None

    @property
    def default_env_vars(self) -> dict[str, str]:
        return {}

    @property
    def default_volumes(self) -> list[str]:
        return []

    @property
    def extra_ports(self) -> list[str]:
        """Portas secundárias para mapeamento no container Docker (ex: '7359:7359/udp')."""
        return []

    @property
    def env_vars_schema(self) -> list[dict[str, Any]]:
        """Esquema de variáveis de ambiente para orientação e validação no front-end."""
        return []

    @property
    def volumes_schema(self) -> list[dict[str, Any]]:
        """Esquema de volumes de persistência da aplicação."""
        return []

    @property
    def env_vars(self) -> dict[str, str]:
        """Retorna o dicionário mesclado de variáveis de ambiente."""
        merged = dict(self.default_env_vars)
        user_env = self.config.get("env") or self.config.get("env_vars") or {}
        if isinstance(user_env, dict):
            for k, v in user_env.items():
                if v is not None:
                    merged[str(k)] = str(v)
        elif isinstance(user_env, list):
            for item in user_env:
                if "=" in str(item):
                    k, v = str(item).split("=", 1)
                    merged[k.strip()] = v.strip()
        return merged

    @property
    def volumes(self) -> list[str]:
        """Retorna a lista de volumes mapeados."""
        user_vols = self.config.get("volumes")
        if user_vols:
            if isinstance(user_vols, list):
                return [str(v) for v in user_vols]
            elif isinstance(user_vols, dict):
                return [f"{k}:{v}" for k, v in user_vols.items()]
        return list(self.default_volumes)

    def validate_config(self) -> None:
        """Valida se todas as portas, identificadores e variáveis de ambiente obrigatórias foram fornecidas corretamente."""
        _ = self.container_name
        _ = self.host
        _ = self.host_port
        _ = self.container_port
        _ = self.restart_policy

        effective_envs = self.env_vars
        for key in effective_envs:
            if not _SAFE_ENV_KEY_RE.fullmatch(key):
                raise ValueError(
                    f"Nome de variável de ambiente inválido: '{key}'."
                )

        for vol in self.volumes:
            if not vol or "\x00" in vol or "\n" in vol or "\r" in vol:
                raise ValueError(f"Mapeamento de volume inválido: '{vol}'.")

        for schema in self.env_vars_schema:
            if schema.get("required"):
                name = schema.get("name")
                val = effective_envs.get(name)
                if not val or not str(val).strip():
                    raise ValueError(
                        f"A variável de ambiente obrigatória '{name}' não foi informada para a aplicação '{self.name}'."
                    )

    def get_effective_config(self) -> dict[str, Any]:
        """Retorna a configuração efetivamente utilizada nesta instância."""
        return {
            "container_name": self.container_name,
            "host": self.host,
            "host_port": self.host_port,
            "container_port": self.container_port,
            "restart_policy": self.restart_policy,
            "env": self.env_vars,
            "volumes": self.volumes,
        }

    @property
    def version_command(self) -> str | None:
        """Comando opcional a ser executado via docker exec (ex: 'docker exec redis-app redis-server -v')."""
        return None

    def get_installed_version(self, session: Any) -> str | None:
        """Consulta a versão real da aplicação Docker rodando no container LXC."""
        # 1. Tenta comando de versão específico da aplicação se configurado
        if self.version_command:
            try:
                res = session.exec(self.version_command, timeout=30, raise_on_error=False)
                if res and res.exit_code == 0 and res.stdout:
                    ver = self._extract_version_string(res.stdout)
                    if ver:
                        return ver
            except Exception:
                pass

        quoted_name = shlex.quote(self.container_name)

        # 2. Tenta obter o rótulo de versão org.opencontainers.image.version via docker inspect
        try:
            cmd = f"docker inspect --format '{{{{index .Config.Labels \"org.opencontainers.image.version\"}}}}' {quoted_name}"
            res = session.exec(cmd, timeout=30, raise_on_error=False)
            if res and res.exit_code == 0 and res.stdout.strip():
                lbl = res.stdout.strip()
                if lbl and lbl != "<no value>":
                    return lbl
        except Exception:
            pass

        # 3. Tenta inspecionar variáveis de ambiente do container Docker procurando por *_VERSION
        try:
            cmd = f"docker inspect --format '{{{{range .Config.Env}}}}{{{{println .}}}}{{{{end}}}}' {quoted_name}"
            res = session.exec(cmd, timeout=30, raise_on_error=False)
            if res and res.exit_code == 0 and res.stdout:
                for line in res.stdout.splitlines():
                    if "_VERSION=" in line or line.startswith("VERSION="):
                        val = line.split("=", 1)[1].strip()
                        ver = self._extract_version_string(val)
                        if ver:
                            return ver
        except Exception:
            pass

        # 4. Fallback: obtém a tag da imagem a partir do container (ex: 'redis:7-alpine' -> '7-alpine')
        try:
            cmd = f"docker inspect --format '{{{{.Config.Image}}}}' {quoted_name}"
            res = session.exec(cmd, timeout=30, raise_on_error=False)
            if res and res.exit_code == 0 and res.stdout.strip():
                img_name = res.stdout.strip()
                if ":" in img_name:
                    tag = img_name.split(":", 1)[1]
                    if tag:
                        return tag
                return img_name
        except Exception:
            pass

        return None

    @staticmethod
    def _extract_version_string(output: str) -> str | None:
        """Extrai o padrão numérico de versão a partir da saída de um comando."""
        text = output.strip()
        if not text:
            return None
        match = re.search(r"(\d+\.\d+(?:\.\d+)?(?:[~+.\-\w]+)?)", text)
        if match:
            return match.group(1)
        return text.splitlines()[0] if text else None

    def metadata(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "slug": self.slug,
            "category": self.category,
            "description": getattr(self, "description", ""),
            "version": "latest",
            "image": self.image,
            "container_name": self.container_name,
            "is_web_app": self.is_web_app,
            "protocol": self.protocol,
            "website_url": self.website_url,
            "documentation_url": self.documentation_url,
            "default_config": {
                "host": self.default_host,
                "host_port": self.default_host_port,
                "container_port": self.default_container_port,
                "restart_policy": self.default_restart_policy,
                "env": self.default_env_vars,
                "volumes": self.default_volumes,
            },
            "env_vars_schema": self.env_vars_schema,
            "volumes_schema": self.volumes_schema,
        }

    def get_plan(self) -> ProvisionPlan:
        self.validate_config()

        quoted_name = shlex.quote(self.container_name)
        quoted_name_filter = shlex.quote(f"name={self.container_name}")
        quoted_restart = shlex.quote(self.restart_policy)
        quoted_image = shlex.quote(self.image)

        port_mapping = shlex.quote(f"{self.host}:{self.host_port}:{self.container_port}")
        extra_ports_str = ""
        if self.extra_ports:
            extra_ports_str = " " + " ".join(f"-p {shlex.quote(p)}" for p in self.extra_ports)

        env_args = ""
        if self.env_vars:
            env_args = " " + " ".join(
                f"-e {shlex.quote(f'{k}={v}')}" for k, v in self.env_vars.items()
            )

        vol_args = ""
        if self.volumes:
            vol_args = " " + " ".join(f"-v {shlex.quote(v)}" for v in self.volumes)

        # 1. Garantir que o runtime Docker está instalado no LXC (idempotente)
        docker_install_cmd = (
            "if ! command -v docker >/dev/null 2>&1; then "
            "export DEBIAN_FRONTEND=noninteractive && "
            "apt-get -o Acquire::Check-Valid-Until=false -o Acquire::Check-Date=false update && "
            "apt-get install -y --no-install-recommends ca-certificates curl gnupg && "
            "install -m 0755 -d /etc/apt/keyrings && "
            "curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc && "
            "chmod a+r /etc/apt/keyrings/docker.asc && "
            "echo \"deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $(. /etc/os-release && echo \"$VERSION_CODENAME\") stable\" | tee /etc/apt/sources.list.d/docker.list > /dev/null && "
            "apt-get -o Acquire::Check-Valid-Until=false -o Acquire::Check-Date=false update && "
            "apt-get install -y --no-install-recommends docker-ce docker-ce-cli containerd.io && "
            "systemctl enable --now docker; "
            "fi"
        )

        docker_validate_cmd = "docker info >/dev/null 2>&1 || docker version"

        # 2. Execução idempotente do container da aplicação Docker
        app_run_cmd = (
            f"if ! docker ps -q --filter {quoted_name_filter} --filter \"status=running\" | grep -q .; then "
            f"if docker ps -aq --filter {quoted_name_filter} | grep -q .; then "
            f"docker start {quoted_name}; "
            f"else "
            f"docker run -d --name {quoted_name} --restart {quoted_restart} -p {port_mapping}{extra_ports_str}{env_args}{vol_args} {quoted_image}; "
            f"fi; "
            f"fi"
        )

        # 3. Validação do container da aplicação Docker
        app_validate_cmd = (
            f"docker ps --filter {quoted_name_filter} --filter \"status=running\" | grep -q {quoted_name} && "
            f"[ \"$(docker inspect -f '{{{{.State.Running}}}}' {quoted_name} 2>/dev/null)\" = \"true\" ]"
        )

        step = ProvisionStep(
            component_name=self.name,
            install_commands=[
                docker_install_cmd,
                app_run_cmd,
            ],
            validation_commands=[
                docker_validate_cmd,
                app_validate_cmd,
            ],
        )

        return ProvisionPlan(
            name=f"{self.name.capitalize()} Docker Application Provision Plan",
            description=f"Plano de provisionamento para a aplicação Docker {self.name}",
            steps=[step],
        )
