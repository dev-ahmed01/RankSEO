"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { api } from "@/lib/api";
import type { Plan } from "@/lib/types";
import { Badge, Panel } from "@/components/ui/primitives";

const PILLARS = [
  {
    title: "Your own Search Console data, explained",
    body: "RankSEO reads your authorised property's real impressions, clicks, CTR and position data and explains each opportunity with the evidence behind it — observed site impressions, never a market-wide search-volume estimate.",
  },
  {
    title: "Business-eligibility checks before anything is surfaced",
    body: "A page is only recommended for a query when it is genuinely relevant and your business actually serves that market or service. Excluded locations and services are hard blocks, not a ranking penalty.",
  },
  {
    title: "Monitor Only until you say otherwise",
    body: "Every site starts in Monitor Only. Nothing is published to your website without an explicit, reviewed approval — and a subscription never changes that on its own.",
  },
];

const HOW_IT_WORKS = [
  "Connect and verify your site (DNS TXT, a well-known token, or an authorised Google Search Console property).",
  "RankSEO crawls the pages you've authorised and imports your real Search Console data.",
  "Deterministic scoring surfaces opportunities with a transparent breakdown — demand, relevance, intent, ranking/CTR, trend — and the evidence behind each.",
  "You review every recommendation. Nothing changes on your live site without your approval.",
];

function formatPrice(cents: number | null, currency: string): string {
  if (cents == null) return "Contact us";
  return new Intl.NumberFormat("en-GB", { style: "currency", currency, minimumFractionDigits: 0 }).format(cents / 100);
}

function PlansSection() {
  const [plans, setPlans] = useState<Plan[] | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    api
      .get<Plan[]>("/billing/plans")
      .then(setPlans)
      .catch(() => setFailed(true));
  }, []);

  if (failed) {
    return <p className="text-sm text-ink-muted">Plan pricing is temporarily unavailable — contact us for current pricing.</p>;
  }

  if (!plans) {
    return <p className="text-sm text-ink-muted">Loading plans…</p>;
  }

  return (
    <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
      {plans.map((plan) => (
        <Panel key={plan.id} className="flex flex-col gap-3 p-5">
          <div>
            <h3 className="text-base font-semibold text-ink">{plan.name}</h3>
            <p className="mt-1 text-2xl font-semibold text-ink">
              {formatPrice(plan.monthly_price_cents, plan.currency)}
              {plan.monthly_price_cents != null ? <span className="text-sm font-normal text-ink-muted"> /month</span> : null}
            </p>
          </div>
          <ul className="flex flex-1 flex-col gap-1.5 text-sm text-ink-muted">
            {Object.entries(plan.limits).map(([key, value]) => (
              <li key={key}>
                {value} {key.replace(/^max_/, "").replace(/_/g, " ")}
              </li>
            ))}
          </ul>
        </Panel>
      ))}
    </div>
  );
}

export function WelcomeContent() {
  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-16 px-4 py-16 sm:px-6 lg:px-8">
      <header className="flex flex-col gap-4 text-center">
        <span className="mx-auto text-sm font-semibold uppercase tracking-wide text-accent">RankSEO</span>
        <h1 className="text-3xl font-semibold tracking-tight text-ink sm:text-4xl">
          Evidence-driven SEO optimisation, built on your own data
        </h1>
        <p className="mx-auto max-w-2xl text-balance text-base text-ink-muted">
          RankSEO connects to your authorised website and Search Console property and surfaces optimisation
          opportunities with the evidence behind each one. No invented search volume, no ranking guarantees, and
          nothing publishes to your site without your review.
        </p>
        <div className="mx-auto flex gap-3">
          <Link
            href="/sign-in"
            className="inline-flex h-8 items-center justify-center rounded-[5px] border border-accent bg-accent px-3 text-sm font-medium text-white transition-colors hover:bg-accent-hover hover:border-accent-hover"
          >
            Sign in
          </Link>
          <Link
            href="/setup"
            className="inline-flex h-8 items-center justify-center rounded-[5px] border border-line-strong bg-surface px-3 text-sm font-medium text-ink transition-colors hover:bg-hover"
          >
            Set up the first workspace
          </Link>
        </div>
      </header>

      <section className="grid gap-5 sm:grid-cols-3">
        {PILLARS.map((pillar) => (
          <Panel key={pillar.title} className="p-5">
            <h2 className="text-sm font-semibold text-ink">{pillar.title}</h2>
            <p className="mt-2 text-sm text-ink-muted">{pillar.body}</p>
          </Panel>
        ))}
      </section>

      <section>
        <h2 className="text-lg font-semibold text-ink">How it works</h2>
        <ol className="mt-4 flex flex-col gap-3">
          {HOW_IT_WORKS.map((step, index) => (
            <li key={step} className="flex gap-3 text-sm text-ink-muted">
              <Badge className="h-fit shrink-0">{index + 1}</Badge>
              <span>{step}</span>
            </li>
          ))}
        </ol>
      </section>

      <section>
        <h2 className="text-lg font-semibold text-ink">Plans</h2>
        <p className="mt-1 text-sm text-ink-muted">
          Limits shown are configured on this account and may change — this list is read live from RankSEO's own
          plan configuration, not a fixed marketing table.
        </p>
        <div className="mt-4">
          <PlansSection />
        </div>
      </section>

      <footer className="border-t border-line pt-6 text-center text-xs text-ink-muted">
        RankSEO. Search Console data shown anywhere in this product reflects observed impressions on your own
        verified property, not total market search volume. No outcome is guaranteed.
      </footer>
    </div>
  );
}
