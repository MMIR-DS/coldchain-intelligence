import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_application_image_uses_non_root_user_and_single_dependency_manifest():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "USER 10001:10001" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "scripts/healthcheck.py" in dockerfile
    assert dockerfile.count("pip install") == 1
    assert "pip install --no-cache-dir paho-mqtt psycopg2-binary" not in dockerfile


def test_compose_simulator_uses_least_privilege_runtime():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    simulator = compose.split("  simulator:", 1)[1].split("\nvolumes:", 1)[0]
    assert 'user: "10001:10001"' in simulator
    assert "read_only: true" in simulator
    assert "no-new-privileges:true" in simulator
    assert "cap_drop:" in simulator
    assert "tmpfs:" in simulator


def test_environment_template_has_no_development_database_secret():
    env = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "coldchain_dev_change_me" not in env
    assert "POSTGRES_PASSWORD=" in env
    assert "GRAFANA_PASSWORD=" in env
    assert "COLDCHAIN_DB_URL=postgresql://" not in env


def test_dockerignore_excludes_secrets_and_local_state():
    ignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert ".env" in ignore
    assert "!.env.example" in ignore
    assert "*.db" in ignore
    assert ".git" in ignore
