// The words of the real Ask FinHive panel. Every failure has one fixed sentence: never the server's own
// text, never a name or an amount.
import { ApiError } from "@/api/client";

export const NOT_SET_UP =
  "Ask FinHive is not set up yet. It needs an API key for the AI service. The owner can add one: put the line OPENROUTER_API_KEY=your-key in the file .env in the src/FinHive folder, then close FinHive and start it again.";
export const DAILY_LIMIT = "The daily limit for the AI service is reached. It resets at midnight IST.";
export const PERSONAL_LIMIT = "You have used your calls for today. They come back at midnight IST.";
export const MONTHLY_LIMIT = "The monthly limit for the AI service is reached. It resets next month.";
export const TOO_FAST = "You are asking too quickly. Wait a minute and try again.";
export const UNAVAILABLE = "The assistant is unavailable right now. Please try again.";
export const FAILED = "Something went wrong. Please try again.";
export const THINKING = "Looking at the ledger…";

/** Why a question got no answer, as the panel shows it. `blocked` ends asking until the page is reloaded. */
export interface AskFailure {
  text: string;
  blocked: boolean;
}

export function failureOf(error: unknown): AskFailure {
  if (error instanceof ApiError) {
    switch (error.code) {
      case "ask_not_set_up":
        return { text: NOT_SET_UP, blocked: true };
      case "daily_limit_reached":
        return { text: DAILY_LIMIT, blocked: true };
      case "personal_limit_reached":
        return { text: PERSONAL_LIMIT, blocked: true };
      case "monthly_limit_reached":
        return { text: MONTHLY_LIMIT, blocked: true };
      case "rate_limited":
        return { text: TOO_FAST, blocked: false };
      case "ask_unavailable":
        return { text: UNAVAILABLE, blocked: false };
    }
  }
  return { text: FAILED, blocked: false };
}

export const PROPOSAL_WAITING_OWNER =
  "This change is waiting for the owner. Nothing has changed yet. The owner can confirm it under Approvals.";
export const PROPOSAL_NOTHING_CHANGED = "Nothing has changed yet. Confirm to make this change.";
export const PROPOSAL_CONFIRMED = "Confirmed. The change was made.";
export const PROPOSAL_CANCELLED = "Cancelled. Nothing was changed.";

/** Why a confirm or cancel did not go through. The proposal stays where it was unless the text says otherwise. */
export function decisionFailure(error: unknown): string {
  if (error instanceof ApiError) {
    switch (error.code) {
      case "edit_conflict":
        return "This proposal changed since you saw it. Open Approvals to review it.";
      case "not_pending":
        return "This proposal was already decided. Open Approvals to see it.";
      case "approval_conflicts":
      case "securities_not_active":
        return "Another change or a closed security stands in the way. Open Approvals to review it.";
      case "forbidden":
        return "Your role cannot confirm or cancel this change.";
      case "not_found":
        return "That proposal is gone. Open Approvals to see it.";
    }
  }
  return "That did not work. Nothing was changed. Try again, or use Approvals.";
}
