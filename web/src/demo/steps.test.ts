import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { Role } from "@/api/types";
import { registerDemoTarget, setDemoPace, type DemoTarget } from "./bus";
import { DEMO_STEPS, type DemoContext } from "./steps";

// A stand-in app: it records what a step asks the shell and the screens to do.
let log: string[];
let unregister: (() => void)[];
const ctx: DemoContext = {
  role: (role: Role) => void log.push(`role:${role}`),
  openScreen: (id) => void log.push(`screen:${id}`),
  setAsk: (open) => void log.push(`ask:${open}`),
};

beforeEach(() => {
  log = [];
  setDemoPace(0);
  unregister = (["securities", "approvals", "reports", "import", "ask", "preferences"] as DemoTarget[]).map((target) =>
    registerDemoTarget(
      target,
      (command, arg) => void log.push(`${target}.${command}${arg === undefined ? "" : `(${String(arg)})`}`),
    ),
  );
});
afterEach(() => unregister.forEach((u) => u()));

const run = async (id: string, index = 0) => {
  await DEMO_STEPS.find((s) => s.id === id)!.actions[index]!.run(ctx);
  return log;
};

describe("demo steps: what each Show me does", () => {
  it("has about nine steps, each with a title, a sentence and a Show me", () => {
    expect(DEMO_STEPS.length).toBeGreaterThanOrEqual(9);
    for (const step of DEMO_STEPS) {
      expect(step.title.length).toBeGreaterThan(0);
      expect(step.text.length).toBeGreaterThan(40);
      expect(step.actions[0]?.label).toBe("Show me");
    }
    expect(new Set(DEMO_STEPS.map((s) => s.id)).size).toBe(DEMO_STEPS.length);
  });

  it("speaks plain business words: no API terms and no status codes", () => {
    const words = /\b(API|HTTP|REST|JSON|endpoint|route|payload|multipart|If-Match|ETag)\b/i;
    const verbs = /\b(POST|GET|PATCH|PUT|DELETE)\b/; // upper case only: "delete" is an ordinary word
    const codes = /\b[2-5]\d\d\b/;
    for (const step of DEMO_STEPS) {
      const text = `${step.title} ${step.text}`;
      expect(text).not.toMatch(words);
      expect(text).not.toMatch(verbs);
      expect(text).not.toMatch(codes);
    }
  });

  it("the ledger: owner, securities screen, scroll, filter, then a cell edit", async () => {
    expect(await run("ledger")).toEqual([
      "role:owner",
      "screen:securities",
      "securities.reset",
      "securities.scroll",
      "securities.filter(Active)",
      "securities.edit",
    ]);
  });

  it("roles: viewer, then bookkeeper, then back to owner, on the securities screen", async () => {
    expect(await run("roles")).toEqual([
      "screen:securities",
      "securities.reset",
      "role:viewer",
      "role:bookkeeper",
      "role:owner",
    ]);
  });

  it("extend and paid off, as the owner, on the securities screen", async () => {
    expect(await run("extend-paid-off")).toEqual([
      "role:owner",
      "screen:securities",
      "securities.reset",
      "securities.extendOne",
      "securities.paidOff",
    ]);
  });

  it("delete several: the securities screen, then three securities sent to the owner", async () => {
    expect(await run("delete-several")).toEqual([
      "role:owner",
      "screen:securities",
      "securities.reset",
      "securities.deleteSeveral",
    ]);
  });

  it("approve: the approvals screen as the owner, to the overlap warning, then anyway", async () => {
    expect(await run("approve-conflict")).toEqual(["role:owner", "screen:approvals", "approvals.approveToConflict"]);
    log.length = 0;
    expect(await run("approve-anyway")).toEqual(["role:owner", "screen:approvals", "approvals.approveAnyway"]);
  });

  it("import: preview first, and Commit it is a second button", async () => {
    expect(await run("import")).toEqual(["role:owner", "screen:import", "import.preview"]);
    log.length = 0;
    expect(DEMO_STEPS.find((s) => s.id === "import")!.actions.map((a) => a.label)).toEqual(["Show me", "Commit it"]);
    expect(await run("import", 1)).toEqual(["screen:import", "import.commit"]);
  });

  it("deposits and people each open their own list, as the owner", async () => {
    expect(await run("deposits")).toEqual(["role:owner", "screen:deposits"]);
    log.length = 0;
    expect(await run("people")).toEqual(["role:owner", "screen:people"]);
  });

  it("export, ask and preferences each land on their own screen", async () => {
    expect(await run("export")).toEqual(["role:owner", "screen:export"]);
    log.length = 0;
    expect(await run("ask")).toEqual(["ask:true", "ask.askAndRate"]);
    log.length = 0;
    expect(await run("preferences")).toEqual(["ask:false", "role:owner", "screen:preferences", "preferences.recolour"]);
  });

  it("the report flow: make and send, modify and print, then approve", async () => {
    expect(await run("report-make")).toEqual(["ask:false", "role:owner", "screen:reports", "reports.makeReport"]);
    log.length = 0;
    expect(await run("report-modify")).toEqual(["role:owner", "screen:approvals", "approvals.modifySeven"]);
    log.length = 0;
    expect(DEMO_STEPS.find((s) => s.id === "report-modify")!.actions.map((a) => a.label)).toEqual([
      "Show me",
      "Print view",
    ]);
    expect(await run("report-modify", 1)).toEqual(["screen:approvals", "approvals.printModified"]);
    log.length = 0;
    expect(await run("report-approve")).toEqual(["role:owner", "screen:approvals", "approvals.approveModified"]);
  });

  it("every step's screen is the first screen its Show me opens", async () => {
    for (const step of DEMO_STEPS) {
      log.length = 0;
      await step.actions[0]!.run(ctx);
      const first = log.find((l) => l.startsWith("screen:") || l.startsWith("ask:true"));
      expect(first === `screen:${step.screen}` || (step.screen === "ask" && first === "ask:true")).toBe(true);
    }
  });
});
