import { useState, useEffect } from 'react';
import { ArrowRight, Shield } from 'lucide-react';
import { environmentName, promotionReview } from './promotionReview';
import wordpressApi from '../../services/wordpress';
import { Spinner } from 'serverkit-sdk';
import { Modal } from 'serverkit-sdk';
import { Button } from 'serverkit-sdk';
import { Select, SelectTrigger, SelectContent, SelectItem, SelectValue } from 'serverkit-sdk';
import { Checkbox } from 'serverkit-sdk';
import { Label } from 'serverkit-sdk';
import { Input } from 'serverkit-sdk';
import { useTranslation } from 'serverkit-sdk';

const PromoteModal = ({ sourceEnv, targetEnv, onClose, onPromote }) => {
    const { t } = useTranslation();
    const [promotionType, setPromotionType] = useState('code');
    const [config, setConfig] = useState({
        include_plugins: true,
        include_themes: true,
        include_mu_plugins: true,
        include_uploads: false,
        backup_target_first: true,
        sanitize: false,
        sanitization_profile_id: '',
        exclude_tables: '',
        truncate_tables: ''
    });
    const [loading, setLoading] = useState(false);
    const [profiles, setProfiles] = useState([]);

    useEffect(() => {
        loadProfiles();
    }, []);

    async function loadProfiles() {
        try {
            const data = await wordpressApi.getSanitizationProfiles();
            setProfiles(data.profiles || []);
            const defaultProfile = (data.profiles || []).find(p => p.is_default);
            if (defaultProfile) {
                setConfig(prev => ({ ...prev, sanitization_profile_id: String(defaultProfile.id) }));
            }
        } catch {
            setProfiles([]);
        }
    }

    async function handleSubmit(e) {
        e.preventDefault();
        if (loading || review.missingPaths || review.conflicts.length) return;
        setLoading(true);
        try {
            await onPromote({
                source_env_id: sourceEnv.id,
                target_env_id: targetEnv.id,
                type: promotionType,
                config: review.options
            });
        } finally {
            setLoading(false);
        }
    }

    function handleConfigChange(key, value) {
        setConfig(prev => ({ ...prev, [key]: value }));
    }

    const sourceType = sourceEnv.environment_type || 'development';
    const targetType = targetEnv.is_production ? 'production' : targetEnv.environment_type || 'staging';
    const review = promotionReview(promotionType, config);

    return (
        <Modal open={true} onClose={onClose} title={t('wp.promoteModal.promoteEnvironment', 'Promote environment')} size="lg">
            <form onSubmit={handleSubmit}>
                <div className="promote-direction">
                    <div className={`promote-env-pill ${sourceType}`}>
                        <span className="promote-env-type">{sourceType}</span>
                        <span className="promote-env-name">{environmentName(sourceEnv)}</span>
                    </div>
                    <ArrowRight size={20} className="promote-arrow" />
                    <div className={`promote-env-pill ${targetType}`}>
                        <span className="promote-env-type">{targetType}</span>
                        <span className="promote-env-name">{environmentName(targetEnv)}</span>
                    </div>
                </div>

                <div className="form-group">
                    <Label>{t('wp.promoteModal.promotionType', 'Promotion type')}</Label>
                    <div className="radio-group">
                        <label className="radio-label">
                            <input
                                type="radio"
                                name="promotionType"
                                value="code"
                                checked={promotionType === 'code'}
                                onChange={e => setPromotionType(e.target.value)}
                            />
                            <div className="radio-content">
                                <strong>{t('wp.promoteModal.codeOnly', 'Code only')}</strong>
                                <span>{t('wp.promoteModal.syncThemesPluginsAndMuPlugins', 'Sync themes, plugins, and mu-plugins via rsync')}</span>
                            </div>
                        </label>
                        <label className="radio-label">
                            <input
                                type="radio"
                                name="promotionType"
                                value="database"
                                checked={promotionType === 'database'}
                                onChange={e => setPromotionType(e.target.value)}
                            />
                            <div className="radio-content">
                                <strong>{t('wp.promoteModal.databaseOnly', 'Database only')}</strong>
                                <span>{t('wp.promoteModal.exportTransformAndImportDatabase', 'Export, transform, and import database')}</span>
                            </div>
                        </label>
                        <label className="radio-label">
                            <input
                                type="radio"
                                name="promotionType"
                                value="full"
                                checked={promotionType === 'full'}
                                onChange={e => setPromotionType(e.target.value)}
                            />
                            <div className="radio-content">
                                <strong>{t('wp.promoteModal.fullCodeDatabase', 'Full (code + database)')}</strong>
                                <span>{t('wp.promoteModal.completeEnvironmentPromotion', 'Complete environment promotion')}</span>
                            </div>
                        </label>
                    </div>
                </div>

                {(promotionType === 'code' || promotionType === 'full') && (
                    <div className="form-group">
                        <Label>{t('wp.promoteModal.codeOptions', 'Code options')}</Label>
                        <div className="checkbox-group">
                            <label className="checkbox-label">
                                <Checkbox
                                    checked={config.include_plugins}
                                    onCheckedChange={v => handleConfigChange('include_plugins', v)}
                                />
                                <span>{t('wp.promoteModal.includePlugins', 'Include plugins')}</span>
                            </label>
                            <label className="checkbox-label">
                                <Checkbox
                                    checked={config.include_themes}
                                    onCheckedChange={v => handleConfigChange('include_themes', v)}
                                />
                                <span>{t('wp.promoteModal.includeThemes', 'Include themes')}</span>
                            </label>
                            <label className="checkbox-label">
                                <Checkbox
                                    checked={config.include_mu_plugins}
                                    onCheckedChange={v => handleConfigChange('include_mu_plugins', v)}
                                />
                                <span>{t('wp.promoteModal.includeMuPlugins', 'Include mu-plugins')}</span>
                            </label>
                            <label className="checkbox-label">
                                <Checkbox
                                    checked={config.include_uploads}
                                    onCheckedChange={v => handleConfigChange('include_uploads', v)}
                                />
                                <span>{t('wp.promoteModal.includeUploadsMediaFiles', 'Include uploads (media files)')}</span>
                            </label>
                        </div>
                    </div>
                )}

                {(promotionType === 'database' || promotionType === 'full') && (
                    <>
                        <div className="form-group">
                            <label className="checkbox-label">
                                <Checkbox
                                    checked={config.sanitize}
                                    onCheckedChange={v => handleConfigChange('sanitize', v)}
                                />
                                <span>{t('wp.promoteModal.sanitizeDatabaseDuringPromotion', 'Sanitize database during promotion')}</span>
                            </label>
                        </div>

                        {config.sanitize && profiles.length > 0 && (
                            <div className="form-group">
                                <Label>
                                    <Shield size={14} style={{ marginRight: 4, verticalAlign: -2 }} />
                                    {t('wp.promoteModal.sanitizationProfile', 'Sanitization profile')}
                                </Label>
                                <Select
                                    value={config.sanitization_profile_id || 'manual'}
                                    onValueChange={v => handleConfigChange('sanitization_profile_id', v === 'manual' ? '' : v)}
                                >
                                    <SelectTrigger>
                                        <SelectValue placeholder={t('wp.promoteModal.manualConfiguration', 'Manual configuration')} />
                                    </SelectTrigger>
                                    <SelectContent>
                                        <SelectItem value="manual">{t('wp.promoteModal.manualConfiguration2', 'Manual configuration')}</SelectItem>
                                        {profiles.map(p => (
                                            <SelectItem key={p.id} value={String(p.id)}>
                                                {p.name}{p.is_default ? ' (default)' : ''}{p.is_builtin ? '' : ' (custom)'}
                                            </SelectItem>
                                        ))}
                                    </SelectContent>
                                </Select>
                                {config.sanitization_profile_id && (
                                    <span className="form-hint">
                                        {profiles.find(p => String(p.id) === config.sanitization_profile_id)?.description || ''}
                                    </span>
                                )}
                            </div>
                        )}

                        <div className="form-group">
                            <Label>{t('wp.promoteModal.excludeTablesOptional', 'Exclude tables (optional)')}</Label>
                            <Input
                                value={config.exclude_tables}
                                onChange={e => handleConfigChange('exclude_tables', e.target.value)}
                                placeholder={t('wp.promoteModal.eGWpStatisticsWpActionscheduler', 'e.g. wp_statistics, wp_actionscheduler_logs')}
                            />
                            <span className="form-hint">{t('wp.promoteModal.commaSeparatedTableNamesToOmit', 'Comma-separated table names to omit from the promotion entirely.')}</span>
                        </div>
                        <div className="form-group">
                            <Label>{t('wp.promoteModal.truncateTablesOptional', 'Truncate tables (optional)')}</Label>
                            <Input
                                value={config.truncate_tables}
                                onChange={e => handleConfigChange('truncate_tables', e.target.value)}
                                placeholder={t('wp.promoteModal.eGWpSessionsWpWoocommerce', 'e.g. wp_sessions, wp_woocommerce_log')}
                            />
                            <span className="form-hint">{t('wp.promoteModal.commaSeparatedTablesToKeepBut', 'Comma-separated tables to keep but empty (structure promoted, rows dropped).')}</span>
                        </div>
                    </>
                )}

                <div className="form-group">
                    <label className="checkbox-label">
                        <Checkbox
                            checked={config.backup_target_first}
                            onCheckedChange={v => handleConfigChange('backup_target_first', v)}
                        />
                        <span>{t('wp.promoteModal.createSnapshotOfTargetBeforePromoting', 'Create snapshot of target before promoting')}</span>
                    </label>
                    {!config.backup_target_first && (
                        <span className="error-message">{t('wp.promoteModal.noBackup', 'This promotion will skip the safety backup.')}</span>
                    )}
                </div>

                <div className="promote-warning" aria-live="polite">
                    <Shield size={18} aria-hidden="true" />
                    <div>
                        <strong>{t('wp.promoteModal.changesOn', 'Changes on {{name}}', { name: environmentName(targetEnv) })}</strong>
                        {targetType === 'production' && <p>{t('wp.promoteModal.thisWillAffectTheLiveSite', 'This will affect the live site.')}</p>}
                        {review.paths.length > 0 && (
                            <p>{t('wp.promoteModal.syncPaths', 'Sync {{paths}}. Files absent from the source may be removed.', { paths: review.paths.join(', ') })}</p>
                        )}
                        {review.missingPaths && <p className="error-message">{t('wp.promoteModal.selectPath', 'Select at least one directory.')}</p>}
                        <p>{review.changesDatabase
                            ? t('wp.promoteModal.replaceData', 'Import the source database. Newer orders, accounts and edits on the target may be lost.')
                            : t('wp.promoteModal.keepData', 'The target database stays in place.')}</p>
                        {review.options.exclude_tables?.length > 0 && (
                            <p>{t('wp.promoteModal.excluded', 'Skip {{tables}} during export.', { tables: review.options.exclude_tables.join(', ') })}</p>
                        )}
                        {review.options.truncate_tables?.length > 0 && (
                            <p>{t('wp.promoteModal.emptied', 'Import {{tables}} without rows.', { tables: review.options.truncate_tables.join(', ') })}</p>
                        )}
                        {review.conflicts.length > 0 && (
                            <p className="error-message">{t('wp.promoteModal.conflict', 'Choose either exclude or truncate for {{tables}}.', { tables: review.conflicts.join(', ') })}</p>
                        )}
                        {targetType === 'production' && (review.changesDatabase || review.options.include_uploads) && (
                            <Button type="button" size="sm" variant="outline" disabled={loading} onClick={() => {
                                setPromotionType('code');
                                handleConfigChange('include_uploads', false);
                            }}>
                                {t('wp.promoteModal.keepLive', 'Switch to code only and keep live uploads')}
                            </Button>
                        )}
                    </div>
                </div>

                <div className="modal-actions">
                    <Button type="button" variant="outline" onClick={onClose} disabled={loading}>
                        {t('wp.promoteModal.cancel', 'Cancel')}
                    </Button>
                    <Button type="submit" disabled={loading || review.missingPaths || review.conflicts.length > 0}>
                        {loading ? <><Spinner size="sm" /> {t('wp.promoteModal.promoting', 'Promoting…')}</> : t('wp.promoteModal.promote', 'Promote')}
                    </Button>
                </div>
            </form>
        </Modal>
    );
};

export default PromoteModal;
