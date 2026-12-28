import { describe, expect, it } from "vitest";
import { afterWakePhrase } from "../../components/kosh/wake-phrase";

describe("afterWakePhrase", () => {
  it.each([
    ["hey mira", ""], ["Hey Mira, paid 500 for chai", "paid 500 for chai"], ["so then hey Meera what is my balance", "what is my balance"],
    ["ok mira", ""], ["Hi Mira", ""], ["Hello, Mira! who owes me money", "who owes me money"], ["हेलो मीरा", ""], ["हे मीरा", ""], ["हे मीरा मेरा बैलेंस", "मेरा बैलेंस"], ["hey mirror log an expense", "log an expense"],
    // What Sarvam wrote for eleven real greetings, near and far.
    ["हे मीरा।", ""], ["Hey Meera.", ""], ["Hello Meera.", ""], ["Hi Meera, who owes me money?", "who owes me money?"],
    // One clear greeting came back as "HE Meera.", scripts get mixed, and a soft "hey" leaves only the name.
    ["HE Meera.", ""], ["Hey मीरा", ""], ["हे Mira, 500 diye", "500 diye"], ["Hello मीरा।", ""], ["Hey-Mira", ""], ["Meera.", ""], ["मीरा", ""],
    ["हे मीरा, रमेश को 5000 दिए।", "रमेश को 5000 दिए।"],
    ["হে মীরা", ""], ["এই মীরা", ""], ["হাই মিরা, আমার ব্যালেন্স কত", "আমার ব্যালেন্স কত"], ["হ্যালো মীরা।", ""], ["ए मीरा", ""], ["ஹே மீரா", ""], ["హే మీరా, నా బ్యాలెన్స్", "నా బ్యాలెన్స్"], ["હે મીરા", ""], ["ಹೇ ಮೀರಾ", ""], ["ഹേ മീര", ""], ["ਹੇ ਮੀਰਾ", ""], ["ହେ ମୀରା", ""],
  ])("wakes on %s", (heard, rest) => expect(afterWakePhrase(heard)).toBe(rest));
  it.each(["", "Meera kal aayegi", "usne kaha he Meera", "he mera", "He Mera kaam", "ke Mira", "हे मेरा", "Shelingebum", "मेरी माँ आ रही है।", "I said hi Meera", "tell her hello Mira", "Hi Mira's mother", "paid Mira 500", "hey Miranda called", "yeh paisa he mera", "so he mera friend", "mera balance", "ke mera", "office ke Mira ko bulao", "I paid Meera for my mirror", "hey Mira's laptop", "अरे मीरा सुनो", "hey kosh", "আমি এই মীরা কে চিনি", "এই মীরাকে দাও", "মীরাকে টাকা দিয়েছি"])(
    "ignores %s", (heard) => expect(afterWakePhrase(heard)).toBeNull());
});
