import { useState } from 'react';
import { Button, useTranslation } from 'serverkit-sdk';
import wordpressApi from '../../../services/wordpress';
import { enrollmentSummary } from './twoFactorSummary';

export default function TwoFactorEnrollment({ siteId, canPrefill, onPrefill }) {
    const { t } = useTranslation();
    const [result, setResult] = useState(null);
    const [checking, setChecking] = useState(false);

    async function check() {
        setChecking(true);
        setResult(null);
        try {
            setResult(await wordpressApi.getTwoFactorEnrollment(siteId) || {});
        } catch {
            setResult({});
        } finally {
            setChecking(false);
        }
    }

    return (
        <section className="wp-enrollment">
            <div className="wp-enrollment__body">
                <h4>{t('wp.twoFactor.title', 'Administrator two-factor authentication')}</h4>
                <p aria-live="polite">
                    {result ? enrollmentSummary(result, t)
                        : t('wp.twoFactor.intro', 'Check how many administrators have configured the Two Factor plugin on this site. Only totals are shown.')}
                </p>
                {result?.status === 'known' && (
                    <p>{t('wp.twoFactor.setup', 'Each administrator chooses a method in WordPress under Users → Profile → Two-Factor Options. This check does not enforce enrollment.')}</p>
                )}
                <a href="https://wordpress.org/plugins/two-factor/" target="_blank" rel="noopener noreferrer">
                    {t('wp.twoFactor.guide', 'Two Factor on WordPress.org')}
                </a>
            </div>
            <div className="wp-enrollment__actions">
                {result?.status === 'unknown' && result.reason === 'missing' && canPrefill && (
                    <Button type="button" size="sm" variant="outline" onClick={onPrefill}>
                        {t('wp.twoFactor.prefill', 'Fill in plugin name')}
                    </Button>
                )}
                <Button type="button" size="sm" variant="outline" disabled={checking} onClick={check}>
                    {checking ? t('wp.twoFactor.checking', 'Checking…') : t('wp.twoFactor.check', 'Check enrollment')}
                </Button>
            </div>
        </section>
    );
}
