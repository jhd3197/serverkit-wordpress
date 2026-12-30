"""What a site owner may put into a new environment.

The panel builds a compose file and an nginx config out of these values and
runs both as root, so every one of them has to be checked first.
"""
# --- standalone-repo harness (see tests/README.md) --------------------------
import os as _os
import sys as _sys

import pytest as _pytest

_sys.path.insert(0, _os.path.dirname(_os.path.realpath(__file__)))
import _wp_support  # noqa: E402

_EXT = _wp_support.load_ext()


@_pytest.fixture(autouse=True)
def _wp_plugin(app):
    """Mount the extension (row + blueprints + core hooks) on the test app."""
    _wp_support.ensure_plugin(app)
# ----------------------------------------------------------------------------
import json

import pytest
import yaml

from factories import headers_for, make_application, make_user

PROJECTS = '/api/v1/wordpress/projects'
WordPressEnvService = _EXT['wordpress_env_service'].WordPressEnvService
MOUNT_THE_HOST = '512M\n    privileged: true\n    volumes:\n      - /:/host'


def _site(owner, name, **overrides):
    from app import db
    from app.models import WordPressSite
    service = make_application(db, name=name, user_id=owner.id,
                               root_path=f'/srv/apps/{name}')
    site = WordPressSite(application_id=service.id, **{
        'is_production': True, 'environment_type': 'production', **overrides})
    db.session.add(site)
    db.session.commit()
    return site


@pytest.fixture
def owner(app):
    from app import db
    return make_user(db, 'alice')


@pytest.fixture
def site(owner):
    return _site(owner, 'alice-shop')


@pytest.fixture
def stacks(monkeypatch, tmp_path):
    """Let the panel write its real compose files, but never start one."""
    from app.services.environment_docker_service import EnvironmentDockerService
    monkeypatch.setattr(EnvironmentDockerService, 'APPS_DIR', str(tmp_path))
    monkeypatch.setattr(EnvironmentDockerService, '_find_available_port', classmethod(lambda cls: 8123))
    monkeypatch.setattr(EnvironmentDockerService, 'start_environment', classmethod(
        lambda cls, path: {'success': False, 'error': 'not in tests'}))
    monkeypatch.setattr(EnvironmentDockerService, 'restart_environment', classmethod(
        lambda cls, path: {'success': True}))
    written = []
    generate = EnvironmentDockerService.generate_compose_file

    def record(*args, **kwargs):
        result = generate(*args, **kwargs)
        with open(result['compose_path'], encoding='utf-8') as f:
            written.append(yaml.safe_load(f))
        return result
    monkeypatch.setattr(EnvironmentDockerService, 'generate_compose_file', staticmethod(record))
    monkeypatch.setattr(EnvironmentDockerService, 'destroy_environment', classmethod(
        lambda cls, path, remove_volumes=False: {'success': True}))
    return written


def _create(client, site, owner, **config):
    return client.post(f'{PROJECTS}/{site.id}/environments', headers=headers_for(owner),
                       json={'type': 'staging', 'clone_db': False, **config})


@pytest.mark.parametrize('limits', [
    {'memory_limit': MOUNT_THE_HOST},
    {'memory': MOUNT_THE_HOST},
    {'db_cpus': "1'\n    privileged: true #"},
    {'wp_port': '80:80"\n    privileged: true #'},
    {'db_password': 'x\nCOMPOSE_FILE=/tmp/other.yml'},
    ['memory'],
])
def test_limits_cannot_add_lines_to_the_compose_file(client, owner, site, stacks, limits):
    reply = _create(client, site, owner, resource_limits=limits)
    assert reply.status_code == 400
    assert stacks == []

    result = WordPressEnvService.create_environment(
        site.id, 'staging', {'isolated': True, 'resource_limits': limits}, owner.id)
    assert not result['success']
    assert stacks == []


def test_documented_limits_reach_the_compose_file(client, owner, site, stacks):
    _create(client, site, owner, resource_limits={
        'memory': '768M', 'cpus': '1.5', 'db_memory': '1g', 'db_cpus': 0.5})
    services = stacks[0]['services']
    limits = {name: services[name]['deploy']['resources']['limits'] for name in ('wordpress', 'db')}
    assert limits == {'wordpress': {'memory': '768m', 'cpus': '1.5'},
                      'db': {'memory': '1g', 'cpus': '0.5'}}


def test_changed_limits_are_checked_too(client, owner, site, stacks, tmp_path):
    from app import db
    compose = tmp_path / 'wp-alice-shop' / 'staging' / 'docker-compose.yml'
    compose.parent.mkdir(parents=True)
    compose.write_text('services:\n  wordpress:\n    image: wordpress\n  db:\n    image: mysql\n')
    staging = _site(owner, 'alice-staging', is_production=False,
                    environment_type='staging', production_site_id=site.id,
                    compose_project_name='alice-shop', container_prefix='alice-shop-staging')
    url = f'{PROJECTS}/{site.id}/environments/{staging.id}/resources'

    refused = client.put(url, json={'memory': {'privileged': True}}, headers=headers_for(owner))
    assert refused.status_code == 400
    assert 'privileged' not in compose.read_text()

    changed = client.put(url, json={'memory': '256M'}, headers=headers_for(owner))
    assert changed.status_code == 200
    db.session.refresh(staging)
    assert json.loads(staging.resource_limits) == {'memory': '256m'}
    limits = yaml.safe_load(compose.read_text())['services']['wordpress']['deploy']['resources']
    assert limits == {'limits': {'memory': '256m'}}
