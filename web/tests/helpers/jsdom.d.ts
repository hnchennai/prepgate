// jsdom is installed (Vitest's jsdom environment uses it) but its types are not. The built
// landing test (slice-4b-landing.test.ts) builds a DOM itself; this types the part it uses.
declare module "jsdom" {
  export class VirtualConsole {}
  export interface JSDOMOptions {
    url?: string;
    pretendToBeVisual?: boolean;
    runScripts?: "dangerously" | "outside-only";
    virtualConsole?: VirtualConsole;
  }
  export class JSDOM {
    constructor(html?: string, options?: JSDOMOptions);
    readonly window: Window & typeof globalThis;
  }
}
