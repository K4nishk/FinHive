import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}

const inr = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 });

/** Whole rupees, Indian grouping: 1850000 -> ₹18,50,000. */
export function formatInr(amount: number | null | undefined): string {
  return amount == null ? "" : inr.format(amount);
}

/** An ISO date as the desktop shows it: 05/12/2026. */
export function formatDate(iso: string | null | undefined): string {
  return iso ? new Date(`${iso}T00:00:00`).toLocaleDateString("en-IN") : "";
}

/**
 * A moment as the report screens show it: "06 Dec 10:42" (24-hour, this computer's time zone), with
 * the year ("06 Dec 2026 10:42") on paper.
 */
export function formatWhen(iso: string | null | undefined, options: { year?: boolean } = {}): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const parts = new Intl.DateTimeFormat("en-GB", {
    day: "2-digit",
    month: "short",
    ...(options.year ? { year: "numeric" } : {}),
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(date);
  const part = (type: string) => parts.find((p) => p.type === type)?.value ?? "";
  const day = [part("day"), part("month"), options.year ? part("year") : ""].filter(Boolean).join(" ");
  return `${day} ${part("hour")}:${part("minute")}`;
}

/**
 * A moment on India's clock whatever this computer's zone is, as the printed report's footer shows
 * it: "17 Dec 2026, 14:05" (24-hour). Empty for a missing or unreadable time.
 */
export function formatWhenIst(iso: string | null | undefined): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(date);
  const part = (type: string) => parts.find((p) => p.type === type)?.value ?? "";
  return `${part("day")} ${part("month")} ${part("year")}, ${part("hour")}:${part("minute")}`;
}
