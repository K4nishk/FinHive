import {
  BarChart3,
  CheckSquare,
  ChevronsLeft,
  ChevronsRight,
  Download,
  Landmark,
  MessageSquare,
  Presentation,
  Settings,
  ShieldCheck,
  Table2,
  Upload,
  UserCog,
  Users,
  X,
} from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { lazy, Suspense, useEffect, useMemo, useRef, useState, type ComponentType } from "react";
import { toast } from "sonner";
import { recomputeStatuses } from "@/api/account";
import type { Role } from "@/api/types";
import { DemoLine, DemoNote } from "@/auth/DemoNote";
import { can, type Action } from "@/auth/permissions";
import { useRole } from "@/auth/role";
import { SessionMenu } from "@/features/account/SessionMenu";
import { Button } from "@/components/ui/button";
import type { DemoContext, ScreenId } from "@/demo/steps";
import { AccountSettings } from "@/features/account/AccountSettings";
import { KeyBanner } from "@/features/account/KeyBanner";
import { ExportTab } from "@/features/export/ExportTab";
import { ImportTab } from "@/features/imports/ImportTab";
import { DEPOSITS, type PickedRows } from "@/features/securities/ledger";
import { SpreadsheetTab } from "@/features/securities/SpreadsheetTab";
import { applyStatusColours, applyTheme } from "@/features/settings/preferences";
import { useApplySavedPreferences } from "@/features/settings/usePreferences";
import { cn } from "@/lib/utils";

// Build-time switch: `VITE_API_MOCK=1` is the stand-in server with the demo (local development and
// the vitest run). In every other build it is `false` here, so the lazy imports below, and with
// them the demo panel, the presenter notes, the role switch, the stand-in server and the screens
// of later lanes, are not in `web/dist` at all (checked by `npm run check:dist`).
const MOCK = __API_MOCK__;
/** The stand-in server with its developer tools. The one-file demo for a client has none of them. */
const DEV_TOOLS = __API_MOCK__ && !__DEMO_FILE__;

const DemoPanel = MOCK ? lazy(() => import("@/demo/DemoPanel").then((m) => ({ default: m.DemoPanel }))) : null;
const PresenterNotes = DEV_TOOLS
  ? lazy(() => import("@/demo/PresenterNotes").then((m) => ({ default: m.PresenterNotes })))
  : null;
const AdminTab = DEV_TOOLS
  ? lazy(() => import("@/features/admin/AdminTab").then((m) => ({ default: m.AdminTab })))
  : null;
const ApprovalsTab = lazy(() => import("@/features/approvals/ApprovalsTab").then((m) => ({ default: m.ApprovalsTab })));
// Ask FinHive: the stand-in server's canned panel in the mock build, the real one (the API's
// `POST /api/agent/turns`) in every other build (lane ASK-WEB, Q197). The mock panel is not in `web/dist`.
const AskPanel = MOCK
  ? lazy(() => import("@/features/ask/AskPanel").then((m) => ({ default: m.AskPanel })))
  : lazy(() => import("@/features/ask/AskPanelLive").then((m) => ({ default: m.AskPanel })));
const ReportsTab = lazy(() => import("@/features/reports/ReportsTab").then((m) => ({ default: m.ReportsTab })));
const DepositReportDialog = lazy(() =>
  import("@/features/reports/DepositReportDialog").then((m) => ({ default: m.DepositReportDialog })),
);
const PeopleTab = lazy(() => import("@/features/people/PeopleTab").then((m) => ({ default: m.PeopleTab })));
const PreferencesTab = DEV_TOOLS
  ? lazy(() => import("@/features/settings/PreferencesTab").then((m) => ({ default: m.PreferencesTab })))
  : null;

/** Keeps the saved theme and status colours on the page (the preferences screen is a later lane's). */
function SavedLook() {
  useApplySavedPreferences();
  return null;
}

interface Screen {
  id: string;
  label: string;
  icon: ComponentType<{ className?: string }>;
  /** On the real API only the screens that are real show; the rest wait for lane 4b-3. */
  ready: boolean;
  /** Hidden from a role that could not use it. */
  needs?: Action;
  /** false: opened from the top bar only (Account settings, Q145). */
  sidebar?: boolean;
}

const SCREENS: Screen[] = [
  { id: "securities", label: "Securities", icon: Table2, ready: true },
  { id: "deposits", label: "Deposits", icon: Landmark, ready: true },
  { id: "people", label: "People", icon: Users, ready: true },
  // Opened from the Deposits grid's Export button.
  { id: "deposits-export", label: "Export Deposits", icon: Download, ready: true, needs: "export", sidebar: false },
  { id: "approvals", label: "Approvals", icon: CheckSquare, ready: true },
  { id: "import", label: "Import", icon: Upload, ready: true, needs: "import" },
  { id: "export", label: "Export", icon: Download, ready: true, needs: "export" },
  { id: "preferences", label: "Preferences", icon: Settings, ready: DEV_TOOLS, needs: "preferences" },
  { id: "admin", label: "Admin", icon: ShieldCheck, ready: DEV_TOOLS, needs: "admin.recompute" },
  { id: "reports", label: "Reports", icon: BarChart3, ready: true },
  // Lane W-ACCT (Q145): on the real API, from the "Account settings" link in the top bar.
  { id: "account", label: "Account settings", icon: UserCog, ready: !MOCK, sidebar: false },
];

const NARROW = 768; // Tailwind's md breakpoint, in px: below it the sidebar starts collapsed

/** The shell: a sidebar that collapses, a header bar, a workspace of open tabs, and the Ask panel. */
export function App() {
  const [collapsed, setCollapsed] = useState(() => typeof window !== "undefined" && window.innerWidth < NARROW);
  const [tabs, setTabs] = useState<string[]>(["securities"]);
  const [active, setActive] = useState("securities");
  const [picked, setPicked] = useState<PickedRows | null>(null); // rows ticked on a list, for Reports
  const [depositReport, setDepositReport] = useState<{ picked: PickedRows; sent: () => void } | null>(null);
  const [askOpen, setAskOpen] = useState(false);
  const [demoOpen, setDemoOpen] = useState(__DEMO_FILE__);
  const [notesOn, setNotesOn] = useState(false); // presenter notes: off until the owner turns them on
  const [resetKey, setResetKey] = useState(0); // a new key remounts the screens, so the demo starts clean
  const { role, setRole } = useRole();
  const client = useQueryClient();

  const open = (id: string) => {
    setTabs((t) => (t.includes(id) ? t : [...t, id]));
    setActive(id);
  };
  const report = (rows: PickedRows) => {
    setPicked(rows);
    open("reports");
  };
  const close = (id: string) => {
    if (id === "reports") setPicked(null);
    const rest = tabs.filter((t) => t !== id);
    setTabs(rest);
    if (active === id) setActive(rest[rest.length - 1] ?? "");
  };
  const screen = (id: string) => SCREENS.find((s) => s.id === id)!;
  const allowed = (id: string) => {
    const needs = screen(id).needs;
    return !needs || can(role, needs);
  };

  // A role switch closes the tabs the new role may not use.
  function changeRole(next: Role) {
    setRole(next);
    const keep = (id: string) => {
      const needs = screen(id).needs;
      return !needs || can(next, needs);
    };
    setTabs((t) => t.filter(keep));
    if (!keep(active)) setActive("securities");
  }

  // The demo drives the shell through one stable object; `latest` keeps it pointing at this render.
  const latest = useRef({ changeRole, open });
  latest.current = { changeRole, open };
  const demoContext = useMemo<DemoContext | null>(
    () =>
      __API_MOCK__
        ? {
            role: (next) => latest.current.changeRole(next),
            openScreen: (id: ScreenId) => latest.current.open(id),
            setAsk: setAskOpen,
          }
        : null,
    [],
  );

  // After a reset the screens have unmounted (Preferences puts the saved look back as it goes), so
  // the default look is applied last.
  useEffect(() => {
    if (resetKey === 0) return;
    applyTheme(null);
    applyStatusColours({});
  }, [resetKey]);

  /** Reseeds the made-up data and puts the shell back as it started. */
  async function resetDemo() {
    (await import("@/api/mockServer")).resetMock();
    setRole("owner");
    setTabs(["securities"]);
    setActive("securities");
    setPicked(null);
    setDepositReport(null);
    setAskOpen(false);
    setNotesOn(false);
    setResetKey((k) => k + 1);
    void client.resetQueries();
  }

  // The 403 path: a forbidden write that is reached anyway is refused by the server and said plainly.
  async function tryBlockedWrite() {
    try {
      await recomputeStatuses();
    } catch {
      toast.error("403: your role cannot recompute statuses. The control is hidden, and the server refuses it too.");
    }
  }

  return (
    <div className="flex h-full">
      {MOCK ? <SavedLook /> : null}
      <aside
        className={cn(
          "flex shrink-0 flex-col border-r border-border bg-muted transition-[width]",
          collapsed ? "w-14" : "w-52",
        )}
      >
        <div className="flex h-12 items-center justify-between px-3">
          {collapsed ? null : <span className="text-sm font-semibold tracking-tight">FinHive</span>}
          <Button
            variant="ghost"
            size="icon"
            onClick={() => setCollapsed((c) => !c)}
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          >
            {collapsed ? <ChevronsRight /> : <ChevronsLeft />}
          </Button>
        </div>
        <nav className="flex flex-col gap-1 px-2">
          {SCREENS.filter((s) => s.ready && s.sidebar !== false && allowed(s.id)).map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              title={label}
              onClick={() => open(id)}
              aria-current={active === id ? "page" : undefined}
              className={cn(
                "flex h-9 items-center gap-3 rounded-md px-2 text-sm hover:bg-background disabled:opacity-40",
                active === id && "bg-background font-medium",
              )}
            >
              <Icon className="size-4 shrink-0" />
              {collapsed ? null : label}
            </button>
          ))}
          <button
            onClick={() => setAskOpen((o) => !o)}
            title="Ask FinHive"
            aria-pressed={askOpen}
            className={cn(
              "flex h-9 items-center gap-3 rounded-md px-2 text-sm hover:bg-background",
              askOpen && "bg-background font-medium",
            )}
          >
            <MessageSquare className="size-4 shrink-0" />
            {collapsed ? null : "Ask FinHive"}
          </button>
        </nav>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-12 shrink-0 items-center gap-3 border-b border-border px-4">
          <div className="flex h-full min-w-0 items-end gap-1 overflow-x-auto">
            {tabs.map((id) => (
              <div
                key={id}
                className={cn(
                  "flex h-9 shrink-0 items-center gap-2 rounded-t-md border border-b-0 border-border px-3 text-sm",
                  active === id ? "bg-background" : "bg-muted text-muted-foreground",
                )}
              >
                <button onClick={() => setActive(id)}>{screen(id).label}</button>
                <button onClick={() => close(id)} aria-label={`Close ${screen(id).label}`}>
                  <X className="size-3.5" />
                </button>
              </div>
            ))}
          </div>
          <span className="ml-auto hidden text-xs text-muted-foreground lg:inline">{MOCK ? "Made-up data" : null}</span>
          {DEV_TOOLS && role === "owner" ? (
            <label
              className="hidden shrink-0 items-center gap-2 text-xs text-muted-foreground sm:flex"
              title="Notes for the person presenting, on each screen"
            >
              <input type="checkbox" checked={notesOn} onChange={(e) => setNotesOn(e.target.checked)} />
              Presenter notes
            </label>
          ) : null}
          {MOCK ? (
            <Button
              variant={demoOpen ? "default" : "outline"}
              size="sm"
              aria-pressed={demoOpen}
              onClick={() => setDemoOpen((o) => !o)}
            >
              <Presentation /> Demo
            </Button>
          ) : null}
          {DEV_TOOLS && !can(role, "admin.recompute") ? (
            <Button
              variant="ghost"
              size="sm"
              className="hidden sm:inline-flex"
              onClick={() => void tryBlockedWrite()}
              title="Demo: sends a write this role is not allowed to make"
            >
              Try a blocked write
            </Button>
          ) : null}
          {MOCK ? (
            <label
              className={cn(
                "flex shrink-0 items-center gap-2 text-xs text-muted-foreground",
                tabs.length === 0 && "ml-auto",
              )}
            >
              <span className="hidden sm:inline">{__DEMO_FILE__ ? "Signed in as" : "Prototype role"}</span>
              <select
                aria-label="Prototype role"
                className="h-8 rounded-md border border-border bg-background px-2 text-sm text-foreground"
                value={role}
                onChange={(e) => changeRole(e.target.value as Role)}
              >
                <option value="owner">Owner</option>
                <option value="bookkeeper">Bookkeeper</option>
                <option value="viewer">Viewer</option>
              </select>
            </label>
          ) : (
            <SessionMenu role={role} onAccount={() => open("account")} />
          )}
        </header>
        <Suspense fallback={null}>
          {MOCK && PresenterNotes && role === "owner" && notesOn ? (
            <PresenterNotes screens={[active, ...(askOpen ? ["ask"] : [])]} />
          ) : null}
        </Suspense>
        {__DEMO_FILE__ ? <DemoLine /> : MOCK ? null : <DemoNote />}
        {!MOCK && role === "owner" ? <KeyBanner onOpen={() => open("account")} /> : null}
        <div className="flex min-h-0 flex-1">
          <main key={resetKey} className="min-h-0 min-w-0 flex-1">
            {active === "securities" ? <SpreadsheetTab onOpenExport={() => open("export")} onReport={report} /> : null}
            {active === "deposits" ? (
              <SpreadsheetTab
                ledger={DEPOSITS}
                onOpenExport={() => open("deposits-export")}
                onReport={(picked, sent) => setDepositReport({ picked, sent })}
              />
            ) : null}
            {active === "deposits-export" ? <ExportTab ledger={DEPOSITS} /> : null}
            <Suspense fallback={null}>
              {active === "people" ? <PeopleTab /> : null}
              {active === "approvals" ? <ApprovalsTab /> : null}
              {active === "deposits" && depositReport ? (
                <DepositReportDialog
                  picked={depositReport.picked}
                  onClose={() => setDepositReport(null)}
                  onSent={() => {
                    depositReport.sent();
                    setDepositReport(null);
                  }}
                />
              ) : null}
              {active === "reports" ? (
                <ReportsTab
                  onOpenApprovals={() => open("approvals")}
                  picked={picked}
                  onClearPicked={() => setPicked(null)}
                />
              ) : null}
              {active === "preferences" && PreferencesTab ? <PreferencesTab /> : null}
              {active === "admin" && AdminTab ? <AdminTab /> : null}
            </Suspense>
            {active === "import" ? <ImportTab /> : null}
            {active === "export" ? <ExportTab /> : null}
            {active === "account" ? <AccountSettings role={role} /> : null}
            {active === "" ? (
              <p className="p-6 text-sm text-muted-foreground">Open a screen from the sidebar.</p>
            ) : null}
          </main>
          <Suspense fallback={null}>
            {askOpen ? <AskPanel key={resetKey} onClose={() => setAskOpen(false)} /> : null}
            {MOCK && DemoPanel && demoOpen ? (
              <DemoPanel ctx={demoContext!} onReset={() => void resetDemo()} onClose={() => setDemoOpen(false)} />
            ) : null}
          </Suspense>
        </div>
      </div>
    </div>
  );
}
