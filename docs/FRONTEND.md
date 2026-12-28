# KoshAI web — frontend guide

Next.js 16 (App Router, React 19, TypeScript strict), Tailwind CSS v4, TanStack Query.
Source lives in `apps/web/src`. Read this before adding a screen.

## 1. Principles

* **The server is the authority.** The UI never computes money, tax or balances; it shows
  what the API returned. Client-side checks (balanced entry, password hints) exist only for
  fast feedback and are always re-checked by the API and the database.
* **Paise in, paise out.** Amounts are integers in paise. Display with `inr()` / `<Money>`;
  collect with `<MoneyInput>` (gives paise). Never `parseFloat` an amount, never multiply by 100
  yourself.
* **Indian formatting everywhere.** `₹1,23,45,678.90` (lakh/crore grouping), dates as
  `23 Dec 2026` in IST (`fmtDate`), financial years as `FY 2026–27` (`fyLabel`).
* **Every list has four states**: loading (skeleton), error (message + retry), empty (what
  this is + the one action that fills it), content. Use `<DataState>`.
* **Calm, dense, legible.** Finance users scan columns. Right-align figures with tabular
  numerals (`num` on `Th`/`Td`), keep rows compact, never truncate an amount.
* **Honest AI.** Anything a model produced is labelled, shows its confidence or grounding,
  and is never applied without an explicit confirm. Unverified statutory rules show an
  "Unverified — confirm with your CA" badge wherever their numbers appear.
* **Accessible by default.** Real `<button>`/`<a>`/`<label>`; every icon-only control has
  `aria-label`; dialogs via the provided `Dialog`/`Sheet` (focus-trapped); visible focus
  rings (global); colour is never the only signal (pair with icon or text); honour
  `prefers-reduced-motion` (global).
* **Security in the browser.** No tokens or financial data in `localStorage`/`sessionStorage`
  (theme, sidebar, voice preferences and dashboard layouts only). Never use `dangerouslySetInnerHTML` with API data — render
  OCR text, email subjects, narrations, vendor names as plain text. No external scripts,
  fonts, images or iframes (CSP is `default-src 'self'`). No `target="_blank"` to
  user-supplied URLs.

## 2. Design language

Ink on warm paper with one accent, kesar (saffron). Serif display for page titles and hero
figures (`display` class), Geist Sans for UI, tabular figures for money (`num`), Geist Mono
only for machine strings (`code`: hashes, keys, IDs).

Use semantic Tailwind colours only — they switch with the theme:

| Token | Use |
|---|---|
| `bg-bg`, `bg-surface`, `bg-surface-2`, `bg-surface-3` | page, cards, subtle fills, hover fills |
| `border-line`, `border-line-strong` | hairlines, input borders |
| `text-ink`, `text-ink-2`, `text-ink-3` | primary, secondary, muted text |
| `accent`, `accent-soft`, `accent-line`, `accent-ink` | the one brand colour: primary emphasis, focus, selected |
| `pos` / `neg` / `warn` / `info` (+ `-soft`) | success / danger / caution / informational |

Never write raw hex or Tailwind palette colours (`text-red-500`) in a screen. Radii: cards
`rounded-[14px]`, controls `rounded-[8px]`–`[10px]`. Shadows: `shadow-sm` (resting),
`shadow-md` (raised), `shadow-lg` (overlays). Motion: `animate-rise` for entering content,
`stagger` on a grid parent for sequenced reveal; nothing bounces. Links, buttons, tabs, rows and
fields ease between states and give when pressed from global CSS, so do not add that per component.
Overlays use `animate-pop` / `animate-pop-out`. A custom overlay that may be unmounted at once needs
`<Leaving />` (`ui/leaving.tsx`) inside it, or it will vanish without a closing animation.

**Side panel.** Collapsed, it opens over the page while a mouse is on it and closes when the mouse leaves; "Keep open" pins
it. Rows must stay in the same place in both states, so a click never lands on something that moved. It has no tooltips:
the names appear when it opens, and each icon has an `aria-label` for screen readers. Groups are small headings with their
pages indented under a line. `e2e/sidebar.mjs` checks this.

**Customisable dashboards.** Pass `<Dashboard id name widgets>` a list of widgets (id, title, aliases,
size, `render`). Layout, chat, preview and versions come with it. Never put a critical warning or an
"Unverified" badge in a widget of its own: people can hide widgets. The layout agent must stay free of
API calls. The studio may call only `/assistant/layout` (and
`/assistant/transcribe` when the person dictates), and `e2e/dashboard.mjs` fails on any other write.

**Speak to type.** Put `<DictateButton value onChange maxLength />` (`voice/dictate-button.tsx`) beside any chat-style
box. It only fills the box; sending stays with the person. It pauses "Hey Mira" while it listens.

**A conversation** (`lib/ear.ts`, `lib/talk-mic.ts`, `kosh-provider.tsx`). One microphone stays open until the conversation ends. `Ear` finds where words begin and end; it learns the room's noise, how
much of Mira's own voice comes back, and how long this person pauses. Speech over her stops her at once; that clip is first written down and dropped if it is her own words. Only clips with speech leave the
page. It ends on "I'm done", the round button (`mira-orb.tsx`), closing the window, another tab, or three quiet minutes, and then "Hey Mira" is on again.
Mira has one button outside the chat, the same `MiraOrb`: its panel holds talk, type, examples and the "Hey Mira" switch. Do not add another one. Her look is `MiraGem` (`mira-gem.tsx`) everywhere; `--heard` is the loudness from `KoshLevelContext`.

Primary action per screen: one `variant="primary"` (ink) button. `variant="accent"` is
reserved for capture/confirm moments. Destructive: `variant="danger"`, always behind a
confirmation that names the thing being destroyed.

## 3. Building blocks (import from `@/components/ui/*`)

| File | Exports |
|---|---|
| `button` | `Button` (`variant` primary/accent/secondary/ghost/danger/link, `size` sm/md/lg/icon, `loading`, `icon`), `Spinner` |
| `input` | `Input`, `Textarea`, `Select` (native), `Checkbox`, `MoneyInput` (`value` paise, `onValueChange`), `Field` (label + hint + error, render-prop wiring `id`/aria) |
| `card` | `Card`, `CardHeader`, `CardBody`, `Badge` (`tone`), `StatusBadge` (maps API status strings), `Kbd`, `Skeleton`, `EmptyState`, `Callout`, `Avatar` |
| `overlay` | `Dialog`, `Sheet` (right drawer for detail/drill-down), `Menu*`, `Popover*`, `Tabs*`, `Segmented` |
| `table` | `Table`, `THead`, `Th`, `Tr` (`interactive`), `Td`, `Money`, `TableSkeleton`, `Pagination`, `DataState` |
| `page` | `Page` (width + padding), `PageHeader` (eyebrow/title/description/actions/back), `StatCard`, `DescriptionList`, `Section` |
| `charts` | `Sparkline`, `TrendChart`, `BarList`, `Meter`, `Donut` (SVG, paise-aware) |
| `waterfall` | `Waterfall` — opening → movements → closing bridge (cash flow) |
| `confirm` | `ConfirmDialog` (`title`, `description`, `confirmLabel`, `tone`, `busy`, `error`, `onConfirm`, optional children for a reason field) — use for every destructive action |
| `switch` | `Switch` (accessible on/off toggle) |
| `tooltip` | `Tooltip` |
| `otp` | `OtpInput` |

Also: `@/components/account-select` (`AccountSelect`), `@/components/step-up` (`useStepUp`),
`@/components/voice/capture-context` (`useCapture().open()`), `@/components/ledger/*`
(`EntrySheet` — reuse it for any "view source entry" drill-down).

Helpers: `@/lib/format` (`inr`, `inrCompact`, `parseRupees`, `fmtDate`, `fmtDateTime`,
`relativeTime`, `todayIST`, `fyStart`, `fyLabel`, `monthStart`, `titleCase`, `bps`, `pct`,
`shortHash`), `@/lib/use-now` (`useNow` — a ticking clock for countdowns without impure renders),
`@/lib/user-agent` (`describeUserAgent` → "Chrome on macOS"), `@/lib/permission-catalogue`
(permission keys, labels and `SYSTEM_ROLE_NAMES`, mirrored from `koshai/core/permissions.py`),
`@/lib/schedule-iii` (Schedule III heads), `@/lib/use-stored` (`useStored`, `useMediaQuery`, `useOnline`), `@/lib/api` (`api.get/post/put/patch/delete/upload/download`, `ApiError`,
`errorMessage`, `Page<T>`), `@/lib/session` (`useSession()` → `session`, `can(permission)`,
`refresh`, `signOut`), `@/lib/accounts` (`useAccounts`), `@/lib/india` (`STATES`,
`ENTITY_TYPES`), `@/lib/cn` (`cn`). Icons: `lucide-react`, 16 px in buttons, stroke 1.8–2.

## 4. Data fetching

```tsx
"use client";
const list = useQuery({ queryKey: ["bills", status, offset], queryFn: () => api.get<Page<Bill>>("/commerce/bills", { status, limit: 50, offset }), placeholderData: keepPreviousData });
const create = useMutation({ mutationFn: (body: BillIn) => api.post<Bill>("/commerce/bills", body),
  onSuccess: () => { queryClient.invalidateQueries({ queryKey: ["bills"] }); toast.success("Bill saved"); },
  onError: (e) => toast.error(errorMessage(e)) });
```

* Paths are relative to `/api/v1`. The client adds the CSRF header, redirects to `/login` on
  401, and — on `403 step_up_required` — opens the authenticator prompt and **retries the
  request automatically**. You do not handle step-up yourself; just call the API.
* Show field errors from 422s with `error.fields` (`ApiError`) under the matching `Field`.
* Gate actions with `can("module.permission")` (hide what the user may not do; the API
  still enforces it). Auditors are read-only: no create/edit controls for `session.role === "auditor"`.
* After a mutation that posts to the ledger, invalidate `["journals"]`, `["accounts"]`,
  `["reports"]`, `["dashboard"]` and your own keys.
* Many actions return either a finished result or a *pending approval* (team workspaces).
  Always handle both: "Posted" vs "Sent for approval — a second person must approve".

## 5. Screen anatomy

```tsx
export default function BillsPage() {
  return (
    <Page>
      <PageHeader eyebrow="Money" title="Payables" description="One sentence on what lives here."
        actions={<Button variant="primary" icon={<Plus className="h-4 w-4" />}>New bill</Button>} />
      <Card>
        {/* filter bar */}
        <DataState loading={q.isPending} error={q.error} onRetry={() => q.refetch()} empty={rows.length === 0}
          emptyState={<EmptyState icon={…} title="No bills yet" description="…" action={…} />}>
          <Table>…</Table>
          <Pagination total={total} limit={50} offset={offset} onChange={setOffset} />
        </DataState>
      </Card>
    </Page>
  );
}
```

* Routes live under `src/app/(app)/<route>/page.tsx` (the group provides the authenticated
  shell). Client components start with `"use client"`. Wrap pages that read
  `useSearchParams()` in `<Suspense>`.
* A section with several views uses `Tabs` synced to `?tab=` so links and the back button work.
* Row click opens a `Sheet` with the detail; deep-link it with a query param (`?bill=<id>`).
* Forms: `Dialog` for ≤ ~8 fields, a dedicated route for anything larger. Disable submit
  until valid; show the server's message on failure; keep the dialog open on error.
* Copy: sentence case, plain words, say what will happen ("Post entry", not "Submit").
  Explain consequences of irreversible actions in the dialog description.
* Public pages that are not behind sign-in (the contract signer at `src/app/sign/page.tsx`, the
  invitation page) live outside the `(app)` group and must pass `quiet401: true` on API calls.
  Secrets that arrive in a link (signing tokens) are read from the URL fragment once, kept in
  memory only, and scrubbed from the address bar.
* The public landing page is `src/app/page.tsx`; it and Settings → About share `components/settings/about.tsx`.
* "Add an account" is drawn from `GET /connectors/catalogue`. To offer another gateway, bank or mail
  service, add a row to `modules/connectors/catalogue.py`; the web app needs no change.
* The reference implementation is `src/app/(app)/ledger/page.tsx` with
  `src/components/ledger/*` — match its structure, density and tone.

## 6. Checks

```
cd apps/web
npx tsc --noEmit          # must be clean
npx eslint src            # must be clean
node e2e/smoke.mjs        # with the stack running (scripts/dev.py + npm run dev)
node e2e/capture.mjs      # voice/text capture → draft → ledger, and an injection refused
node e2e/contracts.mjs --api-log <file with the API's stdout>   # draft → PDF → e-sign by the candidate
node e2e/org.mjs --api-log <file with the API's stdout>         # every /org tab, invite → invitee signs up → accepts
node e2e/money.mjs        # vendor → bill (GST, TDS) → payment; customer → invoice → receipt; card CSV → expense
node e2e/connect.mjs      # add mailboxes, Razorpay, any channel, statement, record (API with --practice-logins)
node e2e/compliance.mjs   # compliance profile, mark a filing done, hire/turnover what-ifs, CA attestation (step-up)
node e2e/features.mjs --api-log <file with the API's stdout>    # tour of every area: payroll run → payslip → bank file → paid,
                          # claim + advance, copilot (incl. injection refused) + brief PDF, all reports, audit, settings,
                          # integrations, workflow draft → enable, a 2nd member approving the founder's entry, sign-in hardening
node e2e/sidebar.mjs      # collapsed side panel: opens under the mouse, shifts nothing, stays open when pinned
node e2e/wake.mjs         # "Hey Mira" again and again: after closing her, in a noisy room, after leaving her page
node e2e/cowork.mjs --api-log <file with the API's stdout>      # assistant keys for one person and a team, reminders
node e2e/look.mjs --stand-in 9470   # "Look into it" on Home; plays Sarvam Managed Agents itself (see the top of the file)
node e2e/demo.mjs         # try it without an account, an expense into the ledger, credits run out, the owner gives more (free)
node e2e/talk.mjs         # payment links, calls and voice notes, with stand-ins (free)
```

These spend Sarvam credits, so run them by hand: `live.mjs`, `talk_live.mjs`, `voice_note_live.mjs`, `look.mjs --live`.

Run the full set against a fresh database (`scripts/dev.py --data-dir <empty dir>`) before calling a change done.

Do not run `next build` while `next dev` is running (they share `.next`).
