import shlex
import pytest

from app.components.postgresql_component import PostgresqlComponent


@pytest.mark.parametrize(
    "bad_path",
    [
        "/../pyproject.toml",
        "/%2e%2e/pyproject.toml",
        "//etc/passwd",
        "/../../etc/passwd",
        "/api/nonexistent",
    ],
)
def test_serve_spa_blocks_path_traversal(client, bad_path):
    response = client.get(bad_path)
    assert response.status_code == 404
    assert "root:x:0:0" not in response.text
    assert "[project]" not in response.text


def test_docker_component_rejects_invalid_container_name():
    comp = PostgresqlComponent(
        config={
            "container_name": "pg; rm -rf /",
            "env": {"POSTGRES_PASSWORD": "secret"},
        }
    )
    with pytest.raises(ValueError, match="Nome de container Docker inválido"):
        comp.get_plan()


def test_docker_component_rejects_invalid_host():
    comp = PostgresqlComponent(
        config={
            "host": "0.0.0.0; id",
            "env": {"POSTGRES_PASSWORD": "secret"},
        }
    )
    with pytest.raises(ValueError, match="Endereço de host inválido"):
        comp.get_plan()


def test_docker_component_rejects_invalid_env_key():
    comp = PostgresqlComponent(
        config={
            "env": {
                "POSTGRES_PASSWORD": "secret",
                "BAD;KEY": "value",
            }
        }
    )
    with pytest.raises(ValueError, match="Nome de variável de ambiente inválido"):
        comp.get_plan()


def test_docker_component_safely_quotes_special_chars_in_env_values():
    tricky_secret = 'p$ss"$(touch /tmp/pwn)`id`;echo'
    comp = PostgresqlComponent(
        config={
            "env": {"POSTGRES_PASSWORD": tricky_secret},
        }
    )
    plan = comp.get_plan()
    run_cmd = plan.steps[0].install_commands[1]
    expected_arg = f"-e {shlex.quote(f'POSTGRES_PASSWORD={tricky_secret}')}"
    assert expected_arg in run_cmd
    # Ensure it is single-quoted (no double-quoted expansion)
    assert f'-e POSTGRES_PASSWORD="{tricky_secret}"' not in run_cmd

