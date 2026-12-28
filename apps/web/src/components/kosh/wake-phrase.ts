/** Recognising "Hey Mira" in what Sarvam wrote down. Pure, so it can be tested. */

// How engines spell it, in every script Mira works in. One sentence can mix them ("Hey मीरा"), so greeting and name are looked up apart.
const words = (list: string) => new Set(list.split(" "));
const NAME = words("mira meera miraa mirra meira myra mirah मीरा मिरा মীরা মিরা மீரா மிரா మీరా మిరా મીરા મિરા ಮೀರಾ ಮೀರ ಮಿರಾ മീരാ മീര മിറ ਮੀਰਾ ਮਿਰਾ ମୀରା ମିରା");
const MISHEARD = words("mirror"); // only right after a plain "hey"
/** Mira is also a person's name, so a greeting must stand right before it. These count anywhere in a sentence. */
const CALL = words("hey hay ok okay हे हेय ओके হে হেই ওকে ஹே ஹேய் ஓகே హే హేయ్ ఓకే હે હેય ઓકે ಹೇ ಹೇಯ್ ಓಕೆ ഹേ ഹേയ് ഓക്കേ ഓകെ ਹੇ ਹੇਅ ਓਕੇ ହେ ହେଇ ଓକେ");
/** These only as the first words: "I said hi Meera" is not a call. */
const GREETING = words("he hi hii hello helo hallo hei heyy ey ae हाय हाई हेलो हैलो हलो ए হাই হায় হায় হ্যালো হেলো হেয় হেয় এই এ");

/** The words after the wake phrase ("" when nothing followed), or null when it was not said. */
export function afterWakePhrase(heard: string): string | null {
  const said = [...heard.matchAll(/[\p{L}\p{M}\p{N}'’]+/gu)].map((m) => ({ word: m[0].toLowerCase(), end: m.index + m[0].length }));
  const rest = (i: number) => heard.slice(said[i]!.end).replace(/^[\s,.!?।-]+/, "").trim();
  for (let i = 1; i < said.length; i += 1) {
    const before = said[i - 1]!.word, word = said[i]!.word;
    if (NAME.has(word) ? CALL.has(before) || (i === 1 && GREETING.has(before)) : MISHEARD.has(word) && CALL.has(before)) return rest(i);
  }
  return said.length === 1 && NAME.has(said[0]!.word) ? "" : null; // her name and nothing else: the "hey" was too soft to hear
}
