"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import useSWR, { mutate as globalMutate } from "swr";

import { ApiError, api, fetcher, setCsrfToken } from "@/lib/api";
import type { Role, Session, Site, Workspace } from "@/lib/types";
import { ToastStack, type ToastMessage } from "./ui/overlay";

const SITE_STORAGE_KEY = "rankseo.active-site";

interface AppState {
  session: Session | null;
  sites: Site[];
  activeSite: Site | null;
  activeWorkspace: Workspace | null;
  role: Role | null;
  loading: boolean;
  error: unknown;
  setActiveSite: (siteId: string) => void;
  refreshSession: () => Promise<void>;
  refreshSites: () => Promise<void>;
  signOut: () => Promise<void>;
  toast: (toast: Omit<ToastMessage, "id">) => void;
  can: (role: Role) => boolean;
}

const AppContext = createContext<AppState | null>(null);

const ROLE_RANK: Record<Role, number> = { viewer: 1, editor: 2, owner: 3 };

export function AppProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<ToastMessage[]>([]);
  const [activeSiteId, setActiveSiteId] = useState<string | null>(null);

  const sessionQuery = useSWR<Session>("/auth/session", fetcher, {
    revalidateOnFocus: false,
    shouldRetryOnError: false,
  });

  const authenticated = Boolean(sessionQuery.data);
  const sitesQuery = useSWR<Site[]>(authenticated ? "/sites" : null, fetcher, {
    revalidateOnFocus: false,
  });

  useEffect(() => {
    if (sessionQuery.data?.csrf_token) setCsrfToken(sessionQuery.data.csrf_token);
  }, [sessionQuery.data?.csrf_token]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const stored = window.localStorage.getItem(SITE_STORAGE_KEY);
    if (stored) setActiveSiteId(stored);
  }, []);

  const sites = useMemo(() => sitesQuery.data ?? [], [sitesQuery.data]);

  const activeSite = useMemo(() => {
    if (sites.length === 0) return null;
    return sites.find((site) => site.id === activeSiteId) ?? sites[0] ?? null;
  }, [sites, activeSiteId]);

  const activeWorkspace = useMemo(() => {
    if (!activeSite || !sessionQuery.data) return null;
    return sessionQuery.data.workspaces.find((w) => w.id === activeSite.workspace_id) ?? null;
  }, [activeSite, sessionQuery.data]);

  const setActiveSite = useCallback((siteId: string) => {
    setActiveSiteId(siteId);
    if (typeof window !== "undefined") {
      window.localStorage.setItem(SITE_STORAGE_KEY, siteId);
    }
  }, []);

  const toast = useCallback((message: Omit<ToastMessage, "id">) => {
    const id = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    setToasts((current) => [...current, { ...message, id }]);
    window.setTimeout(() => {
      setToasts((current) => current.filter((item) => item.id !== id));
    }, message.tone === "error" ? 8000 : 4500);
  }, []);

  const dismissToast = useCallback((id: string) => {
    setToasts((current) => current.filter((item) => item.id !== id));
  }, []);

  const refreshSession = useCallback(async () => {
    await sessionQuery.mutate();
  }, [sessionQuery]);

  const refreshSites = useCallback(async () => {
    await sitesQuery.mutate();
  }, [sitesQuery]);

  const signOut = useCallback(async () => {
    try {
      await api.post("/auth/logout");
    } catch {
      // Signing out locally is still correct even if the call fails.
    }
    setCsrfToken(null);
    await globalMutate(() => true, undefined, { revalidate: false });
    window.location.href = "/sign-in";
  }, []);

  const role = activeWorkspace?.role ?? null;
  const can = useCallback(
    (required: Role) => Boolean(role && ROLE_RANK[role] >= ROLE_RANK[required]),
    [role],
  );

  const value = useMemo<AppState>(
    () => ({
      session: sessionQuery.data ?? null,
      sites,
      activeSite,
      activeWorkspace,
      role,
      loading: sessionQuery.isLoading || (authenticated && sitesQuery.isLoading),
      error: sessionQuery.error ?? sitesQuery.error ?? null,
      setActiveSite,
      refreshSession,
      refreshSites,
      signOut,
      toast,
      can,
    }),
    [
      sessionQuery.data,
      sessionQuery.isLoading,
      sessionQuery.error,
      sitesQuery.isLoading,
      sitesQuery.error,
      sites,
      activeSite,
      activeWorkspace,
      role,
      authenticated,
      setActiveSite,
      refreshSession,
      refreshSites,
      signOut,
      toast,
      can,
    ],
  );

  return (
    <AppContext.Provider value={value}>
      {children}
      <ToastStack toasts={toasts} onDismiss={dismissToast} />
    </AppContext.Provider>
  );
}

export function useApp(): AppState {
  const context = useContext(AppContext);
  if (!context) throw new Error("useApp must be used inside <AppProvider>");
  return context;
}

/** True when the session query failed with 401, i.e. the user must sign in. */
export function isUnauthenticated(error: unknown): boolean {
  return error instanceof ApiError && error.isAuthError;
}
