"""A snapshot or backup belongs to one site, on disk as well."""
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
import os
from types import SimpleNamespace

import pytest

from factories import headers_for, make_application, make_user

SITES = '/api/v1/wordpress/sites'
WordPressService = _EXT['wordpress_service'].WordPressService
GitWordPressService = _EXT['git_wordpress_service'].GitWordPressService


def _site(owner, name, root):
    from app import db
    from app.models import WordPressSite
    service = make_application(db, name=name, user_id=owner.id, root_path=str(root))
    site = WordPressSite(application_id=service.id, is_production=True, environment_type='production',
                         db_name=name, db_user=name, git_repo_url='https://git.example.com/a.git')
    db.session.add(site)
    db.session.commit()
    return site


@pytest.fixture
def tenants(app, tmp_path):
    from app import db
    alice, bob = make_user(db, 'alice'), make_user(db, 'bob')
    return SimpleNamespace(alice=alice, bob=bob, alices=_site(alice, 'shop', tmp_path / 'shop'),
                           bobs=_site(bob, 'shop-two', tmp_path / 'shop-two'))


@pytest.fixture
def dumps(monkeypatch, tmp_path):
    """The panel's real snapshot code, with a dump that holds the database name."""
    from app.services import db_sync_service
    service = db_sync_service.DatabaseSyncService
    restored = []

    def dump(cmd, path, **kwargs):
        with open(path, 'w') as f:
            f.write(cmd[-1])
        return {'success': True}

    def load(cmd, path, **kwargs):
        with open(path) as f:
            restored.append((cmd[-1], f.read()))
        return {'success': True, 'output': ''}
    monkeypatch.setattr(service, 'SNAPSHOT_DIR', str(tmp_path / 'snapshots'))
    monkeypatch.setattr(service, '_ensure_dirs', classmethod(
        lambda cls: os.makedirs(cls.SNAPSHOT_DIR, exist_ok=True)))
    monkeypatch.setattr(service, '_run_mysql', classmethod(lambda cls, *a, **k: {'success': False}))
    monkeypatch.setattr(service, 'upload_snapshot_offsite', staticmethod(lambda path: None))
    monkeypatch.setattr(db_sync_service, 'run_to_gzip', dump)
    monkeypatch.setattr(db_sync_service, 'run_from_gzip', load)
    return restored


def _snapshot(client, site, owner, name='before update'):
    reply = client.post(f'{SITES}/{site.id}/snapshots', json={'name': name}, headers=headers_for(owner))
    assert reply.status_code == 201, reply.get_json()
    return reply.get_json()['snapshot']


def test_two_sites_never_share_a_snapshot_file(client, tenants, dumps):
    mine = _snapshot(client, tenants.alices, tenants.alice)
    theirs = _snapshot(client, tenants.bobs, tenants.bob)
    assert mine['name'] == theirs['name'] == 'before update'
    assert mine['file_path'] != theirs['file_path']

    url = f"{SITES}/{tenants.alices.id}/snapshots/{mine['id']}"
    assert client.post(f'{url}/restore', headers=headers_for(tenants.alice)).status_code == 200
    assert dumps == [('shop', 'shop')]


def test_automatic_snapshots_get_their_own_file_too(client, tenants, dumps):
    """Restoring takes one first, called after the snapshot's id: picking that
    name for a snapshot must not catch the other site's data."""
    theirs = _snapshot(client, tenants.bobs, tenants.bob)
    trap = _snapshot(client, tenants.alices, tenants.alice, name=f"pre_restore_{theirs['id']}")
    client.post(f"{SITES}/{tenants.bobs.id}/snapshots/{theirs['id']}/restore", headers=headers_for(tenants.bob))
    with open(trap['file_path']) as f:
        assert f.read() == 'shop'


def test_a_replaced_snapshot_file_is_left_alone(client, tenants, dumps):
    """Snapshots from before could still share one: refuse to load it."""
    mine = _snapshot(client, tenants.alices, tenants.alice)
    with open(mine['file_path'], 'w') as f:
        f.write('shop-two')
    url = f"{SITES}/{tenants.alices.id}/snapshots/{mine['id']}"
    assert client.post(f'{url}/restore', headers=headers_for(tenants.alice)).status_code == 409
    assert dumps == []
    assert client.delete(url, headers=headers_for(tenants.alice)).status_code == 200
    assert os.path.exists(mine['file_path'])
