/** Opening a week for the first time, or right after a server restart, takes far longer than a routine score check. */
export const FIRST_LOAD_TIMEOUT = 60000;
export const UPDATE_TIMEOUT = 30000;
export const RETRY_DELAY = 4000;

/** Browsers word a timeout or dropped connection differently ("Fetch is aborted", "Load failed"), so say it plainly. */
export function feedErrorMessage(error, loaded) {
  if (error?.name === "FeedUnavailable") return loaded ? "Score feed is unavailable. Showing the last successful update." : "The server is not ready yet. Trying again…";
  if (error?.name !== "AbortError" && error?.name !== "TypeError") return error.message;
  return loaded ? "The server is slow to answer. Showing the last successful update." : "The server is slow to answer. Trying again…";
}

export const waitingLines = ["Warming up the kicker…", "Measuring for the first down…", "Asking the ref for another look…",
  "Drawing it up on the whiteboard…", "Refilling the Gatorade…", "Calling an audible…", "Icing the kicker…", "Checking under the hood…",
  "Timing Tom Brady's 40. Get comfortable…", "Tom Brady is un-retiring again…", "Checking the air pressure for Tom…",
  "Down 28–3. Tom isn't worried…", "Calling up pick 199…", "Making Tom an avocado ice cream…", "Tom wants one more season…",
  "Cutting the sleeves off Bill's hoodie…", "Waiting for Belichick to smile…", "Belichick has no comment…",
  "Bill lists this page as questionable…", "We're on to Cincinnati…", "Bill says do your job. We're trying…"];

/** What the wait really is, once it is long enough to wonder about. */
export function waitNote(seconds) {
  if (seconds < 6) return "Getting scores and saved picks.";
  if (seconds < 20) return "Still working. The first load can take a little longer.";
  return "Still trying. The server may be restarting, so leave this open and it will load by itself.";
}
