"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { ApiError, api, setCsrfToken } from "@/lib/api";
import type { Session } from "@/lib/types";
import { Button, Field, Input, Panel } from "@/components/ui/primitives";
import { InlineError, Notice } from "@/components/ui/states";

export default function SignInPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [submitting, setSubmitting] = useState(false);
  const [needsFirstOwner, setNeedsFirstOwner] = useState<boolean | null>(null);

  useEffect(() => {
    api
      .get<{ needs_first_owner: boolean }>("/auth/bootstrap-state")
      .then((state) => setNeedsFirstOwner(state.needs_first_owner))
      .catch(() => setNeedsFirstOwner(null));
  }, []);

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const session = await api.post<Session>("/auth/login", { email, password });
      setCsrfToken(session.csrf_token);
      router.replace("/");
      router.refresh();
    } catch (caught) {
      setError(caught);
    } finally {
      setSubmitting(false);
    }
  }

  const rateLimited = error instanceof ApiError && error.status === 429;

  return (
    <div className="flex min-h-dvh items-center justify-center px-4 py-12">
      <div className="w-full max-w-sm">
        <div className="mb-6 flex items-center gap-2">
          <span
            aria-hidden="true"
            className="flex h-6 w-6 items-center justify-center rounded-[5px] bg-accent text-xs font-bold text-white"
          >
            R
          </span>
          <span className="text-lg font-semibold tracking-tight text-ink">RankSEO</span>
        </div>

        <h1 className="text-xl font-semibold text-ink">Sign in</h1>
        <p className="mt-1 text-sm text-ink-muted">
          Evidence-driven organic growth intelligence for websites you are authorised to analyse.
        </p>

        {needsFirstOwner ? (
          <Notice tone="info" className="mt-4">
            No account exists yet.{" "}
            <Link href="/setup" className="font-medium text-accent hover:underline">
              Create the first owner
            </Link>{" "}
            to get started. RankSEO ships with no default password.
          </Notice>
        ) : null}

        <Panel className="mt-5 p-5">
          <form onSubmit={handleSubmit} className="flex flex-col gap-4" noValidate>
            <Field label="Email" htmlFor="email" required>
              <Input
                id="email"
                name="email"
                type="email"
                autoComplete="username"
                required
                value={email}
                onChange={(event) => setEmail(event.target.value)}
                aria-invalid={error ? true : undefined}
              />
            </Field>
            <Field label="Password" htmlFor="password" required>
              <Input
                id="password"
                name="password"
                type="password"
                autoComplete="current-password"
                required
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                aria-invalid={error ? true : undefined}
              />
            </Field>

            {error ? (
              rateLimited ? (
                <Notice tone="warning">
                  Too many failed attempts from here. Wait a few minutes before trying again.
                </Notice>
              ) : (
                <InlineError error={error} />
              )
            ) : null}

            <Button type="submit" variant="primary" loading={submitting} className="w-full">
              Sign in
            </Button>
          </form>
        </Panel>

        <p className="mt-4 text-2xs text-ink-subtle">
          Sessions are server-side, stored as a hash, and expire automatically. RankSEO never holds
          your password and never stores an access token in the browser.
        </p>
      </div>
    </div>
  );
}
