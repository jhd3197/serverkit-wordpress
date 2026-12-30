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


@pytest.fixture
def hosts(app, monkeypatch):
    """Hostnames this panel already serves, one per way of claiming one."""
    from app import db
    from app.models.application_preview import ApplicationPreview
    from app.models.domain import Domain
    from app.models.exposed_service import ExposedService
    from app.services.nginx_service import NginxService
    from app.services.site_domain_service import SiteDomainService
    other = make_application(db, name='bob-shop', user_id=make_user(db, 'bob').id)
    monkeypatch.setattr(SiteDomainService, 'panel_host', classmethod(lambda cls: 'panel.example.com'))
    monkeypatch.setattr(NginxService, 'list_sites', classmethod(lambda cls: [
        {'name': 'wp-bob-shop-staging', 'domains': ['staging.bob.example.com']}]))
    db.session.add_all([
        Domain(name='Bob.example.com', application_id=other.id),
        ApplicationPreview(application_id=other.id, domain='pr-1.example.com', status='running', pr_number=1),
        ExposedService(hostname='tunnel.example.com', tunnel_id=1, port=80),
    ])
    db.session.commit()
    return ['panel.example.com', 'bob.example.com', 'BOB.example.com.', 'pr-1.example.com',
            'tunnel.example.com', 'staging.bob.example.com']


NOT_A_HOST = ['new.example.com; } server { listen 81', 'new.example.com:80; include /etc/x',
              'new.example.com\nreturn 200;', 'localhost', '203.0.113.9', '*.example.com',
              ['a.example.com']]


def test_an_environment_cannot_take_a_hostname_in_use(client, owner, site, stacks, hosts):
    for host in hosts:
        reply = _create(client, site, owner, domain=host)
        assert (host, reply.status_code) == (host, 400)
        result = WordPressEnvService.create_environment(site.id, 'development', {'domain': host}, owner.id)
        assert (host, result['success']) == (host, False)
    assert stacks == []


@pytest.mark.parametrize('host', NOT_A_HOST)
def test_an_environment_domain_is_only_a_hostname(client, owner, site, stacks, host):
    assert _create(client, site, owner, domain=host).status_code == 400
    assert not WordPressEnvService.create_environment(
        site.id, 'development', {'domain': host}, owner.id)['success']
    assert stacks == []


def test_the_suggested_hostname_must_be_free_too(client, owner, site, stacks, hosts):
    from app import db
    from app.models.domain import Domain
    db.session.add(Domain(name='example.com', application_id=site.application_id, is_primary=True))
    db.session.add(Domain(name='staging.example.com', application_id=99))
    db.session.commit()
    assert _create(client, site, owner).status_code == 400
    assert stacks == []

    _create(client, site, owner, domain='free.example.com')
    assert len(stacks) == 1


def test_a_new_site_cannot_take_a_hostname_in_use(client, owner, hosts, monkeypatch):
    from app.services.site_domain_service import SiteDomainService
    from app.services.template_service import TemplateService
    installs = []
    monkeypatch.setattr(TemplateService, 'install_template', classmethod(
        lambda cls, **kwargs: installs.append(kwargs['app_name']) or {'success': False, 'error': 'stop'}))
    monkeypatch.setattr(SiteDomainService, 'subdomain_for', classmethod(
        lambda cls, name, base=None: f'{name}.example.com'))

    def create(**fields):
        return client.post('/api/v1/wordpress/sites', headers=headers_for(owner),
                           json={'name': 'New Shop', **fields})
    for label in ('panel', 'bob', 'tunnel'):
        assert 'already in use' in create(subdomain=label).get_json()['error']
    for host in hosts + ['https://panel.example.com/']:
        assert 'already in use' in create(domain=host).get_json()['error']
    assert 'valid domain' in create(domain='203.0.113.9').get_json()['error']
    assert installs == []

    create(domain='https://New-Shop.example.net/')
    assert installs == ['new-shop']


def test_attaching_a_domain_keeps_the_sites_own_and_refuses_others(app, owner, site, hosts, monkeypatch):
    from app import db
    from app.models.domain import Domain
    from app.services.dns_provider_service import DNSProviderService
    WordPressService = _EXT['wordpress_service'].WordPressService
    db.session.add(Domain(name='alice.example.com', application_id=site.application_id))
    db.session.commit()
    records, published = [], []
    monkeypatch.setattr(DNSProviderService, 'ensure_a_record', classmethod(
        lambda cls, host, ip: records.append(host) or {'created': True}))
    monkeypatch.setattr(WordPressService, '_write_app_vhost', classmethod(
        lambda cls, service: published.append(service.name) or {}))

    def attach(host):
        return WordPressService.attach_custom_domain(site.application, host, migrate=False)
    for host in hosts:
        assert not attach(host)['success']
    assert (records, published) == ([], [])

    assert attach('alice.example.com')['success']
    assert records == ['alice.example.com']


@pytest.mark.parametrize('username', ['a:b', 'root:$1$x$y\nadmin', '', 'a' * 65, 7, None])
def test_a_basic_auth_name_is_one_field(client, owner, site, monkeypatch, username):
    from app import db
    from app.services.environment_domain_service import EnvironmentDomainService
    written = []
    monkeypatch.setattr(EnvironmentDomainService, 'enable_basic_auth', classmethod(
        lambda cls, *args: written.append(args[1]) or {'success': True, 'password_hash': 'x'}))
    site.container_prefix = 'alice-shop'
    db.session.commit()
    url = f'{PROJECTS}/{site.id}/environments/{site.id}/auth'

    assert client.post(url, json={'username': username}, headers=headers_for(owner)).status_code == 400
    assert written == []
    assert client.post(url, json={'username': 'dev@acme.io'}, headers=headers_for(owner)).status_code == 200
    assert client.post(url, json={}, headers=headers_for(owner)).status_code == 200
    assert written == ['dev@acme.io', 'admin']


@pytest.mark.parametrize('name', ['bob-shop', 'wp-bob-shop-staging', '../serverkit', '--privileged', 'a\nb', 'x' * 101])
def test_an_environment_cannot_take_a_name_in_use(client, owner, site, stacks, hosts, name):
    assert _create(client, site, owner, name=name).status_code == 400
    assert not WordPressEnvService.create_environment(
        site.id, 'development', {'name': name}, owner.id)['success']
    assert stacks == []

    _create(client, site, owner, name='Alice Shop (try 2)')
    assert len(stacks) == 1


def test_an_environment_cannot_overwrite_another_sites_stack(client, owner, stacks):
    """"bobs-blog" and "bobs--blog" become the same folder and containers."""
    from app import db
    bob = make_user(db, 'bob')
    blog = _site(bob, 'bobs-blog')
    _site(bob, 'bobs-blog staging', is_production=False, environment_type='staging',
          production_site_id=blog.id, compose_project_name='bobs-blog', container_prefix='bobs-blog-staging')
    mine = _site(owner, 'bobs--blog')
    nested = _site(owner, 'bobs')

    refused = _create(client, mine, owner)
    assert refused.status_code == 400
    assert 'already exists' in refused.get_json()['error']
    assert stacks == []
    _create(client, nested, owner)
    assert len(stacks) == 1


@pytest.mark.parametrize('branch', ['--upload-pack=x', 'a b', 'a..b', ['main']])
def test_an_environment_branch_is_only_a_branch(client, owner, site, stacks, branch):
    assert _create(client, site, owner, type='multidev', branch=branch).status_code == 400
    assert stacks == []


def test_deleting_a_site_leaves_other_vhosts(app, owner, site, monkeypatch):
    from app import db
    from app.models.domain import Domain
    from app.services.nginx_service import NginxService
    WordPressService = _EXT['wordpress_service'].WordPressService
    db.session.add(Domain(name='alice.example.com', application_id=site.application_id))
    second = _site(owner, 'wp-bob-shop-staging')
    third = _site(owner, 'serverkit')
    db.session.commit()
    monkeypatch.setattr(NginxService, 'list_sites', classmethod(lambda cls: [
        {'name': 'alice-shop', 'domains': ['alice.example.com', '*.alice.example.com']},
        {'name': 'wp-bob-shop-staging', 'domains': ['staging.bob.example.com']},
        {'name': 'serverkit', 'domains': []}]))
    deleted = []
    monkeypatch.setattr(NginxService, 'delete_site', classmethod(lambda cls, name: deleted.append(name)))
    for row in (site, second, third):
        WordPressService._teardown_wp_site(row)
    assert deleted == ['alice-shop']
