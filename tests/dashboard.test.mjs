import test from "node:test";
import assert from "node:assert/strict";
import { filterGames, gameSummary, inputFreshness, orderedGames, sourceAgeLabel, spreadLabel, totalRecord, validateMatchupRefresh, weeklyTossUp } from "../web/src/content/dashboard/football.mjs";

test("pregame freshness distinguishes missing, stale and unofficial evidence", () => {
  const now = Date.parse("2026-11-19T22:00:00Z");
  const source = {status:"ok",retrieved_at:"2026-11-19T19:00:00Z"};
  assert.equal(inputFreshness(null,"weather",now).stale,true);
  assert.equal(inputFreshness(source,"injuries",now).stale,false);
  assert.equal(inputFreshness(source,"injuries",now,true).stale,true);
  assert.equal(inputFreshness(source,"inactives",now).label,"Official lists unverified");
  assert.equal(inputFreshness({...source,retrieved_at:"2026-11-20T00:00:00Z"},"weather",now).label,"Time unverified");
});

const rows = [
  { eventId: "1", state: "post", kickoff: "2026-11-15T18:00Z", homeName: "Jets", awayName: "Bills", homeCode: "NYJ", awayCode: "BUF", slateEligible: true, originalCorrect: true, pickProbability: .75 },
  { eventId: "2", state: "pre", kickoff: "2026-11-17T01:15Z", homeName: "Ravens", awayName: "Chargers", homeCode: "BAL", awayCode: "LAC", slateEligible: true, originalCorrect: null, pickProbability: .64 },
  { eventId: "3", state: "post", kickoff: "2026-11-13T01:15Z", homeName: "Giants", awayName: "Commanders", homeCode: "NYG", awayCode: "WSH", slateEligible: false, originalCorrect: null, pickProbability: null },
];

test("toss-up prefers the closest saved winner forecast and falls back to current spreads", () => {
  const watched = [
    {...rows[0], state: "pre", marketSpread: {quoteStatus: "pregame", latestLine: -1.5}},
    {...rows[1], marketSpread: {quoteStatus: "pregame", latestLine: -3}},
    {...rows[2], marketSpread: {quoteStatus: "last observed pregame", latestLine: 0}},
  ];
  assert.equal(weeklyTossUp(watched).row.eventId, "1");
  watched[0] = {...watched[0], homeProbability: .57, pick: "NYJ"};
  watched[1] = {...watched[1], homeProbability: .47, pick: "LAC"};
  assert.equal(weeklyTossUp(watched).row.eventId, "2");
  assert.equal(weeklyTossUp(watched).forecastCount, 2);
  assert.equal(spreadLabel(watched[1], -3, "Away"), "LAC +3");
  assert.equal(spreadLabel(watched[1], 0), "BAL PK");
});

test("total records separate user picks, model abstentions, pushes and pending games", () => {
  const totals = [
    { userPick: "Over", userCorrect: false, correct: true, actualOutcome: "Under", analysis: { lean: "Under" } },
    { userPick: "Over", userCorrect: true, correct: null, actualOutcome: "Over", analysis: null },
    { userPick: "Over", userCorrect: null, correct: null, actualOutcome: "Push", analysis: { lean: "Over" } },
    { userPick: null, userCorrect: null, correct: null, actualOutcome: null, analysis: { lean: "Under" } },
    { userPick: null, userCorrect: null, correct: null, actualOutcome: "Over", analysis: { lean: "Even" } },
  ];
  assert.deepEqual(totalRecord(totals), { selections: 3, wins: 1, losses: 0, pushes: 1, pending: 1, unavailable: 1, abstentions: 1 });
  assert.deepEqual(totalRecord(totals, "user"), { selections: 3, wins: 1, losses: 1, pushes: 1, pending: 0, unavailable: 2, abstentions: 0 });
});

test("filters intersect and clearing them restores the full population", () => {
  assert.equal(filterGames(rows, { search: "BUF" }).length, 1);
  assert.equal(filterGames(rows, { slate: "sunmon" }).length, 2);
  assert.equal(filterGames(rows, { status: "pre", search: "Bills" }).length, 0);
  assert.equal(filterGames(rows, {}).length, 3);
});
test("pending games and games without picks cannot become losses", () => {
  assert.deepEqual(gameSummary(rows), { games: 3, live: 0, upcoming: 1, decided: 1, wins: 1, losses: 0 });
});
test("live-first ordering does not mutate source rows", () => {
  assert.equal(orderedGames(rows)[0].eventId, "2");
  assert.equal(rows[0].eventId, "1");
});
test("stale and missing source times stay visibly stale", () => {
  assert.equal(sourceAgeLabel("2026-11-15T18:00Z", Date.parse("2026-11-15T18:03Z")).stale, true);
  assert.equal(sourceAgeLabel(null).stale, true);
});

test("a partial static score feed cannot replace the reviewed slate", () => {
  assert.throws(() => validateMatchupRefresh(rows, rows.slice(0, 1)), /incomplete/);
  assert.throws(() => validateMatchupRefresh(rows, []), /incomplete/);
  assert.equal(rows.length, 3);
});
test("refreshed game identities must match, including duplicates and home/away", () => {
  assert.throws(() => validateMatchupRefresh(rows, [rows[0], rows[0], rows[2]]), /identities/);
  assert.throws(() => validateMatchupRefresh(rows, rows.map((r,i) => i === 2 ? {...r, homeCode:"BAL"} : r)), /identities/);
  assert.throws(() => validateMatchupRefresh(rows, rows.map((r,i) => i === 2 ? {...r, eventId:"new"} : r)), /identities/);
});
test("complete reordered score updates are accepted without changing the old snapshot", () => {
  const next = [...rows].reverse().map(row => ({...row, homeScore:24, awayScore:17}));
  assert.doesNotThrow(() => validateMatchupRefresh(rows, next));
  assert.equal(rows[0].homeScore, undefined);
});

test("the lock form keeps its submit button on desktop, where shared detail actions are hidden", async () => {
  const { readFile } = await import("node:fs/promises");
  const css = await readFile(new URL("../web/src/content/dashboard/dashboard.css", import.meta.url), "utf8");
  assert.match(css, /^\.nfl-lock-form \.nfl-detail-actions \{ display:flex;/m);
});
test("the documented setup snapshot includes every week the client must validate", async () => {
  const { readFile } = await import("node:fs/promises");
  for (const doc of ["README.md", "docs/hosting.md"]) {
    const text = await readFile(new URL(`../${doc}`, import.meta.url), "utf8");
    for (const [, path] of text.matchAll(/configure_dashboard\.py --snapshot (\S+)/g)) {
      const snapshot = JSON.parse(await readFile(new URL(`../${path}`, import.meta.url), "utf8"));
      assert.equal(Object.keys(snapshot.seasonSchedule).length, 18, `${doc}: ${path}`);
    }
  }
});
