=== RankSEO Connector ===
Contributors: rankseo
Tags: seo, metadata, title, meta description
Requires at least: 5.8
Tested up to: not yet tested against any live WordPress version
Requires PHP: 7.4
Stable tag: 0.1.0
License: GPLv2 or later

Applies RankSEO's server-approved title/meta description overrides to
your site, pulled from a signed, versioned manifest on a 5-minute
schedule - never on an individual page request, so a RankSEO outage
never slows your site down.

== Description ==

RankSEO is an SEO intelligence platform. This plugin is the WordPress
half of its publishing connector: it polls RankSEO for a signed
manifest of approved metadata changes, verifies the signature with
your site's own Ed25519 public key (configured here, never fetched
automatically), and applies the overrides through standard WordPress
filters. If a page has no override, your theme's or SEO plugin's
normal title/description is used unchanged.

Compatible by design with Yoast SEO and Rank Math (their own title/
description filters are honoured so RankSEO's value takes effect
without disabling either plugin's other features) - **this
compatibility has not yet been verified against a live installation
of either plugin**. Test on staging before relying on it in
production.

== Installation ==

1. Upload this folder to `/wp-content/plugins/`.
2. Activate through the WordPress "Plugins" screen.
3. Go to Settings → RankSEO Connector and enter the API base URL,
   connector credential, and public key shown on your RankSEO
   dashboard's connector-install screen for this site.

== Changelog ==

= 0.1.0 =
Initial version. Not yet tested against a live WordPress installation.
