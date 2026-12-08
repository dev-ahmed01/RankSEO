<?php
/**
 * Fetches, verifies, and caches the signed manifest. Mirrors
 * packages/connector-sdk's ConnectorClient exactly: same pull model
 * (never fetches during a page request - only on the WP-Cron schedule
 * registered in the main plugin file), same Ed25519-over-canonical-JSON
 * signature scheme, same replay protection (a fetched version must be
 * strictly greater than the cached one), same "keep the last known good
 * manifest on any failure" behaviour.
 *
 * Requires the `sodium` PHP extension (bundled with PHP >= 7.2) for
 * Ed25519 verification - unlike the Node SDK, which needs a DER-wrapping
 * workaround, PHP's sodium_crypto_sign_verify_detached() accepts the
 * raw 32-byte public key directly.
 */

if (!defined('ABSPATH')) {
    exit;
}

class RankSEO_Client
{
    const OPTION_MANIFEST = 'rankseo_connector_manifest';
    const OPTION_SETTINGS = 'rankseo_connector_settings';

    /** Deterministic JSON matching rankseo/publish/manifests.py::canonical_bytes
     * (json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True))
     * byte for byte: sorted keys at every level, no whitespace, forward
     * slashes unescaped, non-ASCII escaped as \uXXXX. PHP's json_encode()
     * already escapes non-ASCII by default and JSON_UNESCAPED_SLASHES
     * turns off its own (Python does not have) slash-escaping - the one
     * thing left to do by hand is the recursive key sort, since
     * json_encode never reorders associative array keys on its own.
     */
    private function canonical_json($value)
    {
        $sorted = $this->sort_keys_recursive($value);
        return json_encode($sorted, JSON_UNESCAPED_SLASHES);
    }

    private function sort_keys_recursive($value)
    {
        if (is_array($value)) {
            $is_list = array_keys($value) === range(0, count($value) - 1);
            if ($is_list) {
                return array_map(array($this, 'sort_keys_recursive'), $value);
            }
            $out = array();
            $keys = array_keys($value);
            sort($keys, SORT_STRING);
            foreach ($keys as $key) {
                $out[$key] = $this->sort_keys_recursive($value[$key]);
            }
            return $out;
        }
        return $value;
    }

    private function base64url_decode($value)
    {
        $padded = str_pad(strtr($value, '-_', '+/'), strlen($value) % 4 === 0 ? strlen($value) : strlen($value) + (4 - strlen($value) % 4), '=');
        return base64_decode($padded);
    }

    private function verify_signature($public_key_b64, $payload, $signature_b64)
    {
        if (!function_exists('sodium_crypto_sign_verify_detached')) {
            return false; // fail closed if the sodium extension is unavailable
        }
        $public_key = $this->base64url_decode($public_key_b64);
        if (strlen($public_key) !== SODIUM_CRYPTO_SIGN_PUBLICKEYBYTES) {
            return false;
        }
        $signature = $this->base64url_decode($signature_b64);
        $message = $this->canonical_json($payload);
        try {
            return sodium_crypto_sign_verify_detached($signature, $message, $public_key);
        } catch (\Exception $e) {
            return false;
        }
    }

    public function get_settings()
    {
        return wp_parse_args(get_option(self::OPTION_SETTINGS, array()), array(
            'api_base_url' => '',
            'credential' => '',
            'public_key' => '',
        ));
    }

    public function get_cached_manifest()
    {
        return get_option(self::OPTION_MANIFEST, null);
    }

    /** Looks up one URL's override from the cached manifest only - never
     * makes a network call. Safe to call on every single page render. */
    public function lookup($url)
    {
        $cached = $this->get_cached_manifest();
        if (!$cached || empty($cached['payload']['entries'])) {
            return null;
        }
        foreach ($cached['payload']['entries'] as $entry) {
            if (isset($entry['url']) && $entry['url'] === $url) {
                return $entry;
            }
        }
        return null;
    }

    /** Called only from the WP-Cron hook - never from a request handler. */
    public function fetch_and_cache_manifest()
    {
        $settings = $this->get_settings();
        if (empty($settings['api_base_url']) || empty($settings['credential']) || empty($settings['public_key'])) {
            return false; // not configured yet - nothing to do, not an error
        }

        $response = wp_remote_get(
            rtrim($settings['api_base_url'], '/') . '/connector/manifest',
            array(
                'headers' => array('Authorization' => 'Bearer ' . $settings['credential']),
                'timeout' => 15,
            )
        );
        if (is_wp_error($response)) {
            return false; // keep the last known good manifest
        }
        if (wp_remote_retrieve_response_code($response) !== 200) {
            return false;
        }
        $body = json_decode(wp_remote_retrieve_body($response), true);
        if (!is_array($body) || empty($body['payload']) || empty($body['signature'])) {
            return false;
        }

        if (!$this->verify_signature($settings['public_key'], $body['payload'], $body['signature'])) {
            return false; // bad signature - never apply, never cache
        }

        $cached = $this->get_cached_manifest();
        if ($cached && isset($cached['payload']['version'], $body['payload']['version'])
            && $body['payload']['version'] < $cached['payload']['version']) {
            return false; // replay protection: a version must strictly increase
        }
        if ($cached && isset($cached['payload']['version'], $body['payload']['version'])
            && $body['payload']['version'] === $cached['payload']['version']) {
            return true; // idempotent re-fetch of the same version, not an error
        }

        update_option(self::OPTION_MANIFEST, array(
            'payload' => $body['payload'],
            'signature' => $body['signature'],
            'applied_at' => gmdate('c'),
        ), false);

        $this->heartbeat($body['payload']['version']);
        return true;
    }

    private function heartbeat($applied_version)
    {
        $settings = $this->get_settings();
        wp_remote_post(
            rtrim($settings['api_base_url'], '/') . '/connector/heartbeat',
            array(
                'headers' => array('Authorization' => 'Bearer ' . $settings['credential'], 'Content-Type' => 'application/json'),
                'body' => json_encode(array('sdk_version' => RANKSEO_CONNECTOR_VERSION, 'applied_manifest_version' => $applied_version, 'platform' => 'wordpress')),
                'timeout' => 10,
                'blocking' => false, // fire-and-forget - never block the cron run on this
            )
        );
    }
}
