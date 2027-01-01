import test from "node:test";
import assert from "node:assert/strict";
import {choiceLabel,combineWeeks,nflTabs,nextViewUrl,nextWeekUrl,performanceHref,validatePerformance,viewFromUrl} from "../web/src/content/performance/performance.mjs";

test("season rates use game counts rather than averaging weekly rates",()=>{
  const metrics = combineWeeks([{wins:1,losses:0,decided:1,probabilityGames:1,brier:.04,logLoss:.2},{wins:1,losses:8,decided:9,probabilityGames:9,brier:.5,logLoss:1.2}]);
  assert.equal(metrics.accuracy,.2);
  assert.equal(metrics.wins,2);
  assert.equal(metrics.losses,8);
  assert.equal(metrics.probabilityGames,10);
  assert.ok(Math.abs(metrics.brier-.454)<1e-12);
  assert.ok(Math.abs(metrics.logLoss-1.1)<1e-12);
  assert.equal(combineWeeks([]).accuracy,null);
  assert.equal(combineWeeks([]).brier,null);
});

test("navigation stays local in previews and uses the unlisted hosted routes in production",()=>{
  assert.equal(performanceHref("performance",{hostname:"localhost"}),"?page=performance&view=1&tab=dashboard");
  assert.equal(performanceHref("performance",{hostname:"johnnyd-ai-api.azurewebsites.net"}),"https://www.johnnyd.ai/nfl/performance/");
  assert.equal(performanceHref("props",{hostname:"localhost",search:"?week=17"}),"?page=props&week=17&view=1&tab=dashboard");
  assert.equal(performanceHref("props",{hostname:"johnnyd-ai-api.azurewebsites.net",search:"?week=17"}),"https://www.johnnyd.ai/nfl/props/?week=17");
  assert.equal(performanceHref("games",{hostname:"johnnyd-ai-api.azurewebsites.net",search:"?page=props&week=17"}),"https://www.johnnyd.ai/nfl/?week=17");
  assert.equal(performanceHref("games",{hostname:"localhost"}),"?view=1&tab=dashboard");
});

test("refresh rejects incomplete, wrong-season and duplicate performance evidence",()=>{
  const queries = Object.fromEntries(["performance-picks","performance-summary","performance-weeks","performance-calibration"].map(key=>[key,{rows:[],source:{scope:"Recorded picks"}}]));
  const kinds = ["winner","market","printed-model","printed-user"];
  queries["performance-summary"].rows = kinds.map(kind=>({kind,...combineWeeks([])}));
  queries["performance-weeks"].rows = kinds.flatMap(kind=>Array.from({length:18},(_,index)=>({kind,week:index+1,...combineWeeks([])})));
  const value = {season:2026,generatedAt:"2026-11-16T20:00:00Z",queries};
  validatePerformance(value,2026);
  const spread = {...value,queries:{...queries,"performance-summary":{...queries["performance-summary"],rows:[...queries["performance-summary"].rows,{kind:"spread",...combineWeeks([])}]}}};
  assert.throws(()=>validatePerformance(spread,2026),/Weekly/);
  spread.queries["performance-weeks"] = {...queries["performance-weeks"],rows:[...queries["performance-weeks"].rows,...Array.from({length:18},(_,index)=>({kind:"spread",week:index+1,...combineWeeks([])}))]};
  validatePerformance(spread,2026);
  assert.throws(()=>validatePerformance(value,2025));
  assert.throws(()=>validatePerformance({...value,queries:{}},2026));
  const pick = {selectionId:"one",season:2026,week:10,eventId:"1",home:"BAL",away:"LAC",kind:"winner",status:"final",probability:.7};
  queries["performance-picks"].rows = [pick,pick];
  assert.throws(()=>validatePerformance(value,2026));
  queries["performance-picks"].rows = [{...pick,probability:NaN}];
  assert.throws(()=>validatePerformance(value,2026));
  queries["performance-picks"].rows = [];
  queries["performance-summary"].rows[0].recorded=1;
  assert.throws(()=>validatePerformance(value,2026));
});

test("spread choices read from the picked team's side",()=>{
  const row = {kind:"spread",home:"DET",away:"NYG",line:-5.5};
  assert.deepEqual([{...row,pick:"DET"},{...row,pick:"NYG"},{...row,pick:"NYG",line:0},{...row,pick:"Even"},{...row,pick:null}].map(choiceLabel),
    ["DET -5.5","NYG +5.5","NYG PK","Even","No saved pick"]);
  assert.equal(choiceLabel({kind:"market",pick:"Over",line:42.5}),"Over 42.5");
  assert.equal(choiceLabel({kind:"winner",pick:"DET",line:null}),"DET");
});

test("switching tabs in place keeps the week, order and other settings",()=>{
  const games = "https://johnnyd-ai-api.azurewebsites.net/nfl/?view=1&tab=dashboard&week=16&order=latest";
  const props = nextViewUrl(games,"props"), season = nextViewUrl(props,"performance");
  assert.deepEqual([games,props,season].map(viewFromUrl),["games","props","performance"]);
  assert.equal(new URL(season).searchParams.get("week"),"16");
  assert.equal(nextViewUrl(season,"games"),games);
  assert.equal(viewFromUrl("https://x.test/?page=other"),"games");
});

test("tabs are Games, Props, then Cards only where the card checker runs",()=>{
  assert.deepEqual(nflTabs(true).map(([view])=>view),["games","props","cards"]);
  assert.deepEqual(nflTabs(false).map(([view])=>view),["games","props"]);
  assert.equal(viewFromUrl("https://x.test/?page=cards"),"cards");
  assert.equal(viewFromUrl("https://x.test/?page=performance"),"performance");
});

test("a tab switch without a week falls back to a full page load",()=>{
  assert.equal(nextViewUrl("https://x.test/nfl/?page=performance","games"),null);
});

test("switching weeks in place keeps the tab and sort order",()=>{
  const next = new URL(nextWeekUrl("https://x.test/nfl/?page=props&week=16&order=latest",19));
  assert.deepEqual([next.searchParams.get("week"),next.searchParams.get("order"),viewFromUrl(next.href)],["19","latest","props"]);
});
