/** Light, dark or the system's choice. Stored in localStorage; index.html applies it before the
 * first paint so the page never flashes the wrong theme. */
export type ThemeChoice = "light" | "dark" | "system";

const KEY = "emotion-clips:theme";
const listeners = new Set<() => void>();
const media = () => window.matchMedia?.("(prefers-color-scheme: dark)");

export function getTheme(): ThemeChoice {
  try {
    const v = localStorage.getItem(KEY);
    return v === "light" || v === "dark" ? v : "system";
  } catch {
    return "system";
  }
}

export function resolvedTheme(choice: ThemeChoice = getTheme()): "light" | "dark" {
  if (choice !== "system") return choice;
  return media()?.matches ? "dark" : "light";
}

function apply(): void {
  document.documentElement.classList.toggle("dark", resolvedTheme() === "dark");
  listeners.forEach((fn) => fn());
}

export function setTheme(choice: ThemeChoice): void {
  try {
    if (choice === "system") localStorage.removeItem(KEY);
    else localStorage.setItem(KEY, choice);
  } catch {
    // storage unavailable: the choice lasts for this page only
  }
  apply();
}

export function subscribeTheme(fn: () => void): () => void {
  listeners.add(fn);
  const m = media();
  m?.addEventListener("change", apply);
  return () => {
    listeners.delete(fn);
    m?.removeEventListener("change", apply);
  };
}
