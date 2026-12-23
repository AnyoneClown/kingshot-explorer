import { useSyncExternalStore } from "react";

/** A phone, by the same width as in styles.css. */
const PHONE = "(max-width: 640px)";

// Everyone who follows the width is told by one listener, so the page changes in one step: the
// frame (tabs for the strip) and what looks at the frame (the drawer) are never out of step.
const followers = new Set<() => void>();
let query: MediaQueryList | undefined;
const tellAll = (): void => {
  for (const follower of followers) follower();
};

function follow(changed: () => void): () => void {
  followers.add(changed);
  if (!query) {
    query = matchMedia(PHONE);
    query.addEventListener("change", tellAll);
  }
  return () => {
    followers.delete(changed);
    if (followers.size > 0) return;
    query?.removeEventListener("change", tellAll);
    query = undefined;
  };
}

/**
 * Whether the window is a phone's, followed as it changes. For what a phone gets as another
 * structure (a list for a table, tabs for the side rail); what only moves or shrinks is left
 * to styles.css.
 */
export function usePhone(): boolean {
  return useSyncExternalStore(follow, () => matchMedia(PHONE).matches);
}
