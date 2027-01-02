import React, { useEffect, useMemo, useState } from "react";
import { Button, DataComponent, Dialog, Icon, SortableItem, SortableRegion, useDataApp } from "../../data-app-public.jsx";
import { PLAYOFF_ROUNDS, cardPicks, changedQuarterbacks, inputFreshness, isUndecided, kickoffLabel, orderedGames, pickRecords, predictionLabel, roundChance, sourceAgeLabel, spreadLabel, totalRecord, weekLabel } from "./football.mjs";
import { useAnalysisRefresh } from "./use-analysis-refresh.js";
import { NflViews, PerformanceContent } from "../performance/PerformanceContent.jsx";
import { switchWeek, useCards, useNflView, useNflWeek } from "../performance/use-nfl-view.js";
import { CardsContent } from "../cards/CardsContent.jsx";
import { KickoffLoader } from "../shared/KickoffLoader.jsx";

function MarketTotal({ total, state }) {
  if (!total) return <div className="nfl-market-total"><span>Over / under</span><p>Refresh to load available market totals.</p></div>;
  const analysis = total.analysis;
  return <div className="nfl-market-total" data-reviewed-rows>
    <div className="nfl-market-heading"><strong>Over / under</strong><strong>{total.latestLine ?? "Line unavailable"}</strong></div>
    {total.latestLine != null && <p>{total.book} · {total.quoteStatus}<br />First observed {total.firstObservedLine} · Move {total.movement > 0 ? "+" : ""}{total.movement}</p>}
    {total.projection ? <p>Projected {total.projection.projected_total.toFixed(1)} · 80% range {total.projection.interval_80.join("–")}</p> : <p>{state === "post" || state === "in" ? "No saved pregame projection" : "Projection pending fresh pregame inputs"}</p>}
    {analysis && <p><strong>Latest analysis: {analysis.lean === "Even" ? "No lean" : analysis.lean} {total.latestLine}</strong> · {Math.round(Math.max(analysis.over_probability, analysis.under_probability) * 100)}%</p>}
    {total.originalPick ? <p className={total.correct === true ? "nfl-total-won" : total.correct === false ? "nfl-total-lost" : ""}>Tracked pick: {total.originalPick.lean} {total.originalLine} · {total.correct === true ? "Won" : total.correct === false ? "Lost" : total.actualOutcome === "Push" ? "Push" : "Pending"}</p> : <p>No pregame market pick recorded</p>}
    <p>Experimental: these picks have not beaten a coin flip in testing on past seasons.</p>
    {total.observedAt && <small>Line seen {new Date(total.observedAt).toLocaleString("en-US", {timeZone:"America/New_York", month:"short", day:"numeric", hour:"numeric", minute:"2-digit"})} ET</small>}
  </div>;
}

function MarketSpread({ row }) {
  const spread = row.marketSpread;
  const analysis = spread?.analysis;
  const margin = spread?.projection?.projected_home_margin;
  const status = spread?.correct === true ? "Won" : spread?.correct === false ? "Lost" : spread?.actualOutcome === "Push" ? "Push" : "Pending";
  return <div className="nfl-market-total" data-reviewed-rows>
    <div className="nfl-market-heading"><strong>Point spread</strong><strong>{spreadLabel(row, spread?.latestLine)}</strong></div>
    {spread?.latestLine != null && <p>{spread.book} · {spread.quoteStatus}{spread.movement !== 0 && <> · First seen {spreadLabel(row, spread.firstObservedLine)}</>}</p>}
    {analysis && <p><strong>{analysis.lean === "Even" ? "No spread lean" : `Cover pick: ${spreadLabel(row, spread.latestLine, analysis.lean)}`}</strong>{analysis.lean !== "Even" && ` · ${Math.round(Math.max(analysis.home_cover_probability, analysis.away_cover_probability) * 100)}%`}</p>}
    {margin != null && <p>Projected margin: {Math.abs(margin) < .05 ? "Tied" : `${margin > 0 ? row.homeCode : row.awayCode} by ${Math.abs(margin).toFixed(1)}`} · Experimental</p>}
    {spread?.originalPick ? <p className={status === "Won" ? "nfl-total-won" : status === "Lost" ? "nfl-total-lost" : ""}>Tracked pick: {spreadLabel(row, spread.originalLine, spread.originalPick.lean)} · {status}</p> :
      <p>{row.state === "pre" ? margin == null ? "Spread pick pending fresh pregame inputs" : "Awaiting a directional pick at a current line" : "No saved pregame spread pick"}</p>}
  </div>;
}

function TeamRow({ row, side }) {
  const opponent = side === "home" ? "away" : "home";
  const winner = row.state === "post" && row[side + "Score"] > row[opponent + "Score"];
  const started = row.state === "in" || row.state === "post";
  return <div className={`nfl-team ${winner ? "is-winner" : ""}`}>
    {row[side + "Logo"] ? <img src={row[side + "Logo"]} alt="" width="34" height="34" loading="lazy" /> : <span className="nfl-no-logo" aria-hidden="true" />}
    <span className="nfl-team-name">{side === "home" && <span className="nfl-at">{row.neutral ? "vs" : "at"} </span>}{row[side + "Name"]}</span>
    {started && <span className="nfl-score" aria-label={`${row[side + "Score"] ?? "No"} points`}>{row[side + "Score"] ?? "—"}</span>}
  </div>;
}

const etTime = value => new Date(value).toLocaleString("en-US", { timeZone: "America/New_York", weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) + " ET";

function GameCard({ row, onDetails }) {
  const when = row.state === "in" ? row.statusDetail || row.clock || "In progress" : row.state === "post" ? "Final" : row.state === "pre" ? kickoffLabel(row.kickoff, row.timeTbd) : row.statusDetail || "Status unavailable";
  return <article className={`nfl-game ${row.state === "in" ? "is-live" : ""}`} data-testid="game-card" data-event-id={row.eventId} data-reviewed-rows>
    <div className="nfl-game-top"><span className={`nfl-when state-${row.state}`}>{row.state === "in" && <span className="nfl-live-dot" />}{row.state === "in" ? `Live · ${when}` : when}</span>
      {!isUndecided(row) && <button type="button" className="nfl-details-link" onClick={() => onDetails(row)} aria-label={`Details for ${row.awayName} at ${row.homeName}`}>Details</button>}</div>
    <div className="nfl-teams"><TeamRow row={row} side="away" /><TeamRow row={row} side="home" /></div>
    {isUndecided(row) ? <p className="nfl-undecided">Teams not set yet</p> : <ul className="nfl-picks">{cardPicks(row).map(pick => <li key={pick.kind}>
      <span className="nfl-pick-kind">{pick.label}</span>
      <span className="nfl-pick-text"><strong>{pick.text || "—"}</strong>{pick.chance != null && <span> {pick.chance}%</span>}{pick.now && <small>Now {pick.now}</small>}</span>
      <span className={`nfl-mark is-${pick.status.toLowerCase().replace(" ", "-")}`}>{pick.status}</span>
    </li>)}</ul>}
    {changedQuarterbacks(row).map(change => <p key={change.team} className="nfl-qb-alert">QB change: {change.now} now starts for {change.team}</p>)}
  </article>;
}

function Records({ rows }) {
  return <div className="nfl-records" data-reviewed-rows>{pickRecords(rows).map(record => <div key={record.kind}>
    <span>{record.label}</span><strong>{record.wins}–{record.losses}</strong>
    <small>{[record.pushes && `${record.pushes} ${record.pushes === 1 ? "push" : "pushes"}`, record.pending && `${record.pending} pending`].filter(Boolean).join(" · ") || "Won–lost"}</small>
  </div>)}</div>;
}

const price = value => value > 0 ? `+${value}` : String(value);
const chanceText = value => `${Math.round(value * 100)}%`;
const incentiveText = item => `${item.status === "confirmed" ? "Confirmed" : "Reported"} bonus: ${item.needed} more ${item.stat.replace("rec_", "receiving_").replace("rush_", "rushing_").replace("pass_", "passing_").replaceAll("_", " ")}${item.bonus ? ` for $${item.bonus.toLocaleString("en-US")}` : ""}`;

function TopProps({ props, week }) {
  if (!props) return <div className="nfl-empty"><strong>No props for {weekLabel(week)}</strong><p>Up to three are saved before kickoff, once the week's games have been analyzed and priced.</p></div>;
  const { wins, losses } = props.record;
  return <section className="nfl-props" aria-label="Top player props" data-reviewed-rows>
    <div className="nfl-props-heading"><h2>Top props</h2><span>Experimental{wins + losses ? ` · ${wins}–${losses} so far` : ""}</span></div>
    {props.picks.length ? <ol>{props.picks.map(pick => <li key={`${pick.player}:${pick.bet}`}>
      <div className="nfl-prop-top"><span>{pick.team} vs {pick.opponent}</span><span className={`nfl-mark is-${pick.result.toLowerCase().replace(" ", "-")}`}>{pick.result}</span></div>
      <h3>{pick.player}</h3>
      <p className="nfl-prop-bet">{pick.bet.charAt(0).toUpperCase() + pick.bet.slice(1)}</p>
      <dl>
        <div><dt>Our chance</dt><dd>{chanceText(pick.chanceWithoutIncentive)}</dd></div>
        <div><dt>Odds imply</dt><dd>{chanceText(pick.implied)}</dd></div>
        <div><dt>{pick.book}</dt><dd>{price(pick.price)}</dd></div>
      </dl>
      <p className="nfl-prop-why">{pick.reason}</p>
      {pick.incentives.map(item => <p className="nfl-prop-why" key={item.stat}><a href={item.url} target="_blank" rel="noreferrer">{incentiveText(item)}</a>{item.published ? ` (${item.published})` : ""}. With it: {chanceText(pick.chance)}.</p>)}
    </li>)}</ol> : <p className="nfl-prop-why">No props qualify right now.</p>}
  </section>;
}

function PlayoffRecord({ record }) {
  if (!record?.some(item => item.wins + item.losses + item.pushes)) return null;
  return <p className="nfl-playoff-record" data-reviewed-rows>Playoffs so far: {record.map(item => `${item.label} ${item.wins}–${item.losses}${item.pushes ? `–${item.pushes}` : ""}`).join(" · ")}</p>;
}

function Bracket({ bracket }) {
  if (!bracket) return null;
  const stages = [["playoffs", "In"], ["divisional", "Div"], ["conference", "Conf"], ["superBowl", "SB"], ["champion", "Win"]].slice(bracket.seedsFinal ? 1 : 0);
  return <section className="nfl-bracket" aria-label="Playoff chances" data-reviewed-rows>
    <h2>Playoff chances <small>Experimental</small></h2>
    <p>Chance of reaching each round{bracket.seedsFinal ? "" : `, with ${bracket.remainingRegularGames} regular-season games left. Seeds are the most likely ones`}. Updated {etTime(bracket.updatedAt)}.</p>
    <div className="nfl-bracket-tables">{["AFC", "NFC"].map(league => <table key={league}>
      <thead><tr><th scope="col">{league}</th>{stages.map(([key, label]) => <th scope="col" key={key}>{label}</th>)}</tr></thead>
      <tbody>{bracket.teams.filter(team => team.league === league).sort((a, b) => bracket.seedsFinal ? a.seed - b.seed : b.playoffs - a.playoffs || a.likelySeed - b.likelySeed || b.champion - a.champion).map(team => <tr key={team.team}>
        <th scope="row"><small>{bracket.seedsFinal ? team.seed : team.likelySeed}</small> {team.team}</th>{stages.map(([key]) => <td key={key}>{roundChance(team[key])}</td>)}
      </tr>)}</tbody>
    </table>)}</div>
  </section>;
}

function BackgroundLines({ collection, week }) {
  if (!collection) return null;
  const current = collection.weeks?.find(item => item.week === week);
  const time = value => new Date(value).toLocaleString("en-US", {timeZone:"America/New_York",month:"short",day:"numeric",hour:"numeric",minute:"2-digit"}) + " ET";
  return <details className="nfl-automation"><summary>Background lines · {collection.enabled ? "On" : "Off"}{current?.state === "failed" ? " · Retry pending" : ""}</summary>
    <p>{collection.cadence}</p>
    {current ? <><p>Week {week}: {current.message || "Checking available quotes…"}</p>
      {current.lastSuccessAt && <p>Last successful source check: {time(current.lastSuccessAt)}<br />Last pregame quote captured: {current.lastQuoteAt ? time(current.lastQuoteAt) : "None yet"}</p>}
      {current.nextCheckAt && <p>Next check due: {time(current.nextCheckAt)}</p>}
    </> : <p>This week is outside the current collection window or awaiting its first check. Upcoming games enter collection eight days before kickoff.</p>}
    {collection.error && <p role="status">{collection.error}</p>}
    <p>{collection.provider}. Checks capture totals and spreads. The coverage above counts games with total quotes. Line refreshes reuse saved pregame projections.</p>
  </details>;
}

function InputStatus({ row, latest, now }) {
  const sources = latest?.sources || row.forecastSources || {};
  const historical = row.state === "post" || row.state === "in";
  const asOf = historical ? Date.parse(row.forecastIssuedAt) : now;
  return <section className="nfl-detail-section" data-reviewed-rows><h3>{historical ? "Saved input receipts" : "Pregame input freshness"}</h3>
    {latest?.check && <p>{latest.check.stage === "final" ? "Final" : "Preliminary"} check: {latest.check.ready ? "Passed" : "Blocked"} · {new Date(latest.check.checked_at).toLocaleString("en-US", {timeZone:"America/New_York"})} ET</p>}
    <dl>{Object.entries({stats:"Team & QB statistics", injuries:"Injury reports", depth:"Projected quarterbacks", weather:"Kickoff weather", staff:"Coaching staff", inactives:"Official inactive lists"}).map(([kind,label]) => {
      const source = sources[kind];
      const age = inputFreshness(source, kind, asOf, latest?.check?.stage === "final");
      return <div key={kind}><dt>{label}</dt><dd className={age.stale ? "nfl-input-stale" : ""}>{source?.url?.startsWith("https://") ? <a href={source.url} target="_blank" rel="noreferrer">{age.label}</a> : age.label}{source?.retrieved_at && <small>{new Date(source.retrieved_at).toLocaleString("en-US", {timeZone:"America/New_York",month:"short",day:"numeric",hour:"numeric",minute:"2-digit"})} ET</small>}</dd></div>;
    })}</dl>
    {latest?.check?.reasons?.length > 0 && <ul>{latest.check.reasons.map(reason => <li key={reason}>{reason}</li>)}</ul>}
    <p>{historical ? "Ages are measured when the saved forecast was issued." : "Fresh reports support preliminary picks. Final picks also require verified official inactive lists for both teams; missing evidence blocks release."}</p>
  </section>;
}

function SpreadHistory({ row }) {
  const history = row.marketSpread?.history || [];
  return <section className="nfl-detail-section" data-reviewed-rows>
    <h3>Point spread and line history</h3>
    <MarketSpread row={row} />
    {history.length > 0 && <div className="nfl-history-scroll" tabIndex={0} role="region" aria-label="Spread line observations">
      <table><thead><tr><th>Observed (ET)</th><th>Provider</th><th>Home spread</th><th>Cover pick then</th></tr></thead>
        <tbody>{history.map(item => <tr key={`${item.book_id}:${item.observed_at}`}>
          <td>{new Date(item.observed_at).toLocaleString("en-US", {timeZone:"America/New_York", month:"short", day:"numeric", hour:"numeric", minute:"2-digit"})}</td>
          <td>{item.book}</td><td>{spreadLabel(row, item.line)}</td>
          <td>{!item.analysis ? "No forecast" : item.analysis.lean === "Even" ? "No lean" : spreadLabel(row, item.line, item.analysis.lean)}</td>
        </tr>)}</tbody>
      </table>
    </div>}
    <p>A cover means the selected team’s score plus its spread beats its opponent’s score. Equal adjusted scores are a push. Results use the first saved directional pick and its exact line.</p>
  </section>;
}

function Detail({ row, onClose, latest, now }) {
  if (!row) return null;
  const clockText = value => value ? value.slice(11, 16).replace(/^(\d{2}):(\d{2})$/, (_, h, m) => `${Number(h) % 12 || 12}:${m} ${Number(h) >= 12 ? "PM" : "AM"}`) : "Unavailable";
  return <div className="nfl-detail-body">
    <div className="nfl-detail-matchup">{row.awayLogo && <img src={row.awayLogo} width="64" height="64" alt={`${row.awayName} logo`} />}<span>at</span>{row.homeLogo && <img src={row.homeLogo} width="64" height="64" alt={`${row.homeName} logo`} />}</div>
    <p className="nfl-detail-kickoff">{kickoffLabel(row.kickoff, row.timeTbd)} · {row.venue || "Venue unavailable"}</p>
    {row.pick && <section className="nfl-detail-section"><h3>Saved prediction</h3><div className="nfl-detail-pick"><strong>{row.pick} · {Math.round(row.pickProbability * 100)}%</strong><span>{predictionLabel(row)}</span></div><p>{row.forecastIssuedAt?.length === 10 ? `Issued ${row.forecastIssuedAt}` : `Issued ${new Date(row.forecastIssuedAt).toLocaleString("en-US", { timeZone: "America/New_York" })} ET`}</p><p>Estimated win probability, conditional on a decisive result.</p>{row.originalHomeProbability !== row.homeProbability && <p>Original pick: {row.originalPick} at {Math.round(Math.max(row.originalHomeProbability, 1 - row.originalHomeProbability) * 100)}%.</p>}</section>}
    <section className="nfl-detail-section"><h3>Quarterbacks in the saved forecast</h3><dl><div><dt>{row.awayCode}</dt><dd>{row.awayQb || "No saved projection"}{row.awayQbStatus && ` · ${row.awayQbStatus}`}</dd></div><div><dt>{row.homeCode}</dt><dd>{row.homeQb || "No saved projection"}{row.homeQbStatus && ` · ${row.homeQbStatus}`}</dd></div></dl>{row.currentQbs?.source === "Latest input check" && <p>Latest input check ({etTime(row.currentQbs.checkedAt)}): {row.awayCode} {row.currentQbs.away?.name || "Unknown"} · {row.homeCode} {row.currentQbs.home?.name || "Unknown"}</p>}</section>
    <InputStatus row={row} latest={latest} now={now} />
    {row.totalProjection && <section className="nfl-detail-section" data-reviewed-rows><h3>Total points projection</h3><p><strong>{row.totalProjection.projected_total.toFixed(1)} combined points</strong> · Experimental</p><p>80% predictive range: {row.totalProjection.interval_80[0]}–{row.totalProjection.interval_80[1]} points. A separate scoring model; an over/under lean also requires the exact printed line.</p></section>}
    <section className="nfl-detail-section"><h3>Kickoff on each team’s home clock</h3><dl><div><dt>{row.awayCode}</dt><dd>{clockText(row.awayClockKickoff)}{row.awayTimeZoneShift ? ` · ${Math.abs(row.awayTimeZoneShift)}h ${row.awayTimeZoneShift > 0 ? "east" : "west"}` : row.awayTimeZoneShift === 0 ? " · Same time zone" : ""}</dd></div><div><dt>{row.homeCode}</dt><dd>{clockText(row.homeClockKickoff)}{row.homeTimeZoneShift ? ` · ${Math.abs(row.homeTimeZoneShift)}h ${row.homeTimeZoneShift > 0 ? "east" : "west"}` : row.homeTimeZoneShift === 0 ? " · Same time zone" : ""}</dd></div></dl><p>Experimental travel context. Arrival times and actual acclimation are unknown.</p></section>
    {row.shadowComparisons?.length > 0 && <section className="nfl-detail-section" data-reviewed-rows><h3>Model comparison</h3><p>Estimated chance of a {row.homeCode} win. Research models are tracked separately from the saved primary pick.</p><dl>{row.shadowComparisons.filter(item => ["efficiency_qb", "body_clock", "elimination", "combined"].includes(item.model)).map(item => <div key={item.model}><dt>{{efficiency_qb: "Efficiency + QB", body_clock: "With body clock", elimination: "With eliminated teams", combined: "All new metrics"}[item.model]}</dt><dd>{Math.round(item.homeProbability * 100)}% · Experimental</dd></div>)}{row.eloHomeProbability != null && <div><dt>Independent Elo</dt><dd>{Math.round(row.eloHomeProbability * 100)}%</dd></div>}{row.marketHomeProbability != null && <div><dt>Market benchmark</dt><dd>{Math.round(row.marketHomeProbability * 100)}% · Margin removed</dd></div>}</dl></section>}
    <section className="nfl-detail-section"><h3>Market total and line history</h3><MarketTotal total={row.marketTotal} />{row.marketTotal?.forecastIssuedAt && <p>Projection issued {new Date(row.marketTotal.forecastIssuedAt).toLocaleString("en-US", {timeZone:"America/New_York"})} ET. Refreshing a line can change its lean without rebuilding these model inputs.</p>}{row.marketTotal?.history?.length > 0 && <div className="nfl-history-scroll" tabIndex={0} role="region" aria-label="Total line observations"><table><thead><tr><th>Observed (ET)</th><th>Provider</th><th>Line</th><th>Analysis then</th></tr></thead><tbody>{row.marketTotal.history.map(item => <tr key={`${item.book_id}:${item.observed_at}`}><td>{new Date(item.observed_at).toLocaleString("en-US", {timeZone:"America/New_York", month:"short",day:"numeric",hour:"numeric",minute:"2-digit"})}</td><td>{item.book}</td><td>{item.line}</td><td>{item.analysis?.lean || "No forecast"}</td></tr>)}</tbody></table></div>}<p>First observed is the first quote captured by this tracker, rather than the market opening line. Quotes may be delayed; provider update time is unknown. Printed brochure totals remain fixed and separate.</p></section>
    {row.marketTotal?.historyObservationCount > row.marketTotal?.history?.length && <p className="nfl-history-note">Showing {row.marketTotal.history.length} line/analysis changes and latest provider checks from {row.marketTotal.historyObservationCount} captured observations. Every timestamped observation remains saved on the server.</p>}
    <SpreadHistory row={row} />
    <div className="nfl-detail-actions"><Button className="nfl-detail-close" onClick={onClose}>Back to games</Button></div>
  </div>;
}

function TotalRecord({ label, record }) {
  return <div><span>{label}</span><strong>{record.selections ? `${record.wins}–${record.losses}` : "—"}</strong><small>{record.pending} pending · {record.pushes} pushes{record.abstentions ? ` · ${record.abstentions} no lean` : ""}{record.unavailable ? ` · ${record.unavailable} without a pick` : ""}</small></div>;
}

function BrochureCard({ rows, teams, onDetails }) {
  const [expanded, setExpanded] = useState(false);
  return <><span id="nfl-weekly-totals" className="nfl-section-anchor" aria-hidden="true" /><DataComponent id="weekly-totals" queryId="brochure" title="Your printed card" kind="custom" variant="plain" sourceRows={rows} displayRows={rows} description="Fixed brochure selections, tracked separately from the market totals on every game below." className="nfl-brochure-evidence">
    <div className="nfl-total-records" data-reviewed-rows><TotalRecord label="Your totals record" record={totalRecord(rows, "user")} /><TotalRecord label="Model totals record" record={totalRecord(rows)} /></div>
    <Button className="nfl-total-toggle" aria-expanded={expanded} aria-controls="nfl-total-card-content" onClick={() => setExpanded(value => !value)}><span>{rows.length ? `${rows.length} games · Printed totals & results` : "Weekly totals"}</span><span>{expanded ? "Hide" : "View"} <span aria-hidden="true">{expanded ? "−" : "+"}</span></span></Button>
    <div id="nfl-total-card-content" className={`nfl-total-content ${expanded ? "is-expanded" : ""}`}>
    {rows.length ? <div className="nfl-brochure-grid">{rows.map(row => {
      const game = teams.find(game => game.eventId === row.eventId);
      return <article className="nfl-total-card" key={row.selectionId || row.eventId} data-reviewed-rows aria-label={`${row.awayCode} at ${row.homeCode} over / under ${row.line}`}>
        <div className="nfl-total-status"><span className={`nfl-status is-${row.state}`}>{row.state === "post" ? "Final" : row.state === "in" ? "Live" : row.state === "pre" ? "Upcoming" : "Status unavailable"}</span><span>{kickoffLabel(row.kickoff || game?.kickoff)}</span></div>
        <div className="nfl-total-matchup"><span><img src={game?.awayLogo} alt={`${row.awayCode} logo`} width="30" height="30" />{row.awayCode}</span><small>at</small><span><img src={game?.homeLogo} alt={`${row.homeCode} logo`} width="30" height="30" />{row.homeCode}</span></div>
        <div className="nfl-total-line"><span>Printed total</span><strong>{row.line}</strong></div>
        <div className="nfl-total-user"><span>Your pick</span><strong>{row.userPick ? `${row.userPick} ${row.line}` : "Not recorded"}</strong>{row.userPick && <small className={row.userCorrect === true ? "is-correct" : row.userCorrect === false ? "is-miss" : ""}>{row.userCorrect === true ? "Won" : row.userCorrect === false ? "Lost" : row.actualOutcome === "Push" ? "Push" : "Pending"}{row.userReportedAfterKickoff ? " · Reported after kickoff" : ""}</small>}</div>
        {row.analysis ? <><div className="nfl-total-lean"><span>Model pick</span><strong>{row.analysis.lean === "Even" ? "No lean" : row.analysis.lean} · {row.line}</strong><span>{Math.round(Math.max(row.analysis.over_probability,row.analysis.under_probability)*100)}% · Experimental</span></div><p>Projected total: {row.projection.projected_total.toFixed(1)} · 80% range {row.projection.interval_80[0]}–{row.projection.interval_80[1]}</p>{row.analysis.push_probability > 0 && <p>Push: {Math.round(row.analysis.push_probability*100)}%</p>}</> : <p className="nfl-total-unavailable"><strong>Model pick: —</strong><br />No pregame forecast recorded</p>}
        <div className="nfl-total-result">{row.actualOutcome ? <><strong>{row.actualOutcome} · {row.actualTotal} points</strong><span>{row.correct === true ? "Model pick won" : row.correct === false ? "Model pick lost" : row.actualOutcome === "Push" ? "Push · separate from wins/losses" : row.analysis?.lean === "Even" ? "50/50 · excluded from pick record" : "No model pick to grade"}</span></> : <span>{row.liveTotal != null ? `Live combined score: ${row.liveTotal} · Not final` : "Awaiting final score"}</span>}</div>
        {game && <Button className="nfl-total-details" onClick={() => onDetails(game)} aria-label={`Game details for ${row.awayCode} at ${row.homeCode} total`}>Game details ↗</Button>}
      </article>;
    })}</div> : <p className="nfl-total-empty">Send your three matchups and their printed totals each week to add the next card.</p>}
    <p className="nfl-total-note">Send your three matchups and printed totals each week. Future cards use saved pregame model picks; games already underway receive no new prediction. Pushes stay separate. Contest settlement follows the card’s own rules.</p>
    </div>
  </DataComponent></>;
}

export function DashboardContent() {
  const view = useNflView();
  const cards = useCards();
  if (view === "cards" && cards) return <CardsContent />;
  return view === "performance" ? <PerformanceContent /> : <MatchupsContent view={view} />;
}

function MatchupsContent({ view }) {
  const { snapshot, queries, visible } = useDataApp();
  const [selected, setSelected] = useState(null);
  const [tick, setTick] = useState(Date.now());
  const { job, refresh: refreshAnalysis, busy } = useAnalysisRefresh(snapshot.period?.week);
  useEffect(() => { const timer = setInterval(() => setTick(Date.now()), 15000); return () => clearInterval(timer); }, []);
  const all = queries.matchups?.rows || [];
  const brochure = queries.brochure?.rows || [];
  const [latestFirst, setLatestFirst] = useState(() => new URL(window.location.href).searchParams.get("order") === "latest");
  const changeOrder = () => {
    // Kept in the address so the choice survives changing weeks.
    const url = new URL(window.location.href);
    if (latestFirst) url.searchParams.delete("order"); else url.searchParams.set("order", "latest");
    window.history.replaceState(window.history.state, "", url);
    setLatestFirst(!latestFirst);
  };
  const games = useMemo(() => orderedGames(all, latestFirst), [all, latestFirst]);
  const undecided = games.length > 0 && games.every(isUndecided);
  const selectedRow = selected ? all.find(row => row.eventId === selected.eventId) || selected : null;
  const age = sourceAgeLabel(queries.matchups?.source?.executedAt || snapshot.generatedAt, tick);
  const stale = age.stale || snapshot.nflFeed?.status === "unavailable";
  const loadedWeek = snapshot.period?.week;
  const requested = Number(useNflWeek() || loadedWeek);
  const shownWeek = Number.isInteger(requested) && requested >= 1 && requested <= 22 ? requested : loadedWeek;
  const pending = shownWeek !== loadedWeek;
  // A quick answer replaces the dimmed old week directly; only a real wait shows the loading screen.
  const [waited, setWaited] = useState(false);
  useEffect(() => {
    setSelected(null);
    setWaited(false);
    if (!pending) return undefined;
    const timer = setTimeout(() => setWaited(true), 500);
    return () => clearTimeout(timer);
  }, [pending, shownWeek]);
  const loading = pending && (waited || snapshot.nflFeed?.week !== loadedWeek);
  return <div className="nfl-dashboard">
    <div className="nfl-toolbar">
      <NflViews active={view} />
      <div className="nfl-toolbar-controls">
        <label className="nfl-week-select"><span className="nfl-visually-hidden">NFL week</span><select aria-label="NFL week" value={shownWeek} onChange={event => switchWeek(event.target.value)}>{[...new Set([...Object.keys(snapshot.seasonSchedule || {[snapshot.period?.week]:[]}), ...Object.keys(PLAYOFF_ROUNDS)])].map(week => <option key={week} value={week}>{weekLabel(week)}</option>)}</select></label>
        {view === "games" && (loading || games.length > 1) && <Button className="nfl-tool" onClick={changeOrder} aria-label={`Games sorted ${latestFirst ? "latest" : "earliest"} kickoff first. Show ${latestFirst ? "earliest" : "latest"} first`}>{latestFirst ? "Latest first" : "Earliest first"}</Button>}
        <Button className="nfl-tool nfl-tool-refresh" disabled={busy || pending} onClick={refreshAnalysis} aria-label="Refresh data and analysis"><Icon name="refresh" /><span>{busy ? "Refreshing…" : "Refresh"}</span></Button>
      </div>
    </div>
    {loading ? <KickoffLoader key={shownWeek} title={`Loading ${weekLabel(shownWeek)}`} error={snapshot.nflFeed?.error} /> : <div className={pending ? "nfl-week-changing" : undefined} aria-busy={pending || undefined}>
    <p className={`nfl-feed-label ${stale ? "is-stale" : ""}`} role="status"><span className="nfl-feed-dot" />{snapshot.period?.season} season · {stale ? "Last update" : snapshot.nflFeed?.status === "connected" ? "Updated" : "Snapshot"} {age.text}</p>
    {job.message && <div className={`nfl-job-status is-${job.state}`} role="status">{job.week ? `Week ${job.week}: ` : ""}{job.message}</div>}
    {snapshot.nflFeed?.error && <div className="nfl-feed-warning" role="status">Live updates are temporarily unavailable. Scores below retain their last successful update.</div>}
    {view === "props" ? <>
      <TopProps props={queries.matchups?.props} week={snapshot.period?.week} />
      <footer className="nfl-footer"><span>Prices: Bovada · Results: ESPN</span><span>Experimental estimates, never a guarantee.</span></footer>
    </> : <>
    <Records rows={games} />
    <PlayoffRecord record={queries.matchups?.playoffRecord} />
    {undecided && <Bracket bracket={queries.matchups?.bracket} />}
    <span id="nfl-matchups" className="nfl-section-anchor" aria-hidden="true" />
    <SortableRegion id="nfl:matchups" variant="freeform" authoredRevision={1} className="nfl-matchup-region">
      <SortableItem id="weekly-games" label="Weekly matchups" kind="custom"><DataComponent id="weekly-games" queryId="matchups" title="Games" kind="custom" variant="plain" sourceRows={games} displayRows={games} description="Sorted by kickoff time. Each mark grades the first saved pregame pick." className="nfl-grid-evidence">
        <div className="nfl-game-grid">{games.map(row => <GameCard key={row.eventId} row={row} onDetails={setSelected} />)}</div>
      </DataComponent></SortableItem>
    </SortableRegion>
    {!undecided && <Bracket bracket={queries.matchups?.bracket} />}
    {brochure.length > 0 && visible("weekly-totals") && <BrochureCard rows={brochure} teams={all} onDetails={setSelected} />}
    {job.automation && <details className="nfl-automation"><summary>Automatic preparation · {job.automation.enabled ? "On" : "Off"}</summary><p>{job.automation.cadence}</p>{job.automation.nextCheckAt && <p>Next due: Week {job.automation.nextWeek} · {new Date(job.automation.nextCheckAt).toLocaleString("en-US", {timeZone:"America/New_York"})} ET</p>}<p>Opening the current week rechecks injuries, quarterbacks, coaches and weather when the last check is over two hours old, reusing the day's fitted model. Full statistics refits run daily (up to six scheduled and four manual per UTC day). Blocked pregame checks retry every ten minutes until their window closes.</p>{job.automation.error && <p role="status">{job.automation.error}</p>}{job.automation.recent?.[0]?.message && <p>Last scheduled attempt: Week {job.automation.recent[0].week} · {job.automation.recent[0].message}</p>}</details>}
    <BackgroundLines collection={job.marketCollection} week={snapshot.period?.week} />
    <footer className="nfl-footer"><span>Team logos: NFL.com · Scores: ESPN</span><span>Preliminary picks require a final lineup check.</span></footer>
    </>}
    </div>}
    <Dialog className="nfl-game-dialog" open={Boolean(selectedRow)} onClose={() => setSelected(null)} title={selectedRow ? `${selectedRow.awayName} at ${selectedRow.homeName}` : "Game details"}><Detail row={selectedRow} latest={selectedRow?.state === "pre" && job.week === snapshot.period?.week ? job.inputs?.find(input => input.eventId === selectedRow?.eventId) : null} now={tick} onClose={() => setSelected(null)} /></Dialog>
  </div>;
}
