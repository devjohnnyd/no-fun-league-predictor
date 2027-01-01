import { useSyncExternalStore } from "react";
import { nextViewUrl, nextWeekUrl, viewFromUrl } from "./performance.mjs";

const CHANGED = "nfl:view";
const current = () => viewFromUrl(window.location.href);
const subscribe = notify => {
  window.addEventListener(CHANGED, notify);
  window.addEventListener("popstate", notify);
  return () => { window.removeEventListener(CHANGED, notify); window.removeEventListener("popstate", notify); };
};

/** The open tab, read from the address so reloading, sharing and the Back button all agree. */
export const useNflView = () => useSyncExternalStore(subscribe, current, () => "games");

/** Only the local card checker's server adds this tag, so the public site never shows a tab it cannot run. */
export const hasCards = () => Boolean(document.querySelector('meta[name="nfl-cards"]'));

const currentWeek = () => new URL(window.location.href).searchParams.get("week");
/** The requested week as written in the address, or null before the server has chosen one. */
export const useNflWeek = () => useSyncExternalStore(subscribe, currentWeek, () => null);

// johnnyd.ai shows this page in a frame, so it has to be told which address to display.
const tellParent = () => {
  if (window.parent !== window) window.parent.postMessage({ type: CHANGED, view: current(), week: currentWeek() }, "*");
};
if (typeof window !== "undefined") window.addEventListener("popstate", tellParent);

function show(url) {
  window.history.pushState(window.history.state, "", url);
  window.dispatchEvent(new Event(CHANGED));
  tellParent();
}

export function switchWeek(week) {
  if (String(week) !== currentWeek()) show(nextWeekUrl(window.location.href, week));
}

/** Switch tabs in place. Returns false when only a full page load can work. */
export function switchView(view) {
  const next = nextViewUrl(window.location.href, view);
  if (!next) return false;
  if (view === current()) return true;
  show(next);
  window.scrollTo(0, 0);
  return true;
}
