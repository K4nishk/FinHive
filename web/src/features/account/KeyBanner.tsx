// The owner's key banners across the app: the rotation, from 14 days before the due date and when
// overdue (Q141), and the request for a fresh key backup after a rotation (Q149), which matters most
// after a start-up rotation the owner did not see. A key from .env shows its banner on the Account
// page only: it never becomes due, so it would sit on every screen for good.
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { getKeyStatus } from "@/api/accountSettings";
import { getKeyPlaceStatus } from "@/api/key";
import { getActivity } from "@/api/security";
import { Button } from "@/components/ui/button";
import { keyPlaceKey } from "@/features/key/KeyPlaceSection";
import { TEXT } from "@/features/key/keyText";
import { formatWhen } from "@/lib/utils";
import { accountKeys, BannerLine } from "./AccountSettings";
import { backupBanner, keyBanner, type Banner } from "./accountText";
import { activityKey } from "./SecuritySections";

let seenSince: string | null = null; // until the page is loaded again

export function KeyBanner({ onOpen }: { onOpen: () => void }) {
  const status = useQuery({ queryKey: accountKeys.key, queryFn: getKeyStatus, retry: false });
  const banner = status.data?.banner === "environment" ? null : keyBanner(status.data);
  const askBackup = backupBanner(status.data);
  const place = useQuery({ queryKey: keyPlaceKey, queryFn: getKeyPlaceStatus, retry: false });
  const askNewKey: Banner | null = place.data?.new_key_advised ? { tone: "warning", text: TEXT.newKeyAdvised } : null;
  const activity = useQuery({ queryKey: activityKey, queryFn: getActivity, retry: false, staleTime: Infinity });
  const [seen, setSeen] = useState(seenSince);
  const { since, to_check: toCheck = 0 } = activity.data ?? {};
  const askLook = since && toCheck > 0 && since !== seen;
  if (!banner && !askBackup && !askNewKey && !askLook) return null;
  return (
    <div className="flex shrink-0 flex-wrap items-center gap-3 border-b border-border px-4 py-2">
      {banner ? <BannerLine banner={banner} /> : null}
      {askBackup ? <BannerLine banner={askBackup} /> : null}
      {askNewKey ? <BannerLine banner={askNewKey} /> : null}
      {askLook ? (
        <>
          <BannerLine
            banner={{
              tone: "info",
              text: `${toCheck} ${toCheck === 1 ? "thing" : "things"} to check in the security record since your sign-in on ${formatWhen(since)}.`,
            }}
          />
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              seenSince = since;
              setSeen(since);
            }}
          >
            Seen
          </Button>
        </>
      ) : null}
      <Button variant="outline" size="sm" onClick={onOpen}>
        Account settings
      </Button>
    </div>
  );
}
