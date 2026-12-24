// @vitest-environment jsdom
// Lane KEY (Q212 to Q214): the locked screen, the restore, the set-up step and "Change location".
// What each screen sends, what it shows on each refusal, and that the app stays behind the screen.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { setTransportForTests } from "@/api/client";
import { KeyGate, SetupGate } from "./KeyGates";
import { KeyPlaceSection } from "./KeyPlaceSection";
import { ROTATED_NOTICE } from "@/features/account/accountText";
import { TEXT } from "./keyText";

const who = vi.hoisted(() => ({ role: "owner", signOut: vi.fn(async () => undefined) }));
vi.mock("@/auth/role", () => ({ useRole: () => ({ role: who.role, setRole: () => undefined }) }));
vi.mock("@/auth/session", async (real) => ({ ...(await real<object>()), signOut: who.signOut }));

const WORDS = "acorn.bagel.cider.dune.ember.fjord";
const STICK = "E:\\FinHive key";
const APP = "the ledger";

const json = (body: unknown, status = 200) =>
  new Response(body === null ? null : JSON.stringify(body), {
    status,
    headers: { "Content-Type": status >= 400 ? "application/problem+json" : "application/json" },
  });
const refused = (status: number, code: string, title: string) =>
  json({ type: "about:blank", title, status, code }, status);

const PLACES = {
  places: [
    { folder: STICK, label: "E: KINGSTON", kind: "removable", keeps_access_rules: false },
    { folder: "C:\\Users\\Owner\\FinHive vault", label: "A folder on this PC", kind: "pc", keeps_access_rules: true },
  ],
};
const LOCKED = { state: "locked", reason: "missing", saved_place: STICK };
const STATUS = {
  setup_required: false,
  movable: true,
  saved_place: STICK,
  keeps_access_rules: true,
  old_copy_left: false,
  moves: [
    { at: "2026-12-23T09:00:00Z", user_number: null, action: "restored" },
    { at: "2026-12-22T09:00:00Z", user_number: 1, action: "set" },
  ],
};

const MOVED = { saved_place: STICK, keeps_access_rules: false, old_copy_left: false, offer_rotation: false };

type Call = { method: string; url: string; body: unknown; headers: Headers };
let calls: Call[];
let answers: Record<string, () => Response>;
const sent = (route: string) => calls.filter((c) => `${c.method} ${c.url}` === route);

beforeAll(() => {
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});

beforeEach(() => {
  calls = [];
  who.role = "owner";
  who.signOut.mockClear();
  answers = {
    "GET /api/key/state": () => json({ state: "setup", reason: null, saved_place: null }),
    "GET /api/key/places": () => json(PLACES),
    "GET /api/key/restore/places": () => json(PLACES),
    "GET /api/key": () => json(STATUS),
    "POST /api/key/place-check": () => json({ folder: STICK, keeps_access_rules: false, taken: false }),
    "POST /api/account/key/backup": () =>
      json({ filename: "finhive-key-backup-2026-12-23.json", passphrase: WORDS, file_text: "{}" }),
    "POST /api/key/move": () => json(MOVED),
    "POST /api/account/key/rotate": () => json({ version: 2, rotated_on: "2026-12-24" }),
    "POST /api/key/look-again": () => json(LOCKED),
    "POST /api/key/restore": () => json({ state: "open", reason: null, saved_place: null }),
  };
  setTransportForTests(async (url, init = {}) => {
    const method = init.method ?? "GET";
    calls.push({
      method,
      url: String(url),
      body: init.body ? JSON.parse(String(init.body)) : undefined,
      headers: new Headers(init.headers),
    });
    const answer = answers[`${method} ${url}`];
    return answer ? answer() : refused(404, "not_found", "Not found");
  });
});
afterEach(() => {
  cleanup();
  setTransportForTests(null);
});

function show(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}
const click = async (name: string | RegExp) => fireEvent.click(await screen.findByRole("button", { name }));
const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe("before the sign-in", () => {
  const gate = () =>
    show(
      <KeyGate mock={false}>
        <p>{APP}</p>
      </KeyGate>,
    );

  it("shows the locked screen, with where FinHive looked, and no app", async () => {
    answers["GET /api/key/state"] = () => json(LOCKED);
    gate();
    expect(await screen.findByRole("heading", { name: TEXT.lockedTitle })).toBeTruthy();
    expect(screen.getByText(/did not find it/).textContent).toContain(STICK);
    expect(screen.queryByText(APP)).toBeNull();
  });

  it("stays locked when the key is still not there, and opens when it is", async () => {
    answers["GET /api/key/state"] = () => json(LOCKED);
    gate();
    await click(TEXT.lookAgain);
    expect((await screen.findByRole("alert")).textContent).toBe(TEXT.stillMissing);
    expect(sent("POST /api/key/look-again")[0]!.headers.get("X-FinHive-Session")).toBe("cookie");

    answers["POST /api/key/look-again"] = () => json({ state: "open", reason: null, saved_place: null });
    await click(TEXT.lookAgain);
    expect(await screen.findByText(APP)).toBeTruthy();
  });

  it("goes on to the app where there is no key route (a hosted FinHive)", async () => {
    answers["GET /api/key/state"] = () => refused(404, "not_found", "Not found");
    gate();
    expect(await screen.findByText(APP)).toBeTruthy();
  });

  it("restores from the backup file and its 6 words to a new place", async () => {
    answers["GET /api/key/state"] = () => json(LOCKED);
    answers["POST /api/key/restore"] = () => refused(400, "wrong_words", "Those words do not open this backup");
    gate();
    await click(TEXT.driveLost);
    const restore = await screen.findByRole("button", { name: TEXT.restore });
    expect(restore).toHaveProperty("disabled", true);
    fireEvent.change(screen.getByLabelText(TEXT.backupFile), {
      target: { files: [new File(['{"format":"x"}'], "backup.json")] },
    });
    type(TEXT.sixWords, "Acorn bagel cider dune ember fjord");
    fireEvent.click(await screen.findByRole("radio", { name: /E: KINGSTON/ }));
    await waitFor(() => expect(restore).toHaveProperty("disabled", false));
    fireEvent.click(restore);
    expect((await screen.findByRole("alert")).textContent).toBe("Those words do not open this backup");
    expect(sent("POST /api/key/restore")[0]!.body).toEqual({
      backup: '{"format":"x"}',
      words: "acorn bagel cider dune ember fjord",
      folder: STICK,
    });

    answers["POST /api/key/restore"] = () => json({ state: "open", reason: null, saved_place: null });
    fireEvent.click(restore);
    expect(await screen.findByText(APP)).toBeTruthy();
  });
});

describe("the set-up step", () => {
  const gate = () =>
    show(
      <SetupGate mock={false}>
        <p>{APP}</p>
      </SetupGate>,
    );

  async function toBackup() {
    gate();
    fireEvent.click(await screen.findByRole("radio", { name: /E: KINGSTON/ }));
    await click("Continue");
    await screen.findByLabelText(TEXT.ownerPassword);
  }

  async function toWords() {
    await toBackup();
    type(TEXT.ownerPassword, "owner pass");
    await click(TEXT.saveBackup);
    await screen.findByTestId("backup-words");
  }

  it("keeps the app closed until the owner has moved the key", async () => {
    await toWords();
    expect(screen.queryByText(APP)).toBeNull();
    expect(screen.getByTestId("backup-words").textContent).toContain("2. bagel");
    type(TEXT.checkWords, "bagel ember");
    await click(TEXT.moveNow);
    expect(await screen.findByRole("heading", { name: TEXT.readyTitle })).toBeTruthy();
    expect(sent("POST /api/key/move")[0]!.body).toEqual({
      current_password: "owner pass",
      folder: STICK,
      words: ["bagel", "ember"],
    });
    expect(screen.queryByTestId("backup-words")).toBeNull();
    expect(screen.queryByText(APP)).toBeNull();
    await click(TEXT.open);
    expect(await screen.findByText(APP)).toBeTruthy();
    expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain("owner pass");
  });

  describe("the offer of a new key (Q228)", () => {
    async function moveOut() {
      answers["POST /api/key/move"] = () => json({ ...MOVED, offer_rotation: true });
      await toWords();
      type(TEXT.checkWords, "bagel ember");
      await click(TEXT.moveNow);
      await screen.findByRole("heading", { name: TEXT.newKeyTitle });
    }

    it("goes on without a new key after Not now", async () => {
      await moveOut();
      expect(screen.queryByRole("button", { name: TEXT.open })).toBeNull();
      await click(TEXT.notNow);
      expect(screen.queryByRole("heading", { name: TEXT.newKeyTitle })).toBeNull();
      await click(TEXT.open);
      expect(await screen.findByText(APP)).toBeTruthy();
      expect(sent("POST /api/account/key/rotate")).toHaveLength(0);
    });

    it("makes the new key, then signs out and says to sign in again", async () => {
      await moveOut();
      await click(TEXT.makeNewKey);
      await waitFor(() => expect(who.signOut).toHaveBeenCalledWith(ROTATED_NOTICE));
      expect(sent("POST /api/account/key/rotate")).toHaveLength(1);
    });

    it("says why when it fails, and still lets the owner go on", async () => {
      answers["POST /api/account/key/rotate"] = () => refused(503, "ledger_busy", "busy");
      await moveOut();
      await click(TEXT.makeNewKey);
      expect((await screen.findByRole("alert")).textContent).toContain("The ledger is busy");
      expect(who.signOut).not.toHaveBeenCalled();
      await click(TEXT.notNow);
      expect(await screen.findByRole("button", { name: TEXT.open })).toBeTruthy();
    });

    it("does not offer a second new key when the first one is already in place", async () => {
      answers["POST /api/account/key/rotate"] = () => refused(503, "reencrypt_pending", "restart");
      await moveOut();
      await click(TEXT.makeNewKey);
      expect((await screen.findByRole("alert")).textContent).toContain("restart FinHive");
      expect(screen.queryByRole("button", { name: TEXT.makeNewKey })).toBeNull();
    });
  });

  it("keeps the words on screen after two wrong ones", async () => {
    answers["POST /api/key/move"] = () =>
      refused(400, "words_wrong", "Those are not the words of the backup you saved");
    await toWords();
    type(TEXT.checkWords, "acorn acorn");
    await click(TEXT.moveNow);
    expect((await screen.findByRole("alert")).textContent).toBe("Those are not the words of the backup you saved");
    expect(screen.getByTestId("backup-words")).toBeTruthy();
  });

  it("asks for two words, not one", async () => {
    await toWords();
    type(TEXT.checkWords, "bagel");
    await click(TEXT.moveNow);
    expect((await screen.findByRole("alert")).textContent).toBe(TEXT.checkWords);
    expect(sent("POST /api/key/move")).toHaveLength(0);
  });

  it("starts the backup again when the server no longer has it", async () => {
    answers["POST /api/key/move"] = () => refused(409, "backup_first", "Save a backup of the key first");
    await toWords();
    type(TEXT.checkWords, "bagel ember");
    await click(TEXT.moveNow);
    expect(await screen.findByLabelText(TEXT.ownerPassword)).toHaveProperty("value", "");
    expect(screen.queryByTestId("backup-words")).toBeNull();
  });

  it("does not go on to a folder that holds another key", async () => {
    answers["POST /api/key/place-check"] = () => json({ folder: STICK, keeps_access_rules: true, taken: true });
    gate();
    fireEvent.click(await screen.findByRole("radio", { name: /E: KINGSTON/ }));
    await click("Continue");
    expect((await screen.findByRole("alert")).textContent).toBe(TEXT.taken);
    expect(screen.queryByLabelText(TEXT.ownerPassword)).toBeNull();
  });

  it("takes a typed folder and says why it is refused", async () => {
    answers["POST /api/key/place-check"] = () =>
      refused(400, "inside_finhive", "That folder is inside FinHive. Choose one outside it.");
    gate();
    fireEvent.click(await screen.findByRole("radio", { name: TEXT.otherFolder }));
    type(TEXT.folderPath, "D:\\FinHive\\keys");
    await click("Continue");
    expect((await screen.findByRole("alert")).textContent).toContain("inside FinHive");
    expect(sent("POST /api/key/place-check")[0]!.body).toEqual({ folder: "D:\\FinHive\\keys" });
  });

  it("says so when the chosen drive cannot limit who reads the key", async () => {
    gate();
    fireEvent.click(await screen.findByRole("radio", { name: /E: KINGSTON/ }));
    expect(screen.getByText(TEXT.noAccessRules)).toBeTruthy();
  });

  it("warns against a folder that has FinHive inside it", async () => {
    gate();
    expect((await screen.findByRole("note")).textContent).toContain("has the FinHive folder inside it");
  });

  it("shows anyone but the owner that the owner has a step to do", async () => {
    who.role = "bookkeeper";
    gate();
    expect(await screen.findByRole("heading", { name: TEXT.waitingTitle })).toBeTruthy();
    expect(screen.queryByText(APP)).toBeNull();
    expect(sent("GET /api/key/places")).toHaveLength(0);
    await click("Sign out");
    expect(who.signOut).toHaveBeenCalled();
  });

  it("is not there once the key has its place", async () => {
    answers["GET /api/key/state"] = () => json({ state: "open", reason: null, saved_place: null });
    gate();
    expect(await screen.findByText(APP)).toBeTruthy();
  });
});

describe("Account settings", () => {
  it("shows where the key is kept and who moved it", async () => {
    show(<KeyPlaceSection />);
    expect((await screen.findByTestId("key-place")).textContent).toBe(STICK);
    const rows = screen.getAllByRole("listitem").map((li) => li.textContent);
    expect(rows[0]).toContain("Restored the key from a backup (nobody signed in)");
    expect(rows[1]).toContain("Set the key's place (user 1)");
  });

  it("opens the same steps under Change location", async () => {
    show(<KeyPlaceSection />);
    await click(TEXT.change);
    expect(await screen.findByRole("dialog", { name: TEXT.changeTitle })).toBeTruthy();
    fireEvent.click(await screen.findByRole("radio", { name: /A folder on this PC/ }));
    await click("Continue");
    expect(await screen.findByLabelText(TEXT.ownerPassword)).toBeTruthy();
  });

  it("offers a new key there too, once, when the key has just left FinHive's folder", async () => {
    answers["POST /api/key/move"] = () => json({ ...MOVED, offer_rotation: true });
    show(<KeyPlaceSection />);
    await click(TEXT.change);
    fireEvent.click(await screen.findByRole("radio", { name: /A folder on this PC/ }));
    await click("Continue");
    fireEvent.change(await screen.findByLabelText(TEXT.ownerPassword), { target: { value: "owner pass" } });
    await click(TEXT.saveBackup);
    await screen.findByTestId("backup-words");
    type(TEXT.checkWords, "bagel ember");
    await click(TEXT.moveNow);
    expect(await screen.findByRole("heading", { name: TEXT.newKeyTitle })).toBeTruthy();
    await click(TEXT.notNow);
    expect(screen.queryByRole("heading", { name: TEXT.newKeyTitle })).toBeNull();
    expect(screen.getByRole("status").textContent).toBe(TEXT.moved);
  });

  it("offers no change where the key is not FinHive's to move", async () => {
    answers["GET /api/key"] = () => json({ ...STATUS, movable: false, saved_place: null, moves: [] });
    show(<KeyPlaceSection />);
    expect((await screen.findByTestId("key-place")).textContent).toBe(TEXT.keptNowhere);
    expect(screen.queryByRole("button", { name: TEXT.change })).toBeNull();
  });
});
