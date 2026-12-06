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
