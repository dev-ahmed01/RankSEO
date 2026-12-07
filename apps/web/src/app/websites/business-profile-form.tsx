"use client";

import { useEffect, useState } from "react";
import useSWR from "swr";

import { Button, Divider, Field, Input, Textarea } from "@/components/ui/primitives";
import { InlineError, Notice, TableSkeleton } from "@/components/ui/states";
import { api, fetcher } from "@/lib/api";
import type { BusinessProfile, Site } from "@/lib/types";

/**
 * The business profile is the source of truth for relevance and, critically, for
 * the hard exclusions. Anything listed under "Excluded" is an absolute block:
 * no opportunity will ever be produced for it, however high its demand.
 */

interface FormState {
  business_name: string;
  category: string;
  locale: string;
  brand_terms: string;
  served_countries: string;
  served_cities: string;
  served_services: string;
  excluded_locations: string;
  excluded_services: string;
  conversion_goals: string;
  brand_constraints: string;
}

const EMPTY: FormState = {
  business_name: "",
  category: "",
  locale: "en-GB",
  brand_terms: "",
  served_countries: "",
  served_cities: "",
  served_services: "",
  excluded_locations: "",
  excluded_services: "",
  conversion_goals: "",
  brand_constraints: "",
};

function toList(value: string): string[] {
  return value
    .split(/[,\n]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function fromList(value: string[] | undefined): string {
  return (value ?? []).join(", ");
}

export function BusinessProfileForm({
  site,
  canEdit,
  onSaved,
}: {
  site: Site;
  canEdit: boolean;
  onSaved: () => void;
}) {
  const key = `/sites/${site.id}/business-profile`;
  const { data, isLoading, mutate } = useSWR<BusinessProfile | null>(key, (path: string) =>
    fetcher<BusinessProfile | null>(path),
  );
  const [form, setForm] = useState<FormState>(EMPTY);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!data) return;
    setForm({
      business_name: data.business_name ?? "",
      category: data.category ?? "",
      locale: data.locale ?? "en-GB",
      brand_terms: fromList(data.brand_terms),
      served_countries: fromList(data.served_countries),
      served_cities: fromList(data.served_cities),
      served_services: fromList(data.served_services),
      excluded_locations: fromList(data.excluded_locations),
      excluded_services: fromList(data.excluded_services),
      conversion_goals: fromList(data.conversion_goals),
      brand_constraints: data.brand_constraints ?? "",
    });
  }, [data]);

  function update(field: keyof FormState) {
    return (event: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) =>
      setForm((current) => ({ ...current, [field]: event.target.value }));
  }

  async function save() {
    setBusy(true);
    setError(null);
    try {
      await api.put(key, {
        business_name: form.business_name.trim(),
        category: form.category.trim() || null,
        locale: form.locale.trim() || "en-GB",
        brand_terms: toList(form.brand_terms),
        served_countries: toList(form.served_countries),
        served_cities: toList(form.served_cities),
        served_services: toList(form.served_services),
        excluded_locations: toList(form.excluded_locations),
        excluded_services: toList(form.excluded_services),
        conversion_goals: toList(form.conversion_goals),
        brand_constraints: form.brand_constraints.trim() || null,
        synonyms: data?.synonyms ?? {},
        scoring_settings: data?.scoring_settings ?? {},
      });
      await mutate();
      onSaved();
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  }

  if (isLoading) return <TableSkeleton rows={6} columns={2} />;

  const excludedCount = toList(form.excluded_locations).length + toList(form.excluded_services).length;

  return (
    <div className="flex flex-col gap-5 p-4">
      <Notice tone="info" title="Why this matters">
        RankSEO prioritises commercial fit over raw search demand. Served services and locations
        raise a query&rsquo;s relevance score; anything you list as excluded is an{" "}
        <strong>absolute block</strong>, applied outside the score, so a perfect 100 is still
        rejected.
      </Notice>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <Field label="Business name" htmlFor="business_name" required>
          <Input
            id="business_name"
            value={form.business_name}
            onChange={update("business_name")}
            disabled={!canEdit}
          />
        </Field>
        <Field label="Category" htmlFor="category" hint="For example: student accommodation">
          <Input id="category" value={form.category} onChange={update("category")} disabled={!canEdit} />
        </Field>
      </div>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <Field label="Locale" htmlFor="locale" hint="Used to keep query handling locale-aware.">
          <Input id="locale" value={form.locale} onChange={update("locale")} disabled={!canEdit} />
        </Field>
        <Field
          label="Brand terms"
          htmlFor="brand_terms"
          hint="Comma separated. Used to split branded from non-branded performance."
        >
          <Input
            id="brand_terms"
            value={form.brand_terms}
            onChange={update("brand_terms")}
            disabled={!canEdit}
          />
        </Field>
      </div>

      <Divider />
      <div>
        <h3 className="text-sm font-semibold text-ink">What the business serves</h3>
        <p className="mt-0.5 text-xs text-ink-muted">
          Comma separated or one per line. These raise relevance when a query matches.
        </p>
      </div>

      <Field label="Served services or products" htmlFor="served_services">
        <Textarea
          id="served_services"
          value={form.served_services}
          onChange={update("served_services")}
          disabled={!canEdit}
          placeholder="student accommodation, student studios, en suite rooms"
        />
      </Field>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <Field label="Served cities or areas" htmlFor="served_cities">
          <Textarea
            id="served_cities"
            value={form.served_cities}
            onChange={update("served_cities")}
            disabled={!canEdit}
            placeholder="Manchester, Leeds, Liverpool"
          />
        </Field>
        <Field label="Served countries" htmlFor="served_countries">
          <Textarea
            id="served_countries"
            value={form.served_countries}
            onChange={update("served_countries")}
            disabled={!canEdit}
            placeholder="United Kingdom"
          />
        </Field>
      </div>

      <Divider />
      <div>
        <h3 className="text-sm font-semibold text-negative">Hard exclusions</h3>
        <p className="mt-0.5 text-xs text-ink-muted">
          Markets and services the business does not serve. Queries matching these are blocked
          entirely and listed in the excluded-query report, with the matched term shown.
        </p>
      </div>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <Field
          label="Excluded locations"
          htmlFor="excluded_locations"
          hint="For example a UK accommodation business that does not operate in London."
        >
          <Textarea
            id="excluded_locations"
            value={form.excluded_locations}
            onChange={update("excluded_locations")}
            disabled={!canEdit}
            placeholder="London, Greater London"
          />
        </Field>
        <Field label="Excluded services" htmlFor="excluded_services">
          <Textarea
            id="excluded_services"
            value={form.excluded_services}
            onChange={update("excluded_services")}
            disabled={!canEdit}
            placeholder="short term holiday lets, hotel rooms"
          />
        </Field>
      </div>

      {excludedCount > 0 ? (
        <Notice tone="warning">
          {excludedCount} exclusion rule{excludedCount === 1 ? "" : "s"} active. These are enforced
          before scoring, so no recommendation can be produced for them.
        </Notice>
      ) : null}

      <Divider />

      <Field
        label="Conversion goals"
        htmlFor="conversion_goals"
        hint="Recorded for context. RankSEO will not estimate revenue without actual conversion data."
      >
        <Input
          id="conversion_goals"
          value={form.conversion_goals}
          onChange={update("conversion_goals")}
          disabled={!canEdit}
          placeholder="Viewing booked, Tenancy application started"
        />
      </Field>

      <Field
        label="Brand constraints"
        htmlFor="brand_constraints"
        hint="Wording rules a future optimisation batch must respect."
      >
        <Textarea
          id="brand_constraints"
          value={form.brand_constraints}
          onChange={update("brand_constraints")}
          disabled={!canEdit}
        />
      </Field>

      {error ? <InlineError error={error} /> : null}

      <div className="flex items-center justify-end gap-2">
        <Button
          variant="primary"
          onClick={save}
          loading={busy}
          disabled={!canEdit || !form.business_name.trim()}
        >
          Save business profile
        </Button>
      </div>

      {!canEdit ? (
        <p className="text-2xs text-ink-subtle">
          Your role is read-only in this workspace, so the fields above are disabled.
        </p>
      ) : null}
    </div>
  );
}
