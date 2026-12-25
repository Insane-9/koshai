"""An entry read back in nine languages, from fixed words.

A translator once turned "Paid ₹5,000 to Ramesh" into "Ramesh will give you ₹5,000": every figure right, the money going
the wrong way. So the sentence a person says yes to is never translated. It is a short list of labels and the entry's own values.
"""

from __future__ import annotations

from koshai.core.money import format_inr
from koshai.modules.capture.journal import NotReady, split_tax
from koshai.modules.capture.nlu.intent import CaptureIntent

_KEYS = ("expense", "income", "bill", "invoice", "claim", "transfer", "to", "from", "account", "from_account", "to_account", "category", "date",
         "included", "extra", "ask")


def _words(*values: str) -> dict[str, str]:
    return dict(zip(_KEYS, values, strict=True))


WORDS = {
    "bn-IN": _words("আপনি দিয়েছেন", "আপনি পেয়েছেন", "বিল (আপনাকে দিতে হবে)", "ইনভয়েস (আপনি পাবেন)", "খরচের দাবি", "ট্রান্সফার", "কাকে", "কার কাছ থেকে",
                    "অ্যাকাউন্ট", "কোন অ্যাকাউন্ট থেকে", "কোন অ্যাকাউন্টে", "কীসের জন্য", "তারিখ", "এর মধ্যে আছে", "আলাদা, মোট", "সেভ করব?"),
    "ta-IN": _words("நீங்கள் கொடுத்தது", "உங்களுக்கு வந்தது", "பில் (நீங்கள் கொடுக்க வேண்டும்)", "இன்வாய்ஸ் (உங்களுக்கு வர வேண்டும்)", "செலவு கோரிக்கை", "பணப் பரிமாற்றம்",
                    "யாருக்கு", "யாரிடமிருந்து", "கணக்கு", "எந்தக் கணக்கிலிருந்து", "எந்தக் கணக்குக்கு", "எதற்காக", "தேதி", "இதில் அடங்கும்", "தனி, மொத்தம்", "சேமிக்கட்டுமா?"),
    "te-IN": _words("మీరు ఇచ్చింది", "మీకు వచ్చింది", "బిల్లు (మీరు చెల్లించాలి)", "ఇన్‌వాయిస్ (మీకు రావాలి)", "ఖర్చు క్లెయిమ్", "బదిలీ", "ఎవరికి", "ఎవరి నుండి",
                    "ఖాతా", "ఏ ఖాతా నుండి", "ఏ ఖాతాకు", "దేని కోసం", "తేదీ", "ఇందులో ఉంది", "అదనం, మొత్తం", "సేవ్ చేయనా?"),
    "mr-IN": _words("तुम्ही दिले", "तुम्हाला मिळाले", "बिल (तुम्हाला द्यायचे आहे)", "इनव्हॉइस (तुम्हाला मिळायचे आहे)", "खर्चाचा दावा", "ट्रान्सफर", "कोणाला", "कोणाकडून",
                    "खाते", "कोणत्या खात्यातून", "कोणत्या खात्यात", "कशासाठी", "तारीख", "यात समाविष्ट", "वेगळे, एकूण", "सेव्ह करू का?"),
    "gu-IN": _words("તમે આપ્યા", "તમને મળ્યા", "બિલ (તમારે આપવાનું છે)", "ઇન્વોઇસ (તમને મળવાનું છે)", "ખર્ચનો દાવો", "ટ્રાન્સફર", "કોને", "કોની પાસેથી",
                    "ખાતું", "કયા ખાતામાંથી", "કયા ખાતામાં", "શેના માટે", "તારીખ", "આમાં સામેલ", "અલગ, કુલ", "સેવ કરું?"),
    "kn-IN": _words("ನೀವು ಕೊಟ್ಟದ್ದು", "ನಿಮಗೆ ಬಂದದ್ದು", "ಬಿಲ್ (ನೀವು ಕೊಡಬೇಕು)", "ಇನ್‌ವಾಯ್ಸ್ (ನಿಮಗೆ ಬರಬೇಕು)", "ಖರ್ಚಿನ ಕ್ಲೈಮ್", "ವರ್ಗಾವಣೆ", "ಯಾರಿಗೆ", "ಯಾರಿಂದ",
                    "ಖಾತೆ", "ಯಾವ ಖಾತೆಯಿಂದ", "ಯಾವ ಖಾತೆಗೆ", "ಯಾವುದಕ್ಕಾಗಿ", "ದಿನಾಂಕ", "ಇದರಲ್ಲಿ ಸೇರಿದೆ", "ಪ್ರತ್ಯೇಕ, ಒಟ್ಟು", "ಸೇವ್ ಮಾಡಲೇ?"),
    "ml-IN": _words("നിങ്ങൾ കൊടുത്തത്", "നിങ്ങൾക്ക് കിട്ടിയത്", "ബിൽ (നിങ്ങൾ കൊടുക്കണം)", "ഇൻവോയ്സ് (നിങ്ങൾക്ക് കിട്ടണം)", "ചെലവ് ക്ലെയിം", "ട്രാൻസ്ഫർ", "ആർക്ക്", "ആരിൽ നിന്ന്",
                    "അക്കൗണ്ട്", "ഏത് അക്കൗണ്ടിൽ നിന്ന്", "ഏത് അക്കൗണ്ടിലേക്ക്", "എന്തിന്", "തീയതി", "ഇതിൽ ഉൾപ്പെടുന്നു", "പുറമെ, ആകെ", "സേവ് ചെയ്യട്ടെ?"),
    "pa-IN": _words("ਤੁਸੀਂ ਦਿੱਤੇ", "ਤੁਹਾਨੂੰ ਮਿਲੇ", "ਬਿੱਲ (ਤੁਸੀਂ ਦੇਣਾ ਹੈ)", "ਇਨਵੌਇਸ (ਤੁਹਾਨੂੰ ਮਿਲਣਾ ਹੈ)", "ਖਰਚੇ ਦਾ ਕਲੇਮ", "ਟ੍ਰਾਂਸਫਰ", "ਕਿਸ ਨੂੰ", "ਕਿਸ ਤੋਂ",
                    "ਖਾਤਾ", "ਕਿਸ ਖਾਤੇ ਤੋਂ", "ਕਿਸ ਖਾਤੇ ਵਿੱਚ", "ਕਿਸ ਲਈ", "ਤਾਰੀਖ", "ਇਸ ਵਿੱਚ ਸ਼ਾਮਲ", "ਵੱਖਰਾ, ਕੁੱਲ", "ਸੇਵ ਕਰਾਂ?"),
    "od-IN": _words("ଆପଣ ଦେଇଛନ୍ତି", "ଆପଣ ପାଇଛନ୍ତି", "ବିଲ୍ (ଆପଣଙ୍କୁ ଦେବାକୁ ହେବ)", "ଇନଭଏସ୍ (ଆପଣ ପାଇବେ)", "ଖର୍ଚ୍ଚ ଦାବି", "ଟ୍ରାନ୍ସଫର", "କାହାକୁ", "କାହାଠାରୁ",
                    "ଖାତା", "କେଉଁ ଖାତାରୁ", "କେଉଁ ଖାତାକୁ", "କେଉଁଥିପାଇଁ", "ତାରିଖ", "ଏଥିରେ ସାମିଲ", "ଅଲଗା, ମୋଟ", "ସେଭ କରିବି କି?"),
}


def build(intent: CaptureIntent, language: str) -> str | None:
    """"You paid: ₹5,000. To: Ramesh. Account: HDFC Bank. … Save it?" None for something that is not a money entry."""
    w = WORDS.get(language)
    if w is None or intent.kind not in w or intent.amount_minor is None:
        return None

    def money(minor: int) -> str:
        return format_inr(minor, paise=minor % 100 != 0)

    parts = [(w[intent.kind], money(intent.amount_minor))]
    if intent.counterparty:
        parts.append((w["from" if intent.kind in ("income", "bill") else "to"], intent.counterparty))
    if intent.kind == "transfer":
        parts += [(w[key], a.name) for key, a in (("from_account", intent.payment_account), ("to_account", intent.transfer_to_account)) if a]
    elif intent.payment_account:
        parts.append((w["account"], intent.payment_account.name))
    if intent.category_account:
        parts.append((w["category"], intent.category_account.name))
    if intent.entry_date:
        parts.append((w["date"], f"{intent.entry_date:%d-%m-%Y}"))
    if intent.tax is not None and intent.tax.treatment != "none":
        try:
            split = split_tax(intent.amount_minor, intent.tax)
        except NotReady:
            split = None
        if split is not None and split.tax_minor:
            rate = f" {intent.tax.rate_bps / 100:g}%" if intent.tax.rate_bps is not None else ""
            more = w["included"] if intent.tax.treatment == "inclusive" else f"{w['extra']} {money(split.gross_minor)}"
            parts.append((f"GST{rate}", f"{money(split.tax_minor)} ({more})"))
    stop = "। " if language in ("bn-IN", "pa-IN", "od-IN") else ". "
    return stop.join([*(f"{label}: {value.rstrip('.')}" for label, value in parts), w["ask"]])
