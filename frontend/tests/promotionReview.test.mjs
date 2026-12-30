import assert from 'node:assert/strict';
import { test } from 'node:test';
import { environmentName, promotionReview, rollbackScope } from '../components/wordpress/promotionReview.js';

const config = {
    include_plugins: true, include_themes: true, include_mu_plugins: false,
    include_uploads: false, backup_target_first: true,
    sanitize: false, sanitization_profile_id: '4',
    exclude_tables: ' wp_wc_orders,wp_users,wp_wc_orders, ', truncate_tables: 'wp_logs',
};

test('switching to code only omits all DB settings and live uploads', () => {
    const review = promotionReview('code', config);
    assert.equal(review.changesDatabase, false);
    assert.deepEqual(review.paths, ['wp-content/plugins', 'wp-content/themes']);
    assert.deepEqual(review.options, {
        include_plugins: true, include_themes: true, include_mu_plugins: false,
        include_uploads: false, backup_target_first: true,
    });
});

test('database review matches submitted options and ignores a hidden default profile', () => {
    const review = promotionReview('database', config);
    assert.deepEqual(review.paths, []);
    assert.deepEqual(review.options, {
        exclude_tables: ['wp_wc_orders', 'wp_users'], truncate_tables: ['wp_logs'],
        backup_target_first: true, sanitize: false,
    });
    const full = promotionReview('full', { ...config, sanitize: true });
    assert.equal(full.options.sanitization_profile_id, 4);
    assert.equal(full.paths.length, 2);
});

test('contradictory table operations and empty file selections are visible', () => {
    const conflict = promotionReview('database', { ...config, truncate_tables: 'wp_users' });
    assert.deepEqual(conflict.conflicts, ['wp_users']);
    assert.equal(promotionReview('full', {}).missingPaths, true);
    assert.equal(promotionReview('database', {}).missingPaths, false);
});

test('recovery uses the available scope, including the failed leg of a partial promotion', () => {
    const legacy = { status: 'completed', promotion_type: 'code', pre_promotion_snapshot_id: 6 };
    assert.equal(rollbackScope(legacy), null);
    assert.equal(rollbackScope({ ...legacy, promotion_type: 'database' }), null);
    assert.equal(rollbackScope({ ...legacy, promotion_type: 'database', rollback_scope: 'database' }), 'database');
    assert.equal(rollbackScope({ ...legacy, rollback_scope: 'code', status: 'failed' }), 'code');
    assert.equal(rollbackScope({ ...legacy, rollback_scope: 'database' }), null);
    assert.equal(rollbackScope({ ...legacy, promotion_type: 'database', rollback_scope: null }), null);
    assert.equal(rollbackScope({ ...legacy, rollback_scope: 'code', status: 'rolled_back' }), null);
    assert.equal(environmentName({ id: 1, application: { name: 'Shop' } }), 'Shop');
});
