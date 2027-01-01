// The checks page row a link landed on (fix round 1 item 8). A client navigation does not set
// `:target`, so the page marks the row itself: `data-landed`, the row opened, and focus moved to
// it. Pure over a small document shape, so it is tested without a browser.

export interface RowElement {
  id: string;
  open?: boolean;
  getAttribute(name: string): string | null;
  setAttribute(name: string, value: string): void;
  removeAttribute(name: string): void;
  focus(options?: { preventScroll?: boolean }): void;
}

export interface RowDocument {
  getElementById(id: string): RowElement | null;
  querySelectorAll(selector: string): Iterable<RowElement>;
}

/** Marks the row the hash names, and unmarks any other. Returns the landed row's id, or null. */
export function landOn(doc: RowDocument, hash: string): string | null {
  let id: string | null = null;
  try {
    id = decodeURIComponent(hash.replace(/^#/, "")) || null;
  } catch {
    id = null;
  }
  const row = id === null ? null : doc.getElementById(id);
  const landed = row !== null && row.getAttribute("data-testid") === "check-row" ? row : null;
  for (const other of doc.querySelectorAll("[data-landed]")) if (other !== landed) other.removeAttribute("data-landed");
  if (landed === null) return null;
  landed.setAttribute("data-landed", "true");
  landed.open = true;
  landed.setAttribute("tabindex", "-1");
  landed.focus();
  return landed.id;
}
