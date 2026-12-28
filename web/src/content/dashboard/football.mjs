/** Every game by kickoff, earliest first or exactly reversed. Status never moves a game. */
export function orderedGames(rows, latestFirst = false) {
  const games = [...rows].sort((a, b) => Date.parse(a.kickoff) - Date.parse(b.kickoff) || a.eventId.localeCompare(b.eventId));
  return latestFirst ? games.reverse() : games;
}
export function spreadLabel(row, homeLine, side = "Home") {
  if (homeLine == null) return "Line unavailable";
  const line = side === "Away" ? -homeLine : homeLine;
  return `${side === "Away" ? row.awayCode : row.homeCode} ${line === 0 ? "PK" : line > 0 ? `+${line}` : line}`;
}
export function totalRecord(rows, owner = "model") {
  const chosen = rows.filter(row => owner === "user" ? Boolean(row.userPick) : row.analysis && row.analysis.lean !== "Even");
  const correct = owner === "user" ? "userCorrect" : "correct";
  return { selections: chosen.length, wins: chosen.filter(row => row[correct] === true).length,
    losses: chosen.filter(row => row[correct] === false).length,
    pushes: chosen.filter(row => row.actualOutcome === "Push").length,
    pending: chosen.filter(row => row.actualOutcome == null).length,
    unavailable: rows.filter(row => owner === "user" ? !row.userPick : !row.analysis).length,
    abstentions: owner === "model" ? rows.filter(row => row.analysis?.lean === "Even").length : 0 };
}
const percent = value => value == null ? null : Math.round(value * 100);
const settled = (row, market, outcome) => market?.correct === true ? "Won" : market?.correct === false ? "Lost" : outcome === "Push" ? "Push" :
  row.state === "pre" || row.state === "in" ? "Pending" : "Not graded";

/**
 * The three picks a card shows. Each is the pick that counts toward the record; when a later
 * pregame revision disagrees before kickoff, `now` names it instead of silently replacing the graded pick.
 */
/** No over/under method beat a coin flip on held-out seasons (docs/totals-evaluation.md), so cards show the line without a side. */
export const SHOW_TOTAL_PICKS = false;

export function cardPicks(row, showTotals = SHOW_TOTAL_PICKS) {
  const winner = row.originalPick || row.pick;
  const winnerChance = row.originalHomeProbability ?? row.homeProbability;
  const picks = [{ kind: "winner", label: "Winner", text: winner || null,
    chance: winner && winnerChance != null ? percent(Math.max(winnerChance, 1 - winnerChance)) : null,
    status: row.tied ? "Tie" : settled(row, { correct: row.originalCorrect }),
    now: row.state === "pre" && winner && row.pick !== winner ? `${row.pick} ${percent(row.pickProbability)}%` : null }];
  const markets = [["spread", "Spread", row.marketSpread, ["home_cover_probability", "away_cover_probability"], (line, lean) => spreadLabel(row, line, lean)],
    ["total", "Total", row.marketTotal, ["over_probability", "under_probability"], (line, lean) => `${lean} ${line}`]];
  for (const [kind, label, market, chances, describe] of markets) {
    if (kind === "total" && !showTotals) {
      const line = market?.latestLine ?? market?.originalLine;
      picks.push({ kind, label: "Over/under", text: line == null ? null : String(line), chance: null, status: "Line only", now: null });
      continue;
    }
    const pick = market?.originalPick, latest = market?.analysis;
    const chosen = pick && pick.lean !== "Even";
    picks.push({ kind, label, text: chosen ? describe(market.originalLine, pick.lean) : null,
      chance: chosen ? percent(Math.max(...chances.map(key => pick[key]))) : null,
      status: settled(row, market, market?.actualOutcome),
      now: row.state === "pre" && chosen && latest && latest.lean !== "Even" && latest.lean !== pick.lean ? describe(market.latestLine, latest.lean) : null });
  }
  return picks.map(pick => pick.text ? pick : { ...pick, status: "No pick", now: null });
}

/** One plain record per bet type, counted from exactly what the cards show. */
export function pickRecords(rows, showTotals = SHOW_TOTAL_PICKS) {
  const picks = rows.flatMap(row => cardPicks(row, showTotals));
  return ["winner", "spread", ...(showTotals ? ["total"] : [])].map(kind => {
    const mine = picks.filter(pick => pick.kind === kind);
    const count = status => mine.filter(pick => pick.status === status).length;
    return { kind, label: { winner: "Winners", spread: "Spreads", total: "Totals" }[kind],
      wins: count("Won"), losses: count("Lost"), pushes: count("Push") + count("Tie"), pending: count("Pending") };
  });
}

export function changedQuarterbacks(row) {
  const then = { home: { name: row.homeQb }, away: { name: row.awayQb } };
  return ["away", "home"].filter(side => row.currentQbs?.[side]?.name && then[side]?.name && row.currentQbs[side].name !== then[side].name)
    .map(side => ({ team: row[side + "Code"], before: then[side].name, now: row.currentQbs[side].name }));
}
export function kickoffLabel(value, timeTbd = false) {
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "Kickoff unavailable";
  if (timeTbd) return `${new Intl.DateTimeFormat("en-US", { weekday: "short", month: "short", day: "numeric", timeZone: "America/New_York" }).format(date)} · Time TBD`;
  return `${new Intl.DateTimeFormat("en-US", { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZone: "America/New_York" }).format(date)} ET`;
}
export function predictionLabel(row) {
  return row.predictionStage === "preliminary" ? "Preliminary" : row.predictionStage === "final" ? "Final pick" : "Original pick";
}
export function sourceAgeLabel(value, now = Date.now()) {
  const difference = (now - Date.parse(value)) / 1000;
  if (!Number.isFinite(difference) || difference < -30) return { text: "time unavailable", stale: true };
  const age = Math.max(0, difference);
  return { text: age < 60 ? "just now" : age < 3600 ? `${Math.floor(age / 60)}m ago` : age < 86400 ? `${Math.floor(age / 3600)}h ago` : `${Math.floor(age / 86400)}d ago`, stale: age > 120 };
}
export function inputFreshness(source, kind, now = Date.now(), final = false) {
  const limits = {stats:48, injuries:final ? 2 : 24, depth:final ? 2 : 24, weather:final ? 6 : 12, staff:168, inactives:2};
  if (!source || source.status !== "ok") return {label:"Unavailable", stale:true};
  if (kind === "inactives" && source.official !== true) return {label:"Official lists unverified", stale:true};
  const age = (now - Date.parse(source.retrieved_at)) / 3600000;
  if (!Number.isFinite(age) || age < 0) return {label:"Time unverified", stale:true};
  return {label:sourceAgeLabel(source.retrieved_at, now).text, stale:age > limits[kind]};
}
/** Weeks 19-22 are the playoff rounds, numbered the same way as the server and the public statistics. */
export const PLAYOFF_ROUNDS = { 19: { label: "Wild Card", games: 6 }, 20: { label: "Divisional", games: 4 }, 21: { label: "Conference Championships", games: 2 }, 22: { label: "Super Bowl", games: 1 } };
export const weekLabel = week => PLAYOFF_ROUNDS[week]?.label || `Week ${week}`;
export const isUndecided = row => row.homeCode === "TBD" || row.awayCode === "TBD";
export function roundChance(value) {
  return value <= 0 ? "–" : value < .01 ? "<1%" : value > .99 && value < 1 ? ">99%" : `${Math.round(value * 100)}%`;
}
export function validateMatchupRefresh(currentRows, nextRows, week) {
  // Playoff teams fill in after earlier rounds finish, so only the number of games is fixed.
  if (PLAYOFF_ROUNDS[week]) {
    if (!Array.isArray(nextRows) || nextRows.length !== PLAYOFF_ROUNDS[week].games || new Set(nextRows.map(row => row.eventId)).size !== nextRows.length)
      throw new Error("Playoff schedule is incomplete. Try again shortly.");
    return;
  }
  if (!Array.isArray(currentRows) || !currentRows.length || !Array.isArray(nextRows) || nextRows.length !== currentRows.length)
    throw new Error("Score feed is incomplete. Showing the last complete slate.");
  const expected = new Map(currentRows.map(row => [row.eventId, row]));
  const ids = new Set();
  for (const row of nextRows) {
    const previous = expected.get(row.eventId);
    if (!previous || ids.has(row.eventId) || row.homeCode !== previous.homeCode || row.awayCode !== previous.awayCode)
      throw new Error("Score feed game identities changed. Showing the last complete slate.");
    ids.add(row.eventId);
  }
}
