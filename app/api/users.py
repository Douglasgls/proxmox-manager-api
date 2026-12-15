from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from app.core.dependencies import (
    get_auth_service,
    get_db,
)
from app.core.exceptions import DomainValidationError, InvalidToken
from app.dto.request.create_user import (
    CreateUserDTO,
)
from app.dto.response.user import AuthenticatedUserDTO
from app.models.user import User
from app.security.dependencies import bearer_scheme
from app.services.auth_service import AuthService


router = APIRouter()


@router.post("/users", response_model=AuthenticatedUserDTO)
def create(
    dto: CreateUserDTO,
    db: Session = Depends(get_db),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    service: AuthService = Depends(
        get_auth_service
    ),
):
    has_existing_users = db.query(User.id).first() is not None
    role_to_assign = "admin"

    if has_existing_users:
        if credentials is None or credentials.scheme.lower() != "bearer":
            raise InvalidToken("Missing bearer token")

        current_user = service.get_authenticated_user(credentials.credentials)
        if (current_user.role or "").lower() != "admin":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Permissão de administrador necessária.",
            )
        role_to_assign = dto.role

    try:
        return service.create_user(
            username=dto.username,
            password=dto.password,
            email=dto.email,
            role=role_to_assign,
        )
    except (DomainValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        )
