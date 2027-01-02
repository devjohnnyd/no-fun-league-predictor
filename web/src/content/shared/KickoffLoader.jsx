import React, { useEffect, useState } from "react";
import { waitingLines, waitNote } from "./first-load.mjs";
import "./kickoff-loader.css";

export function KickoffLoader({ title, error, children }) {
  const [seconds, setSeconds] = useState(0);
  // Most loads end within a line or two, so each starts somewhere new.
  const [first] = useState(() => Math.floor(Math.random() * waitingLines.length));
  useEffect(() => { const timer = setInterval(() => setSeconds(value => value + 1), 1000); return () => clearInterval(timer); }, []);
  return <div className="nfl-loader">
    <svg className="nfl-loader-field" viewBox="0 0 320 130" aria-hidden="true">
      <path className="nfl-loader-turf" d="M0 112H320" />
      {Array.from({ length: 11 }, (_, i) => <path key={i} className="nfl-loader-yard" d={`M${10 + i * 30} 112v${i % 5 ? 5 : 10}`} />)}
      <path className="nfl-loader-posts" d="M270 112V72M250 72H290M250 72V22M290 72V22" />
      <ellipse className="nfl-loader-shadow" cx="40" cy="113" rx="13" ry="2.5" />
      <g className="nfl-loader-flight"><g className="nfl-loader-rise"><g className="nfl-loader-ball">
        <path className="nfl-loader-leather" d="M-15 0C-9-11 9-11 15 0C9 11-9 11-15 0Z" />
        <path className="nfl-loader-laces" d="M-6 0H6M-4-3V3M0-3V3M4-3V3" />
      </g></g></g>
    </svg>
    <strong role="status">{title}</strong>
    <span className="nfl-loader-line" key={Math.floor(seconds / 3)} aria-hidden="true">{waitingLines[(first + Math.floor(seconds / 3)) % waitingLines.length]}</span>
    <p>{error || waitNote(seconds)}{seconds >= 6 && <span className="nfl-loader-time" aria-hidden="true"> {seconds}s</span>}</p>
    {children}
  </div>;
}
