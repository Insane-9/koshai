/** Recognising "Hey Mira" in what Sarvam wrote down. Pure, so it can be tested. */

// How engines spell it. Mira is also a person's name, so a greeting must stand right before it. "Hey" and "ok" count anywhere, "hi", "hello" and the Bengali and Hindi "ei" only as the first words.
const LATIN = /\b(?:hey|hay|ok|okay)[\s,]+(?:mira|meera|miraa|mirra|meira|myra|mirror)\b(?!['’])[\s,.!]*/i;
const DEVANAGARI = /(?:^|[\s,])(?:हे|हेय|ओके)[\s,]+(?:मीरा|मिरा)(?=$|[\s,.!।])[\s,.!।]*/;

// The same two words in the other scripts Mira works in.
const OTHER_SCRIPTS = /(?:^|[\s,])(?:(?:হে|হেই|ওকে)[\s,]+(?:মীরা|মিরা)|(?:ஹே|ஹேய்|ஓகே)[\s,]+(?:மீரா|மிரா)|(?:హే|హేయ్|ఓకే)[\s,]+(?:మీరా|మిరా)|(?:હે|હેય|ઓકે)[\s,]+(?:મીરા|મિરા)|(?:ಹೇ|ಹೇಯ್|ಓಕೆ)[\s,]+(?:ಮೀರಾ|ಮೀರ|ಮಿರಾ)|(?:ഹേ|ഹേയ്|ഓക്കേ|ഓകെ)[\s,]+(?:മീരാ|മീര|മിറ)|(?:ਹੇ|ਹੇਅ|ਓਕੇ)[\s,]+(?:ਮੀਰਾ|ਮਿਰਾ)|(?:ହେ|ହେଇ|ଓକେ)[\s,]+(?:ମୀରା|ମିରା))(?=$|[\s,.!।])[\s,.!।]*/;

const GREETED = /^\s*(?:(?:hi|hii|hello|helo|hallo|hei|heyy|ey)[\s,]+(?:mira|meera|miraa|mirra|meira|myra)\b(?!['’])|(?:हाय|हाई|हेलो|हैलो|हलो|ए)[\s,]+(?:मीरा|मिरा)(?=$|[\s,.!।])|(?:হাই|হায়|হায়|হ্যালো|হেলো|হেয়|হেয়|এই|এ)[\s,]+(?:মীরা|মিরা)(?=$|[\s,.!।]))[\s,.!।]*/i;

/** The words after the wake phrase ("" when nothing followed), or null when it was not said. */
export function afterWakePhrase(heard: string): string | null {
  const match = LATIN.exec(heard) ?? DEVANAGARI.exec(heard) ?? OTHER_SCRIPTS.exec(heard) ?? GREETED.exec(heard);
  return match ? heard.slice(match.index + match[0].length).trim() : null;
}
