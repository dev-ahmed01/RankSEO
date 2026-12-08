"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useRef, useState, type ReactNode } from "react";

import { isUnauthenticated, useApp } from "./app-context";
import { Badge, Button, Dot, cx } from "./ui/primitives";
import { ErrorState, Skeleton } from "./ui/states";

interface NavItem {
  href: string;
  label: string;
  /** Planned modules are listed, clearly marked, and never rendered as working. */
  planned?: boolean;
  description?: string;
}

const NAV_SECTIONS: { title: string; items: NavItem[] }[] = [
  {
    title: "Analyse",
    items: [
      { href: "/", label: "Overview" },
      { href: "/websites", label: "Websites" },
      { href: "/pages", label: "Pages" },
      { href: "/search", label: "Search Intelligence" },
      { href: "/opportunities", label: "Opportunities" },
    ],
  },
  {
    title: "Research",
    items: [
      { href: "/technical", label: "Technical SEO" },
      { href: "/content", label: "Content Intelligence" },
      { href: "/linking", label: "Internal Linking" },
      { href: "/competitors", label: "Competitors" },
      { href: "/geographic", label: "Geographic Intelligence" },
      { href: "/ai-search", label: "AI Search Intelligence" },
    ],
  },
  {
    title: "Optimise",
    items: [
      { href: "/optimisation", label: "Optimisation" },
      { href: "/publishing", label: "Publishing" },
      { href: "/experiments", label: "Experiments" },
      { href: "/learning", label: "Learning Intelligence" },
      { href: "/revenue", label: "Revenue Intelligence" },
    ],
  },
  {
    title: "Configure",
    items: [
      { href: "/integrations", label: "Integrations" },
      { href: "/activity", label: "Activity log" },
      { href: "/settings", label: "Settings" },
    ],
  },
];

const PUBLIC_ROUTES = ["/sign-in", "/setup", "/welcome"];

function Logo() {
  return (
    <span className="flex items-center gap-2">
      <span
        aria-hidden="true"
        className="flex h-5 w-5 items-center justify-center rounded-[4px] bg-accent text-[10px] font-bold text-white"
      >
        R
      </span>
      <span className="text-sm font-semibold tracking-tight text-ink">RankSEO</span>
    </span>
  );
}

function SiteSwitcher({ onNavigate }: { onNavigate?: () => void }) {
  const { sites, activeSite, setActiveSite, activeWorkspace } = useApp();
  const [open, setOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    function handle(event: MouseEvent) {
      if (!containerRef.current?.contains(event.target as Node)) setOpen(false);
    }
    function handleKey(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", handle);
    document.addEventListener("keydown", handleKey);
    return () => {
      document.removeEventListener("mousedown", handle);
      document.removeEventListener("keydown", handleKey);
    };
  }, [open]);

  if (sites.length === 0) {
    return (
      <Link
        href="/websites"
        onClick={onNavigate}
        className="flex items-center justify-between gap-2 rounded-[5px] border border-dashed border-line-strong px-2.5 py-2 text-xs text-ink-muted hover:bg-hover"
      >
        Add your first website
        <span aria-hidden="true">+</span>
      </Link>
    );
  }

  const grouped = sites.reduce<Record<string, typeof sites>>((accumulator, site) => {
    const key = site.workspace_id;
    accumulator[key] = [...(accumulator[key] ?? []), site];
    return accumulator;
  }, {});

  return (
    <div className="relative" ref={containerRef}>
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
        aria-haspopup="listbox"
        className="flex w-full items-center justify-between gap-2 rounded-[5px] border border-line bg-surface px-2.5 py-2 text-left hover:bg-hover"
      >
        <span className="min-w-0">
          <span className="block truncate text-xs font-medium text-ink">
            {activeSite?.name ?? "Select a website"}
          </span>
          <span className="mt-0.5 flex items-center gap-1.5">
            <span className="truncate text-2xs text-ink-subtle">{activeWorkspace?.name}</span>
            {activeWorkspace?.kind === "demo" ? <Badge tone="caution">Demo</Badge> : null}
          </span>
        </span>
        <span aria-hidden="true" className="shrink-0 text-2xs text-ink-subtle">
          ▾
        </span>
      </button>

      {open ? (
        <div
          role="listbox"
          className="fade-in absolute left-0 right-0 top-full z-30 mt-1 max-h-80 overflow-y-auto rounded-[6px] border border-line bg-surface-raised py-1 shadow-pop"
        >
          {Object.entries(grouped).map(([workspaceId, workspaceSites]) => {
            const workspaceName = workspaceSites[0]?.workspace_id === workspaceId ? workspaceId : workspaceId;
            void workspaceName;
            return (
              <div key={workspaceId} className="py-0.5">
                <p className="px-2.5 py-1 text-2xs font-semibold tracking-wide text-ink-subtle uppercase">
                  {workspaceSites[0]?.is_fixture_origin ? "Demo workspace" : "Workspace"}
                </p>
                {workspaceSites.map((site) => (
                  <button
                    key={site.id}
                    type="button"
                    role="option"
                    aria-selected={site.id === activeSite?.id}
                    onClick={() => {
                      setActiveSite(site.id);
                      setOpen(false);
                      onNavigate?.();
                    }}
                    className={cx(
                      "flex w-full items-center justify-between gap-2 px-2.5 py-1.5 text-left text-xs hover:bg-hover",
                      site.id === activeSite?.id ? "text-accent-ink" : "text-ink",
                    )}
                  >
                    <span className="min-w-0">
                      <span className="block truncate">{site.name}</span>
                      <span className="block truncate text-2xs text-ink-subtle">{site.url_prefix}</span>
                    </span>
                    {site.is_verified ? (
                      <Dot tone="positive" />
                    ) : (
                      <Dot tone="caution" />
                    )}
                  </button>
                ))}
              </div>
            );
          })}
          <div className="mt-1 border-t border-line pt-1">
            <Link
              href="/websites"
              onClick={() => {
                setOpen(false);
                onNavigate?.();
              }}
              className="block px-2.5 py-1.5 text-xs text-accent hover:bg-hover"
            >
              Manage websites
            </Link>
          </div>
        </div>
      ) : null}
    </div>
  );
}

function NavLinks({ onNavigate }: { onNavigate?: () => void }) {
  const pathname = usePathname();
  return (
    <nav aria-label="Main" className="flex flex-col gap-5">
      {NAV_SECTIONS.map((section) => (
        <div key={section.title}>
          <p className="px-2.5 pb-1.5 text-2xs font-semibold tracking-wide text-ink-subtle uppercase">
            {section.title}
          </p>
          <ul className="flex flex-col gap-0.5">
            {section.items.map((item) => {
              const active =
                item.href === "/" ? pathname === "/" : pathname.startsWith(item.href);
              if (item.planned) {
                return (
                  <li key={item.href}>
                    <span
                      aria-disabled="true"
                      title={`Planned for ${item.description ?? "a later batch"}; not built yet.`}
                      className="flex cursor-not-allowed items-center justify-between gap-2 rounded-[5px] px-2.5 py-1.5 text-xs text-ink-subtle"
                    >
                      {item.label}
                      <Badge tone="neutral">Planned</Badge>
                    </span>
                  </li>
                );
              }
              return (
                <li key={item.href}>
                  <Link
                    href={item.href}
                    onClick={onNavigate}
                    aria-current={active ? "page" : undefined}
                    className={cx(
                      "flex items-center justify-between gap-2 rounded-[5px] px-2.5 py-1.5 text-xs transition-colors",
                      active
                        ? "bg-accent-soft font-medium text-accent-ink"
                        : "text-ink-muted hover:bg-hover hover:text-ink",
                    )}
                  >
                    {item.label}
                  </Link>
                </li>
              );
            })}
          </ul>
        </div>
      ))}
    </nav>
  );
}

function UserMenu() {
  const { session, signOut, role } = useApp();
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    function handle(event: MouseEvent) {
      if (!ref.current?.contains(event.target as Node)) setOpen(false);
    }
    document.addEventListener("mousedown", handle);
    return () => document.removeEventListener("mousedown", handle);
  }, [open]);

  if (!session) return null;
  const initials = (session.user.full_name ?? session.user.email)
    .split(/[\s@.]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase() ?? "")
    .join("");

  return (
    <div className="relative" ref={ref}>
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
        aria-haspopup="menu"
        className="flex w-full items-center gap-2 rounded-[5px] px-2 py-1.5 text-left hover:bg-hover"
      >
        <span
          aria-hidden="true"
          className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-surface-sunken text-2xs font-semibold text-ink-muted"
        >
          {initials}
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-xs text-ink">
            {session.user.full_name ?? session.user.email}
          </span>
          <span className="block truncate text-2xs text-ink-subtle capitalize">{role ?? "no role"}</span>
        </span>
      </button>
      {open ? (
        <div
          role="menu"
          className="fade-in absolute bottom-full left-0 right-0 z-30 mb-1 rounded-[6px] border border-line bg-surface-raised py-1 shadow-pop"
        >
          <Link
            role="menuitem"
            href="/settings"
            onClick={() => setOpen(false)}
            className="block px-2.5 py-1.5 text-xs text-ink hover:bg-hover"
          >
            Account & settings
          </Link>
          <button
            role="menuitem"
            type="button"
            onClick={signOut}
            className="block w-full px-2.5 py-1.5 text-left text-xs text-ink hover:bg-hover"
          >
            Sign out
          </button>
        </div>
      ) : null}
    </div>
  );
}

function Sidebar({ onNavigate }: { onNavigate?: () => void }) {
  return (
    <div className="flex h-full flex-col gap-5 overflow-y-auto border-r border-line bg-surface px-3 py-4">
      <div className="px-1">
        <Logo />
      </div>
      <SiteSwitcher onNavigate={onNavigate} />
      <div className="min-h-0 flex-1">
        <NavLinks onNavigate={onNavigate} />
      </div>
      <UserMenu />
    </div>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { session, loading, error } = useApp();
  const [mobileOpen, setMobileOpen] = useState(false);
  const isPublic = PUBLIC_ROUTES.includes(pathname);

  useEffect(() => {
    if (!loading && isUnauthenticated(error) && !isPublic) {
      router.replace("/sign-in");
    }
  }, [loading, error, isPublic, router]);

  useEffect(() => {
    setMobileOpen(false);
  }, [pathname]);

  if (isPublic) {
    return <main className="min-h-dvh">{children}</main>;
  }

  if (loading) {
    return (
      <div className="flex min-h-dvh">
        <div className="hidden w-60 shrink-0 border-r border-line bg-surface p-4 lg:block">
          <Skeleton className="h-5 w-24" />
          <Skeleton className="mt-5 h-10 w-full" />
          <div className="mt-6 flex flex-col gap-2">
            {Array.from({ length: 8 }).map((_, index) => (
              <Skeleton key={index} className="h-6 w-full" />
            ))}
          </div>
        </div>
        <div className="flex-1 p-6">
          <Skeleton className="h-6 w-48" />
          <Skeleton className="mt-6 h-40 w-full" />
        </div>
      </div>
    );
  }

  if (error && !isUnauthenticated(error)) {
    return (
      <main className="mx-auto max-w-2xl px-6 py-20">
        <ErrorState error={error} onRetry={() => window.location.reload()} />
      </main>
    );
  }

  if (!session) {
    return (
      <main className="flex min-h-dvh items-center justify-center px-6">
        <p className="text-sm text-ink-muted">Redirecting to sign in…</p>
      </main>
    );
  }

  return (
    <div className="flex min-h-dvh">
      <a href="#main" className="skip-link text-xs">
        Skip to main content
      </a>

      <aside className="hidden w-60 shrink-0 lg:block">
        <div className="sticky top-0 h-dvh">
          <Sidebar />
        </div>
      </aside>

      {mobileOpen ? (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div
            className="absolute inset-0 bg-black/30"
            onClick={() => setMobileOpen(false)}
            aria-hidden="true"
          />
          <div className="relative h-full w-64 max-w-[80vw]">
            <Sidebar onNavigate={() => setMobileOpen(false)} />
          </div>
        </div>
      ) : null}

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-20 flex items-center gap-3 border-b border-line bg-canvas/95 px-4 py-2.5 backdrop-blur lg:hidden">
          <Button
            variant="ghost"
            size="sm"
            onClick={() => setMobileOpen(true)}
            aria-label="Open navigation"
            aria-expanded={mobileOpen}
          >
            ☰
          </Button>
          <Logo />
        </header>
        <main id="main" className="min-w-0 flex-1 px-4 py-5 sm:px-6 sm:py-6">
          {children}
        </main>
      </div>
    </div>
  );
}

/** Standard page heading used by every screen. */
export function PageHeader({
  title,
  description,
  actions,
  meta,
}: {
  title: string;
  description?: ReactNode;
  actions?: ReactNode;
  meta?: ReactNode;
}) {
  return (
    <div className="mb-5 flex flex-wrap items-start justify-between gap-3">
      <div className="min-w-0">
        <h1 className="text-xl font-semibold text-ink">{title}</h1>
        {description ? (
          <p className="mt-1 max-w-3xl text-sm text-ink-muted">{description}</p>
        ) : null}
        {meta ? <div className="mt-2 flex flex-wrap items-center gap-2">{meta}</div> : null}
      </div>
      {actions ? <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div> : null}
    </div>
  );
}
