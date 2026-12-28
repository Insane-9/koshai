# Mira's voice: what we tried with Bulbul v4 Flash

Tested on 28 December 2026 with the real Sarvam service, for about ₹20 of credits. Sentences are ones Mira says; names and amounts are invented.

## What was wrong

KoshAI already used Sarvam's latest voice model, `bulbul:v4-flash`, but not well. Two mistakes were ours:

1. **No voice was named** for English and Hinglish, so Sarvam used its default, `shubh_enhi_ads`: a man's voice for adverts. Mira talks as a woman ("kar sakti hoon").
2. **Hinglish was sent in English letters.** Sarvam's guide says to write each language in its own script. The voice read some Hindi words as English ones.

## Before and after

| | Before | After |
|---|---|---|
| Voice | `shubh_enhi_ads`, about 95 Hz: a man | `simran_enhi_customer` and `simran_en_customer`, about 210 Hz: a woman |
| Hinglish clips with a wrong word | **7 of 15** | **0 of 15** |
| "use kholkar" (open it) | heard as the English word "use" | उसे खोलकर, right every time |
| "Maine doosri entry" (I … a second entry) | heard as "Main" | मैंने, right every time |
| Wait for the sound, middle of 8 sentences | 0.9 s | 0.8 s |
| Price | ₹2 per 1,000 characters | the same |

Listen: "main use badal nahi sakti", [before](voice/1-before.mp3) and [after](voice/1-after.mp3) · "Maine doosri entry nahi banayi", [before](voice/2-before.mp3) and
[after](voice/2-after.mp3) · an expense read back, [Bulbul v3](voice/3-bulbul-v3.mp3), [before](voice/3-before.mp3) and [after](voice/3-after.mp3).

## Bulbul v3 against v4 Flash

The first two rows are eight sentences sent the same way; the third is the five-sentence test below.

| | v3 | v4 Flash |
|---|---|---|
| Wait for the sound, middle value | 1.4 s | 0.8 to 0.9 s |
| Price per 1,000 characters | ₹3 | ₹2 |
| Hinglish in English letters, clips with a wrong word | 1 of 5 | 7 of 15 |
| Amounts such as ₹1,42,267 | right | right |
| Years | "2027" was heard as "2011" once in 4 | right in all 9 |

So v4 Flash is faster and cheaper, but **more sensitive to script** than v3. In Hindi letters it made no mistake.

## Three ways to fix the script

| Way | Clips with a wrong word | Extra wait | Extra cost |
|---|---|---|---|
| Nothing | 7 of 15 | none | none |
| Sarvam's `/transliterate` before each reply | 4 of 15: it wrote "use" as यूज़ | 0.7 to 0.9 s | about as much as the speech |
| **A word list in KoshAI** (`modules/capture/speech.py`), chosen | **0 of 15** | none | none |

The list works because Mira's Hinglish lines are fixed templates. A test fails if a new line uses a Hindi word that is not on it. English words, names and amounts are left alone.
An answer written freely by a model can still hold a Hindi word that is not on the list; that word stays in English letters.

## Mira is a woman, wherever Sarvam has a voice for it

We measured the pitch of the voice for each language. English and Hinglish had a man's voice and Malayalam an unclear one, so those are changed:

| Language | Before | Now |
|---|---|---|
| English | Shubh, 95 Hz (about) | Simran, 240 Hz |
| Hinglish | Shubh, 95 Hz (about) | Simran, 202 Hz |
| Punjabi | Harpreet, 130 Hz: a man | the same: there is no woman's voice |
| Malayalam | Nimisha, 149 to 161 Hz: unclear | Anagha, 214 Hz |
| Bengali, Tamil, Telugu | Roopa 225, Nila 253, Bindu 214 | the same |
| Marathi, Gujarati | Ishita 219, Pooja 272 | the same |
| Kannada, Odia | Sahana 237, Ipsita 216 | the same |

All the Punjabi voices of v4 Flash measured as men (112 to 145 Hz). We kept Harpreet, a voice made for Punjabi. A woman's Hindi
voice also read four Punjabi lines without a wrong word, so that remains possible.

**Voice settings > Mira's voice** offers Simran (the usual one) or Aparna, for English and Hinglish. Aparna also read all 10 of her clips right. The models that write her words are told she is
a woman too, so she says "main kar sakti hoon". Calls from a payment link use Aparna, chosen in Sarvam's Voice Agents.

## What we would ask Sarvam to fix

1. **Romanised Hindi.** Most people type Hinglish in English letters. "use", "main" and "maine" are everyday words, and v3 read them better.
2. **`/transliterate` and context.** In "main use badal nahi sakti. Use reject karwaiye" it got the first "use" right and the second wrong.
3. **A Punjabi woman's voice.** v4 Flash has none that measures as one.
4. **The default voice.** An advert voice is a surprise in an assistant. A neutral one, or a required `speaker`, would show the choice to developers.

Next for us: Sarvam's streaming endpoint gave the first sound after 0.17 to 0.26 s, where the whole clip takes 0.6 to 0.7 s. KoshAI still waits for the whole clip.

## How it was measured, and its limits

Each sentence was spoken by Bulbul, written down again by Saaras v4, and compared with the right words, ignoring spelling variants such as रखूं and रखूँ. A wrong word can therefore
be a hearing mistake by Saaras, though the same words failed again and again. The Hinglish test is five sentences, chosen because they hold words that are easy to misread, three times each (once for v3).
Waiting times are from one computer in India on one afternoon. This measures whether words are right, not whether the voice is pleasant: that needs people's ears.
