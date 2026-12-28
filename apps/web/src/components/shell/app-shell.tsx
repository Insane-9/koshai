"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Bell, Check, ChevronDown, ChevronsUpDown, Flag, Info, Keyboard, LogOut, Menu as MenuIcon, Mic, Monitor, Moon, PanelLeftClose, PanelLeftOpen, Plus, Search, Settings, ShieldAlert, Sun, WifiOff, X } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { useOnline, useStored } from "@/lib/use-stored";
import { Mark } from "@/components/brand";
import { SecondLockReminder, VerifyEmailBanner } from "@/components/auth/account-checks";
import { ThemeMenu } from "@/components/theme-menu";
import { openReport } from "@/lib/report";
import { useTheme } from "@/components/theme";
import { Avatar, Badge, Kbd } from "@/components/ui/card";
import { Leaving } from "@/components/ui/leaving";
import { Menu, MenuContent, MenuItem, MenuLabel, MenuSeparator, MenuTrigger, Popover, PopoverContent, PopoverTrigger } from "@/components/ui/overlay";
import { Tooltip } from "@/components/ui/tooltip";
import { useCapture } from "@/components/voice/capture-context";
import { api, type Page } from "@/lib/api";
import { cn } from "@/lib/cn";
import { relativeTime, titleCase } from "@/lib/format";
import { useReminders } from "@/lib/reminders";
import { useSession } from "@/lib/session";
import { ReminderAlert } from "@/components/reminders/reminder-alert";
import { CommandPalette } from "./command-palette";
import { IdleLock } from "./idle-lock";
import { activeHref, SECONDARY, visibleNav, type NavGroup, type NavItem } from "./nav";
import { CreditRequests } from "./credit-requests";
import { DemoBanner } from "./demo";
import { MyCreditsChip } from "./my-credits";
import { SarvamCredits } from "./sarvam-credits";
import { SHORTCUT_CHORDS, ShortcutsDialog } from "./shortcuts-dialog";

interface Workspace { id: string; name: string; mode: string; status: string; role_key: string; role_name: string }
interface Notification { id: string; kind: string; severity: string; title: string; body: string | null; link: string | null; read_at: string | null; created_at: string }

function useBadges(enabled: { drafts: boolean; approvals: boolean }) {
  const drafts = useQuery({
    queryKey: ["badge", "drafts"],
    queryFn: () => api.get<Page<unknown>>("/capture/drafts", { status: "draft", limit: 1 }),
    enabled: enabled.drafts, refetchInterval: 45_000, retry: false,
  });
  const approvals = useQuery({
    queryKey: ["badge", "approvals"],
    queryFn: () => api.get<Page<unknown>>("/approvals", { view: "inbox" }),
    enabled: enabled.approvals, refetchInterval: 45_000, retry: false,
  });
  return { drafts: drafts.data?.total ?? drafts.data?.items.length ?? 0, approvals: approvals.data?.total ?? approvals.data?.items.length ?? 0 };
}

function NavLink({ item, active, collapsed, peek = false, count, onNavigate }: { item: NavItem; active: boolean; collapsed: boolean; peek?: boolean; count: number; onNavigate?: () => void }) {
  const narrow = collapsed && !peek;
  return (
    <Link
      href={item.href}
      onClick={onNavigate}
      aria-current={active ? "page" : undefined}
      aria-label={narrow ? item.label : undefined}
      className={cn(
        "group relative flex h-9 items-center gap-3 rounded-[9px] px-2.5 text-[13.5px] font-medium transition-colors",
        active ? "bg-accent-soft text-ink shadow-sm ring-1 ring-accent-line" : "text-ink-2 hover:bg-surface/70 hover:text-ink",
        collapsed && "px-[13.5px]", // the icon sits in the same spot with and without its label
      )}
    >
      {/* The marker sits on the panel's edge, or on the group's line when the page is inside a group. */}
      {active && <span className={cn("absolute h-4 w-[3px] rounded-r-full bg-accent", collapsed ? "-left-2" : "-left-3 [.border-l_&]:-left-[10px]")} aria-hidden="true" />}
      <item.icon className={cn("h-[17px] w-[17px] shrink-0", active ? "text-accent" : "text-ink-3 group-hover:text-ink-2")} strokeWidth={1.9} />
      {!narrow && <span className="truncate">{item.label}</span>}
      {count > 0 && (
        <span className={cn("num flex h-[18px] min-w-[18px] items-center justify-center rounded-full bg-accent px-1 text-[10.5px] font-semibold text-accent-ink", narrow ? "absolute -right-0.5 -top-0.5" : "ml-auto")}>
          {count > 99 ? "99+" : count}
        </span>
      )}
    </Link>
  );
}

/** "peek" is a collapsed sidebar opened by the pointer: the same rows in the same places, with their names. */
function Sidebar({ collapsed, peek = false, onToggle, onNavigate, mobile = false }: { collapsed: boolean; peek?: boolean; onToggle?: () => void; onNavigate?: () => void; mobile?: boolean }) {
  const pathname = usePathname();
  const { can } = useSession();
  const groups = visibleNav(can);
  const current = activeHref(pathname);
  const [opened, setOpened] = useState<Record<string, boolean>>({});
  const holdsPage = (group: NavGroup) => group.items.some((i) => i.href === current);
  const isOpen = (group: NavGroup) => !group.folded || (opened[group.label ?? ""] ?? holdsPage(group));
  const reminders = useReminders();
  const badges = useBadges({ drafts: can("capture.read"), approvals: can("approvals.read") });

  return (
    <nav aria-label="Primary" className={cn("flex h-full flex-col bg-surface-2/60", !mobile && "border-r border-line")}>
      <div className={cn("flex h-14 shrink-0 items-center gap-2.5 px-4")}>
        <Link href="/home" onClick={onNavigate} className="flex items-center gap-2.5" aria-label="KoshAI home">
          <Mark size={26} />
          {(!collapsed || peek) && <span className="text-[16px] font-semibold tracking-tight">Kosh<span className="text-accent">AI</span></span>}
        </Link>
        {!collapsed && onToggle && (
          <button type="button" onClick={onToggle} className="ml-auto rounded-md p-1.5 text-ink-3 hover:bg-surface hover:text-ink" aria-label="Collapse sidebar">
            <PanelLeftClose className="h-4 w-4" />
          </button>
        )}
      </div>
      {collapsed && onToggle && (
        <div className="shrink-0 px-2 pb-1">
          <button type="button" onClick={onToggle} className="flex h-9 w-full items-center gap-3 rounded-[9px] border border-line bg-surface px-[13px] text-[13px] font-medium text-ink-2 shadow-sm hover:text-ink" aria-label="Expand sidebar">
            <PanelLeftOpen className="h-4 w-4 shrink-0" />{peek && <span className="truncate">Keep open</span>}
          </button>
        </div>
      )}
      <div className={cn("min-h-0 flex-1 space-y-2 overflow-y-auto pb-4 pt-2", collapsed ? "px-2" : "px-3")}>
        {groups.map((group) => (
          <div key={group.label ?? "main"} className={cn(!collapsed && group.label && "border-t border-line pt-2")}>
            {group.label && !collapsed && (
              <button type="button" aria-expanded={isOpen(group)} onClick={() => setOpened((o) => ({ ...o, [group.label!]: !isOpen(group) }))}
                className={cn("flex h-8 w-full items-center justify-between rounded-[9px] px-2.5 text-[11px] font-semibold uppercase tracking-[0.08em] hover:bg-surface/70 hover:text-ink", holdsPage(group) ? "text-accent" : "text-ink-2")}>
                {group.label}<ChevronDown className={cn("h-3.5 w-3.5 transition-transform", isOpen(group) && "rotate-180")} aria-hidden="true" />
              </button>
            )}
            {/* The same height with and without the name, so the rows stay put when the pointer opens the sidebar. */}
            {group.label && collapsed && (
              <div className="flex h-8 items-center gap-2.5 px-[13.5px]">
                {peek && <span className={cn("shrink-0 text-[11px] font-semibold uppercase tracking-[0.08em]", holdsPage(group) ? "text-accent" : "text-ink-2")}>{group.label}</span>}
                <span className="h-px flex-1 bg-line-strong" aria-hidden="true" />
              </div>
            )}
            <div className={cn("space-y-0.5", !collapsed && !isOpen(group) && "hidden", !collapsed && group.label && "ml-[18px] border-l border-line-strong pl-2")}>
              {group.items.map((item) => (
                <NavLink key={item.href} item={item} active={current === item.href} collapsed={collapsed} peek={peek} onNavigate={onNavigate}
                  count={item.badge === "drafts" ? badges.drafts : item.badge === "approvals" ? badges.approvals : item.badge === "reminders" ? reminders.data?.due ?? 0 : 0} />
              ))}
            </div>
          </div>
        ))}
      </div>
      <div className={cn("shrink-0 space-y-0.5 border-t border-line py-2", collapsed ? "px-2" : "px-3")}>
        {SECONDARY.map((item) => <NavLink key={item.href} item={item} active={current === item.href} collapsed={collapsed} peek={peek} count={0} onNavigate={onNavigate} />)}
      </div>
    </nav>
  );
}

function WorkspaceSwitcher() {
  const { session, refresh } = useSession();
  const router = useRouter();
  const queryClient = useQueryClient();
  const { data } = useQuery({ queryKey: ["workspaces"], queryFn: () => api.get<{ items: Workspace[] }>("/auth/workspaces"), staleTime: 60_000 });
  const switchTo = async (id: string) => {
    if (id === session?.workspace?.id) return;
    await api.post("/auth/workspaces/switch", { org_id: id });
    queryClient.clear(); // nothing from the previous workspace may linger in memory
    await refresh();
    router.replace("/home");
    router.refresh();
  };
  return (
    <Menu>
      <MenuTrigger className="flex h-9 min-w-0 max-w-[145px] items-center gap-2 rounded-[9px] border border-line bg-surface px-2 sm:px-2.5 text-sm shadow-sm hover:bg-surface-2 sm:max-w-[240px]">
        <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-[5px] bg-ink text-[11px] font-semibold text-ink-inverse">{session?.workspace?.name?.[0]?.toUpperCase() ?? "?"}</span>
        <span className="truncate font-medium max-[379px]:sr-only">{session?.workspace?.name ?? "Workspace"}</span>
        <ChevronsUpDown className="h-3.5 w-3.5 shrink-0 text-ink-3 max-[379px]:hidden" />
      </MenuTrigger>
      <MenuContent align="start" className="w-64">
        <MenuLabel>Workspaces</MenuLabel>
        {(data?.items ?? []).map((w) => (
          <MenuItem key={w.id} onSelect={() => void switchTo(w.id)}>
            <span className="flex h-5 w-5 items-center justify-center rounded-[5px] bg-surface-3 text-[11px] font-semibold">{w.name[0]?.toUpperCase()}</span>
            <span className="min-w-0 flex-1">
              <span className="block truncate">{w.name}</span>
              <span className="block text-[11.5px] text-ink-3">{w.role_name}</span>
            </span>
            {w.id === session?.workspace?.id && <Check className="h-4 w-4 text-accent" />}
          </MenuItem>
        ))}
        {!session?.is_demo && <><MenuSeparator /><MenuItem onSelect={() => router.push("/onboarding?new=1")}><Plus className="h-4 w-4" /> New workspace</MenuItem></>}
      </MenuContent>
    </Menu>
  );
}

function Notifications() {
  const queryClient = useQueryClient();
  const { data } = useQuery({
    queryKey: ["notifications"],
    queryFn: () => api.get<{ items: Notification[]; unread?: number }>("/notifications", { limit: 20 }),
    refetchInterval: 60_000, retry: false,
  });
  const items = data?.items ?? [];
  const unread = data?.unread ?? items.filter((n) => !n.read_at).length;
  const markAll = async () => {
    await api.post("/notifications/read-all").catch(() => undefined);
    void queryClient.invalidateQueries({ queryKey: ["notifications"] });
  };
  const tone = (s: string) => (s === "critical" ? "bg-neg" : s === "warning" ? "bg-warn" : s === "success" ? "bg-pos" : "bg-info");
  return (
    <Popover>
      <PopoverTrigger className="relative flex h-9 w-9 items-center justify-center rounded-[9px] text-ink-2 hover:bg-surface-2 hover:text-ink" aria-label={`Notifications${unread ? `, ${unread} unread` : ""}`}>
        <Bell className="h-[18px] w-[18px]" strokeWidth={1.9} />
        {unread > 0 && <span className="absolute right-1.5 top-1.5 h-2 w-2 rounded-full bg-accent ring-2 ring-bg" />}
      </PopoverTrigger>
      <PopoverContent className="w-[min(360px,calc(100vw-1rem))] p-0">
        <div className="flex items-center justify-between border-b border-line px-4 py-3">
          <span className="text-sm font-semibold">Notifications</span>
          {unread > 0 && <button type="button" onClick={() => void markAll()} className="text-xs font-medium text-accent hover:underline">Mark all read</button>}
        </div>
        <ul className="max-h-[420px] overflow-y-auto">
          {items.length === 0 && <li className="px-4 py-10 text-center text-sm text-ink-3">You&apos;re all caught up.</li>}
          {items.map((n) => {
            const body = (
              <div className={cn("flex gap-3 px-4 py-3 hover:bg-surface-2/70", !n.read_at && "bg-accent-soft/40")}>
                <span className={cn("mt-1.5 h-2 w-2 shrink-0 rounded-full", tone(n.severity))} />
                <div className="min-w-0">
                  <div className="text-[13.5px] font-medium text-ink">{n.title}</div>
                  {n.body && <div className="mt-0.5 line-clamp-2 text-[12.5px] text-ink-3">{n.body}</div>}
                  <div className="mt-1 text-[11.5px] text-ink-3">{relativeTime(n.created_at)}</div>
                </div>
              </div>
            );
            return (
              <li key={n.id} className="border-b border-line/60 last:border-0">
                {n.link ? <Link href={n.link} onClick={() => void api.post(`/notifications/${n.id}/read`).catch(() => undefined)}>{body}</Link> : body}
              </li>
            );
          })}
        </ul>
      </PopoverContent>
    </Popover>
  );
}

function UserMenu({ onOpenShortcuts }: { onOpenShortcuts: () => void }) {
  const { session, signOut } = useSession();
  const { theme, setTheme } = useTheme();
  const router = useRouter();
  if (!session) return null;
  return (
    <Menu>
      <MenuTrigger className="rounded-full outline-offset-2" aria-label="Account menu">
        <Avatar name={session.user.full_name} size={32} />
      </MenuTrigger>
      <MenuContent className="w-64">
        <div className="px-2.5 py-2">
          <div className="truncate text-sm font-semibold text-ink">{session.user.full_name}</div>
          <div className="truncate text-xs text-ink-3">{session.is_demo ? "Sample business, no account" : session.user.email}</div>
          {session.role && <Badge className="mt-2">{titleCase(session.role)}</Badge>}
        </div>
        <MenuSeparator />
        <MenuItem onSelect={() => router.push("/settings")}><Settings className="h-4 w-4" /> Settings &amp; security</MenuItem>
        <MenuItem onSelect={onOpenShortcuts}><Keyboard className="h-4 w-4" /> Keyboard shortcuts <Kbd className="ml-auto">?</Kbd></MenuItem>
        <MenuItem onSelect={() => router.push("/settings?tab=about")}><Info className="h-4 w-4" /> About KoshAI</MenuItem>
        <MenuItem onSelect={() => openReport({ source: "other", shown: "Reported from the menu" })}><Flag className="h-4 w-4" /> Report a problem</MenuItem>
        <MenuLabel>Theme</MenuLabel>
        <div className="flex gap-1 px-2 pb-1.5">
          {([["light", Sun], ["dark", Moon], ["system", Monitor]] as const).map(([value, Icon]) => (
            <button key={value} type="button" onClick={() => setTheme(value)} aria-pressed={theme === value}
              className={cn("flex h-8 flex-1 items-center justify-center gap-1.5 rounded-[7px] text-xs font-medium capitalize", theme === value ? "bg-surface-2 text-ink ring-1 ring-line" : "text-ink-3 hover:text-ink")}>
              <Icon className="h-3.5 w-3.5" /> {value}
            </button>
          ))}
        </div>
        <MenuSeparator />
        <MenuItem onSelect={() => void signOut()}><LogOut className="h-4 w-4" /><span>Sign out<span className="block text-[11.5px] text-ink-3">On this device only</span></span></MenuItem>
        <MenuItem tone="danger" onSelect={() => void signOut(true)}><ShieldAlert className="h-4 w-4" /><span>Sign out everywhere<span className="block text-[11.5px] text-ink-3">On all your devices, this one too</span></span></MenuItem>
      </MenuContent>
    </Menu>
  );
}

const COLLAPSE_KEY = "koshai.sidebar";

export function AppShell({ children }: { children: ReactNode }) {
  const { session, can } = useSession();
  const router = useRouter();
  const capture = useCapture();
  const online = useOnline();
  const [collapsedPref, setCollapsedPref] = useStored(COLLAPSE_KEY, "0");
  const collapsed = collapsedPref === "1";
  const [mobileOpen, setMobileOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const pendingG = useRef(false);
  const gTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    const isTyping = (target: EventTarget | null) =>
      target instanceof HTMLElement &&
      (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName));

    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen((v) => !v);
        return;
      }
      if (isTyping(e.target) || e.metaKey || e.ctrlKey || e.altKey) return;

      if (e.key === "?" || (e.code === "Slash" && e.shiftKey)) {
        e.preventDefault();
        setShortcutsOpen((v) => !v);
        return;
      }

      const key = e.key.toLowerCase();
      if (pendingG.current) {
        pendingG.current = false;
        if (gTimer.current) clearTimeout(gTimer.current);
        const match = SHORTCUT_CHORDS.find((item) => item.chord === key);
        if (match) {
          e.preventDefault();
          router.push(match.href);
        }
        return;
      }
      if (key === "g") {
        pendingG.current = true;
        if (gTimer.current) clearTimeout(gTimer.current);
        gTimer.current = setTimeout(() => { pendingG.current = false; }, 1000);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      if (gTimer.current) clearTimeout(gTimer.current);
    };
  }, [router]);

  // <main> is "relative" so hidden labels inside it cannot make the whole page scroll and push the top bar away.
  // Each page eases in. Played on <main> itself, so nothing is remounted and scrolling is untouched.
  const main = useRef<HTMLElement>(null);
  const pathname = usePathname();
  useLayoutEffect(() => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    main.current?.animate([{ opacity: 0, transform: "translateY(6px)" }, { opacity: 1, transform: "none" }], { duration: 280, easing: "cubic-bezier(0.16, 1, 0.3, 1)" });
  }, [pathname]);

  // A collapsed sidebar opens over the page while the pointer is on it. The short waits keep a passing pointer from opening it.
  const [peek, setPeek] = useState(false);
  const peekTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const peekSoon = (open: boolean, wait: number) => {
    if (peekTimer.current) clearTimeout(peekTimer.current);
    peekTimer.current = setTimeout(() => setPeek(open), wait);
  };
  useEffect(() => () => { if (peekTimer.current) clearTimeout(peekTimer.current); }, []);
  const toggle = () => {
    if (peekTimer.current) clearTimeout(peekTimer.current);
    setPeek(false);
    setCollapsedPref(collapsed ? "0" : "1");
  };
  const frozen = session?.workspace?.status === "frozen";

  return (
    <div className="flex h-dvh overflow-hidden bg-bg">
      <aside className={cn("relative z-30 hidden shrink-0 transition-[width] duration-200 ease-out lg:block", collapsed ? "w-[60px]" : "w-[244px]")}
        onPointerEnter={(e) => { if (collapsed && e.pointerType === "mouse") peekSoon(true, 120); }}
        onPointerLeave={(e) => { if (e.pointerType === "mouse") peekSoon(false, 220); }}>
        <div className={cn("absolute inset-y-0 left-0 overflow-hidden bg-bg transition-[width,box-shadow] duration-200 ease-out", collapsed && !peek ? "w-[60px]" : "w-[244px]", collapsed && peek && "shadow-lg")}>
          <Sidebar collapsed={collapsed} peek={collapsed && peek} onToggle={toggle} />
        </div>
      </aside>

      {mobileOpen && (
        <div data-state="open" className="fixed inset-0 z-40 data-[state=closed]:animate-fade-out lg:hidden" role="dialog" aria-modal="true" aria-label="Navigation">
          <Leaving />
          <div className="absolute inset-0 bg-black/40 animate-fade" onClick={() => setMobileOpen(false)} />
          <div data-drawer className="absolute inset-y-0 left-0 w-[280px] animate-[drawer-in_0.3s_var(--ease-out-expo)] bg-bg shadow-lg">
            <button type="button" onClick={() => setMobileOpen(false)} className="absolute right-3 top-3.5 z-10 rounded-md p-1.5 text-ink-3 hover:bg-surface-2" aria-label="Close navigation"><X className="h-4 w-4" /></button>
            <Sidebar collapsed={false} mobile onNavigate={() => setMobileOpen(false)} />
          </div>
        </div>
      )}

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 shrink-0 items-center gap-1 border-b border-line bg-bg/85 px-2 backdrop-blur sm:gap-2 sm:px-4">
          <button type="button" className="shrink-0 rounded-[9px] p-2 text-ink-2 hover:bg-surface-2 lg:hidden" onClick={() => setMobileOpen(true)} aria-label="Open navigation"><MenuIcon className="h-5 w-5" /></button>
          <WorkspaceSwitcher />
          <button type="button" onClick={() => setPaletteOpen(true)}
            className="ml-1 hidden h-9 min-w-0 flex-1 items-center gap-2.5 rounded-[9px] border border-line bg-surface px-3 text-[13.5px] text-ink-3 shadow-sm hover:border-line-strong sm:flex sm:max-w-sm">
            <Search className="h-4 w-4 shrink-0" /> <span className="truncate">Search, jump to, or ask…</span>
            <span className="ml-auto flex gap-1"><Kbd>⌘</Kbd><Kbd>K</Kbd></span>
          </button>
          <div className="ml-auto flex shrink-0 items-center gap-0.5 sm:gap-1">
            {!online && <Badge tone="warn" className="mr-1"><WifiOff className="h-3 w-3" /> <span className="max-sm:sr-only">Offline</span></Badge>}
            <SarvamCredits />
            <MyCreditsChip />
            {session?.ai_provider === "offline" && (
              <Tooltip content="No Sarvam API key is configured. Typed capture and rule-based parsing work; speech, OCR and generated explanations are off.">
                <span><Badge tone="neutral" className="mr-1 hidden md:inline-flex">AI offline</Badge></span>
              </Tooltip>
            )}
            <button type="button" className="flex h-9 w-9 items-center justify-center rounded-[9px] text-ink-2 hover:bg-surface-2 sm:hidden" onClick={() => setPaletteOpen(true)} aria-label="Search"><Search className="h-[18px] w-[18px]" /></button>
            {(can("capture.create") || can("copilot.ask")) && (
              <Tooltip content={<span>Log or ask <Kbd className="ml-1 border-white/20 bg-white/10 text-ink-inverse">Space</Kbd></span>}>
                <button type="button" onClick={() => capture.open()} className="hidden h-9 items-center gap-2 rounded-[9px] bg-accent px-3 text-[13.5px] font-medium text-accent-ink shadow-sm hover:brightness-105 md:flex">
                  <Mic className="h-4 w-4" /> Ask Mira
                </button>
              </Tooltip>
            )}
            <ThemeMenu />
            <Tooltip content={<span>Keyboard shortcuts <Kbd className="ml-1 border-white/20 bg-white/10 text-ink-inverse">?</Kbd></span>}>
              <button
                type="button"
                onClick={() => setShortcutsOpen(true)}
                // Phones have no keyboard; the account menu still lists the shortcuts.
                className="hidden h-9 w-9 items-center justify-center rounded-[9px] text-ink-2 hover:bg-surface-2 hover:text-ink sm:flex"
                aria-label="Keyboard shortcuts"
              >
                <Keyboard className="h-[18px] w-[18px]" strokeWidth={1.9} />
              </button>
            </Tooltip>
            <Notifications />
            <UserMenu onOpenShortcuts={() => setShortcutsOpen(true)} />
          </div>
        </header>

        <DemoBanner />
        <VerifyEmailBanner />
        {frozen && (
          <div role="alert" className="flex items-center gap-2 border-b border-neg/30 bg-neg-soft px-4 py-2 text-[13px] text-neg">
            <ShieldAlert className="h-4 w-4 shrink-0" />
            This workspace is frozen pending a security review. You can read everything; changes are paused.
            <Link href="/trust" className="ml-auto font-medium underline">Open Trust &amp; security</Link>
          </div>
        )}

        <main ref={main} id="main" className="relative min-h-0 flex-1 overflow-y-auto pb-24 lg:pb-0">{children}</main>
      </div>

      <CommandPalette open={paletteOpen} onOpenChange={setPaletteOpen} onCapture={() => capture.open()} onShortcuts={() => setShortcutsOpen(true)} />
      <ShortcutsDialog open={shortcutsOpen} onOpenChange={setShortcutsOpen} />
      <ReminderAlert />
      <SecondLockReminder />
      <CreditRequests />
      <IdleLock />
    </div>
  );
}
