// Lane KEY (Q212 to Q214): the owner gives the key a place, a restart without the drive is locked,
// and the backup restores it to another place. On its own FinHive Web server (serve_key.py) with its
// own throwaway folders, so it leaves the other specs' servers alone. Written by the lane, run by
// the owner: `npm run build && npm run e2e -- e2e/key.spec.ts`.
import { expect, test, type Page } from "@playwright/test";
import { spawn, type ChildProcess } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, renameSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { PROJECTS, portOf, type ProjectName } from "./servers";

const python = process.env.FINHIVE_E2E_PYTHON ?? "python";

let server: ChildProcess | null = null;
let root = "";
let base = "";

async function start(): Promise<void> {
  server = spawn(
    python,
    [
      "e2e/serve_key.py",
      "--port",
      new URL(base).port,
      "--data",
      join(root, "data"),
      "--credentials",
      join(root, "owner.json"),
    ],
    { stdio: "ignore" },
  );
  await expect
    .poll(async () => (await fetch(`${base}/api/key/state`).catch(() => null))?.status ?? 0, { timeout: 90_000 })
    .toBe(200);
}

async function stop(): Promise<void> {
  const running = server;
  server = null;
  if (!running || running.exitCode !== null) return;
  const gone = new Promise((resolve) => running.once("exit", resolve));
  running.kill("SIGINT");
  await gone;
}

async function signIn(page: Page): Promise<void> {
  const owner = JSON.parse(readFileSync(join(root, "owner.json"), "utf8")) as { email: string; password: string };
  await page.getByLabel("Email").fill(owner.email);
  await page.getByLabel("Password").fill(owner.password);
  await page.getByRole("button", { name: "Sign in" }).click();
}

test.beforeAll(async () => {
  const project = test.info().project.name as ProjectName;
  base = `http://127.0.0.1:${portOf(project) + PROJECTS.length + 8}`;
  root = mkdtempSync(join(tmpdir(), "finhive-e2e-key-"));
});

test.afterAll(async () => {
  await stop();
  rmSync(root, { recursive: true, force: true });
});

test("set the key's place, start locked without it, restore from the backup", async ({ page }) => {
  test.setTimeout(240_000);
  const drive = join(root, "drive");
  const place = join(drive, "FinHive key");
  const second = join(root, "second drive", "FinHive key");
  await start();

  // Set-up: the owner cannot use FinHive until the key has a place.
  await page.goto(base);
  await signIn(page);
  await expect(page.getByRole("heading", { name: "Where should the master key live?" })).toBeVisible();
  await page.getByRole("radio", { name: "Another folder" }).check();
  await page.getByLabel("Folder path").fill(place);
  await page.getByRole("button", { name: "Continue" }).click();
  const owner = JSON.parse(readFileSync(join(root, "owner.json"), "utf8")) as { password: string };
  await page.getByLabel("Owner's password").fill(owner.password);
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Save the backup file" }).click();
  const backup = join(root, "backup.json");
  await (await download).saveAs(backup);
  const items = await page.getByTestId("backup-words").getByRole("listitem").allTextContents();
  const words = items.map((item) => item.replace(/^\d+\.\s*/, ""));
  expect(words).toHaveLength(6);
  await page.getByLabel("To check your copy, type word 2 and word 5").fill(`${words[1]} ${words[4]}`);
  await page.getByRole("button", { name: "Save the key here and check it" }).click();
  await expect(page.getByRole("heading", { name: "FinHive is ready" })).toBeVisible();
  await page.getByRole("button", { name: "Open FinHive" }).click();
  await expect(page.getByTestId("signed-in-role")).toHaveText("Signed in as owner");
  expect(existsSync(join(place, "master_key.key"))).toBe(true);
  expect(existsSync(join(root, "data", "encryption", "master_key.key"))).toBe(false);

  // A restart without the drive: locked, and "Look again" finds nothing.
  await stop();
  renameSync(drive, join(root, "drawer"));
  await start();
  await page.goto(base);
  await expect(page.getByRole("heading", { name: "Plug in your key drive" })).toBeVisible();
  expect((await fetch(`${base}/api/securities`)).status).toBe(423);
  await page.getByRole("button", { name: "Look again" }).click();
  await expect(page.getByRole("alert")).toHaveText("The key is still not there.");

  // The drive is lost: the backup file and its words put the key somewhere else.
  await page.getByRole("button", { name: "The drive is lost or broken" }).click();
  await page.getByLabel("Backup file").setInputFiles(backup);
  await page.getByLabel("The 6 words, in order").fill(words.join(" "));
  await page.getByRole("radio", { name: "Another folder" }).check();
  await page.getByLabel("Folder path").fill(second);
  await page.getByRole("button", { name: "Restore" }).click();
  await signIn(page);
  await expect(page.getByTestId("signed-in-role")).toHaveText("Signed in as owner");
  expect(existsSync(join(second, "master_key.key"))).toBe(true);
});
