/** Recognising "Hey Mira" in what Sarvam wrote down. Pure, so it can be tested. */

// How engines spell it. Mira is also a person's name, so only "hey" and "ok" count: "hi Meera" to a colleague must not open the mic.
const LATIN = /\b(?:hey|hay|ok|okay)[\s,]+(?:mira|meera|miraa|mirra|meira|myra|mirror)\b(?!['’])[\s,.!]*/i;
const DEVANAGARI = /(?:^|[\s,])(?:हे|हेय|ओके)[\s,]+(?:मीरा|मिरा)(?=$|[\s,.!।])[\s,.!।]*/;

// Speech engines often write "Hey Mira" as "He Mera" or "ke Mira". "Mera" is also Hindi for "my", so those spellings only count as the first words heard.
const MISHEARD = /^\s*(?:(?:(?:hey|he|hay)[\s,]+(?:mera|mira|meera)|ke[\s,]+(?:mira|meera))\b(?!['’])|(?:हे|हेय)[\s,]+मेरा(?=$|[\s,.!।]))[\s,.!।]*/i;

/** The words after the wake phrase ("" when nothing followed), or null when it was not said. */
export function afterWakePhrase(heard: string): string | null {
  const match = LATIN.exec(heard) ?? DEVANAGARI.exec(heard) ?? MISHEARD.exec(heard);
  return match ? heard.slice(match.index + match[0].length).trim() : null;
}
