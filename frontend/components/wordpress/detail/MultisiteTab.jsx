import React, { useState, useEffect, useCallback } from 'react';
import { Network, Plus, RefreshCw, ExternalLink } from 'lucide-react';
import wordpressApi from '../../../services/wordpress';
import { useToast, useConfirm } from 'serverkit-sdk';
import { Button } from 'serverkit-sdk';
import { Input } from 'serverkit-sdk';
import { Label } from 'serverkit-sdk';
import { Pill } from 'serverkit-sdk';
import { SkeletonBoundary } from 'serverkit-sdk';
import { InfoList, InfoItem } from 'serverkit-sdk';
import { useTranslation } from 'serverkit-sdk';
import { OverviewGridSkeleton } from './wpDetailShared';

// Blocker codes the backend returns, with the copy shown for each. The
// server's English message is the fallback for any code not listed here.
const BLOCKER_KEYS = {
    not_docker: 'wp.multisiteTab.blockerNotDocker',
    environment: 'wp.multisiteTab.blockerEnvironment',
    unsupported_runtime: 'wp.multisiteTab.blockerUnsupportedRuntime',
    no_db_service: 'wp.multisiteTab.blockerNoDbService',
    unreachable: 'wp.multisiteTab.blockerUnreachable',
    no_site_url: 'wp.multisiteTab.blockerNoSiteUrl',
    port_in_url: 'wp.multisiteTab.blockerPortInUrl',
    subdomain_ip_host: 'wp.multisiteTab.blockerSubdomainIpHost',
    subdomain_not_published: 'wp.multisiteTab.blockerSubdomainNotPublished',
    subdomain_dns: 'wp.multisiteTab.blockerSubdomainDns',
    subdomain_cert: 'wp.multisiteTab.blockerSubdomainCert',
};

// Multisite — turn a single site into a network of subdirectories or
// subdomains and manage the network's sites. The conversion takes a full
// backup first and rolls back on its own if any step fails. For subdomains,
// the backend's plan says which of DNS, certificate and web server name
// ServerKit sets up itself and what the user has to do first.
const MultisiteTab = ({ siteId, site, onUpdate }) => {
    const { t } = useTranslation();
    const toast = useToast();
    const { confirm } = useConfirm();
    const [status, setStatus] = useState(null);
    const [loading, setLoading] = useState(true);
    const [mode, setMode] = useState('subdirectory');
    const [enabling, setEnabling] = useState(false);
    const [sites, setSites] = useState([]);
    const [sitesError, setSitesError] = useState(null);
    const [form, setForm] = useState({ slug: '', title: '', email: '' });
    const [creating, setCreating] = useState(false);

    const loadSites = useCallback(async () => {
        try {
            const data = await wordpressApi.listNetworkSites(siteId);
            setSites(data.sites || []);
            setSitesError(null);
        } catch (err) {
            setSitesError(err.message || t('wp.multisiteTab.failedToLoadSites', 'Failed to load network sites'));
        }
    }, [siteId, t]);

    const load = useCallback(async () => {
        setLoading(true);
        try {
            const data = await wordpressApi.getMultisite(siteId);
            setStatus(data);
            if (data.multisite) await loadSites();
        } catch (err) {
            toast.error(err.message || t('wp.multisiteTab.failedToLoad', 'Failed to load multisite status'));
        } finally {
            setLoading(false);
        }
    }, [siteId, loadSites, toast, t]);

    useEffect(() => { load(); }, [load]);

    // A restored pre-convert backup leaves the earlier network's tables; the
    // conversion removes them after its backup, so say so before it runs.
    const leftoverNote = (n) => t('wp.multisiteTab.leftoverTables', 'This database still has {{n}} tables from an earlier network. Enabling removes them after the backup, which keeps a copy.', { n });

    async function handleEnable() {
        if (enabling) return;
        const leftovers = status?.leftover_tables?.length || 0;
        const message = t('wp.multisiteTab.enableConfirm', 'ServerKit backs up this site first, then converts it into a network. This site becomes the main site at the same address. Going back to a single site later means restoring that backup.');
        const ok = await confirm({
            title: t('wp.multisiteTab.enableTitle', 'Enable multisite'),
            message: leftovers ? `${message} ${leftoverNote(leftovers)}` : message,
            confirmText: t('wp.multisiteTab.enableButton', 'Enable multisite'),
            variant: 'warning',
        });
        if (!ok) return;
        setEnabling(true);
        toast.info(t('wp.multisiteTab.enabling', 'Backing up and converting… this can take a few minutes.'), { duration: 6000 });
        try {
            const res = await wordpressApi.enableMultisite(siteId, mode);
            toast.success(res.message || t('wp.multisiteTab.enabled', 'Multisite enabled'));
            await load();
            onUpdate?.();
        } catch (err) {
            toast.error(err.message || t('wp.multisiteTab.failedToEnable', 'Failed to enable multisite'), { duration: 10000 });
            await load();
        } finally {
            setEnabling(false);
        }
    }

    async function handleCreate(e) {
        e.preventDefault();
        if (creating) return;
        setCreating(true);
        try {
            const res = await wordpressApi.createNetworkSite(siteId, {
                slug: form.slug.trim(),
                title: form.title.trim(),
                email: form.email.trim(),
            });
            toast.success(t('wp.multisiteTab.siteAdded', 'Added {{url}}', { url: res.site?.url || form.slug }));
            setForm({ slug: '', title: '', email: '' });
            if (res.sites) setSites(res.sites); else await loadSites();
        } catch (err) {
            toast.error(err.message || t('wp.multisiteTab.failedToAddSite', 'Failed to add the site'));
        } finally {
            setCreating(false);
        }
    }

    if (loading && !status) return <SkeletonBoundary loading skeleton={<OverviewGridSkeleton panels={2} />} />;

    if (!status || status.multisite === null) {
        return (
            <div className="app-overview-grid">
                <div className="app-overview-left">
                    <div className="app-panel">
                        <div className="app-panel-header">{t('wp.multisiteTab.title', 'Multisite')}</div>
                        <div className="app-panel-body">
                            <p className="hint">{t('wp.multisiteTab.noAnswer', 'WordPress did not answer, so the network state is unknown. Start the site and check again.')}</p>
                            <div className="app-detail-actions">
                                <Button variant="outline" size="sm" onClick={load} disabled={loading}>
                                    <RefreshCw size={15} /> {t('wp.multisiteTab.checkAgain', 'Check again')}
                                </Button>
                            </div>
                        </div>
                    </div>
                </div>
            </div>
        );
    }

    if (!status.multisite) {
        const plan = status.subdomain;
        const host = plan?.host || '';
        const subdomain = mode === 'subdomain';
        const blockers = [...(status.blockers || []), ...(subdomain ? plan?.blockers || [] : [])];
        const subdomainAvailable = (status.available_modes || []).includes('subdomain');
        const canEnable = status.can_enable && (!subdomain || (Boolean(host) && !(plan?.blockers || []).length));
        const blockerText = (b) => (BLOCKER_KEYS[b.code]
            ? t(BLOCKER_KEYS[b.code], b.message, {
                url: status.site_url,
                image: b.image || t('wp.multisiteTab.unknownImage', 'an unknown image'),
                host: b.host || host,
                ip: b.record?.value || t('wp.multisiteTab.thisServersIp', 'this server\'s public IP'),
            })
            : b.message);
        // What ServerKit does for a subdomain network, line by line; anything
        // it cannot do is listed with the blockers instead.
        const setup = [];
        if (subdomain && plan?.dns) {
            if (plan.dns.resolves) setup.push(t('wp.multisiteTab.setupDnsReady', 'The DNS record *.{{host}} already points here.', { host }));
            else if (plan.dns.auto) setup.push(t('wp.multisiteTab.setupDnsAuto', 'Add the DNS record *.{{host}} at {{provider}}.', { host, provider: plan.dns.provider }));
            if (!plan.https?.needed) setup.push(t('wp.multisiteTab.setupHttpsNone', 'The site uses HTTP, so network sites need no certificate.'));
            else if (plan.https.covered) setup.push(t('wp.multisiteTab.setupHttpsCovered', 'The wildcard certificate for {{host}} already covers network sites.', { host }));
            else if (plan.https.auto) setup.push(t('wp.multisiteTab.setupHttpsAuto', 'Issue a certificate for {{host}} and *.{{host}} through {{provider}}.', { host, provider: plan.https.provider }));
            setup.push(t('wp.multisiteTab.setupServerName', 'Add *.{{host}} to this site\'s web server.', { host }));
        }
        return (
            <div className="app-overview-grid">
                <div className="app-overview-left">
                    <div className="app-panel">
                        <div className="app-panel-header">{t('wp.multisiteTab.title', 'Multisite')}</div>
                        <div className="app-panel-body">
                            <p className="hint">{t('wp.multisiteTab.intro', 'A multisite network runs many WordPress sites from this one install. They share its plugins, themes and users, and each site has its own content.')}</p>
                            {status.site_url && (
                                <InfoList>
                                    <InfoItem label={t('wp.multisiteTab.siteUrl', 'Site URL')} value={status.site_url} />
                                </InfoList>
                            )}

                            <div className="wp-multisite__mode" role="radiogroup" aria-labelledby="ms-mode-label">
                                <Label id="ms-mode-label">{t('wp.multisiteTab.networkType', 'Network type')}</Label>
                                <div className="radio-group">
                                    <label className="radio-label">
                                        <input
                                            type="radio"
                                            name="multisiteMode"
                                            value="subdirectory"
                                            checked={mode === 'subdirectory'}
                                            onChange={(e) => setMode(e.target.value)}
                                            disabled={enabling}
                                        />
                                        <div className="radio-content">
                                            <strong>{t('wp.multisiteTab.subdirectories', 'Subdirectories')}</strong>
                                            <span>{t('wp.multisiteTab.subdirectoriesHint', 'Sites live under this address, such as {{example}}. No DNS or certificate changes.', { example: `${status.site_url || 'https://example.com'}/news/` })}</span>
                                        </div>
                                    </label>
                                    <label className={`radio-label ${subdomainAvailable ? '' : 'radio-label--disabled'}`}>
                                        <input
                                            type="radio"
                                            name="multisiteMode"
                                            value="subdomain"
                                            checked={mode === 'subdomain'}
                                            onChange={(e) => setMode(e.target.value)}
                                            disabled={!subdomainAvailable || enabling}
                                        />
                                        <div className="radio-content">
                                            <strong>{t('wp.multisiteTab.subdomains', 'Subdomains')}</strong>
                                            <span>{t('wp.multisiteTab.subdomainsHint', 'Sites get their own host, such as {{example}}. ServerKit points *.{{host}} at this site, with a certificate when the site uses HTTPS.', { example: `news.${host || 'example.com'}`, host: host || 'example.com' })}</span>
                                        </div>
                                    </label>
                                </div>
                            </div>

                            {setup.length > 0 && (
                                <div className="wp-multisite__setup">
                                    <strong>{t('wp.multisiteTab.setupTitle', 'ServerKit will')}</strong>
                                    <ul>
                                        {setup.map((line) => <li key={line}>{line}</li>)}
                                    </ul>
                                </div>
                            )}

                            {blockers.length > 0 && (
                                <div className="wp-multisite__blockers">
                                    <strong>{t('wp.multisiteTab.blockersTitle', 'Before you can enable multisite')}</strong>
                                    <ul>
                                        {blockers.map((b) => (
                                            <li key={b.code}>{blockerText(b)}</li>
                                        ))}
                                    </ul>
                                </div>
                            )}

                            {status.leftover_tables?.length > 0 && (
                                <p className="hint">{leftoverNote(status.leftover_tables.length)}</p>
                            )}

                            <ol className="wp-multisite__steps">
                                <li>{t('wp.multisiteTab.stepBackup', 'Back up the files and database. If the backup fails, nothing changes.')}</li>
                                {subdomain && <li>{t('wp.multisiteTab.stepSubdomain', 'Point *.{{host}} at this site. If this fails, WordPress is not touched.', { host: host || 'example.com' })}</li>}
                                <li>{t('wp.multisiteTab.stepConvert', 'Create the network tables and add the multisite settings to wp-config.php.')}</li>
                                <li>{t('wp.multisiteTab.stepRewrite', 'Install the network rewrite rules in .htaccess.')}</li>
                                <li>{t('wp.multisiteTab.stepVerify', 'Check that the site still answers. If any step fails, the site is rolled back.')}</li>
                            </ol>

                            <div className="app-detail-actions">
                                <Button
                                    onClick={handleEnable}
                                    loading={enabling}
                                    loadingText={t('wp.multisiteTab.enablingShort', 'Enabling…')}
                                    disabled={!canEnable}
                                    disabledReason={canEnable ? undefined : t('wp.multisiteTab.resolveBlockers', 'Resolve the items listed above first')}
                                >
                                    <Network size={15} />
                                    {t('wp.multisiteTab.enableButton', 'Enable multisite')}
                                </Button>
                            </div>
                        </div>
                    </div>
                </div>
            </div>
        );
    }

    const networkAdmin = site?.url ? `${site.url.replace(/\/$/, '')}/wp-admin/network/` : null;
    const domain = status.network_domain || '';
    const subdomainNetwork = status.mode === 'subdomain';

    return (
        <div className="app-overview-grid">
            <div className="app-overview-left">
                <div className="app-panel">
                    <div className="app-panel-header">{t('wp.multisiteTab.network', 'Network')}</div>
                    <div className="app-panel-body">
                        <InfoList>
                            <InfoItem
                                label={t('wp.multisiteTab.networkType', 'Network type')}
                                value={status.mode === 'subdomain' ? t('wp.multisiteTab.subdomains', 'Subdomains') : t('wp.multisiteTab.subdirectories', 'Subdirectories')}
                            />
                            <InfoItem label={t('wp.multisiteTab.networkDomain', 'Network domain')} value={domain || '—'} />
                            <InfoItem label={t('wp.multisiteTab.sites', 'Sites')} value={String(sites.length)} />
                        </InfoList>
                        {networkAdmin && (
                            <div className="app-detail-actions">
                                <Button variant="outline" size="sm" asChild>
                                    <a href={networkAdmin} target="_blank" rel="noopener noreferrer">
                                        <ExternalLink size={15} /> {t('wp.multisiteTab.networkAdmin', 'Network admin')}
                                    </a>
                                </Button>
                            </div>
                        )}
                    </div>
                </div>

                <div className="app-panel">
                    <div className="app-panel-header">{t('wp.multisiteTab.networkSites', 'Network sites')}</div>
                    {sitesError ? (
                        <div className="app-panel-body"><p className="hint">{sitesError}</p></div>
                    ) : (
                        <table className="sk-dtable wp-multisite__table">
                            <thead>
                                <tr>
                                    <th>{t('wp.multisiteTab.site', 'Site')}</th>
                                    <th>{t('wp.multisiteTab.path', 'Path')}</th>
                                    <th>{t('wp.multisiteTab.registered', 'Registered')}</th>
                                    <th>{t('wp.multisiteTab.state', 'State')}</th>
                                </tr>
                            </thead>
                            <tbody>
                                {sites.map((s) => (
                                    <tr key={s.blog_id}>
                                        <td>
                                            <a className="sk-cell-name" href={s.url} target="_blank" rel="noopener noreferrer">{s.url}</a>
                                            <div className="sk-cell-sub">{t('wp.multisiteTab.siteId', 'ID {{id}}', { id: s.blog_id })}</div>
                                        </td>
                                        <td><span className="sk-cell-mono">{s.path}</span></td>
                                        <td><span className="sk-cell-mono">{s.registered || '—'}</span></td>
                                        <td>
                                            {s.main && <Pill kind="cyan">{t('wp.multisiteTab.mainSite', 'Main site')}</Pill>}
                                            {s.archived && <Pill kind="gray">{t('wp.multisiteTab.archived', 'Archived')}</Pill>}
                                            {s.deleted && <Pill kind="red">{t('wp.multisiteTab.deleted', 'Deactivated')}</Pill>}
                                            {s.spam && <Pill kind="red">{t('wp.multisiteTab.spam', 'Spam')}</Pill>}
                                            {!s.main && !s.archived && !s.deleted && !s.spam && <Pill kind="green">{t('wp.multisiteTab.active', 'Active')}</Pill>}
                                        </td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    )}
                </div>

                <div className="app-panel">
                    <div className="app-panel-header">{t('wp.multisiteTab.addSite', 'Add a site')}</div>
                    <div className="app-panel-body">
                        <form onSubmit={handleCreate}>
                            <div className="form-group">
                                <Label htmlFor="ms-slug">{t('wp.multisiteTab.address', 'Address')}</Label>
                                <div className="wp-multisite__address">
                                    {!subdomainNetwork && <span className="wp-multisite__prefix">{domain ? `${domain}/` : '/'}</span>}
                                    <Input
                                        id="ms-slug"
                                        value={form.slug}
                                        onChange={(e) => setForm((f) => ({ ...f, slug: e.target.value.toLowerCase() }))}
                                        placeholder="news"
                                        maxLength={63}
                                        disabled={creating}
                                        required
                                    />
                                    {subdomainNetwork && <span className="wp-multisite__prefix">{`.${domain}`}</span>}
                                </div>
                                <p className="hint">{t('wp.multisiteTab.addressHint', 'Lowercase letters, numbers and hyphens.')}</p>
                            </div>
                            <div className="form-group">
                                <Label htmlFor="ms-title">{t('wp.multisiteTab.siteTitle', 'Site title')}</Label>
                                <Input
                                    id="ms-title"
                                    value={form.title}
                                    onChange={(e) => setForm((f) => ({ ...f, title: e.target.value }))}
                                    placeholder={t('wp.multisiteTab.siteTitlePlaceholder', 'News')}
                                    maxLength={200}
                                    disabled={creating}
                                    required
                                />
                            </div>
                            <div className="form-group">
                                <Label htmlFor="ms-email">{t('wp.multisiteTab.adminEmail', 'Admin email (optional)')}</Label>
                                <Input
                                    id="ms-email"
                                    type="email"
                                    value={form.email}
                                    onChange={(e) => setForm((f) => ({ ...f, email: e.target.value }))}
                                    placeholder="editor@example.com"
                                    disabled={creating}
                                />
                                <p className="hint">{t('wp.multisiteTab.adminEmailHint', 'Leave empty to make the network admin this site\'s admin. A new email creates a new WordPress user.')}</p>
                            </div>
                            <div className="app-detail-actions">
                                <Button
                                    type="submit"
                                    size="sm"
                                    loading={creating}
                                    loadingText={t('wp.multisiteTab.adding', 'Adding…')}
                                    disabled={!form.slug.trim() || !form.title.trim()}
                                >
                                    <Plus size={15} />
                                    {t('wp.multisiteTab.addSiteButton', 'Add site')}
                                </Button>
                            </div>
                        </form>
                    </div>
                </div>
            </div>
        </div>
    );
};

export default MultisiteTab;
