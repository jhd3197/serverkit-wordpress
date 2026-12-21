import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { enrollmentSummary } from '../components/wordpress/detail/twoFactorSummary.js';

const key = id => id;

test('only a complete aggregate can show a count, including zero enrolled', () => {
    const known = { status: 'known', administrators: 2, enrolled: 0 };
    assert.equal(enrollmentSummary(known, key), 'wp.twoFactor.total');
    assert.equal(enrollmentSummary({ ...known, enrolled: 3 }, key), 'wp.twoFactor.unavailable');
    assert.equal(enrollmentSummary({ ...known, status: 'unknown' }, key), 'wp.twoFactor.unavailable');
    assert.equal(enrollmentSummary({}, key), 'wp.twoFactor.unavailable');
});

test('missing, inactive and unsupported configurations have distinct guidance in both languages', () => {
    for (const locale of ['en', 'es']) {
        const url = new URL(`../locales/${locale}.json`, import.meta.url);
        const strings = JSON.parse(readFileSync(url, 'utf8')).wp.twoFactor;
        for (const reason of ['missing', 'inactive', 'unsupported', 'limit', 'multisite', 'unavailable']) {
            assert.equal(enrollmentSummary({ status: 'unknown', reason }, key), `wp.twoFactor.${reason}`);
            assert.ok(strings[reason]);
        }
        assert.match(strings.total, /{{administrators}}/);
        assert.match(strings.total, /{{enrolled}}/);
        assert.match(strings.missing, /two-factor/);
    }
});
