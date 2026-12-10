/** Start playback, ignoring a refusal (browsers block audio until the first click or key). */
export function play(el: HTMLAudioElement | null | undefined): void {
  const p = el?.play() as Promise<void> | undefined;
  p?.catch(() => undefined);
}
