// Where the master key is kept (lane KEY; Q212 to Q214). The owner's routes are in schema.d.ts. The
// restore routes exist only while FinHive is locked, so the app's schema has no type for their body.
import { request, requestJson } from "./client";
import type { components } from "./schema";

type Schemas = components["schemas"];
export type KeyState = Schemas["KeyStateResponse"];
export type KeyPlaceStatus = Schemas["KeyPlaceStatus"];
export type KeyPlace = Schemas["KeyPlace"];
export type PlaceCheck = Schemas["PlaceCheckResponse"];
export type Moved = Schemas["MoveResponse"];
export type MoveBody = Schemas["MoveRequest"];
export interface RestoreBody {
  backup: string;
  words: string;
  folder: string;
}

/** The key routes of a locked FinHive take no sign-in: this header says the page asked. */
const FROM_PAGE = { "X-FinHive-Session": "cookie" };

export function getKeyState(): Promise<KeyState> {
  return requestJson<KeyState>("/api/key/state");
}
export function lookAgain(): Promise<KeyState> {
  return requestJson<KeyState>("/api/key/look-again", { method: "POST", headers: FROM_PAGE });
}
export async function getRestorePlaces(): Promise<KeyPlace[]> {
  return (await requestJson<{ places: KeyPlace[] }>("/api/key/restore/places", { headers: FROM_PAGE })).places;
}
export function restoreKey(body: RestoreBody): Promise<KeyState> {
  return requestJson<KeyState>("/api/key/restore", { method: "POST", body, headers: FROM_PAGE });
}

/** Somebody is at the page (Q243). */
export async function noteActivity(): Promise<void> {
  await request("/api/key/activity", { method: "POST" });
}
export async function lockNow(): Promise<void> {
  await request("/api/key/lock", { method: "POST" });
}

/** Owner only, from here down. */
export async function lockDown(): Promise<void> {
  await request("/api/key/lock-down", { method: "POST" });
}
export function getKeyPlaceStatus(): Promise<KeyPlaceStatus> {
  return requestJson<KeyPlaceStatus>("/api/key");
}
export async function getKeyPlaces(): Promise<KeyPlace[]> {
  return (await requestJson<{ places: KeyPlace[] }>("/api/key/places")).places;
}
export function checkPlace(folder: string): Promise<PlaceCheck> {
  return requestJson<PlaceCheck>("/api/key/place-check", { method: "POST", body: { folder } });
}
export function moveKey(body: MoveBody): Promise<Moved> {
  return requestJson<Moved>("/api/key/move", { method: "POST", body });
}
