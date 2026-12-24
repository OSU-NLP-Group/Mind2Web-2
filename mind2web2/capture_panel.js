/* The panel in a tab that waits for the person: why it waits, and what they can do.  `actions` are [name, label, main].
   Returns the name of the action that they have clicked, or null.  The page's own scripts cannot look into the panel or
   click it, and the panel is taken out of the page before anything is done with that. */
({ page, message, hint, actions }) => {
  const make = (name, text = "") =>
    Object.assign(document.createElementNS("http://www.w3.org/1999/xhtml", name), { textContent: text });

  if (!globalThis.panel) {
    const host = make("div");
    // The styles of the page must not reach the panel, and it is above everything that the page shows
    host.style.cssText = "all: initial !important; position: fixed !important; inset: auto auto 20px 20px !important";
    host.popover = "manual";
    const root = host.attachShadow({ mode: "closed" });
    const sheet = new CSSStyleSheet(); // which a Content Security Policy admits, unlike a style element
    sheet.replaceSync(`
      section { box-sizing: border-box; width: min(358px, 100vw - 40px); padding: 16px 18px 18px; border-radius: 4px;
        background: #2443de; color: #fff; font: 14px/1.45 system-ui, sans-serif; cursor: move; user-select: none;
        box-shadow: 0 0 0 1px #ffffff59, 0 12px 36px #00000073; }
      p, h1 { margin: 0; }
      .page { margin-bottom: 9px; font-size: 12px; color: #d3daff; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
      h1 { margin-bottom: 5px; font-size: 17px; font-weight: 650; line-height: 1.3; text-wrap: pretty; overflow-wrap: anywhere; }
      div { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 14px; }
      button { padding: 7px 13px; border: 1px solid #ffffff8c; border-radius: 3px; background: none; color: inherit;
        font: inherit; font-weight: 600; cursor: pointer; }
      button:hover { background: #ffffff24; }
      button.main { border-color: #fff; background: #fff; color: #14171a; }
      button.main:hover { background: #e2e7ff; }
      button:focus-visible { outline: 2px solid #fff; outline-offset: 2px; }
      button:disabled { opacity: 0.55; cursor: default; }`);
    root.adoptedStyleSheets = [sheet];
    const box = make("section");
    box.setAttribute("aria-label", "Mind2Web 2");
    root.append(box);
    box.onpointerdown = (event) => { // it may cover something that the person needs, so they can move it
      if (event.target.closest("button")) return;
      const { left, top } = host.getBoundingClientRect();
      const [x, y] = [event.clientX - left, event.clientY - top];
      box.setPointerCapture(event.pointerId);
      box.onpointermove = (move) =>
        host.style.setProperty("inset", `${move.clientY - y}px auto auto ${move.clientX - x}px`, "important");
      box.onpointerup = box.onpointercancel = () => { box.onpointermove = null; };
    };
    globalThis.panel = { host, box, shown: "", clicked: null };
  }

  const { panel } = globalThis;
  if (panel.clicked) return panel.clicked;
  const shown = JSON.stringify([page, message, hint, actions]);
  if (panel.shown !== shown) {
    panel.shown = shown;
    const buttons = actions.map(([name, label, main]) => {
      const button = make("button", label);
      button.className = main ? "main" : "";
      button.onclick = (event) => {
        if (!event.isTrusted) return; // a click by the page's script
        panel.clicked = name;
        for (const each of buttons) each.disabled = true;
      };
      return button;
    });
    const row = make("div");
    row.append(...buttons);
    const cited = Object.assign(make("p", page), { className: "page" });
    panel.box.replaceChildren(cited, make("h1", message), make("p", hint), row);
  }
  // Nothing outside a dialog of the page can be clicked while that is open
  const parent = document.querySelector("dialog:modal") ?? document.documentElement;
  if (panel.host.parentNode !== parent) {
    parent.append(panel.host);
    panel.host.showPopover();
  }
  return null;
}
