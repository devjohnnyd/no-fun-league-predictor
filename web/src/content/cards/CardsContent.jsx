import React, { useEffect, useRef, useState } from "react";
import { NflViews } from "../performance/PerformanceContent.jsx";

/** The card checker is its own local page, shown here at its full height so only the dashboard scrolls. */
export function CardsContent() {
  const frame = useRef(null);
  const observer = useRef(null);
  const [height, setHeight] = useState(720);
  useEffect(() => () => observer.current?.disconnect(), []);
  const fit = () => {
    const page = frame.current?.contentDocument?.querySelector("main");
    if (!page) return;
    observer.current?.disconnect();
    observer.current = new ResizeObserver(() => setHeight(Math.ceil(page.getBoundingClientRect().height)));
    observer.current.observe(page);
  };
  return <div className="nfl-dashboard">
    <div className="nfl-toolbar"><NflViews active="cards" /></div>
    <iframe ref={frame} src="./cards/" title="Card checker" onLoad={fit} style={{ display: "block", width: "100%", height, border: 0 }} />
  </div>;
}
