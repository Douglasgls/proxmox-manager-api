from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from app.access.dto import AccessTokenCreateRequestDTO, MAX_TOKEN_EXPIRATION_DAYS
from app.access.manager import AccessTokenManager
from app.access.model import AccessToken
from app.models.container import Container


def test_access_token_dto_requires_at_least_one_expiration_unit():
    with pytest.raises(ValidationError, match="pelo menos uma unidade de expiração"):
        AccessTokenCreateRequestDTO(description="sem expiracao")


def test_access_token_dto_rejects_excessive_combined_expiration():
    with pytest.raises(ValidationError, match=f"{MAX_TOKEN_EXPIRATION_DAYS} dias"):
        AccessTokenCreateRequestDTO(expires_in_days=365, expires_in_hours=1)


def test_access_token_dto_accepts_valid_combined_expiration():
    dto = AccessTokenCreateRequestDTO(
        description="acesso temporario",
        expires_in_days=1,
        expires_in_hours=2,
        expires_in_minutes=30,
    )
    assert dto.expires_in_days == 1
    assert dto.expires_in_hours == 2
    assert dto.expires_in_minutes == 30


def test_active_tokens_count_handles_naive_and_aware_datetimes():
    now_utc = datetime.now(timezone.utc)
    brt = timezone(timedelta(hours=-3))

    container = Container(
        container_number=101,
        name="ct-tz-test",
        password="secret",
    )
    container.access_tokens = [
        # Naive UTC no futuro -> ativo
        AccessToken(
            container_id="ct-1",
            token_hash="h1",
            active=True,
            revoked_at=None,
            expires_at=(now_utc + timedelta(hours=1)).replace(tzinfo=None),
        ),
        # Aware UTC no futuro -> ativo
        AccessToken(
            container_id="ct-1",
            token_hash="h2",
            active=True,
            revoked_at=None,
            expires_at=now_utc + timedelta(hours=2),
        ),
        # Aware com offset -03:00 no futuro -> ativo
        AccessToken(
            container_id="ct-1",
            token_hash="h3",
            active=True,
            revoked_at=None,
            expires_at=(now_utc + timedelta(hours=3)).astimezone(brt),
        ),
        # Aware expirado -> inativo
        AccessToken(
            container_id="ct-1",
            token_hash="h4",
            active=True,
            revoked_at=None,
            expires_at=now_utc - timedelta(minutes=5),
        ),
        # Revogado -> inativo
        AccessToken(
            container_id="ct-1",
            token_hash="h5",
            active=True,
            revoked_at=now_utc,
            expires_at=now_utc + timedelta(hours=4),
        ),
    ]

    assert container.active_tokens_count == 3


def test_list_tokens_metadata_rolls_back_and_propagates_commit_failure():
    now_utc = datetime.now(timezone.utc)
    expired_token = SimpleNamespace(
        id="tok-1",
        created_at=now_utc - timedelta(days=2),
        expires_at=now_utc - timedelta(minutes=1),
        active=True,
        last_used_at=None,
        description="expirado",
    )
    session = MagicMock()
    session.commit.side_effect = RuntimeError("db commit failed")

    service = MagicMock()
    service.list_by_container.return_value = [expired_token]
    service.repository.session = session

    manager = AccessTokenManager(service)
    with pytest.raises(RuntimeError, match="db commit failed"):
        manager.list_tokens_metadata("ct-1")

    session.rollback.assert_called_once()

