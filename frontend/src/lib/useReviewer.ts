import { useSyncExternalStore } from "react";

import { getReviewer, subscribeReviewer } from "./reviewer";

/** The handle of the user the app is reviewing as, or null for the tenant's owner. */
export function useReviewer(): string | null {
  return useSyncExternalStore(subscribeReviewer, getReviewer, () => null);
}
