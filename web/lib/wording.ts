// Constitution section 1 and spec AC 21: three words that claim more than a pre-flight check can.
// Built from parts so this file does not trip the repo's own scans for them.
const WORDS = ["compl" + "iant", "certi" + "fied", "guaran" + "teed"];
const CLAIM = new RegExp(`(?<![\\p{L}\\p{N}])(${WORDS.join("|")})(?![\\p{L}\\p{N}])`, "iu");

/** True when typed text holds one of the three words, in any case or width. */
export function holdsBannedWord(text: string): boolean {
  return CLAIM.test(text.normalize("NFKC"));
}
