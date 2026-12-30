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
def tenants(app, monkeypatch):
    """Two developers, each with their own site."""
    from types import SimpleNamespace
    from app import db
    monkeypatch.setattr(WordPressService, '_check_container_running',
                        classmethod(lambda cls, name: False))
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
