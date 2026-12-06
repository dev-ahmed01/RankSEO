"use client";

import type { ApiErrorBody } from "./types";

/**
 * Typed API client.
 *
 * Requests are same-origin (`/api/v1/...` is rewritten to the API in
 * next.config.ts), so the session cookie travels automatically and nothing
 * token-shaped is ever held in JavaScript. The CSRF token is read from the
 * readable `rankseo_csrf` cookie and echoed in `X-CSRF-Token`, which is the
 * double-submit pattern the API enforces.
 */

export const API_PREFIX = "/api/v1";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly field: string | null;
  readonly hint: string | null;
  readonly requestId: string | null;

  constructor(status: number, body: ApiErrorBody | null, fallback: string) {
    const message = body?.error?.message ?? fallback;
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = body?.error?.code ?? "unknown_error";
    this.field = body?.error?.field ?? null;
    this.hint = body?.error?.hint ?? null;
    this.requestId = body?.request_id ?? null;
  }

  get isAuthError(): boolean {
    return this.status === 401;
  }

  get isPermissionError(): boolean {
    return this.status === 403 && this.code !== "csrf_token_missing";
  }
}

function readCookie(name: string): string | null {
  if (typeof document === "undefined") return null;
  const match = document.cookie.match(new RegExp(`(?:^|; )${name}=([^;]*)`));
  return match?.[1] ? decodeURIComponent(match[1]) : null;
}

let csrfToken: string | null = null;

export function setCsrfToken(token: string | null): void {
  csrfToken = token;
}

function currentCsrfToken(): string {
  return csrfToken ?? readCookie("rankseo_csrf") ?? "";
}

type Method = "GET" | "POST" | "PATCH" | "PUT" | "DELETE";

interface RequestOptions {
  method?: Method;
  body?: unknown;
  formData?: FormData;
  signal?: AbortSignal;
  /** Treat a 404 as `null` instead of throwing (used for optional resources). */
  nullOn404?: boolean;
}

async function parseError(response: Response): Promise<ApiErrorBody | null> {
  try {
    return (await response.json()) as ApiErrorBody;
  } catch {
    return null;
  }
}

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const method = options.method ?? "GET";
  const headers: Record<string, string> = { Accept: "application/json" };
  let body: BodyInit | undefined;

  if (options.formData) {
    body = options.formData;
  } else if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(options.body);
  }
  if (method !== "GET") {
    headers["X-CSRF-Token"] = currentCsrfToken();
  }

  const response = await fetch(`${API_PREFIX}${path}`, {
    method,
    headers,
    body,
    credentials: "same-origin",
    signal: options.signal,
    cache: "no-store",
  });

  if (response.status === 404 && options.nullOn404) {
    return null as T;
  }
  if (!response.ok) {
    throw new ApiError(response.status, await parseError(response), response.statusText);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  const text = await response.text();
  if (!text) return undefined as T;
  return JSON.parse(text) as T;
}

export const api = {
  get: <T,>(path: string, init?: Omit<RequestOptions, "method" | "body">) =>
    request<T>(path, { ...init, method: "GET" }),
  post: <T,>(path: string, body?: unknown, init?: Omit<RequestOptions, "method" | "body">) =>
    request<T>(path, { ...init, method: "POST", body }),
  patch: <T,>(path: string, body?: unknown) => request<T>(path, { method: "PATCH", body }),
  put: <T,>(path: string, body?: unknown) => request<T>(path, { method: "PUT", body }),
  del: <T,>(path: string) => request<T>(path, { method: "DELETE" }),
  upload: <T,>(path: string, formData: FormData) => request<T>(path, { method: "POST", formData }),
};

/** SWR fetcher. A 404 on an optional resource resolves to `null`. */
export const fetcher = <T,>(path: string): Promise<T> => api.get<T>(path);

export function buildQuery(params: Record<string, string | number | boolean | null | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === null || value === undefined || value === "") continue;
    search.set(key, String(value));
  }
  const query = search.toString();
  return query ? `?${query}` : "";
}

/** Poll a background job until it reaches a terminal state. */
export async function waitForJob(
  jobId: string,
  onProgress?: (job: { status: string; progress: number; progress_message: string | null }) => void,
  options: { intervalMs?: number; timeoutMs?: number } = {},
): Promise<{ status: string; error: string | null; result: Record<string, unknown> }> {
  const interval = options.intervalMs ?? 1200;
  const timeout = options.timeoutMs ?? 10 * 60 * 1000;
  const startedAt = Date.now();

  for (;;) {
    const job = await api.get<{
      status: string;
      progress: number;
      progress_message: string | null;
      error: string | null;
      result: Record<string, unknown>;
    }>(`/jobs/${jobId}`);
    onProgress?.(job);
    if (["succeeded", "failed", "cancelled"].includes(job.status)) {
      return { status: job.status, error: job.error, result: job.result };
    }
    if (Date.now() - startedAt > timeout) {
      return {
        status: "timeout",
        error: "The job is still running. Check the Activity log for its final state.",
        result: {},
      };
    }
    await new Promise((resolve) => setTimeout(resolve, interval));
  }
}
