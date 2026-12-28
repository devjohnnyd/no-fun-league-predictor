import test from "node:test";
import assert from "node:assert/strict";
import { FIRST_LOAD_TIMEOUT, feedErrorMessage, waitNote } from "../web/src/content/shared/first-load.mjs";
import { cardPicks, changedQuarterbacks, inputFreshness, isUndecided, kickoffLabel, orderedGames, pickRecords, roundChance, sourceAgeLabel, spreadLabel, totalRecord, validateMatchupRefresh, weekLabel } from "../web/src/content/dashboard/football.mjs";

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

test("spread labels name the team that gets the points", () => {
  assert.equal(spreadLabel(rows[1], -3, "Away"), "LAC +3");
  assert.equal(spreadLabel(rows[1], 0), "BAL PK");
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

test("games stay in kickoff order whatever their status", () => {
  assert.deepEqual(orderedGames(rows).map(row => row.eventId), ["3", "1", "2"]);
  assert.deepEqual(orderedGames(rows.map(row => row.eventId === "2" ? {...row, state:"in"} : row)).map(row => row.eventId), ["3", "1", "2"]);
  assert.equal(rows[0].eventId, "1");
});

test("the reverse order is the exact opposite and leaves the source rows alone", () => {
  const tied = [...rows, {...rows[0], eventId:"1b"}];
  assert.deepEqual(orderedGames(tied, true), orderedGames(tied).reverse());
  assert.deepEqual(orderedGames(rows, true).map(row => row.eventId), ["2", "1", "3"]);
  assert.equal(rows[0].eventId, "1");
});

const graded = {
  eventId:"9", state:"post", kickoff:"2026-12-27T18:00Z", homeCode:"BAL", awayCode:"CLE", pick:"CLE", pickProbability:.52, homeProbability:.48,
  originalPick:"BAL", originalHomeProbability:.594, originalCorrect:true,
  marketSpread:{originalPick:{lean:"Home",home_cover_probability:.52,away_cover_probability:.42},originalLine:-3,latestLine:-2.5,correct:null,actualOutcome:"Push"},
  marketTotal:{originalPick:{lean:"Over",over_probability:.6,under_probability:.38},originalLine:40.5,latestLine:41,correct:false,actualOutcome:"Under"},
};
test("each card pick shows the graded selection with exactly one mark", () => {
  assert.deepEqual(cardPicks(graded, true).map(({text, chance, status}) => [text, chance, status]),
    [["BAL",59,"Won"], ["BAL -3",52,"Push"], ["Over 40.5",60,"Lost"]]);
});
test("a later pregame revision is named without replacing the graded pick", () => {
  const upcoming = {...graded, state:"pre", originalCorrect:null, marketSpread:{...graded.marketSpread,actualOutcome:null,analysis:{lean:"Away"}}, marketTotal:null};
  const [winner, spread, total] = cardPicks(upcoming, true);
  assert.deepEqual([winner.text, winner.now, winner.status], ["BAL", "CLE 52%", "Pending"]);
  assert.deepEqual([spread.now, spread.status], ["CLE +2.5", "Pending"]);
  assert.deepEqual([total.text, total.status], [null, "No pick"]);
  assert.equal(cardPicks({...upcoming, state:"unknown"})[0].status, "Not graded");
  assert.equal(cardPicks({...graded, tied:true, originalCorrect:null})[0].status, "Tie");
});
test("over/unders show the line with no side, chance, grade or record", () => {
  const total = cardPicks(graded)[2];
  assert.deepEqual([total.text, total.chance, total.status, total.now], ["41", null, "Line only", null]);
  assert.equal(cardPicks({...graded, marketTotal:null})[2].text, null);
  assert.deepEqual(pickRecords([graded]).map(record => record.kind), ["winner", "spread"]);
  assert.deepEqual(cardPicks(graded).slice(0, 2), cardPicks(graded, true).slice(0, 2));
});
test("records count exactly what the cards show", () => {
  const records = Object.fromEntries(pickRecords([graded, {...graded, state:"pre", originalCorrect:null, marketTotal:null}], true).map(r => [r.kind, r]));
  assert.deepEqual([records.winner.wins, records.winner.losses, records.winner.pending], [1, 0, 1]);
  assert.deepEqual([records.spread.pushes, records.spread.losses], [2, 0]);
  assert.deepEqual([records.total.losses, records.total.pending], [1, 0]);
});
test("only a real starting quarterback change raises a warning", () => {
  const row = {homeCode:"BAL",awayCode:"CLE",homeQb:"A",awayQb:"B",currentQbs:{home:{name:"C"},away:{name:"B"}}};
  assert.deepEqual(changedQuarterbacks(row), [{team:"BAL",before:"A",now:"C"}]);
  assert.deepEqual(changedQuarterbacks({...row, currentQbs:{home:{},away:null}}), []);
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

test("playoff rounds are named, may fill in teams, and must have every game", () => {
  assert.deepEqual([18, 19, "22"].map(weekLabel), ["Week 18", "Wild Card", "Super Bowl"]);
  const round = home => Array.from({ length: 4 }, (_, index) => ({ eventId: String(index), homeCode: home, awayCode: "TBD" }));
  validateMatchupRefresh(round("TBD"), round("BUF"), 20);
  validateMatchupRefresh(undefined, round("BUF"), 20);
  assert.throws(() => validateMatchupRefresh(undefined, round("BUF").slice(1), 20), /incomplete/);
  assert.throws(() => validateMatchupRefresh(round("TBD"), round("BUF"), 18), /identities changed/);
  assert.equal(isUndecided(round("BUF")[0]), true);
});

test("an unset kickoff time is shown as TBD on its date", () => {
  assert.equal(kickoffLabel("2027-01-16T05:00Z", true), "Sat, Jan 16 · Time TBD");
});

test("round chances never round an uncertain team to certain", () => {
  assert.deepEqual([0, .004, .256, .996, 1].map(roundChance), ["–", "<1%", "26%", ">99%", "100%"]);
});

test("a slow first load gets a minute and a plain message instead of the browser's abort text", () => {
  assert.ok(FIRST_LOAD_TIMEOUT >= 60000);
  const abort = Object.assign(new Error("Fetch is aborted"), {name:"AbortError"});
  assert.match(feedErrorMessage(abort, false), /Trying again/);
  assert.match(feedErrorMessage(abort, true), /last successful update/);
  assert.match(feedErrorMessage(new TypeError("Load failed"), false), /Trying again/);
  const down = Object.assign(new Error("Score feed is unavailable."), {name:"FeedUnavailable"});
  assert.match(feedErrorMessage(down, false), /Trying again/);
  assert.match(feedErrorMessage(down, true), /last successful update/);
  assert.equal(feedErrorMessage(new Error("Score feed has missing or duplicated games."), false), "Score feed has missing or duplicated games.");
  assert.notEqual(waitNote(2), waitNote(30));
});
