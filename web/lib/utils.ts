import { clsx, type ClassValue } from "clsx";
import { extendTailwindMerge } from "tailwind-merge";

// The design's text sizes (app/globals.css, --text-*). Without this, tailwind-merge reads
// text-caption as a colour and drops text-white or text-ink beside it.
const DESIGN_TEXT_SIZES = ["caption", "body", "mono", "lead", "section", "title"];

const twMerge = extendTailwindMerge({
  extend: { classGroups: { "font-size": [{ text: DESIGN_TEXT_SIZES }] } },
});

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}
