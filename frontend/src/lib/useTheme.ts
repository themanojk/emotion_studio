import { useSyncExternalStore } from "react";

import { getTheme, resolvedTheme, subscribeTheme, type ThemeChoice } from "./theme";

/** The stored theme choice and the theme actually shown. */
export function useTheme(): { choice: ThemeChoice; resolved: "light" | "dark" } {
  const choice = useSyncExternalStore(subscribeTheme, getTheme, () => "system" as const);
  // re-read on every change notification (the system theme can flip while "system" is chosen)
  const resolved = useSyncExternalStore(
    subscribeTheme,
    () => resolvedTheme(choice),
    () => "light" as const,
  );
  return { choice, resolved };
}
