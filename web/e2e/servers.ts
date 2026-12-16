import { tmpdir } from "node:os";
import { join } from "node:path";

// Each browser project has its own e2e server (lane rule 21): its own port, ledger, accounts,
// credentials file, sign-in throttle and rate buckets. So nothing one browser's specs do (a wrong
// password, a key rotation, a burst of requests) reaches the other's. Run 20261216-103107: on one
// shared server the WebKit specs met 429 after the Chromium specs and the new account spec.
export const PROJECTS = ["chromium", "webkit"] as const;
export type ProjectName = (typeof PROJECTS)[number];

const BASE_PORT = Number(process.env.FINHIVE_E2E_PORT ?? 8791);
const CREDENTIALS = process.env.FINHIVE_E2E_CREDENTIALS ?? join(tmpdir(), "finhive-e2e-credentials.json");

/** The port of a project's server: FINHIVE_E2E_PORT for the first, the next port for the second. */
export const portOf = (project: ProjectName): number => BASE_PORT + PROJECTS.indexOf(project);

/** The credentials file of the server on `port`: FINHIVE_E2E_CREDENTIALS with the port before `.json`. */
export const credentialsFileOf = (port: number): string => `${CREDENTIALS.replace(/\.json$/, "")}-${port}.json`;
