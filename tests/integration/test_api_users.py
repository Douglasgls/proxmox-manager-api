from app.models.user import User


def test_create_user_success(client):
    """Bootstrap inicial (0 usuários no banco) permite criar o primeiro admin."""
    response = client.post(
        "/api/users",
        json={
            "username": "joaosilva",
            "password": "Password123!",
            "email": "joao@example.com",
            "role": "admin",
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["username"] == "joaosilva"
    assert data["email"] == "joao@example.com"
    assert "id" in data
    assert "password" not in data
    assert "password_hash" not in data


def test_create_user_requires_auth_when_users_already_exist(client, test_user):
    response = client.post(
        "/api/users",
        json={
            "username": "attacker",
            "password": "Password123!",
            "email": "attacker@example.com",
            "role": "admin",
        },
    )
    assert response.status_code == 401


def test_create_user_requires_admin_role(client, db, test_user, password_manager, jwt_manager):
    viewer = User(
        username="viewer_user",
        email="viewer@example.com",
        password_hash=password_manager.hash("Secret123!"),
        is_active=True,
        role="viewer",
    )
    db.add(viewer)
    db.commit()
    db.refresh(viewer)
    viewer_token = jwt_manager.create_access_token(user_id=viewer.id, subject=viewer.email)

    response = client.post(
        "/api/users",
        json={
            "username": "new_user",
            "password": "Password123!",
            "email": "new@example.com",
            "role": "admin",
        },
        headers={"Authorization": f"Bearer {viewer_token}"},
    )
    assert response.status_code == 403


def test_create_user_duplicate_username_returns_400(client, test_user, auth_headers):
    response = client.post(
        "/api/users",
        json={
            "username": test_user.username,
            "password": "Password123!",
            "email": "another_email@example.com",
            "role": "admin",
        },
        headers=auth_headers,
    )
    assert response.status_code == 400
    assert "Usuário já existe" in response.json()["detail"]


def test_create_user_duplicate_email_returns_400(client, test_user, auth_headers):
    response = client.post(
        "/api/users",
        json={
            "username": "different_username",
            "password": "Password123!",
            "email": test_user.email,
            "role": "admin",
        },
        headers=auth_headers,
    )
    assert response.status_code == 400
    assert "Este e-mail já está em uso" in response.json()["detail"]
