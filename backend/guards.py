"""Checks on what a caller may create, name or claim, shared by the routes."""
import re

from sqlalchemy import func

from app.models.application_preview import ApplicationPreview
from app.models.domain import Domain
from app.models.exposed_service import ExposedService
from app.services.docker_service import DockerService
from app.services.environment_domain_service import EnvironmentDomainService
from app.services.nginx_service import NginxService
from app.services.site_domain_service import SiteDomainService
from app.services.workspace_service import WorkspaceService
from app.utils.domain import is_ip_address

_HOSTNAME_RE = re.compile(
    r'(?=.{1,253}\Z)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+')

# One field of an htpasswd line: no colon and no line break.
USERNAME_RE = re.compile(r'[A-Za-z0-9._@-]{1,64}')


def creation_error(user, workspace=None):
    """Why ``user`` may not create a site or environment, or ``None``.

    Whoever creates one owns it, and an owner may change everything in it. So
    a read-only account must not end up owning one, and neither may a member
    who only has read access to the active ``workspace``.
    """
    if not user or not user.is_active or not user.is_developer:
        return 'Your role is read-only and cannot create sites'
    workspace_id = WorkspaceService.resolve_workspace_id(user, workspace)
    if workspace_id is not None and not WorkspaceService.can_write_in_workspace(user, workspace_id):
        return 'You have read-only access to this workspace'
    return None


# What a caller may limit, and the name the panel's compose template reads it by.
_LIMITS = {
    'memory': ('memory_limit', DockerService.validate_memory_limit),
    'cpus': ('cpu_limit', DockerService.validate_cpu_limit),
    'db_memory': ('db_memory_limit', DockerService.validate_memory_limit),
    'db_cpus': ('db_cpu_limit', DockerService.validate_cpu_limit),
}


def resource_limits(limits):
    """The usable container limits in ``limits``, by the names in ``_LIMITS``.

    The panel pastes them into a docker-compose.yml that runs as root on the
    host, where one extra line can mount the host's disk. So only known names
    with a checked value get through; anything else raises ``ValueError``.
    """
    if not isinstance(limits, dict):
        raise ValueError('Resource limits must be an object')
    unknown = set(limits) - set(_LIMITS)
    if unknown:
        raise ValueError(f"Unknown resource limit: {', '.join(sorted(map(str, unknown)))}")
    checked = {name: _LIMITS[name][1](value) for name, value in limits.items()}
    return {name: value for name, value in checked.items() if value is not None}


def free_hostname(host, app=None):
    """``host`` as nginx should get it, once nothing else here answers for it.

    nginx takes the text as it comes, so more than a hostname would be extra
    config. And of two vhosts with one name only the first is served, so a
    second one for the panel or another tenant's site can take its visitors,
    sign-ins included. ``app`` is the service that may already have the name.
    Raises ``ValueError`` when the name is unusable or in use.
    """
    host = str(host or '').strip().lower().rstrip('.')
    if not _HOSTNAME_RE.fullmatch(host) or is_ip_address(host):
        raise ValueError('Enter a valid domain, such as example.com')
    domains = Domain.query_active().filter(func.lower(Domain.name) == host)
    previews = ApplicationPreview.query.filter(
        func.lower(ApplicationPreview.domain) == host,
        ApplicationPreview.status != ApplicationPreview.STATUS_DESTROYED)
    if app is not None:
        domains = domains.filter(Domain.application_id != app.id)
        previews = previews.filter(ApplicationPreview.application_id != app.id)
    tunnels = ExposedService.query.filter(func.lower(ExposedService.hostname) == host)
    # Environments have no Domain row; only their vhost says which name they use.
    vhosts = (site for site in NginxService.list_sites() if app is None or site['name'] != app.name)
    if (host == SiteDomainService.panel_host()
            or any(query.first() is not None for query in (domains, previews, tunnels))
            or any(host == name.lower() for site in vhosts for name in site['domains'])):
        raise ValueError(f'{host} is already in use on this server. Choose another domain.')
    return host


def environment_config(site, env_type, config):
    """``config`` for a new environment of ``site`` with every value checked.

    Raises ``ValueError`` with a message for the caller.
    """
    config = dict(config or {})
    if config.get('domain'):
        config['domain'] = free_hostname(config['domain'])
    else:
        domains = site.application.domains if site.application else []
        free_hostname(EnvironmentDomainService.generate_domain(
            domains[0].name if domains else '', env_type, config.get('branch')))
    limits = resource_limits(config.pop('resource_limits', None) or {})
    if limits:
        config['resource_limits'] = {_LIMITS[name][0]: value for name, value in limits.items()}
    return config
