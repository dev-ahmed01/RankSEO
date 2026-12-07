import type { Metadata } from "next";
import { rankseoClient } from "../../../lib/rankseo";

interface Props {
  params: { slug: string };
}

// The page's own build-time/CMS-sourced metadata — whatever this site
// would have served with no RankSEO integration at all. Replace with a
// real CMS lookup; this is illustrative.
async function getNativeMetadata(slug: string): Promise<{ title: string; description: string }> {
  return { title: `Blog post: ${slug}`, description: "Our default blog post description." };
}

function canonicalUrlFor(slug: string): string {
  return `https://example.com/blog/${slug}`;
}

/**
 * Server-side metadata resolution: this runs on the server during
 * rendering, before any HTML reaches the browser, so the override is part
 * of the actual response — not a client-side `document.title` rewrite
 * (which Google's renderer may or may not see, and which would be
 * indistinguishable from cloaking). `generateMetadata` is Next.js's own
 * server-side API for exactly this.
 *
 * `lookup()` reads the already-fetched, already-verified manifest with no
 * network call on the request path (see lib/rankseo.ts). When there is no
 * override for this URL — including while the manifest has not loaded yet
 * on a cold start — this falls back to the page's own native metadata,
 * never to a blank or placeholder title.
 */
export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const native = await getNativeMetadata(params.slug);
  const override = rankseoClient.lookup(canonicalUrlFor(params.slug));
  return {
    title: override?.title ?? native.title,
    description: override?.description ?? native.description,
  };
}

export default function BlogPostPage({ params }: Props) {
  return (
    <article>
      <h1>{params.slug}</h1>
      <p>Page content goes here. Only the &lt;title&gt; and meta description are ever affected by RankSEO.</p>
    </article>
  );
}
