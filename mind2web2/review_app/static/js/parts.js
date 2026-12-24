// Small parts that the sheet and the open page share.

import { html, useEffect, useRef } from "../vendor/htm-preact.js";
import { capture, decide, decodeURI_, dismiss, isLast, notify, set, state, underWay } from "./store.js";

// What seems wrong with a page, or has been decided, in a few words
export const LABELS = {
  ready: "Ready", accepted: "Kept as it is", flagged: "Flagged as wrong", pending: "Not captured yet",
  refused: "The site refused the browser", failed: "Could not be loaded", check: "Shows a bot check",
  login: "Asks to log in", consent: "Asks about cookies", error: "Shows an error", empty: "Has little text", missing: "Does not exist",
};

export const count = (number, noun) => `${number.toLocaleString("en")} ${noun}${number === 1 ? "" : "s"}`;

export const when = (time) => new Date(time).toLocaleString("en", { dateStyle: "long", timeStyle: "short" });

/** A URL, unless following it would do something else than open a web page. */
export const webUrl = (url) => (/^https?:/i.test(url) ? url : undefined);

/** A page's address in two parts: the site, and the rest as a person reads it. */
export function address(page) {
  if (!URL.canParse(page.url)) return [page.url, ""];
  const { host, pathname, search } = new URL(page.url);
  return [host.replace(/^www\./, ""), decodeURI_((pathname + search).replace(/^\/$/, ""))];
}

/** Why a page was not captured, without what its label says already. */
export const reasonOf = (page) => page.message.replace(/^[^:“]*: /, "").replace(/^\w/, (letter) => letter.toUpperCase());

/** Whether what a person drags over the app are files. */
export const hasFiles = (event) => event.dataTransfer.types.includes("Files");

/** Whether what they drag has left the whole part of the app that listens, and not only one element in it. */
export const hasLeft = ({ currentTarget, relatedTarget }) => !currentTarget.contains(relatedTarget);

export const Key = ({ children }) => html`<kbd aria-hidden="true">${children}</kbd>`;

// A person's decision, drawn onto the page by hand.  Its slant differs from page to page.
const STROKES = { // each one twice, not quite in the same place, so that its width varies
  accepted: ["M11 60 C 20 62, 31 74, 37 90 C 44 62, 62 32, 93 9", "M12 62 C 22 65, 30 76, 37 91 C 46 64, 61 36, 92 11"],
  flagged: ["M12 17 C 33 27, 66 58, 88 90", "M13 19 C 35 31, 64 58, 89 92", "M86 10 C 70 38, 36 66, 14 88", "M85 12 C 71 37, 38 63, 13 90"],
};

export function Mark({ kind, slant = 0, drawn = false }) {
  if (!STROKES[kind]) return null;
  return html`
    <svg class=${`mark ${kind} ${drawn ? "drawn" : ""}`} viewBox="0 0 100 100" aria-hidden="true">
      <g transform=${`rotate(${slant} 50 50)`} filter="url(#pencil)">
        ${STROKES[kind].map((path) => html`<path d=${path} pathLength="1" />`)}
      </g>
    </svg>`;
}

export const MarkOn = ({ page }) => html`
  <${Mark} kind=${page.status} drawn=${state.drawn.has(page.id)} slant=${parseInt(page.id.slice(0, 4), 16) % 15 - 7} />`;

/** What makes a stroke that of a pencil: its edges are rough. */
export const Pencil = () => html`
  <svg width="0" height="0" style=${{ position: "absolute" }} aria-hidden="true">
    <filter id="pencil" x="-10%" y="-10%" width="120%" height="120%">
      <feTurbulence type="fractalNoise" baseFrequency="0.25" numOctaves="2" seed="5" result="noise" />
      <feDisplacementMap in="SourceGraphic" in2="noise" scale="3" xChannelSelector="R" yChannelSelector="G" />
    </filter>
  </svg>`;

/** What a person can decide about pages. */
export function Decisions({ pages }) {
  const all = (...statuses) => pages.every((page) => statuses.includes(page.status));
  const some = pages.length > 1;
  const attention = pages.some((page) => page.attention);
  const decided = all("accepted", "flagged");
  return html`
    ${decided && html`<button onClick=${() => decide("clear", pages)}>Take back <${Key}>U<//></button>`}
    ${!all("accepted", "ready", "missing") && !decided && html`
      <button onClick=${() => decide("accept", pages)}>Keep as ${some ? "they are" : "it is"} <${Key}>A<//></button>`}
    ${pages.every((page) => page.file) && !all("flagged") && html`
      <button onClick=${() => decide("flag", pages)}>Flag as wrong <${Key}>X<//></button>`}
    <button class=${attention ? "primary" : ""} disabled=${pages.every((page) => underWay(page.id))}
      onClick=${() => capture(pages)}>Capture ${attention ? "" : "again "}in Chrome <${Key}>C<//></button>`;
}

export function Notices() {
  return html`<div class="notices" role="status">${state.notices.map((notice) => html`
    <div key=${notice.id} class=${`notice ${notice.problem ? "problem" : ""}`}>
      <span>${notice.text}</span>
      ${notice.undo && html`<button onClick=${notice.undo}>Undo ${isLast(notice.undo) && html`<${Key}>Z<//>`}</button>`}
      <button class="close" aria-label="Dismiss" onClick=${() => dismiss(notice)}>×</button>
    </div>`)}</div>`;
}

/** Copies a command, unless the browser does not allow that, as at the address of another computer. */
export const Copy = ({ text }) => navigator.clipboard && html`
  <button onClick=${() => navigator.clipboard.writeText(text).then(() => notify("Copied the command"))}>Copy</button>`;

export function Dialog({ title, children }) {
  const ref = useRef();
  useEffect(() => ref.current.showModal(), []);
  const close = () => set({ dialog: null });
  return html`
    <dialog ref=${ref} aria-label=${title} onClose=${close} onClick=${(event) => event.target === ref.current && close()}>
      <div class="dialog">
        <h2>${title}</h2>
        ${children}
      </div>
    </dialog>`;
}
