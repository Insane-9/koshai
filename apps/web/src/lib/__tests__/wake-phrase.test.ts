import { describe, expect, it } from "vitest";
import { afterWakePhrase } from "../../components/kosh/wake-phrase";

describe("afterWakePhrase", () => {
  it.each([
    ["hey mira", ""], ["Hey Mira, paid 500 for chai", "paid 500 for chai"], ["so then hey Meera what is my balance", "what is my balance"],
    ["ok mira", ""], ["Hi Mira", ""], ["Hello, Mira! who owes me money", "who owes me money"], ["हेलो मीरा", ""], ["हे मीरा", ""], ["हे मीरा मेरा बैलेंस", "मेरा बैलेंस"], ["hey mirror log an expense", "log an expense"],
    // What Chrome really wrote for a clear "Hey Mira, what is my cash balance?"
    ["He Mera what is my cash balance", "what is my cash balance"], ["he mera", ""], ["ke Mira", ""], ["he Mira who owes me money", "who owes me money"],
    ["হে মীরা", ""], ["ஹே மீரா", ""], ["హే మీరా, నా బ్యాలెన్స్", "నా బ్యాలెన్స్"], ["હે મીરા", ""], ["ಹೇ ಮೀರಾ", ""], ["ഹേ മീര", ""], ["ਹੇ ਮੀਰਾ", ""], ["ହେ ମୀରା", ""],
  ])("wakes on %s", (heard, rest) => expect(afterWakePhrase(heard)).toBe(rest));
  it.each(["I said hi Meera", "tell her hello Mira", "Hi Mira's mother", "mira", "paid Mira 500", "hey Miranda called", "yeh paisa he mera", "so he mera friend", "mera balance", "ke mera", "office ke Mira ko bulao", "I paid Meera for my mirror", "hey Mira's laptop", "अरे मीरा सुनो", "hey kosh", "మీరా", "মীরাকে টাকা দিয়েছি"])(
    "ignores %s", (heard) => expect(afterWakePhrase(heard)).toBeNull());
});
