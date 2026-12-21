const directories = [
    ['include_plugins', 'plugins'],
    ['include_themes', 'themes'],
    ['include_mu_plugins', 'mu-plugins'],
    ['include_uploads', 'uploads'],
];

const tableNames = input => [...new Set((input || '').split(',').map(name => name.trim()).filter(Boolean))];

// The request and the review must describe the same operation, even if the
// user changes the promotion type after editing advanced settings.
export function promotionReview(type, config) {
    const changesFiles = type === 'code' || type === 'full';
    const changesDatabase = type === 'database' || type === 'full';
    const options = { backup_target_first: config.backup_target_first };
    const paths = [];
    if (changesFiles) {
        for (const [key, name] of directories) {
            options[key] = Boolean(config[key]);
            if (options[key]) paths.push(`wp-content/${name}`);
        }
    }
    if (changesDatabase) {
        options.exclude_tables = tableNames(config.exclude_tables);
        options.truncate_tables = tableNames(config.truncate_tables);
        options.sanitize = Boolean(config.sanitize);
        if (options.sanitize && config.sanitization_profile_id) {
            options.sanitization_profile_id = Number(config.sanitization_profile_id);
        }
    }
    const conflicts = changesDatabase
        ? options.exclude_tables.filter(name => options.truncate_tables.includes(name)) : [];
    return { options, paths, changesDatabase, conflicts, missingPaths: changesFiles && !paths.length };
}

export function rollbackScope(promotion) {
    if (!['completed', 'failed'].includes(promotion.status)) return null;
    if (promotion.rollback_scope === promotion.promotion_type
        && ['database', 'code'].includes(promotion.rollback_scope)) return promotion.rollback_scope;
    return null;
}

export function environmentName(env) {
    return env?.application?.name || env?.name || `#${env?.id}`;
}
