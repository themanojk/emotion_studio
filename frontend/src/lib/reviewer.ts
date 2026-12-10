/** Who the app reviews as. There is no login yet, so the choice lives in localStorage and is sent
 * to the API as the X-User-Handle header on every request. */
const KEY = "emotion-clips:reviewer";
const listeners = new Set<() => void>();

export function getReviewer(): string | null {
  try {
    return localStorage.getItem(KEY);
  } catch {
    return null;
  }
}

export function setReviewer(handle: string | null): void {
  try {
    if (handle) localStorage.setItem(KEY, handle);
    else localStorage.removeItem(KEY);
  } catch {
    // storage unavailable (private mode): the choice lasts for this page only
  }
  listeners.forEach((fn) => fn());
}

export function subscribeReviewer(fn: () => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}
