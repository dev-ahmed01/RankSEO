import type { Metadata } from "next";

import { WelcomeContent } from "./welcome-content";

// The root layout defaults every page to robots: {index:false} - correct
// for an authenticated dashboard, wrong for this one public marketing
// page, which should be discoverable.
export const metadata: Metadata = {
  title: "RankSEO — Evidence-driven SEO intelligence",
  description:
    "RankSEO connects to your authorised Search Console property and explains, with evidence, which pages and queries are worth optimising. No invented traffic estimates, no ranking guarantees.",
  robots: { index: true, follow: true },
};

export default function WelcomePage() {
  return <WelcomeContent />;
}
