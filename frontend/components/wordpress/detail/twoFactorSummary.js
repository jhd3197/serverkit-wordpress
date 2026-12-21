export function enrollmentSummary(result, t) {
    const { status, administrators, enrolled, reason } = result;
    if (status === 'known' && Number.isSafeInteger(administrators) && Number.isSafeInteger(enrolled)
        && enrolled >= 0 && enrolled <= administrators) {
        return t('wp.twoFactor.total', 'Administrators with a configured method · {{enrolled}} of {{administrators}}', { enrolled, administrators });
    }
    switch (reason) {
        case 'missing':
            return t('wp.twoFactor.missing', 'Enrollment unknown. Two Factor is missing. To opt in, enter two-factor below and confirm installation for this site.');
        case 'inactive':
            return t('wp.twoFactor.inactive', 'Enrollment unknown. To opt in, activate Two Factor with its switch below, then check again.');
        case 'multisite':
            return t('wp.twoFactor.multisite', 'Enrollment unknown. This check supports single sites only.');
        case 'limit':
            return t('wp.twoFactor.limit', 'Enrollment unknown. This check supports up to 100 administrators.');
        case 'unsupported':
            return t('wp.twoFactor.unsupported', 'Enrollment unknown. The installed plugin or provider configuration is unsupported.');
        default:
            return t('wp.twoFactor.unavailable', 'Enrollment unknown. Check that WordPress and WP-CLI are available, then try again.');
    }
}
