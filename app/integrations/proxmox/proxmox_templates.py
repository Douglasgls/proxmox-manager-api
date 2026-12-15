from typing import Any

from proxmoxer.core import ResourceException

from app.integrations.proxmox.exceptions import (
    ProxmoxAPIError,
    ProxmoxConnectionError,
    ShellExecutionError,
)
from app.integrations.proxmox.models import TemplateOperationResult
from app.integrations.proxmox.proxmox_transport import ProxmoxTransport
from app.models.os_template import OsTemplate


class ProxmoxTemplateOps:
    """Operações de listagem, download e remoção de templates LXC no Proxmox VE."""

    def __init__(self, transport: ProxmoxTransport):
        self.transport = transport

    def list_available_templates(self) -> list[OsTemplate]:
        try:
            templates = self.transport.node_api().aplinfo.get()
            return [
                self._available_template_from_data(template)
                for template in templates
            ]
        except ResourceException as exc:
            if self.transport.can_fallback(exc):
                return self._list_available_templates_shell()
            raise self.transport.api_error(exc) from exc
        except ShellExecutionError:
            raise
        except Exception as exc:
            raise ProxmoxConnectionError(
                "Could not list available Proxmox templates"
            ) from exc

    def list_installed_templates(
        self,
        storages: list[str] | None = None,
    ) -> list[OsTemplate]:
        templates: list[OsTemplate] = []
        target_storages = storages if storages is not None else self.transport.template_storages()

        for storage in target_storages:
            templates.extend(self._list_installed_templates_by_storage(storage))

        return templates

    def download_template(
        self,
        storage: str,
        template: str,
    ) -> TemplateOperationResult:
        try:
            task_id = self.transport.node_api().aplinfo.post(
                storage=storage,
                template=template,
            )
            self.transport.wait_for_task(task_id)

            return TemplateOperationResult(
                operation="download_template",
                success=True,
                message="Template downloaded using Proxmox API.",
                storage=storage,
                template=template,
                task_id=str(task_id),
            )
        except ResourceException as exc:
            if self.transport.can_fallback(exc):
                return self._download_template_shell(
                    storage=storage,
                    template=template,
                )
            raise self.transport.api_error(exc) from exc
        except ProxmoxAPIError:
            raise
        except ShellExecutionError:
            raise
        except Exception as exc:
            raise ProxmoxConnectionError(
                "Could not download Proxmox template"
            ) from exc

    def delete_template(self, template: str) -> TemplateOperationResult:
        storage = self._template_storage(template)

        try:
            self.transport.node_api().storage(storage).content(template).delete()

            return TemplateOperationResult(
                operation="delete_template",
                success=True,
                message="Template deleted using Proxmox API.",
                storage=storage,
                template=template,
            )
        except ResourceException as exc:
            if self.transport.can_fallback(exc):
                return self._delete_template_shell(template)
            raise self.transport.api_error(exc) from exc
        except ShellExecutionError:
            raise
        except Exception as exc:
            raise ProxmoxConnectionError(
                "Could not delete Proxmox template"
            ) from exc

    def _list_installed_templates_by_storage(self, storage: str) -> list[OsTemplate]:
        try:
            templates = self.transport.node_api().storage(storage).content.get(
                content="vztmpl"
            )
            return [
                self._installed_template_from_data(template, storage)
                for template in templates
                if template.get("content") in {None, "vztmpl"}
            ]
        except ResourceException as exc:
            if self.transport.can_fallback(exc):
                return self._list_installed_templates_shell(storage)
            raise self.transport.api_error(exc) from exc

    def _list_available_templates_shell(self) -> list[OsTemplate]:
        result = self.transport.shell_executor.pveam("available")
        templates: list[OsTemplate] = []

        for line in result.stdout.splitlines():
            filename = self._template_filename_from_line(line)
            if filename:
                templates.append(
                    self._template_from_filename(
                        filename=filename,
                        downloaded=False,
                        source="available",
                    )
                )

        return templates

    def _list_installed_templates_shell(self, storage: str) -> list[OsTemplate]:
        result = self.transport.shell_executor.pveam("list", storage)
        templates: list[OsTemplate] = []

        for line in result.stdout.splitlines():
            volume_id = self._template_volume_id_from_line(line)
            if not volume_id:
                continue

            template_storage = self._template_storage(volume_id)
            filename = self._template_filename(volume_id)
            templates.append(
                self._template_from_filename(
                    filename=filename,
                    storage=template_storage,
                    downloaded=True,
                    source="installed",
                    size=self._template_size_from_line(line),
                )
            )

        return templates

    def _download_template_shell(
        self,
        storage: str,
        template: str,
    ) -> TemplateOperationResult:
        self.transport.shell_executor.pveam(
            "download",
            storage,
            template,
            timeout=600,
        )

        return TemplateOperationResult(
            operation="download_template",
            success=True,
            message="Template downloaded using local shell fallback.",
            storage=storage,
            template=template,
        )

    def _delete_template_shell(self, template: str) -> TemplateOperationResult:
        self.transport.shell_executor.pveam("remove", template)

        return TemplateOperationResult(
            operation="delete_template",
            success=True,
            message="Template deleted using local shell fallback.",
            storage=self._template_storage(template),
            template=template,
        )

    def _available_template_from_data(self, data: dict[str, Any]) -> OsTemplate:
        filename = (
            data.get("template")
            or data.get("package")
            or data.get("filename")
        )
        return self._template_from_filename(
            filename=filename,
            distribution=data.get("os"),
            version=data.get("version"),
            description=data.get("headline") or data.get("description"),
            downloaded=False,
            size=data.get("size"),
            source="available",
        )

    def _installed_template_from_data(
        self,
        data: dict[str, Any],
        storage: str,
    ) -> OsTemplate:
        volume_id = data.get("volid") or data.get("volume")
        filename = self._template_filename(volume_id)

        return self._template_from_filename(
            filename=filename,
            storage=storage,
            downloaded=True,
            size=data.get("size"),
            source="installed",
        )

    def _template_from_filename(
        self,
        filename: str,
        distribution: str | None = None,
        version: str | None = None,
        description: str | None = None,
        storage: str | None = None,
        downloaded: bool = False,
        size: int | None = None,
        source: str | None = None,
    ) -> OsTemplate:
        return OsTemplate(
            name=self._template_name(filename),
            filename=filename,
            distribution=distribution or self._template_distribution(filename),
            version=version or self._template_version(filename),
            architecture=self._template_architecture(filename),
            description=description,
            storage=storage,
            downloaded=downloaded,
            size=self.transport.int_or_none(size),
            source=source,
        )

    @staticmethod
    def _template_name(filename: str) -> str:
        return (
            filename
            .removesuffix(".tar.zst")
            .removesuffix(".tar.xz")
            .removesuffix(".tar.gz")
        )

    def _template_distribution(self, filename: str) -> str | None:
        parts = self._template_name(filename).split("-")
        return parts[0] if parts else None

    def _template_version(self, filename: str) -> str | None:
        parts = self._template_name(filename).split("-")
        return parts[1] if len(parts) >= 2 else None

    def _template_architecture(self, filename: str) -> str | None:
        _, separator, architecture = self._template_name(filename).rpartition("_")
        return architecture if separator else None

    @staticmethod
    def _template_filename(template: str | None) -> str:
        if not template:
            raise ProxmoxAPIError("Missing template filename")
        return template.rsplit("/", 1)[-1]

    @staticmethod
    def _template_storage(template: str) -> str:
        storage, separator, _ = template.partition(":")
        if not separator:
            raise ProxmoxAPIError("Template reference must include storage")
        return storage

    def _template_filename_from_line(self, line: str) -> str | None:
        for part in reversed(line.split()):
            if self._looks_like_template_filename(part):
                return self._template_filename(part)
        return None

    @staticmethod
    def _template_volume_id_from_line(line: str) -> str | None:
        for part in line.split():
            if ":" in part and "vztmpl/" in part:
                return part
        return None

    def _template_size_from_line(self, line: str) -> int | None:
        parts = line.split()
        if len(parts) < 2:
            return None
        return self.transport.size_to_bytes(parts[-1])

    @staticmethod
    def _looks_like_template_filename(value: str) -> bool:
        return any(
            value.endswith(ext)
            for ext in (".tar.zst", ".tar.xz", ".tar.gz")
        )

