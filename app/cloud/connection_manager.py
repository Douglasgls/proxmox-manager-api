import asyncio
import logging
import os

from websockets.exceptions import ConnectionClosed, InvalidStatus

from app.cloud.auth_service import CloudAuthService
from app.cloud.dispatcher import CloudDispatcher
from app.cloud.models import AgentSettings
from app.cloud.protocol import parse_message
from app.cloud.repository import AgentSettingsRepository
from app.cloud.websocket_client import CloudWebSocketClient
from app.database.session import SessionLocal

logger = logging.getLogger(__name__)

_BACKOFF_STEPS = [5, 10, 30, 60]


class CloudConnectionManager:
    """Orquestrador principal da conexão Agent ↔ Cloud.

    Responsável por:
    - verificar/renovar JWT
    - abrir WebSocket
    - iniciar loop de escuta
    - reconectar automaticamente com backoff
    - detectar perda de conexão
    """

    def __init__(
        self,
        auth_service: CloudAuthService,
        ws_client: CloudWebSocketClient,
        dispatcher: CloudDispatcher,
    ) -> None:
        self._auth_service = auth_service
        self._ws_client = ws_client
        self._dispatcher = dispatcher
        self._running = False
        self._listen_task: asyncio.Task | None = None
        self._reconnect_attempt = 0

    @property
    def is_connected(self) -> bool:
        """Indica se a conexão WebSocket com a Cloud está ativa."""
        return self._ws_client.is_connected

    async def start(self) -> None:
        """Ponto de entrada. Carrega settings, verifica JWT, conecta WS."""

        self._running = True

        settings = self._load_settings()

        if settings is None or not settings.environment_token_encrypted:
            logger.info(
                "Agent not registered yet. "
                "Waiting for Environment Token..."
            )
            return

        await self._connect_with_auth(settings)

    async def stop(self) -> None:
        """Para a conexão e o loop de escuta."""

        self._running = False

        if self._listen_task and not self._listen_task.done():
            self._listen_task.cancel()
            try:
                await self._listen_task
            except asyncio.CancelledError:
                pass

        await self._ws_client.close()
        logger.info("Cloud connection stopped")

    async def notify_registration(self, *, force_reconnect: bool = False) -> None:
        """Chamado quando o Environment Token é registrado ou solicita reconexão.

        Se o manager foi parado (ex.: após unlink), reativa _running automaticamente.
        Se force_reconnect=True e já havia conexão ativa (ex.: troca de token), encerra a anterior antes de reconectar.
        """

        if force_reconnect and self._ws_client.is_connected:
            await self.stop()

        self._running = True

        if self._ws_client.is_connected:
            return

        settings = self._load_settings()
        if settings and settings.environment_token_encrypted:
            logger.info("Environment Token registered. Starting connection...")
            await self._connect_with_auth(settings)

    async def send_message(self, message: str) -> None:
        """Envia uma mensagem formatada via WebSocket se conectado."""

        if not self._running or not self._ws_client.is_connected:
            logger.warning("WebSocket is not connected. Message not sent.")
            return

        print(f"\n[WS ENVIADO] Enviando mensagem via WebSocket: {message}\n")
        await self._ws_client.send(message)

    async def request_node_sync(self, environment_id: str | None = None) -> bool:
        """Envia solicitação de snapshot completo de nós (node.sync.request) para a Cloud."""
        if not self._running or not self._ws_client.is_connected:
            logger.warning("Cannot request node sync: WebSocket is not connected.")
            return False

        from uuid import uuid4
        import json
        payload = {
            "request_id": f"req_{uuid4().hex[:12]}",
            "origin": "agent",
            "type": "node.sync.request",
            "version": 1,
            "environment_id": environment_id,
            "payload": {}
        }
        await self.send_message(json.dumps(payload))
        return True

    async def _connect_with_auth(
        self,
        settings: AgentSettings,
        *,
        force_refresh: bool = False,
    ) -> None:
        """Garante JWT válido e abre conexão WebSocket."""

        cloud_url = os.getenv("CLOUD_URL")
        if not cloud_url:
            logger.error("CLOUD_URL is not configured")
            return

        try:
            settings = await self._ensure_jwt(
                settings,
                cloud_url,
                force_refresh=force_refresh,
            )
        except Exception as exc:
            logger.error("Authentication failed: %s", exc)
            self._schedule_reconnect()
            return

        if not self._running:
            return

        try:
            ws_url = self._build_ws_url(cloud_url)
            await self._ws_client.connect(ws_url, settings.jwt)
            
            if not self._running:
                await self._ws_client.close()
                return
                
            self._reconnect_attempt = 0
            self._listen_task = asyncio.create_task(self._listen_loop())
        except Exception as exc:
            auth_rejected = self._is_auth_rejection(exc)
            if auth_rejected:
                logger.warning("WebSocket handshake rejected authentication (%s). Will force JWT refresh.", exc)
            else:
                logger.error("WebSocket connection failed: %s", exc)
            self._schedule_reconnect(force_refresh=auth_rejected)

    async def _ensure_jwt(
        self,
        settings: AgentSettings,
        cloud_url: str,
        *,
        force_refresh: bool = False,
    ) -> AgentSettings:
        """Verifica se o JWT está válido. Renova se expirado ou se force_refresh=True."""

        if not force_refresh and settings.jwt and not self._auth_service.is_jwt_expired(settings.jwt_expires_at):
            logger.debug("JWT still valid")
            return settings

        logger.info("JWT expired, missing, or rejected. Authenticating...")

        jwt_token, expires_at, env_id = await self._auth_service.renew_jwt(
            settings,
            cloud_url,
        )

        with SessionLocal() as db:
            repository = AgentSettingsRepository(db)
            current = repository.get()
            if current:
                current.jwt = jwt_token
                current.jwt_expires_at = expires_at
                if env_id:
                    current.cloud_environment_id = env_id
                repository.update(current)
                return current

        return settings


    async def _listen_loop(self) -> None:
        """Loop de recebimento de mensagens. Dispatch para handlers."""

        logger.info("Listen loop started")

        try:
            while self._running:
                try:
                    raw = await self._ws_client.receive()
                    print(f"\n[WS RECEBIDO] Mensagem recebida via WebSocket: {raw}\n")
                except Exception as exc:
                    if self._running:
                        auth_rejected = self._is_auth_rejection(exc)
                        if auth_rejected:
                            logger.warning(
                                "WebSocket closed due to auth rejection (%s). Reconnecting with fresh JWT.",
                                exc,
                            )
                        else:
                            logger.warning("WebSocket receive error: %s", exc)
                        await self._reconnect(force_refresh=auth_rejected)
                    return

                message = parse_message(raw)
                if message is None:
                    continue

                await self._dispatcher.dispatch(
                    message,
                    self._ws_client.send,
                )

        except asyncio.CancelledError:
            logger.info("Listen loop cancelled")
        except Exception as exc:
            logger.error("Listen loop error: %s", exc)
            if self._running:
                await self._reconnect()

    async def _reconnect(self, *, force_refresh: bool = False) -> None:
        """Lógica de reconexão com backoff exponencial."""

        await self._ws_client.close()

        if not self._running:
            return

        delay = self._get_backoff_delay()
        logger.info(
            "Reconnecting in %ds (attempt %d)...",
            delay,
            self._reconnect_attempt + 1,
        )

        await asyncio.sleep(delay)
        self._reconnect_attempt += 1

        settings = self._load_settings()
        if settings and settings.environment_token_encrypted:
            await self._connect_with_auth(settings, force_refresh=force_refresh)

    def _schedule_reconnect(self, *, force_refresh: bool = False) -> None:
        """Agenda reconexão em background."""

        if self._running:
            asyncio.create_task(self._reconnect(force_refresh=force_refresh))

    @staticmethod
    def _is_auth_rejection(exc: Exception) -> bool:
        """Retorna True se o erro WebSocket indicar rejeição de autenticação/JWT."""
        if isinstance(exc, ConnectionClosed) and exc.rcvd is not None:
            return exc.rcvd.code == 1008
        if isinstance(exc, InvalidStatus):
            return exc.response.status_code in (401, 403)
        return False

    def _get_backoff_delay(self) -> int:
        """Retorna o delay de backoff baseado no número de tentativas."""

        index = min(self._reconnect_attempt, len(_BACKOFF_STEPS) - 1)
        return _BACKOFF_STEPS[index]

    @staticmethod
    def _build_ws_url(cloud_url: str) -> str:
        """Converte URL HTTP para URL WebSocket."""

        base = cloud_url.rstrip("/")
        if base.startswith("https://"):
            return base.replace("https://", "wss://", 1) + "/ws/agent"
        else:
            return base.replace("http://", "ws://", 1) + "/ws/agent"

    @staticmethod
    def _load_settings() -> AgentSettings | None:
        """Carrega AgentSettings do banco (sessão pontual)."""

        with SessionLocal() as db:
            repository = AgentSettingsRepository(db)
            settings = repository.get()

            if settings:
                # Garantir que os atributos estejam carregados antes de fechar a sessão
                _ = settings.environment_token_encrypted
                _ = settings.jwt
                _ = settings.jwt_expires_at
                db.expunge(settings)

            return settings
