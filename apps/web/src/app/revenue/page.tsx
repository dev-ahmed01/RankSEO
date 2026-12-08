"use client";

import { useState } from "react";
import useSWR from "swr";

import { useApp } from "@/components/app-context";
import { PageHeader } from "@/components/shell";
import { Badge, Button, Field, Input, Panel, PanelHeader } from "@/components/ui/primitives";
import { EmptyState, ErrorState, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable } from "@/components/ui/table";
import { api, fetcher } from "@/lib/api";
import { NO_DATA, humanise, pathOf } from "@/lib/format";
import type { CommercialPerformance, RevenueForecast } from "@/lib/types";

export default function RevenuePage() {
  const { activeSite, can, toast } = useApp();
  const [connecting, setConnecting] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [forecasting, setForecasting] = useState(false);
  const [conversionRate, setConversionRate] = useState("0.05");
  const [revenuePerConversion, setRevenuePerConversion] = useState("100");

  if (!activeSite) {
    return (
      <>
        <PageHeader title="Revenue Intelligence" />
        <EmptyState title="Select a website" description="Choose a website from the switcher to view revenue intelligence." />
      </>
    );
  }

  const siteId = activeSite.id;
  const attributionQuery = useSWR<CommercialPerformance[]>(`/sites/${siteId}/revenue/attribution`, (p: string) => fetcher<CommercialPerformance[]>(p));
  const forecastQuery = useSWR<RevenueForecast | null>(`/sites/${siteId}/revenue/forecast`, (p: string) => fetcher<RevenueForecast | null>(p));

  async function connectGa4() {
    setConnecting(true);
    try {
      const { authorize_url } = await api.post<{ authorize_url: string }>(`/sites/${siteId}/integrations/ga4/connect`, {});
      window.location.href = authorize_url;
    } catch (err) {
      toast({ tone: "error", title: "Could not start GA4 connection", description: err instanceof Error ? err.message : undefined });
      setConnecting(false);
    }
  }

  async function syncNow() {
    setSyncing(true);
    try {
      await api.post(`/sites/${siteId}/revenue/sync`, {});
      toast({ tone: "success", title: "GA4 sync queued." });
    } catch (err) {
      toast({ tone: "error", title: "Could not queue sync", description: err instanceof Error ? err.message : undefined });
    } finally {
      setSyncing(false);
    }
  }

  async function runForecast() {
    setForecasting(true);
    try {
      await api.post(`/sites/${siteId}/revenue/forecast`, {
        conversion_rate: conversionRate ? Number(conversionRate) : null,
        revenue_per_conversion: revenuePerConversion ? Number(revenuePerConversion) : null,
      });
      toast({ tone: "success", title: "Forecast computed." });
      forecastQuery.mutate();
    } catch (err) {
      toast({ tone: "error", title: "Could not compute forecast", description: err instanceof Error ? err.message : undefined });
    } finally {
      setForecasting(false);
    }
  }

  function downloadRoi() {
    const end = new Date();
    const start = new Date(end.getTime() - 28 * 86400000);
    window.open(`/api/v1/sites/${siteId}/revenue/roi.csv?period_start=${start.toISOString().slice(0, 10)}&period_end=${end.toISOString().slice(0, 10)}`, "_blank");
  }

  const forecast = forecastQuery.data;

  return (
    <>
      <PageHeader
        title="Revenue Intelligence"
        description="Observed GA4 organic performance joined with Search Console data on page and date — never an individual-keyword-to-sale attribution claim. Forecasts are transparent scenarios with editable assumptions, never a guarantee."
        actions={
          <div className="flex gap-2">
            <Button disabled={!can("editor")} loading={connecting} onClick={connectGa4}>Connect GA4</Button>
            <Button disabled={!can("editor")} loading={syncing} onClick={syncNow}>Sync now</Button>
            <Button onClick={downloadRoi}>Download ROI (28d)</Button>
          </div>
        }
      />

      <Panel className="m-4">
        <PanelHeader
          title="Forecast"
          description="Conservative / baseline / optimistic scenarios from a documented CTR-uplift assumption applied to this site's own trailing 28-day Search Console history. Not a prediction specific to this site's future results."
          actions={<Button size="sm" disabled={!can("editor")} loading={forecasting} onClick={runForecast}>Recompute</Button>}
        />
        <div className="grid gap-4 p-4 sm:grid-cols-2">
          <Field label="Assumed conversion rate (0-1)"><Input value={conversionRate} onChange={(e) => setConversionRate(e.target.value)} /></Field>
          <Field label="Assumed revenue per conversion"><Input value={revenuePerConversion} onChange={(e) => setRevenuePerConversion(e.target.value)} /></Field>
        </div>
        {forecastQuery.isLoading ? (
          <div className="p-4"><TableSkeleton rows={2} columns={3} /></div>
        ) : !forecast || Object.keys(forecast.scenarios).length === 0 ? (
          <div className="p-4"><EmptyState title="Insufficient data" description="At least 28 days of Search Console history is needed before a forecast can be computed." /></div>
        ) : (
          <div className="grid grid-cols-1 gap-3 p-4 sm:grid-cols-3">
            {Object.entries(forecast.scenarios).map(([name, scenario]) => (
              <div key={name} className="rounded-[6px] border border-line p-3">
                <p className="text-xs font-medium uppercase text-ink-subtle">{name}</p>
                <p className="mt-1 text-xl font-semibold text-ink">{scenario.projected_clicks} clicks</p>
                <p className="text-xs text-ink-subtle">{scenario.projected_conversions ?? NO_DATA} conversions · {scenario.projected_revenue ?? NO_DATA} revenue</p>
                <Badge tone={scenario.confidence === "medium" ? "accent" : "neutral"}>{humanise(scenario.confidence)} confidence</Badge>
              </div>
            ))}
          </div>
        )}
      </Panel>

      <Panel className="m-4">
        <PanelHeader title="Commercial landing page performance" description="Pages with both real GA4 sessions and Search Console data in the trailing 28 days. A page with no GA4 data is not shown — that is a coverage gap, not a zero." />
        {attributionQuery.isLoading ? (
          <div className="p-4"><TableSkeleton rows={4} columns={5} /></div>
        ) : attributionQuery.error ? (
          <div className="p-4"><ErrorState error={attributionQuery.error} onRetry={() => attributionQuery.mutate()} /></div>
        ) : !attributionQuery.data || attributionQuery.data.length === 0 ? (
          <div className="p-4"><EmptyState title="No commercial data yet" description="Connect GA4 and sync to see page-level commercial performance." /></div>
        ) : (
          <DataTable
            caption="Commercial performance"
            rows={attributionQuery.data}
            rowKey={(row) => row.page_id}
            columns={[
              { key: "page", header: "Page", render: (row) => <Cell>{pathOf(row.page_url)}</Cell> },
              { key: "sessions", header: "Organic sessions", render: (row) => <Cell>{row.organic_sessions.toLocaleString()}</Cell> },
              { key: "conversions", header: "Conversions (qualified)", render: (row) => <Cell>{row.organic_conversions} ({row.qualified_conversions})</Cell> },
              { key: "rate", header: "Conv. rate", render: (row) => <Cell>{row.conversion_rate !== null ? `${(row.conversion_rate * 100).toFixed(1)}%` : NO_DATA}</Cell> },
              { key: "revenue", header: "Revenue", render: (row) => <Cell>{row.revenue ?? NO_DATA}</Cell> },
              { key: "search", header: "Search clicks", render: (row) => <Cell muted>{row.search_clicks.toLocaleString()}</Cell>, hideOnMobile: true },
            ]}
          />
        )}
      </Panel>
    </>
  );
}
