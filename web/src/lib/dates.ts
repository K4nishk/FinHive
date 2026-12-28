/** `YYYY-MM-DD` that is a real calendar day between 1900 and 2200 (the security write bodies' bounds). */
export function isIsoDate(text: string): boolean {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(text);
  if (!match) return false;
  const [year, month, day] = [Number(match[1]), Number(match[2]), Number(match[3])];
  if (year < 1900 || year > 2200) return false;
  const date = new Date(Date.UTC(year, month - 1, day));
  return date.getUTCFullYear() === year && date.getUTCMonth() === month - 1 && date.getUTCDate() === day;
}

/** Adds months or days to an ISO date. A month sum clamps to the month's last day (31 Jan + 1 month = 28 Feb). */
export function addToDate(iso: string, amount: number, unit: "months" | "days"): string {
  const [year, month, day] = iso.split("-").map(Number) as [number, number, number];
  if (unit === "days") return new Date(Date.UTC(year, month - 1, day + amount)).toISOString().slice(0, 10);
  const target = new Date(Date.UTC(year, month - 1 + amount, 1));
  const lastDay = new Date(Date.UTC(target.getUTCFullYear(), target.getUTCMonth() + 1, 0)).getUTCDate();
  target.setUTCDate(Math.min(day, lastDay));
  return target.toISOString().slice(0, 10);
}

const IST_AHEAD_MS = 330 * 60_000;

/** Today in India, where the business is. The UTC date is still yesterday until 05:30 there. */
export function todayIso(now: Date = new Date()): string {
  return new Date(now.getTime() + IST_AHEAD_MS).toISOString().slice(0, 10);
}
