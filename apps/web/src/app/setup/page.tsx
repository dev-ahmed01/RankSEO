"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { api, setCsrfToken } from "@/lib/api";
import type { Session } from "@/lib/types";
import { Button, Field, Input, Panel } from "@/components/ui/primitives";
import { InlineError, Notice } from "@/components/ui/states";

const MIN_LENGTH = 12;

function passwordProblems(password: string): string[] {
  const problems: string[] = [];
  if (password.length < MIN_LENGTH) problems.push(`at least ${MIN_LENGTH} characters`);
  const classes = [
    /[a-z]/.test(password),
    /[A-Z]/.test(password),
    /[0-9]/.test(password),
    /[^A-Za-z0-9]/.test(password),
  ].filter(Boolean).length;
  if (classes < 3) problems.push("three of: lower case, upper case, digits, symbols");
  return problems;
}

export default function SetupPage() {
  const router = useRouter();
  const [form, setForm] = useState({
    full_name: "",
    email: "",
    password: "",
    workspace_name: "",
  });
  const [error, setError] = useState<unknown>(null);
  const [submitting, setSubmitting] = useState(false);
  const [closed, setClosed] = useState<boolean | null>(null);

  useEffect(() => {
    api
      .get<{ needs_first_owner: boolean }>("/auth/bootstrap-state")
      .then((state) => setClosed(!state.needs_first_owner))
      .catch(() => setClosed(null));
  }, []);

  const problems = form.password ? passwordProblems(form.password) : [];

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (problems.length > 0) return;
    setSubmitting(true);
    setError(null);
    try {
      const session = await api.post<Session>("/auth/register-owner", form);
      setCsrfToken(session.csrf_token);
      router.replace("/websites");
      router.refresh();
    } catch (caught) {
      setError(caught);
    } finally {
      setSubmitting(false);
    }
  }

  function update(key: keyof typeof form) {
    return (event: React.ChangeEvent<HTMLInputElement>) =>
      setForm((current) => ({ ...current, [key]: event.target.value }));
  }

  return (
    <div className="flex min-h-dvh items-center justify-center px-4 py-12">
      <div className="w-full max-w-md">
        <div className="mb-6 flex items-center gap-2">
          <span
            aria-hidden="true"
            className="flex h-6 w-6 items-center justify-center rounded-[5px] bg-accent text-xs font-bold text-white"
          >
            R
          </span>
          <span className="text-lg font-semibold tracking-tight text-ink">RankSEO</span>
        </div>

        <h1 className="text-xl font-semibold text-ink">Create the first owner</h1>
        <p className="mt-1 text-sm text-ink-muted">
          This runs once. RankSEO ships with no default account and no shared admin password, so the
          first owner is created here and bootstrap then closes permanently.
        </p>

        {closed ? (
          <Notice tone="warning" className="mt-4">
            An account already exists, so this form is disabled.{" "}
            <Link href="/sign-in" className="font-medium underline">
              Sign in instead
            </Link>
            , or ask an owner to invite you.
          </Notice>
        ) : null}

        <Panel className="mt-5 p-5">
          <form onSubmit={handleSubmit} className="flex flex-col gap-4" noValidate>
            <Field label="Your name" htmlFor="full_name">
              <Input
                id="full_name"
                autoComplete="name"
                value={form.full_name}
                onChange={update("full_name")}
                disabled={closed === true}
              />
            </Field>
            <Field label="Email" htmlFor="email" required>
              <Input
                id="email"
                type="email"
                autoComplete="username"
                required
                value={form.email}
                onChange={update("email")}
                disabled={closed === true}
              />
            </Field>
            <Field
              label="Password"
              htmlFor="password"
              required
              hint={`At least ${MIN_LENGTH} characters, combining three of: lower case, upper case, digits, symbols.`}
              error={problems.length > 0 ? `Needs ${problems.join(" and ")}.` : null}
            >
              <Input
                id="password"
                type="password"
                autoComplete="new-password"
                required
                value={form.password}
                onChange={update("password")}
                disabled={closed === true}
              />
            </Field>
            <Field
              label="Workspace name"
              htmlFor="workspace_name"
              required
              hint="Usually your company name. You can add more workspaces later."
            >
              <Input
                id="workspace_name"
                required
                value={form.workspace_name}
                onChange={update("workspace_name")}
                disabled={closed === true}
              />
            </Field>

            {error ? <InlineError error={error} /> : null}

            <Button
              type="submit"
              variant="primary"
              loading={submitting}
              disabled={closed === true || problems.length > 0}
              className="w-full"
            >
              Create owner and workspace
            </Button>
          </form>
        </Panel>

        <p className="mt-4 text-2xs text-ink-subtle">
          Passwords are hashed with Argon2id. The password itself is never stored, logged or
          recoverable.
        </p>
      </div>
    </div>
  );
}
