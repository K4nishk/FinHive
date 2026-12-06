// The guided demo: what each step says (plain business words, for a client) and what "Show me"
// does in the app. A step acts through the DemoContext the shell hands it, so the same steps run
// in the page and in the tests.
import type { Role } from "@/api/types";
import { callDemo, hold } from "./bus";

export type ScreenId = "loans" | "approvals" | "reports" | "import" | "export" | "preferences" | "admin";

export interface DemoContext {
  role(role: Role): void;
  openScreen(id: ScreenId): void;
  setAsk(open: boolean): void;
}

export interface DemoAction {
  label: string;
  run(ctx: DemoContext): Promise<void>;
}

export interface DemoStep {
  id: string;
  title: string;
  /** One or two plain sentences for the client. No API words, no status codes. */
  text: string;
  /** The screen the first action lands on, and the role it needs. */
  screen: ScreenId | "ask";
  actions: DemoAction[];
}

const show = (run: DemoAction["run"], label = "Show me"): DemoAction => ({ label, run });

export const DEMO_STEPS: DemoStep[] = [
  {
    id: "ledger",
    title: "Your loan ledger",
    text: "Every loan is one row. Scroll through them, narrow the list with a search, and type a new amount straight into a cell. It saves in the background, so there is no Save button to press.",
    screen: "loans",
    actions: [
      show(async (ctx) => {
        ctx.role("owner");
        ctx.openScreen("loans");
        await callDemo("loans", "reset");
        await callDemo("loans", "scroll");
        await callDemo("loans", "filter", "Active");
        await hold(900);
        await callDemo("loans", "edit");
      }),
    ],
  },
  {
    id: "roles",
    title: "Different people, different buttons",
    text: "The owner, the bookkeeper and the viewer each see only what their job allows. A viewer can look but cannot change anything.",
    screen: "loans",
    actions: [
      show(async (ctx) => {
        ctx.openScreen("loans");
        await callDemo("loans", "reset");
        for (const role of ["viewer", "bookkeeper", "owner"] as const) {
          ctx.role(role);
          await hold(2000);
        }
      }),
    ],
  },
  {
    id: "extend-paid-off",
    title: "Extend a loan, or mark it paid off",
    text: "Extending a loan, one or many, is sent to the owner to confirm, with the interest worked out. Marking a loan as paid off is sent the same way. The loan waits until then.",
    screen: "loans",
    actions: [
      show(async (ctx) => {
        ctx.role("owner");
        ctx.openScreen("loans");
        await callDemo("loans", "reset");
        await callDemo("loans", "extendOne");
        await hold(600);
        await callDemo("loans", "paidOff");
      }),
    ],
  },
  {
    id: "delete-several",
    title: "Delete several loans at once",
    text: "Deleting many loans is a big step, so it does not happen straight away. The loans stay in the ledger, marked Awaiting approval, until the owner agrees.",
    screen: "loans",
    actions: [
      show(async (ctx) => {
        ctx.role("owner");
        ctx.openScreen("loans");
        await callDemo("loans", "reset");
        await callDemo("loans", "deleteSeveral");
      }),
    ],
  },
  {
    id: "approve-conflict",
    title: "The owner reviews a request",
    text: "The owner sees exactly what is being asked. Here two requests touch the same loan, so FinHive warns about the overlap before anything changes.",
    screen: "approvals",
    actions: [
      show(async (ctx) => {
        ctx.role("owner");
        ctx.openScreen("approvals");
        await callDemo("approvals", "approveToConflict");
      }),
    ],
  },
  {
    id: "approve-anyway",
    title: "Approve anyway",
    text: "After reading the warning, the owner can still go ahead. FinHive records that the warning was overridden.",
    screen: "approvals",
    actions: [
      show(async (ctx) => {
        ctx.role("owner");
        ctx.openScreen("approvals");
        await callDemo("approvals", "approveAnyway");
      }),
    ],
  },
  {
    id: "import",
    title: "Bring in a spreadsheet",
    text: "Choose a CSV file and FinHive checks it before it saves anything: how many rows are new, which replace an existing loan, and which are skipped and why. Replacements wait for the owner.",
    screen: "import",
    actions: [
      show(async (ctx) => {
        ctx.role("owner");
        ctx.openScreen("import");
        await callDemo("import", "preview");
      }),
      {
        label: "Commit it",
        async run(ctx) {
          ctx.openScreen("import");
          await callDemo("import", "commit");
        },
      },
    ],
  },
  {
    id: "export",
    title: "Take a spreadsheet out",
    text: "The export is a CSV that opens safely in a spreadsheet. Any cell that could be mistaken for a formula is marked as plain text, so nothing runs by accident.",
    screen: "export",
    actions: [
      show(async (ctx) => {
        ctx.role("owner");
        ctx.openScreen("export");
      }),
    ],
  },
  {
    id: "ask",
    title: "Ask FinHive",
    text: "Ask a question about the loan book in plain words. Rate the answer with a thumbs up or down, and say what was missing if it fell short.",
    screen: "ask",
    actions: [
      show(async (ctx) => {
        ctx.setAsk(true);
        await callDemo("ask", "askAndRate");
      }),
    ],
  },
  {
    id: "preferences",
    title: "Make it yours",
    text: "Choose the colours for each loan status, in a light or a dark look. The ledger follows as soon as you change one.",
    screen: "preferences",
    actions: [
      show(async (ctx) => {
        ctx.setAsk(false);
        ctx.role("owner");
        ctx.openScreen("preferences");
        await callDemo("preferences", "recolour");
      }),
      {
        label: "See it in the ledger",
        async run(ctx) {
          ctx.openScreen("loans");
          await callDemo("loans", "reset");
          await callDemo("loans", "filter", "Overdue");
        },
      },
    ],
  },
  {
    id: "report-make",
    title: "Work out a report and send it",
    text: "On the Reports screen, pick seven loans and a 3-month extension. FinHive works out each loan's interest and new due date, and the totals, as you go. Then it is sent to the owner for approval.",
    screen: "reports",
    actions: [
      show(async (ctx) => {
        ctx.role("owner");
        ctx.openScreen("reports");
        await callDemo("reports", "makeReport");
      }),
    ],
  },
  {
    id: "report-modify",
    title: "Correct a report before approving it",
    text: "One borrower wants 10 days instead, another paid the same day, and a third has TDS ticked (its interest and commission rates stay locked as entered). Change those rows, save them together, and each row shows what it was and what it is now. The report is now marked Both, because it mixes months and days.",
    screen: "approvals",
    actions: [
      show(async (ctx) => {
        ctx.role("owner");
        ctx.openScreen("approvals");
        await callDemo("approvals", "modifySeven");
      }),
      {
        label: "Print view",
        async run(ctx) {
          ctx.openScreen("approvals");
          await callDemo("approvals", "printModified");
        },
      },
    ],
  },
  {
    id: "report-approve",
    title: "Approve it",
    text: "The owner approves the corrected report. The loan that paid the same day is left exactly as it was: no new dates, no change of status.",
    screen: "approvals",
    actions: [
      show(async (ctx) => {
        ctx.role("owner");
        ctx.openScreen("approvals");
        const same = await callDemo("approvals", "approveModified");
        if (typeof same === "string") {
          ctx.openScreen("loans");
          await callDemo("loans", "reset");
          await callDemo("loans", "filter", same);
        }
      }),
    ],
  },
];
