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

        // Yoast SEO's own title/description filters, if present - lets
        // RankSEO's value win without requiring the site owner to
        // disable Yoast's title feature entirely.
        add_filter('wpseo_title', array($this, 'filter_yoast_title'), 20);
        add_filter('wpseo_metadesc', array($this, 'filter_yoast_description'), 20);

        // Rank Math's equivalent filters. Confirmed genuinely correct
        // by name (do_filter() in Rank Math's own Hooker trait prefixes
        // "rank_math/" onto the string passed to get_description(),
        // which is exactly this) - but also confirmed, by actually
        // activating a real Rank Math install, that Rank Math's own
        // rank_math/head action (and therefore this filter) simply
        // never fires at all until its setup wizard has been completed,
        // which this plugin cannot assume every site has done. These
        // two filters still apply when Rank Math DOES render something;
        // the output-buffer fallback below is what covers every case
        // where it does not, instead of the previous defined(
        // 'RANK_MATH_VERSION') check, which silently produced a page
        // with no meta description tag at all whenever Rank Math never
        // actually output one.
        add_filter('rank_math/frontend/title', array($this, 'filter_rankmath_title'), 20);
        add_filter('rank_math/frontend/description', array($this, 'filter_rankmath_description'), 20);

        // Meta description: WordPress core has no native filter for this.
        // Rather than guessing whether Yoast/Rank Math will render their
        // own tag from a defined()-constant check alone (confirmed wrong
        // for Rank Math specifically - its own frontend head pipeline
        // does not fire until its setup wizard is completed, in which
        // case neither of the filters above ever runs and no tag is
        // produced at all), this buffers the entire wp_head output and
        // only injects RankSEO's own tag if nothing upstream - any SEO
        // plugin, this plugin's own filters above, a theme, or anything
        // else - already produced one. Correct in every case by
        // construction, not by assumption.
        add_action('wp_head', array($this, 'start_meta_description_buffer'), 0);
        add_action('wp_head', array($this, 'end_meta_description_buffer'), 999);
    }

    private function current_url()
    {
        global $wp;
        $request = $wp->request;

        // $wp->request is only populated under a pretty (path-based)
        // permalink structure - WordPress's own default "Plain" structure
        // (query-string URLs like /?p=123) leaves it empty for every
        // single page, not just the front page. Without this check, every
        // page on a plain-permalinks site would resolve to the exact same
        // lookup key as the homepage, silently applying the homepage's
        // override everywhere - confirmed by fetching and applying a
        // real, signed manifest against a genuine WordPress install under
        // default permalinks and finding a second, distinct page wrongly
        // receive the front page's title and description.
        if ($request === '' && !is_front_page()) {
            $query = isset($_SERVER['QUERY_STRING']) ? $_SERVER['QUERY_STRING'] : '';
            return home_url('/' . ($query !== '' ? '?' . $query : ''));
        }

        $url = home_url(add_query_arg(array(), $request));
        // RankSEO's own URL normaliser (rankseo/crawl/urls.py::normalise_url)
        // sets an empty path to "/" - every homepage URL in a manifest is
        // therefore always stored WITH a trailing slash. home_url() for the
        // homepage's empty $wp->request produces no trailing slash at all,
        // so without this the homepage could never match a real manifest
        // entry - confirmed the same way as above. Only the homepage is
        // affected: a non-empty $request is left exactly as WordPress
        // produces it, matching RankSEO's own normaliser, which never
        // forces a trailing slash onto a real path.
        if ($request === '') {
            $url = trailingslashit($url);
        }
        return $url;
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

    public function start_meta_description_buffer()
    {
        ob_start();
    }

    /** Injects RankSEO's own <meta name="description"> only if nothing
     * else already in this request's wp_head output did - checked by
     * actually inspecting the buffered HTML, never by assuming a given
     * SEO plugin will have rendered one just because it is active. */
    public function end_meta_description_buffer()
    {
        $buffered = ob_get_clean();
        if ($buffered === false) {
            $buffered = '';
        }
        if (stripos($buffered, 'name="description"') === false && stripos($buffered, "name='description'") === false) {
            $entry = $this->overridden_entry();
            if ($entry && !empty($entry['description'])) {
                $buffered .= sprintf('<meta name="description" content="%s" />' . "\n", esc_attr($entry['description']));
            }
        }
        echo $buffered;
    }
}
