"""Checks on what a caller may create, name or claim, shared by the routes."""
import re

from sqlalchemy import func

from app.models.application import Application
from app.models.application_preview import ApplicationPreview
from app.models.domain import Domain
from app.models.exposed_service import ExposedService
from app.models.wordpress_site import WordPressSite
from app.services.docker_service import DockerService
from app.services.environment_domain_service import EnvironmentDomainService
from app.services.environment_pipeline_service import EnvironmentPipelineService
from app.services.nginx_service import NginxService
from app.services.site_domain_service import SiteDomainService
from app.services.workspace_service import WorkspaceService
from app.utils.domain import is_ip_address
from app.utils.git_security import validate_ref_name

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


def _free_environment_name(name):
    """``name`` for a new environment's service, unless something has it."""
    name = str(name).strip()
    if not 0 < len(name) <= 100 or name[0] in '-.' or re.search(r'[/\\\x00-\x1f\x7f]', name):
        raise ValueError('Enter a name of up to 100 characters without slashes')
    clash = Application.name_clash_error(name)
    if clash:
        raise ValueError(clash)
    # Removing a service also removes the vhost with its name.
    if any(site['name'] == name for site in NginxService.list_sites()):
        raise ValueError(f'The name {name} is already in use on this server')
    return name


def _check_stack_is_free(site, env_type, branch):
    """Refuse a stack whose folder and containers already belong to another.

    The panel names both after a slug of the site's name plus the environment
    type or branch, and different names can share a slug: "my-site" and
    "my--site" do. It would then rewrite the other stack in place.
    """
    kind = f'multidev-{EnvironmentDomainService.slugify(branch)}' if env_type == 'multidev' else env_type
    prefix = f'{EnvironmentPipelineService._slugify(site.application.name)}-{kind}'
    if WordPressSite.query.filter_by(container_prefix=prefix).first():
        raise ValueError(f'An environment named {prefix} already exists')


def environment_config(site, env_type, config):
    """``config`` for a new environment of ``site`` with every value checked.

    Raises ``ValueError`` with a message for the caller.
    """
    config = dict(config or {})
    branch = config.get('branch')
    if branch and (not isinstance(branch, str) or validate_ref_name(branch)):
        raise ValueError('Invalid branch name')
    if config.get('name'):
        config['name'] = _free_environment_name(config['name'])
    else:
        config.pop('name', None)
    if site.application and (env_type != 'multidev' or branch):
        _check_stack_is_free(site, env_type, branch)
    if config.get('domain'):
        config['domain'] = free_hostname(config['domain'])
    else:
        domains = site.application.domains if site.application else []
        free_hostname(EnvironmentDomainService.generate_domain(
            domains[0].name if domains else '', env_type, branch))
    limits = resource_limits(config.pop('resource_limits', None) or {})
    if limits:
        config['resource_limits'] = {_LIMITS[name][0]: value for name, value in limits.items()}
    return config
