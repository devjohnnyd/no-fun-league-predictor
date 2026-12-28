import { useSyncExternalStore } from "react";
import { nextViewUrl, viewFromUrl } from "./performance.mjs";

const CHANGED = "nfl:view";
const current = () => viewFromUrl(window.location.href);
const subscribe = notify => {
  window.addEventListener(CHANGED, notify);
  window.addEventListener("popstate", notify);
  return () => { window.removeEventListener(CHANGED, notify); window.removeEventListener("popstate", notify); };
};

/** The open tab, read from the address so reloading, sharing and the Back button all agree. */
export const useNflView = () => useSyncExternalStore(subscribe, current, () => "games");

// johnnyd.ai shows this page in a frame, so it has to be told which address to display.
const tellParent = () => {
  if (window.parent !== window) window.parent.postMessage({ type: CHANGED, view: current(), week: new URL(window.location.href).searchParams.get("week") }, "*");
};
if (typeof window !== "undefined") window.addEventListener("popstate", tellParent);

/** Switch tabs in place. Returns false when only a full page load can work. */
export function switchView(view) {
  const next = nextViewUrl(window.location.href, view);
  if (!next) return false;
  if (view === current()) return true;
  window.history.pushState(window.history.state, "", next);
  window.dispatchEvent(new Event(CHANGED));
  tellParent();
  window.scrollTo(0, 0);
  return true;
}
