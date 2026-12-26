/** What a customer reads on the payment page, in the language they choose. `{x}` is filled in by the page. */
export const TALK_LANGUAGES = [
  ["en-IN", "English"], ["hi-IN", "हिन्दी"], ["bn-IN", "বাংলা"], ["ta-IN", "தமிழ்"], ["te-IN", "తెలుగు"], ["mr-IN", "मराठी"],
  ["gu-IN", "ગુજરાતી"], ["kn-IN", "ಕನ್ನಡ"], ["ml-IN", "മലയാളം"], ["pa-IN", "ਪੰਜਾਬੀ"], ["od-IN", "ଓଡ଼ିଆ"],
] as const;
export type TalkLanguage = (typeof TALK_LANGUAGES)[number][0];

const en = {
  when: "When can you pay?", due: "Due", talk: "Talk to Mira", ai: "Mira is an AI assistant. The call is up to 3 minutes and is free for you.",
  end: "End call", connecting: "Connecting", listening: "Mira is listening", speaking: "Mira is speaking", or: "or choose a day",
  day: "Day", amount: "Amount", confirm: "Yes, I will pay {amount} on {day}", heard: "Mira heard this day. Is it right?",
  paid: "I have already paid", question: "I have a question", write: "Write your question", send: "Send", stop: "Do not contact me again",
  thanks: "Thank you", told: "{seller} has been told.", back: "Back", micOff: "The microphone is not available. Please choose a day below.",
  noCall: "Mira could not pick up. Please choose a day below.", settled: "This invoice is already paid. Nothing is due.",
};
export type TalkWords = typeof en;

export const WORDS: Record<TalkLanguage, TalkWords> = {
  "en-IN": en,
  "hi-IN": {
    when: "आप कब भुगतान कर सकते हैं?", due: "देय तारीख", talk: "मीरा से बात करें", ai: "मीरा एक AI सहायक है। कॉल 3 मिनट तक की है और आपके लिए मुफ़्त है।",
    end: "कॉल खत्म करें", connecting: "जोड़ा जा रहा है", listening: "मीरा सुन रही है", speaking: "मीरा बोल रही है", or: "या एक दिन चुनें",
    day: "दिन", amount: "रकम", confirm: "हाँ, {day} को {amount} दे दूँगा/दूँगी", heard: "मीरा ने यह दिन सुना। क्या यह सही है?",
    paid: "भुगतान हो चुका है", question: "मेरा एक सवाल है", write: "अपना सवाल लिखें", send: "भेजें", stop: "मुझसे दोबारा संपर्क न करें",
    thanks: "धन्यवाद", told: "{seller} को बता दिया गया है।", back: "वापस", micOff: "माइक्रोफ़ोन उपलब्ध नहीं है। नीचे एक दिन चुनें।",
    noCall: "मीरा कॉल नहीं उठा सकी। नीचे एक दिन चुनें।", settled: "इस बिल का भुगतान हो चुका है। कुछ बाकी नहीं है।",
  },
  "bn-IN": {
    when: "আপনি কবে টাকা দিতে পারবেন?", due: "শেষ তারিখ", talk: "মীরার সঙ্গে কথা বলুন", ai: "মীরা একজন AI সহকারী। কল ৩ মিনিট পর্যন্ত, আপনার জন্য বিনামূল্যে।",
    end: "কল শেষ করুন", connecting: "সংযোগ হচ্ছে", listening: "মীরা শুনছে", speaking: "মীরা বলছে", or: "অথবা একটি দিন বেছে নিন",
    day: "দিন", amount: "টাকার পরিমাণ", confirm: "হ্যাঁ, {day} তারিখে {amount} দেব", heard: "মীরা এই দিনটি শুনেছে। ঠিক আছে?",
    paid: "আমি টাকা দিয়ে দিয়েছি", question: "আমার একটি প্রশ্ন আছে", write: "আপনার প্রশ্ন লিখুন", send: "পাঠান", stop: "আমার সঙ্গে আর যোগাযোগ করবেন না",
    thanks: "ধন্যবাদ", told: "{seller}-কে জানানো হয়েছে।", back: "ফিরে যান", micOff: "মাইক্রোফোন পাওয়া যাচ্ছে না। নিচে একটি দিন বেছে নিন।",
    noCall: "মীরা কল ধরতে পারেনি। নিচে একটি দিন বেছে নিন।", settled: "এই বিলের টাকা দেওয়া হয়ে গেছে। কিছু বাকি নেই।",
  },
  "ta-IN": {
    when: "நீங்கள் எப்போது பணம் செலுத்த முடியும்?", due: "கடைசி தேதி", talk: "மீராவிடம் பேசுங்கள்", ai: "மீரா ஒரு AI உதவியாளர். அழைப்பு 3 நிமிடம் வரை, உங்களுக்கு இலவசம்.",
    end: "அழைப்பை முடிக்கவும்", connecting: "இணைக்கப்படுகிறது", listening: "மீரா கேட்கிறார்", speaking: "மீரா பேசுகிறார்", or: "அல்லது ஒரு நாளைத் தேர்ந்தெடுக்கவும்",
    day: "நாள்", amount: "தொகை", confirm: "ஆம், {day} அன்று {amount} செலுத்துவேன்", heard: "மீரா இந்த நாளைக் கேட்டார். இது சரியா?",
    paid: "ஏற்கனவே செலுத்திவிட்டேன்", question: "எனக்கு ஒரு கேள்வி உள்ளது", write: "உங்கள் கேள்வியை எழுதுங்கள்", send: "அனுப்பு", stop: "என்னை மீண்டும் தொடர்பு கொள்ள வேண்டாம்",
    thanks: "நன்றி", told: "{seller} நிறுவனத்திடம் தெரிவிக்கப்பட்டது.", back: "பின்செல்", micOff: "மைக்ரோஃபோன் கிடைக்கவில்லை. கீழே ஒரு நாளைத் தேர்ந்தெடுக்கவும்.",
    noCall: "மீராவால் அழைப்பை எடுக்க முடியவில்லை. கீழே ஒரு நாளைத் தேர்ந்தெடுக்கவும்.", settled: "இந்த பில் ஏற்கனவே செலுத்தப்பட்டது. பாக்கி எதுவும் இல்லை.",
  },
  "te-IN": {
    when: "మీరు ఎప్పుడు చెల్లించగలరు?", due: "గడువు తేదీ", talk: "మీరాతో మాట్లాడండి", ai: "మీరా ఒక AI సహాయకురాలు. కాల్ 3 నిమిషాల వరకు, మీకు ఉచితం.",
    end: "కాల్ ముగించండి", connecting: "కనెక్ట్ అవుతోంది", listening: "మీరా వింటోంది", speaking: "మీరా మాట్లాడుతోంది", or: "లేదా ఒక రోజు ఎంచుకోండి",
    day: "రోజు", amount: "మొత్తం", confirm: "అవును, {day}న {amount} చెల్లిస్తాను", heard: "మీరా ఈ రోజు విన్నది. ఇది సరైనదేనా?",
    paid: "ఇప్పటికే చెల్లించాను", question: "నాకు ఒక ప్రశ్న ఉంది", write: "మీ ప్రశ్న రాయండి", send: "పంపండి", stop: "నన్ను మళ్లీ సంప్రదించవద్దు",
    thanks: "ధన్యవాదాలు", told: "{seller}కు తెలియజేశాం.", back: "వెనక్కి", micOff: "మైక్రోఫోన్ అందుబాటులో లేదు. కింద ఒక రోజు ఎంచుకోండి.",
    noCall: "మీరా కాల్ తీసుకోలేకపోయింది. కింద ఒక రోజు ఎంచుకోండి.", settled: "ఈ బిల్లు ఇప్పటికే చెల్లించబడింది. బాకీ ఏమీ లేదు.",
  },
  "mr-IN": {
    when: "तुम्ही पैसे कधी देऊ शकता?", due: "देय तारीख", talk: "मीराशी बोला", ai: "मीरा एक AI सहाय्यक आहे. कॉल 3 मिनिटांपर्यंत असून तुमच्यासाठी मोफत आहे.",
    end: "कॉल संपवा", connecting: "जोडत आहे", listening: "मीरा ऐकत आहे", speaking: "मीरा बोलत आहे", or: "किंवा एक दिवस निवडा",
    day: "दिवस", amount: "रक्कम", confirm: "होय, {day} रोजी {amount} देईन", heard: "मीराने हा दिवस ऐकला. बरोबर आहे का?",
    paid: "मी पैसे दिले आहेत", question: "माझा एक प्रश्न आहे", write: "तुमचा प्रश्न लिहा", send: "पाठवा", stop: "माझ्याशी पुन्हा संपर्क करू नका",
    thanks: "धन्यवाद", told: "{seller} यांना कळवले आहे.", back: "मागे", micOff: "मायक्रोफोन उपलब्ध नाही. खाली एक दिवस निवडा.",
    noCall: "मीरा कॉल घेऊ शकली नाही. खाली एक दिवस निवडा.", settled: "या बिलाचे पैसे दिले गेले आहेत. काही बाकी नाही.",
  },
  "gu-IN": {
    when: "તમે ક્યારે ચૂકવી શકશો?", due: "ચૂકવવાની તારીખ", talk: "મીરા સાથે વાત કરો", ai: "મીરા એક AI સહાયક છે. કૉલ 3 મિનિટ સુધીનો છે અને તમારા માટે મફત છે.",
    end: "કૉલ પૂરો કરો", connecting: "જોડાઈ રહ્યું છે", listening: "મીરા સાંભળે છે", speaking: "મીરા બોલે છે", or: "અથવા એક દિવસ પસંદ કરો",
    day: "દિવસ", amount: "રકમ", confirm: "હા, {day} ના રોજ {amount} ચૂકવીશ", heard: "મીરાએ આ દિવસ સાંભળ્યો. શું તે સાચો છે?",
    paid: "મેં ચૂકવી દીધું છે", question: "મારો એક પ્રશ્ન છે", write: "તમારો પ્રશ્ન લખો", send: "મોકલો", stop: "મારો ફરી સંપર્ક ન કરો",
    thanks: "આભાર", told: "{seller} ને જણાવી દીધું છે.", back: "પાછા", micOff: "માઇક્રોફોન ઉપલબ્ધ નથી. નીચે એક દિવસ પસંદ કરો.",
    noCall: "મીરા કૉલ લઈ શકી નહીં. નીચે એક દિવસ પસંદ કરો.", settled: "આ બિલ ચૂકવાઈ ગયું છે. કંઈ બાકી નથી.",
  },
  "kn-IN": {
    when: "ನೀವು ಯಾವಾಗ ಪಾವತಿಸಬಹುದು?", due: "ಕೊನೆಯ ದಿನಾಂಕ", talk: "ಮೀರಾ ಜೊತೆ ಮಾತನಾಡಿ", ai: "ಮೀರಾ ಒಬ್ಬ AI ಸಹಾಯಕಿ. ಕರೆ 3 ನಿಮಿಷದವರೆಗೆ, ನಿಮಗೆ ಉಚಿತ.",
    end: "ಕರೆ ಮುಗಿಸಿ", connecting: "ಸಂಪರ್ಕಿಸಲಾಗುತ್ತಿದೆ", listening: "ಮೀರಾ ಕೇಳುತ್ತಿದ್ದಾಳೆ", speaking: "ಮೀರಾ ಮಾತನಾಡುತ್ತಿದ್ದಾಳೆ", or: "ಅಥವಾ ಒಂದು ದಿನ ಆರಿಸಿ",
    day: "ದಿನ", amount: "ಮೊತ್ತ", confirm: "ಹೌದು, {day} ರಂದು {amount} ಪಾವತಿಸುತ್ತೇನೆ", heard: "ಮೀರಾ ಈ ದಿನವನ್ನು ಕೇಳಿದಳು. ಇದು ಸರಿಯೇ?",
    paid: "ಈಗಾಗಲೇ ಪಾವತಿಸಿದ್ದೇನೆ", question: "ನನಗೆ ಒಂದು ಪ್ರಶ್ನೆ ಇದೆ", write: "ನಿಮ್ಮ ಪ್ರಶ್ನೆ ಬರೆಯಿರಿ", send: "ಕಳುಹಿಸಿ", stop: "ನನ್ನನ್ನು ಮತ್ತೆ ಸಂಪರ್ಕಿಸಬೇಡಿ",
    thanks: "ಧನ್ಯವಾದಗಳು", told: "{seller} ಅವರಿಗೆ ತಿಳಿಸಲಾಗಿದೆ.", back: "ಹಿಂದೆ", micOff: "ಮೈಕ್ರೊಫೋನ್ ಲಭ್ಯವಿಲ್ಲ. ಕೆಳಗೆ ಒಂದು ದಿನ ಆರಿಸಿ.",
    noCall: "ಮೀರಾ ಕರೆ ಸ್ವೀಕರಿಸಲಾಗಲಿಲ್ಲ. ಕೆಳಗೆ ಒಂದು ದಿನ ಆರಿಸಿ.", settled: "ಈ ಬಿಲ್ ಈಗಾಗಲೇ ಪಾವತಿಯಾಗಿದೆ. ಏನೂ ಬಾಕಿ ಇಲ್ಲ.",
  },
  "ml-IN": {
    when: "നിങ്ങൾക്ക് എപ്പോൾ പണം അടയ്ക്കാനാകും?", due: "അവസാന തീയതി", talk: "മീരയോട് സംസാരിക്കൂ", ai: "മീര ഒരു AI സഹായിയാണ്. കോൾ 3 മിനിറ്റ് വരെ, നിങ്ങൾക്ക് സൗജന്യം.",
    end: "കോൾ അവസാനിപ്പിക്കുക", connecting: "ബന്ധിപ്പിക്കുന്നു", listening: "മീര കേൾക്കുന്നു", speaking: "മീര സംസാരിക്കുന്നു", or: "അല്ലെങ്കിൽ ഒരു ദിവസം തിരഞ്ഞെടുക്കുക",
    day: "ദിവസം", amount: "തുക", confirm: "അതെ, {day}-ന് {amount} അടയ്ക്കാം", heard: "മീര ഈ ദിവസം കേട്ടു. ഇത് ശരിയാണോ?",
    paid: "ഞാൻ പണം അടച്ചു", question: "എനിക്ക് ഒരു ചോദ്യമുണ്ട്", write: "നിങ്ങളുടെ ചോദ്യം എഴുതുക", send: "അയയ്ക്കുക", stop: "എന്നെ ഇനി ബന്ധപ്പെടരുത്",
    thanks: "നന്ദി", told: "{seller}-നെ അറിയിച്ചു.", back: "തിരികെ", micOff: "മൈക്രോഫോൺ ലഭ്യമല്ല. താഴെ ഒരു ദിവസം തിരഞ്ഞെടുക്കുക.",
    noCall: "മീരയ്ക്ക് കോൾ എടുക്കാനായില്ല. താഴെ ഒരു ദിവസം തിരഞ്ഞെടുക്കുക.", settled: "ഈ ബിൽ അടച്ചുകഴിഞ്ഞു. ഒന്നും ബാക്കിയില്ല.",
  },
  "pa-IN": {
    when: "ਤੁਸੀਂ ਕਦੋਂ ਭੁਗਤਾਨ ਕਰ ਸਕਦੇ ਹੋ?", due: "ਆਖਰੀ ਤਾਰੀਖ", talk: "ਮੀਰਾ ਨਾਲ ਗੱਲ ਕਰੋ", ai: "ਮੀਰਾ ਇੱਕ AI ਸਹਾਇਕ ਹੈ। ਕਾਲ 3 ਮਿੰਟ ਤੱਕ ਹੈ ਅਤੇ ਤੁਹਾਡੇ ਲਈ ਮੁਫ਼ਤ ਹੈ।",
    end: "ਕਾਲ ਖਤਮ ਕਰੋ", connecting: "ਜੋੜਿਆ ਜਾ ਰਿਹਾ ਹੈ", listening: "ਮੀਰਾ ਸੁਣ ਰਹੀ ਹੈ", speaking: "ਮੀਰਾ ਬੋਲ ਰਹੀ ਹੈ", or: "ਜਾਂ ਇੱਕ ਦਿਨ ਚੁਣੋ",
    day: "ਦਿਨ", amount: "ਰਕਮ", confirm: "ਹਾਂ, {day} ਨੂੰ {amount} ਦੇ ਦਿਆਂਗਾ/ਦਿਆਂਗੀ", heard: "ਮੀਰਾ ਨੇ ਇਹ ਦਿਨ ਸੁਣਿਆ। ਕੀ ਇਹ ਸਹੀ ਹੈ?",
    paid: "ਮੈਂ ਭੁਗਤਾਨ ਕਰ ਦਿੱਤਾ ਹੈ", question: "ਮੇਰਾ ਇੱਕ ਸਵਾਲ ਹੈ", write: "ਆਪਣਾ ਸਵਾਲ ਲਿਖੋ", send: "ਭੇਜੋ", stop: "ਮੇਰੇ ਨਾਲ ਦੁਬਾਰਾ ਸੰਪਰਕ ਨਾ ਕਰੋ",
    thanks: "ਧੰਨਵਾਦ", told: "{seller} ਨੂੰ ਦੱਸ ਦਿੱਤਾ ਗਿਆ ਹੈ।", back: "ਵਾਪਸ", micOff: "ਮਾਈਕ੍ਰੋਫ਼ੋਨ ਉਪਲਬਧ ਨਹੀਂ ਹੈ। ਹੇਠਾਂ ਇੱਕ ਦਿਨ ਚੁਣੋ।",
    noCall: "ਮੀਰਾ ਕਾਲ ਨਹੀਂ ਚੁੱਕ ਸਕੀ। ਹੇਠਾਂ ਇੱਕ ਦਿਨ ਚੁਣੋ।", settled: "ਇਸ ਬਿੱਲ ਦਾ ਭੁਗਤਾਨ ਹੋ ਚੁੱਕਾ ਹੈ। ਕੁਝ ਬਾਕੀ ਨਹੀਂ ਹੈ।",
  },
  "od-IN": {
    when: "ଆପଣ କେବେ ଟଙ୍କା ଦେଇପାରିବେ?", due: "ଶେଷ ତାରିଖ", talk: "ମୀରା ସହ କଥା ହୁଅନ୍ତୁ", ai: "ମୀରା ଏକ AI ସହାୟକ। କଲ୍ 3 ମିନିଟ୍ ପର୍ଯ୍ୟନ୍ତ, ଆପଣଙ୍କ ପାଇଁ ମାଗଣା।",
    end: "କଲ୍ ଶେଷ କରନ୍ତୁ", connecting: "ସଂଯୋଗ ହେଉଛି", listening: "ମୀରା ଶୁଣୁଛି", speaking: "ମୀରା କହୁଛି", or: "କିମ୍ବା ଗୋଟିଏ ଦିନ ବାଛନ୍ତୁ",
    day: "ଦିନ", amount: "ପରିମାଣ", confirm: "ହଁ, {day} ରେ {amount} ଦେବି", heard: "ମୀରା ଏହି ଦିନ ଶୁଣିଲା। ଏହା ଠିକ୍ କି?",
    paid: "ମୁଁ ଟଙ୍କା ଦେଇସାରିଛି", question: "ମୋର ଗୋଟିଏ ପ୍ରଶ୍ନ ଅଛି", write: "ଆପଣଙ୍କ ପ୍ରଶ୍ନ ଲେଖନ୍ତୁ", send: "ପଠାନ୍ତୁ", stop: "ମୋ ସହ ପୁଣି ଯୋଗାଯୋଗ କରନ୍ତୁ ନାହିଁ",
    thanks: "ଧନ୍ୟବାଦ", told: "{seller}ଙ୍କୁ ଜଣାଇ ଦିଆଯାଇଛି।", back: "ପଛକୁ", micOff: "ମାଇକ୍ରୋଫୋନ୍ ଉପଲବ୍ଧ ନାହିଁ। ତଳେ ଗୋଟିଏ ଦିନ ବାଛନ୍ତୁ।",
    noCall: "ମୀରା କଲ୍ ଉଠାଇପାରିଲା ନାହିଁ। ତଳେ ଗୋଟିଏ ଦିନ ବାଛନ୍ତୁ।", settled: "ଏହି ବିଲ୍‌ର ଟଙ୍କା ଦିଆସରିଛି। କିଛି ବାକି ନାହିଁ।",
  },
};

export const fill = (text: string, values: Record<string, string>) => text.replace(/\{(\w+)\}/g, (_, k: string) => values[k] ?? "");

/** "5 January" in the reader's language, always with the digits everyone reads on a bill. */
export function longDay(iso: string, language: TalkLanguage): string {
  const locale = `${language === "od-IN" ? "or-IN" : language}-u-nu-latn`;
  return new Intl.DateTimeFormat(locale, { day: "numeric", month: "long", timeZone: "UTC" }).format(new Date(`${iso}T00:00:00Z`));
}

export function addDays(iso: string, days: number): string {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

/** The warning against fraud matters most to someone who does not read English. */
export const SAFETY: Record<TalkLanguage, string> = {
  "en-IN": "KoshAI never asks for your bank details, OTP or passwords on this page.",
  "hi-IN": "KoshAI इस पेज पर कभी आपकी बैंक जानकारी, OTP या पासवर्ड नहीं माँगता।",
  "bn-IN": "KoshAI এই পেজে কখনও আপনার ব্যাঙ্কের তথ্য, OTP বা পাসওয়ার্ড চায় না।",
  "ta-IN": "KoshAI இந்தப் பக்கத்தில் உங்கள் வங்கி விவரங்கள், OTP அல்லது கடவுச்சொல்லை ஒருபோதும் கேட்காது.",
  "te-IN": "KoshAI ఈ పేజీలో మీ బ్యాంక్ వివరాలు, OTP లేదా పాస్‌వర్డ్‌లను ఎప్పుడూ అడగదు.",
  "mr-IN": "KoshAI या पेजवर कधीही तुमची बँक माहिती, OTP किंवा पासवर्ड विचारत नाही.",
  "gu-IN": "KoshAI આ પેજ પર ક્યારેય તમારી બેંકની વિગતો, OTP કે પાસવર્ડ માંગતું નથી.",
  "kn-IN": "KoshAI ಈ ಪುಟದಲ್ಲಿ ನಿಮ್ಮ ಬ್ಯಾಂಕ್ ವಿವರ, OTP ಅಥವಾ ಪಾಸ್‌ವರ್ಡ್ ಅನ್ನು ಎಂದಿಗೂ ಕೇಳುವುದಿಲ್ಲ.",
  "ml-IN": "KoshAI ഈ പേജിൽ ഒരിക്കലും നിങ്ങളുടെ ബാങ്ക് വിവരങ്ങളോ OTP-യോ പാസ്‌വേഡോ ചോദിക്കില്ല.",
  "pa-IN": "KoshAI ਇਸ ਪੇਜ 'ਤੇ ਕਦੇ ਵੀ ਤੁਹਾਡੀ ਬੈਂਕ ਜਾਣਕਾਰੀ, OTP ਜਾਂ ਪਾਸਵਰਡ ਨਹੀਂ ਮੰਗਦਾ।",
  "od-IN": "KoshAI ଏହି ପେଜରେ କେବେ ଆପଣଙ୍କ ବ୍ୟାଙ୍କ ତଥ୍ୟ, OTP କିମ୍ବା ପାସୱାର୍ଡ ମାଗେ ନାହିଁ।",
};

/** Above the seller's own voice note: whose it is, that AI changed the language, and the way to the original. */
export const VOICE_NOTE: Record<TalkLanguage, { title: string; ai: string; original: string }> = {
  "en-IN": { title: "A message from {seller}", ai: "This is their own voice, put into your language by AI.", original: "Hear the original" },
  "hi-IN": { title: "{seller} का संदेश", ai: "यह उनकी अपनी आवाज़ है, जिसे AI ने आपकी भाषा में बदला है।", original: "मूल आवाज़ सुनें" },
  "bn-IN": { title: "{seller}-এর বার্তা", ai: "এটি তাঁদের নিজের গলা, AI আপনার ভাষায় রূপান্তর করেছে।", original: "আসল রেকর্ডিং শুনুন" },
  "ta-IN": { title: "{seller} அனுப்பிய செய்தி", ai: "இது அவர்களின் சொந்தக் குரல், AI மூலம் உங்கள் மொழிக்கு மாற்றப்பட்டது.", original: "அசல் பதிவைக் கேளுங்கள்" },
  "te-IN": { title: "{seller} నుండి సందేశం", ai: "ఇది వారి సొంత గొంతు, AI దీన్ని మీ భాషలోకి మార్చింది.", original: "అసలు రికార్డింగ్ వినండి" },
  "mr-IN": { title: "{seller} यांचा संदेश", ai: "हा त्यांचा स्वतःचा आवाज आहे, AI ने तो तुमच्या भाषेत बदलला आहे.", original: "मूळ आवाज ऐका" },
  "gu-IN": { title: "{seller} તરફથી સંદેશ", ai: "આ તેમનો પોતાનો અવાજ છે, AI એ તેને તમારી ભાષામાં ફેરવ્યો છે.", original: "મૂળ અવાજ સાંભળો" },
  "kn-IN": { title: "{seller} ಅವರಿಂದ ಸಂದೇಶ", ai: "ಇದು ಅವರ ಸ್ವಂತ ಧ್ವನಿ, AI ಅದನ್ನು ನಿಮ್ಮ ಭಾಷೆಗೆ ಬದಲಾಯಿಸಿದೆ.", original: "ಮೂಲ ಧ್ವನಿ ಕೇಳಿ" },
  "ml-IN": { title: "{seller} അയച്ച സന്ദേശം", ai: "ഇത് അവരുടെ സ്വന്തം ശബ്ദമാണ്, AI അത് നിങ്ങളുടെ ഭാഷയിലേക്ക് മാറ്റിയതാണ്.", original: "യഥാർത്ഥ ശബ്ദം കേൾക്കുക" },
  "pa-IN": { title: "{seller} ਦਾ ਸੁਨੇਹਾ", ai: "ਇਹ ਉਨ੍ਹਾਂ ਦੀ ਆਪਣੀ ਆਵਾਜ਼ ਹੈ, ਜਿਸ ਨੂੰ AI ਨੇ ਤੁਹਾਡੀ ਭਾਸ਼ਾ ਵਿੱਚ ਬਦਲਿਆ ਹੈ।", original: "ਅਸਲ ਆਵਾਜ਼ ਸੁਣੋ" },
  "od-IN": { title: "{seller}ଙ୍କ ବାର୍ତ୍ତା", ai: "ଏହା ସେମାନଙ୍କ ନିଜ ସ୍ୱର, AI ଏହାକୁ ଆପଣଙ୍କ ଭାଷାରେ ବଦଳାଇଛି।", original: "ମୂଳ ସ୍ୱର ଶୁଣନ୍ତୁ" },
};
