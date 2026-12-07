<?php
/**
 * Settings screen: API base URL, scoped bearer credential, Ed25519
 * public key - every value configured out of band, copied from the
 * RankSEO dashboard's connector-install screen, never fetched by this
 * plugin at runtime (trusting a key delivered over the same channel it
 * authenticates would make verification pointless - the same principle
 * docs/CONNECTOR_SDK.md documents for the Node SDK).
 */

if (!defined('ABSPATH')) {
    exit;
}

class RankSEO_Admin
{
    public function __construct()
    {
        add_action('admin_menu', array($this, 'add_menu'));
        add_action('admin_init', array($this, 'register_settings'));
    }

    public function add_menu()
    {
        add_options_page('RankSEO Connector', 'RankSEO Connector', 'manage_options', 'rankseo-connector', array($this, 'render_page'));
    }

    public function register_settings()
    {
        register_setting('rankseo_connector', RankSEO_Client::OPTION_SETTINGS, array('sanitize_callback' => array($this, 'sanitize')));
    }

    public function sanitize($input)
    {
        return array(
            'api_base_url' => isset($input['api_base_url']) ? sanitize_text_field($input['api_base_url']) : '',
            'credential' => isset($input['credential']) ? sanitize_text_field($input['credential']) : '',
            'public_key' => isset($input['public_key']) ? sanitize_text_field($input['public_key']) : '',
        );
    }

    public function render_page()
    {
        if (!current_user_can('manage_options')) {
            return;
        }
        $client = new RankSEO_Client();
        $settings = $client->get_settings();
        $cached = $client->get_cached_manifest();
        $conflicts = function_exists('rankseo_connector_detect_seo_plugin_conflicts') ? rankseo_connector_detect_seo_plugin_conflicts() : array();
        ?>
        <div class="wrap">
            <h1>RankSEO Connector</h1>
            <?php if (!empty($conflicts)) : ?>
                <div class="notice notice-warning">
                    <p>Detected active SEO plugin(s): <strong><?php echo esc_html(implode(', ', $conflicts)); ?></strong>.
                    RankSEO's title/description filters are compatible by design (see plugin docs), but this has not
                    been verified against a live install - test on a staging site before relying on it in production.</p>
                </div>
            <?php endif; ?>
            <p>Connection health:
                <?php if ($cached && isset($cached['payload']['version'])) : ?>
                    <strong style="color:green;">Connected</strong> — manifest version <?php echo esc_html($cached['payload']['version']); ?>,
                    applied <?php echo esc_html($cached['applied_at']); ?>
                <?php else : ?>
                    <strong style="color:#a00;">Not yet connected</strong> — no manifest has been fetched.
                <?php endif; ?>
            </p>
            <form method="post" action="options.php">
                <?php settings_fields('rankseo_connector'); ?>
                <table class="form-table">
                    <tr>
                        <th scope="row"><label for="rankseo_api_base_url">RankSEO API base URL</label></th>
                        <td><input type="url" id="rankseo_api_base_url" name="<?php echo esc_attr(RankSEO_Client::OPTION_SETTINGS); ?>[api_base_url]" value="<?php echo esc_attr($settings['api_base_url']); ?>" class="regular-text" placeholder="https://app.rankseo.example/api/v1" /></td>
                    </tr>
                    <tr>
                        <th scope="row"><label for="rankseo_credential">Connector credential</label></th>
                        <td><input type="password" id="rankseo_credential" name="<?php echo esc_attr(RankSEO_Client::OPTION_SETTINGS); ?>[credential]" value="<?php echo esc_attr($settings['credential']); ?>" class="regular-text" /></td>
                    </tr>
                    <tr>
                        <th scope="row"><label for="rankseo_public_key">Site public key (Ed25519, base64url)</label></th>
                        <td><input type="text" id="rankseo_public_key" name="<?php echo esc_attr(RankSEO_Client::OPTION_SETTINGS); ?>[public_key]" value="<?php echo esc_attr($settings['public_key']); ?>" class="regular-text" /></td>
                    </tr>
                </table>
                <?php submit_button(); ?>
            </form>
            <p><em>These three values come from the RankSEO dashboard's connector-install screen for this site -
            never generated here, and never fetched automatically.</em></p>
        </div>
        <?php
    }
}
