// The owner's key-rotation banner across the app (Q149): from 14 days before the due date, and when
// the rotation is overdue. A key from .env shows its banner on the Account page only: it never
// becomes due, so it would sit on every screen for good.
import { useQuery } from "@tanstack/react-query";
import { getKeyStatus } from "@/api/accountSettings";
import { Button } from "@/components/ui/button";
import { accountKeys, BannerLine } from "./AccountSettings";
import { keyBanner } from "./accountText";

export function KeyBanner({ onOpen }: { onOpen: () => void }) {
  const status = useQuery({ queryKey: accountKeys.key, queryFn: getKeyStatus, retry: false });
  const banner = status.data?.banner === "environment" ? null : keyBanner(status.data);
  if (!banner) return null;
  return (
    <div className="flex shrink-0 flex-wrap items-center gap-3 border-b border-border px-4 py-2">
      <BannerLine banner={banner} />
      <Button variant="outline" size="sm" onClick={onOpen}>
        Account settings
      </Button>
    </div>
  );
}
