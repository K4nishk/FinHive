// The owner's key banners across the app: the rotation, from 14 days before the due date and when
// overdue (Q141), and the request for a fresh key backup after a rotation (Q149), which matters most
// after a start-up rotation the owner did not see. A key from .env shows its banner on the Account
// page only: it never becomes due, so it would sit on every screen for good.
import { useQuery } from "@tanstack/react-query";
import { getKeyStatus } from "@/api/accountSettings";
import { Button } from "@/components/ui/button";
import { accountKeys, BannerLine } from "./AccountSettings";
import { backupBanner, keyBanner } from "./accountText";

export function KeyBanner({ onOpen }: { onOpen: () => void }) {
  const status = useQuery({ queryKey: accountKeys.key, queryFn: getKeyStatus, retry: false });
  const banner = status.data?.banner === "environment" ? null : keyBanner(status.data);
  const askBackup = backupBanner(status.data);
  if (!banner && !askBackup) return null;
  return (
    <div className="flex shrink-0 flex-wrap items-center gap-3 border-b border-border px-4 py-2">
      {banner ? <BannerLine banner={banner} /> : null}
      {askBackup ? <BannerLine banner={askBackup} /> : null}
      <Button variant="outline" size="sm" onClick={onOpen}>
        Account settings
      </Button>
    </div>
  );
}
