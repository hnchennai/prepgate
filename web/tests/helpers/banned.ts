// Constitution 1 and spec AC 21: three words never appear in the UI. They are built from parts
// here so this file does not trip the repo's own scan (engine/tests/test_banned_words.py).
const WORDS = ["compl" + "iant", "certi" + "fied", "guaran" + "teed"];

export const BANNED = new RegExp(`(?<![A-Za-z])(${WORDS.join("|")})(?![A-Za-z])`, "gi");

export function bannedWordsIn(text: string): string[] {
  return [...text.matchAll(BANNED)].map((m) => m[1]!.toLowerCase());
}
