<?php
/**
 * Plugin Name: RankSEO Connector
 * Plugin URI: https://github.com/dev-ahmed01/RankSEO
 * Description: Server-rendered metadata overrides from RankSEO, via a
 *   signed, versioned, cached manifest - the same pull model and
 *   Ed25519 signature protocol packages/connector-sdk already implements
 *   for Node/Next.js sites. Never fetches on an individual page request;
 *   the manifest is polled on a WP-Cron schedule and cached in an
 *   option, so a RankSEO outage never slows down or breaks the site.
 * Version: 0.1.0
 * Requires PHP: 7.4
 * Requires at least: 5.8
 * License: GPL-2.0-or-later
 *
 * NOT YET TESTED against a live WordPress installation in this
 * development environment (no WordPress instance was available). Do not
 * package or distribute this as a tested release until it has actually
 * been installed, activated, and verified against a real site - see
 * docs/WORDPRESS_CONNECTOR.md for the exact test plan this still needs.
 */

if (!defined('ABSPATH')) {
    exit; // No direct access.
}

define('RANKSEO_CONNECTOR_VERSION', '0.1.0');
define('RANKSEO_CONNECTOR_DIR', plugin_dir_path(__FILE__));
define('RANKSEO_CONNECTOR_CRON_HOOK', 'rankseo_connector_fetch_manifest');

require_once RANKSEO_CONNECTOR_DIR . 'includes/class-rankseo-client.php';
require_once RANKSEO_CONNECTOR_DIR . 'includes/class-rankseo-hooks.php';
require_once RANKSEO_CONNECTOR_DIR . 'includes/class-rankseo-admin.php';

/**
 * Only known third-party SEO plugins that also override document
 * title/meta description are checked for at activation time - this does
 * NOT disable them. CLAUDE.md's brief is explicit that compatibility
 * must not be assumed verified; this is a visible admin-notice warning,
 * not an automatic deactivation of anything.
 */
function rankseo_connector_detect_seo_plugin_conflicts() {
    $known_conflicting = array(
        'wordpress-seo/wp-seo.php' => 'Yoast SEO',
        'seo-by-rank-math/rank-math.php' => 'Rank Math',
        'all-in-one-seo-pack/all_in_one_seo_pack.php' => 'All in One SEO',
    );
    $active = get_option('active_plugins', array());
    $found = array();
    foreach ($known_conflicting as $path => $label) {
        if (in_array($path, $active, true)) {
            $found[] = $label;
        }
    }
    return $found;
}

function rankseo_connector_activate() {
    if (!wp_next_scheduled(RANKSEO_CONNECTOR_CRON_HOOK)) {
        wp_schedule_event(time(), 'rankseo_five_minutes', RANKSEO_CONNECTOR_CRON_HOOK);
    }
}
register_activation_hook(__FILE__, 'rankseo_connector_activate');

function rankseo_connector_deactivate() {
    wp_clear_scheduled_hook(RANKSEO_CONNECTOR_CRON_HOOK);
}
register_deactivation_hook(__FILE__, 'rankseo_connector_deactivate');

add_filter('cron_schedules', function ($schedules) {
    $schedules['rankseo_five_minutes'] = array(
        'interval' => 300,
        'display' => __('Every 5 minutes (RankSEO manifest poll)', 'rankseo-connector'),
    );
    return $schedules;
});

add_action(RANKSEO_CONNECTOR_CRON_HOOK, function () {
    $client = new RankSEO_Client();
    $client->fetch_and_cache_manifest();
});

add_action('plugins_loaded', function () {
    new RankSEO_Hooks();
    if (is_admin()) {
        new RankSEO_Admin();
    }
});
