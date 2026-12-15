import asyncio
import logging

from app.cloud.auth_service import CloudAuthService
from app.cloud.connection_manager import CloudConnectionManager
from app.cloud.dispatcher import CloudDispatcher
from app.cloud.handlers.heartbeat import HeartbeatHandler
from app.cloud.handlers.system import SystemHandler
from app.cloud.handlers.sync import EnvironmentSyncHandler
from app.cloud.handlers.container_provision import ContainerProvisionHandler
from app.cloud.handlers.node_sync import NodeSyncHandler
from app.cloud.websocket_client import CloudWebSocketClient
from app.cloud.publisher import EnvironmentChangedPublisher

logger = logging.getLogger(__name__)


class CloudManager:
    """Fachada do módulo Cloud.

    Instancia todas as dependências e expõe start/stop.
    """

    def __init__(self) -> None:
        self._auth_service = CloudAuthService()
        self._ws_client = CloudWebSocketClient()
        self._dispatcher = CloudDispatcher()

        # Registrar handlers
        self._dispatcher.register("heartbeat", HeartbeatHandler.handle)
        self._dispatcher.register("system.info", SystemHandler.handle_info)
        self._dispatcher.register("environment.sync", EnvironmentSyncHandler.handle_sync)
        self._dispatcher.register("container.provision", ContainerProvisionHandler.handle_provision)
        self._dispatcher.register("node.created", NodeSyncHandler.handle_node_event)
        self._dispatcher.register("node.updated", NodeSyncHandler.handle_node_event)
        self._dispatcher.register("node.status_changed", NodeSyncHandler.handle_node_event)
        self._dispatcher.register("node.removed", NodeSyncHandler.handle_node_event)
        self._dispatcher.register("node.sync.response", NodeSyncHandler.handle_node_event)




        self._connection_manager = CloudConnectionManager(
            auth_service=self._auth_service,
            ws_client=self._ws_client,
            dispatcher=self._dispatcher,
        )

        self._publisher = EnvironmentChangedPublisher(self._connection_manager)

    @property
    def connection_manager(self) -> CloudConnectionManager:
        return self._connection_manager

    @property
    def is_connected(self) -> bool:
        """Indica se a conexão WebSocket com a Cloud está ativa."""
        return self._connection_manager.is_connected

    async def start(self) -> None:
        """Inicia a comunicação com a Cloud."""

        logger.info("CloudManager starting...")
        try:
            self._publisher.loop = asyncio.get_running_loop()
        except Exception as e:
            logger.warning("Failed to store running event loop: %s", e)
        await self._connection_manager.start()

    async def stop(self) -> None:
        """Encerra a comunicação com a Cloud."""

        logger.info("CloudManager stopping...")
        await self._connection_manager.stop()


# Singleton global
cloud_manager = CloudManager()
