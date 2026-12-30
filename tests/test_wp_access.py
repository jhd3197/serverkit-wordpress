"""Who may see, create and delete WordPress sites and environments."""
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
import pytest

from factories import headers_for, make_application, make_user, make_workspace

WordPressService = _EXT['wordpress_service'].WordPressService

SITES = '/api/v1/wordpress/sites'


def _site(owner, name, **overrides):
    from app import db
    from app.models import WordPressSite
    app_fields = {'name': name, 'root_path': f'/srv/apps/{name}', 'user_id': owner.id}
    if 'workspace_id' in overrides:
        app_fields['workspace_id'] = overrides.pop('workspace_id')
    service = make_application(db, **app_fields)
    site = WordPressSite(application_id=service.id, **{
        'is_production': True, 'environment_type': 'production', **overrides})
    db.session.add(site)
    db.session.commit()
    return site


@pytest.fixture
def tenants(app):
    """Two developers, each with their own site."""
    from types import SimpleNamespace
    from app import db
    alice, bob = make_user(db, 'alice'), make_user(db, 'bob')
    return SimpleNamespace(alice=alice, bob=bob,
                           alices=_site(alice, 'alice-shop'), bobs=_site(bob, 'bob-shop'))


def _listed(client, headers):
    return {s['application']['name']
            for s in client.get(SITES, headers=headers).get_json()['sites']}


def test_the_site_list_holds_only_what_the_caller_may_open(client, auth_headers, tenants):
    from app import db
    from app.services.resource_grant_service import ResourceGrantService
    viewer = make_user(db, 'val', role='viewer')

    assert _listed(client, headers_for(tenants.alice)) == {'alice-shop'}
    assert _listed(client, headers_for(viewer)) == set()
    assert _listed(client, auth_headers) == {'alice-shop', 'bob-shop'}

    ResourceGrantService.grant(viewer.id, 'application', tenants.bobs.application_id,
                               role='viewer')
    assert _listed(client, headers_for(viewer)) == {'bob-shop'}


def test_a_workspace_does_not_widen_the_site_list(client, tenants):
    from app import db
    from app.services.workspace_service import WorkspaceService
    shared = make_workspace(db, 'agency', created_by=tenants.bob.id)
    WorkspaceService.add_member(shared.id, tenants.alice.id)
    _site(tenants.bob, 'bob-agency', workspace_id=shared.id)
    _site(tenants.alice, 'alice-agency', workspace_id=shared.id)

    headers = {**headers_for(tenants.alice), 'X-Workspace-Id': str(shared.id)}
    assert _listed(client, headers) == {'alice-agency'}


@pytest.fixture
def created(monkeypatch):
    """Record every attempt to create a site or environment."""
    calls = []
    for name in ('create_site', 'import_site', 'clone_site', 'create_environment'):
        monkeypatch.setattr(WordPressService, name, classmethod(
            lambda cls, *args, _name=name, **kwargs: calls.append(_name) or {'success': True}))
    for service, method in (
            (_EXT['environment_pipeline'].EnvironmentPipelineService, 'create_project_environment'),
            (_EXT['git_wordpress_service'].GitWordPressService, 'create_dev_for_commit')):
        monkeypatch.setattr(service, method, classmethod(
            lambda cls, *args, _name=method, **kwargs: calls.append(_name) or {'success': True}))
    return calls


def _create_everything(client, site, headers):
    from io import BytesIO
    base = f'{SITES}/{site.id}'
    return [
        client.post(SITES, json={'name': 'new'}, headers=headers),
        client.post(f'{SITES}/import', headers=headers, data={
            'name': 'new', 'oldUrl': 'https://old.example', 'sql': (BytesIO(b'--'), 'dump.sql')}),
        client.post(f'{base}/clone', json={'name': 'copy'}, headers=headers),
        client.post(f'{base}/environments', json={'type': 'staging'}, headers=headers),
        client.post(f'/api/v1/wordpress/projects/{site.id}/environments',
                    json={'type': 'staging'}, headers=headers),
        client.post(f'{base}/git/dev-from-commit', json={'commit_sha': 'a' * 40}, headers=headers),
    ]


def test_a_read_only_account_creates_nothing(client, tenants, created):
    """Not even next to a site it owns: the new one would be its own too."""
    from app import db
    viewer = make_user(db, 'val', role='viewer')
    site = _site(viewer, 'val-shop')

    replies = _create_everything(client, site, headers_for(viewer))
    assert [r.status_code for r in replies] == [403] * 6
    assert created == []


def test_a_workspace_viewer_creates_nothing_in_it(client, tenants, created):
    from app import db
    from app.services.workspace_service import WorkspaceService
    shared = make_workspace(db, 'agency', created_by=tenants.bob.id)
    WorkspaceService.add_member(shared.id, tenants.alice.id, role='viewer')
    headers = {**headers_for(tenants.alice), 'X-Workspace-Id': str(shared.id)}

    replies = _create_everything(client, tenants.alices, headers)
    assert [r.status_code for r in replies] == [403] * 6
    assert created == []


def test_a_developer_still_creates_sites(client, tenants, created):
    replies = _create_everything(client, tenants.alices, headers_for(tenants.alice))
    assert {r.status_code for r in replies} == {201}
    assert len(created) == 6


def test_only_the_sites_own_environment_can_be_deleted(client, tenants, monkeypatch):
    from app import db
    torn_down = []
    monkeypatch.setattr(WordPressService, '_teardown_wp_site',
                        classmethod(lambda cls, site, **kw: torn_down.append(site.id)))
    bobs_staging = _site(tenants.bob, 'bob-shop-sta', is_production=False,
                         environment_type='staging', production_site_id=tenants.bobs.id)
    alices_staging = _site(tenants.alice, 'alice-shop-sta', is_production=False,
                           environment_type='staging', production_site_id=tenants.alices.id)
    db.session.commit()
    headers = headers_for(tenants.alice)
    url = f'{SITES}/{tenants.alices.id}/environments'

    foreign = client.delete(f'{url}/{bobs_staging.id}', headers=headers)
    missing = client.delete(f'{url}/99999', headers=headers)
    assert foreign.status_code == missing.status_code == 400
    assert foreign.get_json() == missing.get_json()
    assert torn_down == []

    assert client.delete(f'{url}/{alices_staging.id}', headers=headers).status_code == 200
    assert torn_down == [alices_staging.id]


COMPOSE = '''services:
  wordpress:
    image: serverkit-wp-runtime:x
    container_name: ${APP_NAME}
  db:
    image: mysql:8.4
'''


@pytest.fixture
def docker(monkeypatch, tmp_path):
    """Alice's stack and Bob's, both running. Returns the containers that
    commands went to."""
    import subprocess
    from types import SimpleNamespace
    from app.services.docker_service import DockerService
    rows = []
    for name in ('alice-shop', 'bob-shop-staging-wp'):
        folder = tmp_path / name
        folder.mkdir()
        (folder / 'docker-compose.yml').write_text(COMPOSE)
        (folder / '.env').write_text(f'APP_NAME={name}\n')
        rows += [{'name': name + suffix, 'service': service, 'state': 'running', 'working_dir': str(folder)}
                 for service, suffix in (('db', '-db'), ('wordpress', ''))]
    monkeypatch.setattr(DockerService, 'list_compose_containers',
                        classmethod(lambda cls, all_containers=False: rows))
    asked = []

    def run(cmd, *args, **kwargs):
        if cmd[:2] in (['docker', 'exec'], ['docker', 'logs']):
            asked.extend(part for part in cmd if any(part == row['name'] for row in rows))
        return SimpleNamespace(returncode=0, stdout='', stderr='')
    monkeypatch.setattr(subprocess, 'run', run)
    return asked


def test_renaming_a_service_does_not_reach_another_container(client, tenants, docker, tmp_path):
    """Commands and logs stay with the site's own container, whatever the
    owner calls the service."""
    from app import db
    service = tenants.alices.application
    service.root_path = str(tmp_path / 'alice-shop')
    db.session.commit()
    headers = headers_for(tenants.alice)
    renamed = client.put(f'/api/v1/apps/{service.id}', json={'name': 'bob-shop-staging-wp'}, headers=headers)
    assert renamed.status_code == 200, renamed.get_json()

    assert WordPressService.wp_cli(service.root_path, ['option', 'get', 'home'])['success']
    assert client.get(f'{SITES}/{tenants.alices.id}/analytics', headers=headers).status_code == 200
    assert len(docker) >= 3
    assert set(docker) == {'alice-shop'}


def test_a_preview_never_runs_commands_in_the_live_site(tenants, docker, tmp_path):
    """A preview folder is a copy, whose compose file still names the live
    container. Removing the preview drops its database."""
    from app import db
    service = tenants.alices.application
    service.root_path = str(tmp_path / 'alice-shop')
    db.session.commit()
    preview = str(tmp_path / 'alice-shop-preview-pr-5')
    WordPressService.create_preview_instance(tenants.alices, 5, domain='pr-5.example.com')
    assert (tmp_path / 'alice-shop-preview-pr-5' / 'docker-compose.yml').exists()
    del docker[:]
    assert not WordPressService.wp_cli(preview, ['db', 'drop', '--yes'])['success']
    WordPressService.destroy_preview_instance(tenants.alices, 5)
    assert docker == []


def test_a_service_without_a_stack_has_no_container(client, tenants, monkeypatch):
    """Anyone who may create a service picks its name, so the name alone must
    not open the logs of the container called that."""
    import subprocess
    made = client.post('/api/v1/apps', headers=headers_for(tenants.alice),
                       json={'name': 'bob-shop-staging-wp', 'app_type': 'wordpress'})
    assert made.status_code == 201
    monkeypatch.setattr(subprocess, 'run', lambda cmd, *a, **k: pytest.fail(f'ran {cmd}'))
    reply = client.get(f"{SITES}/{made.get_json()['app']['id']}/analytics", headers=headers_for(tenants.alice))
    assert reply.status_code == 200
    assert reply.get_json()['php_errors']['available'] is False
