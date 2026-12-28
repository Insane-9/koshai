"""How Mira sounds: which Bulbul v4 voice speaks, and Hinglish written the way the voice reads it best.

Sarvam's guide says each language should be in its own script. Mira writes Hinglish in English letters, and the voice then
reads some Hindi words as English ones: "use" (उसे) as "use", "maine" as "main". Her lines are fixed templates, so a word
list does the work: free, at once, and the same every time. Sarvam's /transliterate was tried too: 0.7 to 0.9 seconds and
as much money again for every reply, and it still wrote यूज़ for उसे. The measurements are in docs/VOICE.md.
"""

from __future__ import annotations

import re
from typing import Literal

from koshai.modules.capture.languages import LANGUAGES

Voice = Literal["simran", "aparna"]
DEFAULT_VOICE: Voice = "simran"
# Mira is a woman, so the voices here and in languages.py are women's, checked by pitch (docs/VOICE.md). Only Punjabi has a man's:
# Sarvam has no woman's voice for it. These two are for English and Hinglish; the other nine languages have one voice each.
_VOICES: dict[str, dict[str, str]] = {
    "simran": {"en-IN": "simran_en_customer", "hi-IN": "simran_enhi_customer"},
    "aparna": {"en-IN": "aparna_en_companion", "hi-IN": "aparna_hi_customer"},
}

# Hindi words in English letters that are never English words.
_HINDI = dict(pair.split("=") for pair in """
aa=आ aaj=आज aakhri=आख़िरी aamdani=आमदनी aap=आप aapke=आपके aapki=आपकी aapko=आपको aapne=आपने aaya=आया adhoori=अधूरी ab=अब abhi=अभी accha=अच्छा
achha=अच्छा aksar=अक्सर alag=अलग anumati=अनुमति apne=अपने apni=अपनी aur=और baad=बाद baaki=बाकी baar=बार baare=बारे baat=बात
badal=बदल badalna=बदलना badhiya=बढ़िया bata=बता badli=बदली badlun=बदलूँ bahar=बाहर baje=बजे bana=बना banayi=बनाई bataiye=बताइए batao=बताओ
bhej=भेज bheje=भेजे bhi=भी bhool=भूल bhul=भूल bol=बोल boliye=बोलिए bula=बुला bolein=बोलें bolo=बोलो chaar=चार chahein=चाहें chahiye=चाहिए
chahti=चाहती cheez=चीज़ chhod=छोड़ chhodo=छोड़ो chuka=चुका chuki=चुकी chuniye=चुनिए chunne=चुनने daal=डाल daalte=डालते dabaiye=दबाइए
dekhne=देखने dhanyavad=धन्यवाद dijiye=दीजिए dikhenge=दिखेंगे dilana=दिलाना dilane=दिलाने dilaun=दिलाऊँ dilaungi=दिलाऊँगी diya=दिया diye=दिए
dobara=दोबारा dono=दोनों doon=दूँ doosra=दूसरा doosri=दूसरी dusra=दूसरा dun=दूँ dungi=दूँगी ek=एक gaya=गया gayi=गई ghante=घंटे
haan=हाँ hai=है hain=हैं hata=हटा hatana=हटाना har=हर hisaab=हिसाब ho=हो hoga=होगा hoon=हूँ hona=होना hota=होता hote=होते hua=हुआ hui=हुई
inmein=इनमें iska=इसका iske=इसके iski=इसकी isko=इसको isliye=इसलिए isme=इसमें ismein=इसमें jaankari=जानकारी jab=जब jaise=जैसे jawab=जवाब
jayegi=जाएगी ji=जी jo=जो jodna=जोड़ना juda=जुड़ा ka=का kaam=काम kaat=काट kab=कब kaha=कहा kahan=कहाँ kahiye=कहिए kaise=कैसे kal=कल
kar=कर karega=करेगा karein=करें karke=करके karna=करना karne=करने karo=करो karte=करते karti=करती karun=करूँ karwaiye=करवाइए katta=कटता
kaun=कौन kaunsa=कौन-सा kaunse=कौन-से kaunsi=कौन-सी ke=के kharcha=ख़र्चा kharche=ख़र्चे khol=खोल kholkar=खोलकर khud=ख़ुद khuli=खुली
khushi=ख़ुशी ki=की kijiye=कीजिए kis=किस kisi=किसी kiske=किसके kisko=किसको kitna=कितना kitne=कितने kitni=कितनी kiya=किया ko=को koi=कोई
kripya=कृपया kuch=कुछ kya=क्या kyu=क्यों kyun=क्यों lagega=लगेगा lagta=लगता lega=लेगा lijiye=लीजिए likh=लिख likha=लिखा likhun=लिखूँ
liya=लिया liye=लिए lungi=लूँगी maan=मान madad=मदद mahine=महीने maine=मैंने maloom=मालूम mein=में mera=मेरा mere=मेरे meri=मेरी
mila=मिला mujhe=मुझे mujhse=मुझसे mumkin=मुमकिन naam=नाम nahi=नहीं nahin=नहीं nakad=नकद namaste=नमस्ते neeche=नीचे nhi=नहीं nikla=निकला
paas=पास padh=पढ़ paisa=पैसा paise=पैसे pata=पता paya=पाया pehla=पहला pehle=पहले pehli=पहली phir=फिर poochhiye=पूछिए poora=पूरा
poori=पूरी rahegi=रहेगी rahenge=रहेंगे rahi=रही rahe=रहे rakam=रकम rakh=रख rakha=रखा rakhun=रखूँ rehne=रहने saal=साल sab=सब sabhi=सभी
sahi=सही sakta=सकता sakte=सकते sakti=सकती samay=समय samajh=समझ samajhna=समझना sawaal=सवाल sawaalon=सवालों se=से shaam=शाम shamil=शामिल shukriya=शुक्रिया
sirf=सिर्फ़ subah=सुबह sunaungi=सुनाऊँगी tak=तक tarah=तरह tarikh=तारीख teesra=तीसरा tha=था theek=ठीक thi=थी thik=ठीक tum=तुम ulti=उलटी
unka=उनका unke=उनके unki=उनकी unko=उनको usko=उसको uska=उसका uske=उसके uski=उसकी usmein=उसमें vaapas=वापस wahan=वहाँ wajah=वजह wala=वाला
wali=वाली woh=वो wo=वो yaad=याद yaani=यानी yahan=यहाँ yahi=यही yahin=यहीं ye=ये yeh=यह zaroor=ज़रूर zaroorat=ज़रूरत
""".split())
# Also English words, or names. Only inside a sentence that is Hindi anyway, and never with a capital in the middle of it.
_EITHER = {"ban": "बन", "band": "बंद", "bas": "बस", "de": "दे", "di": "दी", "din": "दिन", "do": "दो", "galat": "ग़लत", "galti": "ग़लती", "hi": "ही", "hue": "हुए", "in": "इन", "is": "इस",
           "ise": "इसे", "ja": "जा", "jod": "जोड़", "le": "ले", "main": "मैं", "mil": "मिल", "na": "ना", "par": "पर", "tab": "तब", "the": "थे", "to": "तो",
           "us": "उस", "use": "उसे", "ya": "या"}
_WORD = re.compile(r"[A-Za-z']+")
_SENTENCE = re.compile(r"(?<=[.!?।])\s+")


def _hindi(sentence: str) -> str:
    said = [w.lower() for w in _WORD.findall(sentence)]
    sure = sum(w in _HINDI for w in said)
    if not sure or sure + sum(w in _EITHER for w in said) < len(said) * 0.3:
        return sentence     # an English answer inside a Hinglish chat, or a name that looks like a word
    first = _WORD.search(sentence)

    def one(m: re.Match[str]) -> str:
        word = m[0].lower()
        if word in _HINDI:
            return _HINDI[word]
        starts = first is not None and m.start() == first.start()
        return _EITHER.get(word, m[0]) if m[0] == word or starts else m[0]
    return re.sub(r"(?<=[\u0900-\u097F])\.(?=\s|$)", "।", _WORD.sub(one, sentence))


def for_voice(text: str, language: str) -> str:
    """The same words, with the Hindi ones in Hindi letters."""
    return " ".join(_hindi(s) for s in _SENTENCE.split(text)) if language == "hi-IN" else text


def voice_for(language: str, choice: str = DEFAULT_VOICE) -> str | None:
    if language in LANGUAGES:
        return LANGUAGES[language].voice
    return _VOICES.get(choice, _VOICES[DEFAULT_VOICE]).get(language)
