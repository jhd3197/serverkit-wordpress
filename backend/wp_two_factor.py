"""On-demand enrollment for the WordPress.org Two Factor plugin only."""
import json

from .wordpress_service import WordPressService


# Fixed WP-CLI code, with no caller-supplied arguments. Aggregate inside
# WordPress so the panel never receives user IDs, providers or credentials.
# https://github.com/WordPress/two-factor/blob/0.17.0/class-two-factor-core.php
# is_user_using_two_factor() reports policy. For enrollment we need an
# enabled AND configured provider, excluding automatic fallback providers.
_CHECK = r"""
echo wp_json_encode((static function () {
    global $wpdb;
    if (is_multisite()) {
        return 'multisite';
    }
    if (!function_exists('is_plugin_active')) {
        require_once ABSPATH . 'wp-admin/includes/plugin.php';
    }
    $plugin = 'two-factor/two-factor.php';
    if (!is_plugin_active($plugin)) {
        if (class_exists('Two_Factor_Core')) {
            return 'unsupported';
        }
        return is_file(WP_PLUGIN_DIR . '/' . $plugin) ? 'inactive' : 'missing';
    }
    if (!is_callable(['Two_Factor_Core', 'get_available_providers_for_user']) ||
        !is_callable(['Two_Factor_Core', 'get_enabled_providers_for_user'])) {
        return 'unsupported';
    }
    $ids = get_users(['role' => 'administrator', 'fields' => 'ID', 'number' => 101]);
    if (!is_array($ids) || $wpdb->last_error) {
        return 'unavailable';
    }
    if (count($ids) > 100) {
        return 'limit';
    }
    $enrolled = 0;
    foreach ($ids as $id) {
        $admin = get_userdata((int) $id);
        if (!$admin || !in_array('administrator', $admin->roles, true)) {
            return 'unavailable';
        }
        $available = Two_Factor_Core::get_available_providers_for_user($admin);
        $enabled = Two_Factor_Core::get_enabled_providers_for_user($admin);
        if (!is_array($available) || !is_array($enabled) || $wpdb->last_error) {
            return 'unavailable';
        }
        if ($available) {
            if (!array_intersect(array_keys($available), $enabled)) {
                return 'unsupported';
            }
            ++$enrolled;
        }
    }
    return ['administrators' => count($ids), 'enrolled' => $enrolled];
})());
"""


def enrollment(path):
    """Return a complete count or an explicit unknown. Never forward CLI output."""
    unknown = {'status': 'unknown', 'reason': 'unavailable'}
    if not path:
        return unknown
    try:
        result = WordPressService.wp_cli(
            path, ['eval', _CHECK, '--skip-themes'], timeout=20, install_if_missing=False,
        )
        if not result['success']:
            return unknown
        data = json.loads(result['output'])
    except (KeyError, ValueError, TypeError, OSError):
        return unknown
    if data in ('missing', 'inactive', 'unsupported', 'multisite', 'limit'):
        return {'status': 'unknown', 'reason': data}
    if not isinstance(data, dict) or set(data) != {'administrators', 'enrolled'}:
        return unknown
    total, enrolled = data['administrators'], data['enrolled']
    if type(total) is not int or type(enrolled) is not int or not 0 <= enrolled <= total <= 100:
        return unknown
    return {'status': 'known', 'administrators': total, 'enrolled': enrolled}
