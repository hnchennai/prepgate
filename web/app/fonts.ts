import localFont from "next/font/local";

// Inter 4.1 and IBM Plex Mono 2.5.0, both SIL OFL 1.1, the same files as the evidence pack
// (engine/src/prepgate_engine/pack/fonts/SOURCES.txt). Inter Medium (500) is from the same
// Inter 4.1 release (spec D48) and is used by the web app only.
export const inter = localFont({
  src: [
    { path: "./fonts/Inter-Regular.ttf", weight: "400", style: "normal" },
    { path: "./fonts/Inter-Medium.ttf", weight: "500", style: "normal" },
    { path: "./fonts/Inter-SemiBold.ttf", weight: "600", style: "normal" },
  ],
  variable: "--font-inter",
  display: "swap",
});

export const plexMono = localFont({
  src: [{ path: "./fonts/IBMPlexMono-Regular.ttf", weight: "400 500", style: "normal" }],
  variable: "--font-plex-mono",
  display: "swap",
});
