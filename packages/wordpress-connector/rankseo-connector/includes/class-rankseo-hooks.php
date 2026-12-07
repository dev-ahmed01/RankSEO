<?php
/**
 * Applies the cached manifest's title/description override to the
 * current page's rendered HTML, with a native-metadata fallback when
 * nothing is cached for this URL. Uses only documented, supported
 * WordPress filter hooks - no core files are modified, and no PHP
 * output buffering/string-replacement of arbitrary HTML is used.
 */

if (!defined('ABSPATH')) {
    exit;
}

class RankSEO_Hooks
{
    /** @var RankSEO_Client */
    private $client;

    public function __construct()
    {
        $this->client = new RankSEO_Client();

        // document_title_parts: the documented, theme-independent way to
        // override <title> since WP 4.4 - never touches wp_title() output
        // or a theme's own <title> tag directly.
        add_filter('document_title_parts', array($this, 'filter_title_parts'), 20);

        // Meta description: WordPress core has no native filter for this
        // (it has no built-in meta description at all), so this is
        // injected via wp_head - but ONLY when no SEO plugin already
        // injects one, checked at runtime, not just at activation, since
        // plugins can be toggled without deactivating this one.
        add_action('wp_head', array($this, 'maybe_render_meta_description'), 1);

        // Yoast SEO's own title filter, if present - lets RankSEO's value
        // win without requiring the site owner to disable Yoast's title
        // feature entirely (they may still want Yoast's other features).
        add_filter('wpseo_title', array($this, 'filter_yoast_title'), 20);
        add_filter('wpseo_metadesc', array($this, 'filter_yoast_description'), 20);

        // Rank Math's equivalent filters.
        add_filter('rank_math/frontend/title', array($this, 'filter_rankmath_title'), 20);
        add_filter('rank_math/frontend/description', array($this, 'filter_rankmath_description'), 20);
    }

    private function current_url()
    {
        global $wp;
        return home_url(add_query_arg(array(), $wp->request));
    }

    private function overridden_entry()
    {
        return $this->client->lookup($this->current_url());
    }

    public function filter_title_parts($parts)
    {
        $entry = $this->overridden_entry();
        if ($entry && !empty($entry['title'])) {
            $parts['title'] = $entry['title'];
        }
        return $parts; // native title parts flow through unchanged when nothing is cached
    }

    public function filter_yoast_title($title)
    {
        $entry = $this->overridden_entry();
        return ($entry && !empty($entry['title'])) ? $entry['title'] : $title;
    }

    public function filter_yoast_description($description)
    {
        $entry = $this->overridden_entry();
        return ($entry && !empty($entry['description'])) ? $entry['description'] : $description;
    }

    public function filter_rankmath_title($title)
    {
        return $this->filter_yoast_title($title);
    }

    public function filter_rankmath_description($description)
    {
        return $this->filter_yoast_description($description);
    }

    /** Only fires if neither Yoast nor Rank Math already rendered a meta
     * description tag this request - avoids a duplicate <meta
     * name="description"> tag, which CLAUDE.md's brief explicitly
     * requires avoiding. Detected at runtime via each plugin's own
     * "is active" check, not assumed from the plugin list alone. */
    public function maybe_render_meta_description()
    {
        if ($this->seo_plugin_handles_meta_description()) {
            return;
        }
        $entry = $this->overridden_entry();
        if ($entry && !empty($entry['description'])) {
            printf('<meta name="description" content="%s" />' . "\n", esc_attr($entry['description']));
        }
    }

    private function seo_plugin_handles_meta_description()
    {
        return (defined('WPSEO_VERSION') || defined('RANK_MATH_VERSION'));
    }
}
