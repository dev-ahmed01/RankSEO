"use client";

import { useState } from "react";

import { Dialog } from "@/components/ui/overlay";
import { Button, Divider, Field, Input, Select } from "@/components/ui/primitives";
import { InlineError, Notice } from "@/components/ui/states";
import { api } from "@/lib/api";

type Mode = "missing_metadata" | "duplicate_metadata" | "high_priority" | "declining_performance" | "category" | "geo";

export function BulkGenerateDialog({
  open,
  siteId,
  onClose,
  onStarted,
}: {
  open: boolean;
  siteId: string;
  onClose: () => void;
  onStarted: (jobId: string) => void;
}) {
  const [mode, setMode] = useState<Mode>("missing_metadata");
  const [category, setCategory] = useState("location");
  const [geo, setGeo] = useState("");
  const [limit, setLimit] = useState(100);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function start() {
    setBusy(true);
    setError(null);
    try {
      const payload: Record<string, unknown> = { limit };
      if (mode === "missing_metadata") payload.missing_metadata = true;
      else if (mode === "duplicate_metadata") payload.duplicate_metadata = true;
      else if (mode === "high_priority") payload.high_priority = true;
      else if (mode === "declining_performance") payload.declining_performance = true;
      else if (mode === "category") payload.page_category = category;
      else if (mode === "geo") payload.geo = geo;

      const response = await api.post<{ job_id: string }>(`/sites/${siteId}/optimisation/bulk`, payload);
      onStarted(response.job_id);
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Bulk generate metadata recommendations"
      description="Runs as a background job, bounded and cancellable from the Activity log. This only generates candidates for review — nothing is published."
      width="max-w-lg"
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={start} loading={busy} disabled={mode === "geo" && !geo.trim()}>
            Start bulk generation
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <Field label="Target pages" htmlFor="bulk-mode">
          <Select id="bulk-mode" value={mode} onChange={(event) => setMode(event.target.value as Mode)}>
            <option value="missing_metadata">Pages with missing metadata</option>
            <option value="duplicate_metadata">Pages with duplicate metadata</option>
            <option value="high_priority">High-priority accepted opportunities (score ≥ 70)</option>
            <option value="declining_performance">Declining organic performance</option>
            <option value="category">A specific page category</option>
            <option value="geo">A specific geographic location</option>
          </Select>
        </Field>

        {mode === "category" ? (
          <Field label="Page category" htmlFor="bulk-category">
            <Select id="bulk-category" value={category} onChange={(event) => setCategory(event.target.value)}>
              <option value="location">Location pages</option>
              <option value="service">Service pages</option>
              <option value="home">Home page</option>
              <option value="pricing">Pricing pages</option>
              <option value="guide">Guides</option>
              <option value="contact">Contact pages</option>
              <option value="other">Other</option>
            </Select>
          </Field>
        ) : null}

        {mode === "geo" ? (
          <Field label="Location" htmlFor="bulk-geo" hint="Must match a served location in the business profile.">
            <Input id="bulk-geo" value={geo} onChange={(event) => setGeo(event.target.value)} placeholder="e.g. Manchester" />
          </Field>
        ) : null}

        <Field label="Maximum pages" htmlFor="bulk-limit" hint="Bounded so a run never processes an unlimited number of pages.">
          <Input
            id="bulk-limit" type="number" min={1} max={2000} value={limit}
            onChange={(event) => setLimit(Number(event.target.value) || 1)}
          />
        </Field>

        <Divider />
        <Notice tone="info">
          Pages that already have an active (non-terminal) recommendation are skipped automatically, so
          running this again never duplicates work. Every excluded location or service is still a hard
          block, regardless of which pages are selected here.
        </Notice>

        {error ? <InlineError error={error} /> : null}
      </div>
    </Dialog>
  );
}
