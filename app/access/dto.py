from datetime import datetime, timedelta
from pydantic import BaseModel, Field, model_validator

MAX_TOKEN_EXPIRATION_DAYS = 365


class AccessTokenCreateRequestDTO(BaseModel):
    description: str | None = Field(default=None, max_length=255)
    expires_in_days: int | None = Field(default=None, ge=1, le=MAX_TOKEN_EXPIRATION_DAYS)
    expires_in_hours: int | None = Field(default=None, ge=1, le=MAX_TOKEN_EXPIRATION_DAYS * 24)
    expires_in_minutes: int | None = Field(default=None, ge=1, le=MAX_TOKEN_EXPIRATION_DAYS * 24 * 60)

    @model_validator(mode="after")
    def validate_expiration(self) -> "AccessTokenCreateRequestDTO":
        if (
            self.expires_in_days is None
            and self.expires_in_hours is None
            and self.expires_in_minutes is None
        ):
            raise ValueError(
                "Informe pelo menos uma unidade de expiração: expires_in_days, expires_in_hours ou expires_in_minutes."
            )

        total_duration = timedelta(
            days=self.expires_in_days or 0,
            hours=self.expires_in_hours or 0,
            minutes=self.expires_in_minutes or 0,
        )
        if total_duration > timedelta(days=MAX_TOKEN_EXPIRATION_DAYS):
            raise ValueError(
                f"A expiração combinada não pode exceder {MAX_TOKEN_EXPIRATION_DAYS} dias."
            )

        return self


class AccessTokenCreateResponseDTO(BaseModel):
    token: str
    expires_at: datetime
    created_at: datetime
    description: str | None = None


class AccessTokenMetadataDTO(BaseModel):
    id: str
    created_at: datetime
    expires_at: datetime
    active: bool
    last_used_at: datetime | None
    description: str | None = None


class AccessTokenRevokeResponseDTO(BaseModel):
    message: str


class ClientConnectionDTO(BaseModel):
    id: str
    hostname: str | None = None
    tailscale_ip: str | None = None
    online: bool = True
    status: str = "ACTIVE"
    last_seen: datetime | None = None
    created_at: datetime | None = None
