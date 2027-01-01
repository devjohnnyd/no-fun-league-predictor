export const pickKinds = {winner:"Game winners",spread:"Point spreads",market:"Over/unders","printed-model":"Printed card: model's picks","printed-user":"Printed card: your picks"};
export const statusNames = {final:"Settled",pending:"Pending",tie:"Tie",push:"Push","no-pick":"No saved pick",abstained:"No lean",unavailable:"Result unavailable"};

/** The recorded choice as a bettor would read it. Spread lines are stored from the home side. */
export function choiceLabel(row) {
  if (!row.pick) return "No saved pick";
  if (row.line == null || (row.kind === "spread" && row.pick === "Even")) return row.pick;
  if (row.kind !== "spread") return `${row.pick} ${row.line}`;
  const line = row.pick === row.home ? row.line : -row.line;
  return `${row.pick} ${line === 0 ? "PK" : line > 0 ? `+${line}` : line}`;
}

export function combineWeeks(rows) {
  const result = Object.fromEntries(["recorded","decided","wins","losses","pending","unavailable","ties","pushes","noPick","abstained","reportedLate","probabilityGames"].map(key=>[key,rows.reduce((sum,row)=>sum+(row[key]||0),0)]));
  result.accuracy = result.decided ? result.wins/result.decided : null;
  for (const [key,field] of [["brier","brier"],["logLoss","logLoss"]])
    result[key] = result.probabilityGames ? rows.reduce((sum,row)=>sum+(row[field]??0)*(row.probabilityGames||0),0)/result.probabilityGames : null;
  return result;
}

export function performanceHref(view, location=window.location) {
  // Games and Props share a week, so switching between them keeps it.
  const week = view === "performance" ? null : new URLSearchParams(location.search).get("week");
  if (location.hostname === "johnnyd-ai-api.azurewebsites.net")
    return `https://www.johnnyd.ai/nfl/${view === "games" ? "" : `${view}/`}${week ? `?week=${encodeURIComponent(week)}` : ""}`;
  return `?${view === "games" ? "" : `page=${view}&`}${week ? `week=${encodeURIComponent(week)}&` : ""}view=1&tab=dashboard`;
}

export function viewFromUrl(href) {
  const page = new URL(href).searchParams.get("page");
  return ["performance", "props", "cards"].includes(page) ? page : "games";
}

/** Tabs in order. Season performance is hidden for now; its address still opens it. Cards needs a server that can read photos. */
export function nflTabs(cards) {
  return [["games","Games"],["props","Props"],...(cards ? [["cards","Cards"]] : [])];
}

/** The same page showing another tab, or null when the week is unknown and the server has to choose it. */
export function nextViewUrl(href, view) {
  const url = new URL(href);
  if (!url.searchParams.get("week")) return null;
  if (view === "games") url.searchParams.delete("page"); else url.searchParams.set("page", view);
  return url.href;
}

/** The same page showing another week, keeping the tab and sort order. */
export function nextWeekUrl(href, week) {
  const url = new URL(href);
  url.searchParams.set("week", String(week));
  return url.href;
}

export function validatePerformance(next, season) {
  if (next?.season !== season || !Number.isFinite(Date.parse(next.generatedAt))) throw new Error("Performance feed scope or timestamp is invalid.");
  for (const key of ["performance-picks","performance-summary","performance-weeks","performance-calibration"])
    if (!Array.isArray(next.queries?.[key]?.rows) || !next.queries[key].source) throw new Error("Performance feed is incomplete.");
  const ids = new Set();
  for (const row of next.queries["performance-picks"].rows) {
    if (row.season !== season || !Number.isInteger(row.week) || row.week<1 || row.week>18 || !row.eventId || !row.home || !row.away || !pickKinds[row.kind] || !statusNames[row.status] || !row.selectionId || ids.has(row.selectionId))
      throw new Error("Performance feed contains conflicting selections.");
    if (row.probability != null && (!Number.isFinite(row.probability) || row.probability<0 || row.probability>1)) throw new Error("Performance probability is invalid.");
    ids.add(row.selectionId);
  }
  const summaries = next.queries["performance-summary"].rows;
  // During a deployment the earlier server still answers, and it does not report spreads yet.
  const kinds = new Set(summaries.map(row=>row.kind));
  if (summaries.length !== kinds.size || Object.keys(pickKinds).some(kind=>kind!=="spread" && !kinds.has(kind)) || summaries.some(row=>!pickKinds[row.kind]))
    throw new Error("Performance summary is incomplete.");
  const weekly = next.queries["performance-weeks"].rows;
  if (weekly.length !== 18*kinds.size || new Set(weekly.map(row=>`${row.kind}:${row.week}`)).size !== weekly.length || weekly.some(row=>!kinds.has(row.kind)))
    throw new Error("Weekly performance coverage is incomplete.");
  const counts = ["recorded","decided","wins","losses","pending","unavailable","ties","pushes","noPick","abstained","reportedLate","probabilityGames"];
  for (const row of [...summaries,...weekly]) {
    if (!pickKinds[row.kind] || (row.week != null && (!Number.isInteger(row.week) || row.week<1 || row.week>18)) || counts.some(key=>!Number.isInteger(row[key]) || row[key]<0) || row.decided!==row.wins+row.losses || row.recorded!==row.decided+row.pending+row.ties+row.pushes+row.unavailable || row.probabilityGames>row.decided)
      throw new Error("Performance counts do not reconcile.");
  }
  for (const row of summaries) {
    const combined = combineWeeks(weekly.filter(item=>item.kind===row.kind));
    if (counts.some(key=>row[key]!==combined[key]) || ["accuracy","brier","logLoss"].some(key=>row[key] == null ? combined[key] != null : !Number.isFinite(row[key]) || combined[key] == null || Math.abs(row[key]-combined[key])>1e-9))
      throw new Error("Season metrics differ from weekly evidence.");
    if (row.recorded !== next.queries["performance-picks"].rows.filter(item=>item.kind===row.kind && item.pick && item.pick!=="Even").length)
      throw new Error("Pick ledger differs from the reported record.");
  }
}
