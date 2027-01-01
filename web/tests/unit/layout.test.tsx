import { isValidElement, type ReactNode } from "react";
import { expect, it, vi } from "vitest";

// The page's frame. PageFocus draws nothing, so no page shows that it is there: this reads the frame.
vi.mock("@/app/fonts", () => ({ inter: { variable: "a" }, plexMono: { variable: "b" } }));
vi.mock("@/components/shell/engine-status", () => ({ EngineStatusLine: () => null, EngineStatusPlaceholder: () => null }));
vi.mock("@/app/globals.css", () => ({}));

import RootLayout from "@/app/layout";
import { PageFocus } from "@/components/shell/page-focus";

function* parts(node: ReactNode): Generator<unknown> {
  if (Array.isArray(node)) for (const one of node as ReactNode[]) yield* parts(one);
  if (!isValidElement<{ children?: ReactNode }>(node)) return;
  yield node.type;
  yield* parts(node.props.children);
}

it("every page has PageFocus once, in the frame that stays when the page changes", () => {
  expect([...parts(RootLayout({ children: null }))].filter((type) => type === PageFocus)).toHaveLength(1);
});
