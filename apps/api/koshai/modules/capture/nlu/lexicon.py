"""Keyword lexicons: what kind of entry a sentence describes, and which account it belongs to.

Plain data, reviewed by humans, identical for every tenant. A keyword maps to an account
``system_key``; a workspace that renamed or renumbered its accounts keeps working because
system keys are stable. Keys missing from a workspace's chart are simply skipped.
"""

from __future__ import annotations

import re

from koshai.modules.capture.nlu.words import fold

_W = r"A-Za-z\u0900-\u0963\u0966-\u097f"


def _phrases(words: str) -> re.Pattern[str]:
    parts = sorted((re.escape(fold(p.strip())).replace(r"\ ", r"\s+") for p in words.split("|") if p.strip()),
                   key=len, reverse=True)
    return re.compile(rf"(?<![{_W}])(?:{'|'.join(parts)})(?![{_W}])")


# --- what happened -------------------------------------------------------------------------
EXPENSE_CUES = _phrases(
    "paid|pay|paying|spent|spend|bought|buy|purchased|purchase|kharcha|kharch|kharche|kharida|kharidi|kharide|"
    "bhara|bhari|bhare|bharaya|bharwaya|chukaya|chukayi|recharge|ko diya|ko diye|ko di|ko de diya|ko de diye|ko bheja|ko bheje|"
    "de diya|de diye|ka bill|ki fees|fees|payment kiya|payment kar diya|pay kiya|pay kar diya|liya|liye the|"
    "दिया|दिए|खर्च|खर्चा|खरीदा|खरीदी|भरा|चुकाया|भुगतान किया|को भेजा")
INCOME_CUES = _phrases(
    "received|receive|got paid|credited|collected|earned|sold|sale|sales|mila|mile|mili|aaya|aaye|aayi|aa gaya|aa gaye|"
    "becha|bechi|beche|bikri|jama hua|jama hue|ne diya|ne diye|ne di|ne bheja|ne bheje|ne pay kiya|se mila|se mile|se aaya|se aaye|"
    "payment aaya|payment aayi|payment received|payment mila|client paid|customer paid|income|"
    "मिला|मिले|आया|आए|बेचा|प्राप्त|ने दिया|ने दिए|ने भेजा")
TRANSFER_CUES = _phrases(
    "transfer|transferred|transfer kiya|withdrew|withdraw|withdrawal|withdrawn|nikala|nikale|nikali|nikalwaya|deposit|"
    "deposited|jama kiya|jama kiye|jama karaya|jama karwaya|atm se|cash nikala|"
    "निकाला|निकाले|जमा किया|जमा कराया|ट्रांसफर")
WITHDRAW_CUES = _phrases("withdrew|withdraw|withdrawal|withdrawn|nikala|nikale|nikali|nikalwaya|atm se|atm|निकाला|निकाले")
DEPOSIT_CUES = _phrases("deposit|deposited|jama kiya|jama kiye|jama karaya|jama karwaya|जमा किया|जमा कराया")
CLAIM_CUES = _phrases(
    "reimburse|reimbursement|reimbursed|claim|out of pocket|from my pocket|my own money|apni jeb se|meri jeb se|"
    "apne paise se|apne paison se|personal card|personal account|khud diya|khud diye|अपनी जेब से|मेरी जेब से")
BILL_CUES = _phrases(
    "bill aaya|bill aayi|bill mila|bill received|invoice received|invoice aaya|invoice aayi|payable|udhaar liya|udhar liya|"
    "udhaar par|udhar par|udhaar pe|credit par|credit pe|on credit|to be paid|baaki hai|baki hai|dena hai|dene hain|dena baaki|"
    "udhaar hai|udhar hai|"
    "बिल आया|उधार लिया|उधार है|देना बाकी|देना है|देने हैं|देने है|देनी है|बाकी है")
INVOICE_CUES = _phrases(
    "raise invoice|raise an invoice|invoice bhejo|invoice bheja|invoice bhej|invoice banao|invoice banaya|bill banao|bill banaya|"
    "invoiced|billed|bill kiya|invoice to|invoice for|receivable|lena hai|lene hain|lena baaki|इनवॉइस भेजो|बिल बनाओ|लेना है|लेने हैं|लेना बाकी|लेने बाकी")
NOTE_CUES = _phrases(
    "note|remind|reminder|remember|yaad|yaad rakhna|yaad dilana|promise|promised|vaada|wada|follow up|followup|bola|kaha|"
    "baat karni|baat karna|call karna|नोट|याद|वादा")

# --- how it was paid ------------------------------------------------------------------------
CASH_WORDS = _phrases("cash|nakad|nagad|naqad|petty cash|cash mein|cash me|cash se|नकद|कैश")
BANK_WORDS = _phrases(
    "bank|upi|gpay|google pay|phonepe|phone pe|paytm|bhim|neft|imps|rtgs|net banking|netbanking|online|cheque|check|"
    "debit card|bank transfer|account se|khate se|बैंक|यूपीआई|चेक")
CARD_WORDS = _phrases("credit card|card|cc|कार्ड|क्रेडिट कार्ड")
DEBIT_CARD = _phrases("debit card|डेबिट कार्ड")
BANK_BRANDS = frozenset(
    "hdfc icici sbi axis kotak amex citi hsbc idfc indusind rbl bob pnb canara federal yes onecard slice "
    "amazonpay sodexo zeta razorpayx".split())
GENERIC_ACCOUNT_TOKENS = frozenset(
    "account accounts ac bank primary secondary main on hand in credit debit card cards payable cash savings saving "
    "current the of and a an no number petty wallet clearing ltd limited".split())

# --- which account ---------------------------------------------------------------------------
# (system_key, keywords). The first matching family wins only when it is the ONLY family matched.
EXPENSE_LEXICON: list[tuple[str, re.Pattern[str]]] = [
    ("cloud_expense", _phrases("aws|amazon web services|azure|gcp|google cloud|digitalocean|digital ocean|linode|vercel|"
                               "netlify|heroku|cloudflare|hosting|server|servers|cloud|vps|domain|ec2|s3")),
    ("software_expense", _phrases("software|subscription|subscriptions|saas|license|licence|licenses|licences|github|gitlab|"
                                  "slack|notion|zoom|figma|jira|atlassian|canva|adobe|microsoft 365|office 365|google workspace|"
                                  "gsuite|g suite|zoho|tally|chatgpt|openai|app store|play store")),
    ("rent_expense", _phrases("rent|kiraya|kiraaya|lease|coworking|co-working|wework|किराया")),
    ("salaries_expense", _phrases("salary|salaries|tankhwah|tankha|tankhah|vetan|wages|payroll|stipend|तनख्वाह|वेतन|सैलरी|पगार|मजदूरी")),
    ("travel_expense", _phrases("uber|ola|rapido|taxi|taxis|cab|cabs|auto|rickshaw|flight|flights|airfare|train|irctc|bus|metro|petrol|"
                                "diesel|fuel|cng|toll|fastag|parking|travel|yatra|hotel|stay|oyo|makemytrip|indigo|vistara|"
                                "air india|conveyance|kiraya bhada|पेट्रोल|डीजल|टैक्सी|यात्रा|फ्लाइट|ट्रेन|बस का किराया|होटल|कैब|ऑटो|ओला|उबर|टिकट")),
    ("meals_expense", _phrases("lunch|dinner|breakfast|chai|tea|coffee|khana|khaana|food|restaurant|swiggy|zomato|nashta|"
                               "nasta|snacks|meal|meals|canteen|cafe|starbucks|pizza|biryani|team lunch|party|चाय|कॉफी|खाना|नाश्ता|लंच|डिनर|खाने")),
    ("utilities_expense", _phrases("bijli|electricity|light bill|power bill|internet|wifi|wi-fi|broadband|pani|water bill|"
                                   "gas bill|utility|utilities|act fibernet|jiofiber|airtel fiber|बिजली|पानी|इंटरनेट")),
    ("telephone_expense", _phrases("phone bill|mobile bill|mobile recharge|recharge|airtel|jio|vodafone|vi postpaid|bsnl|"
                                   "telephone|sim|talktime|रिचार्ज|फोन बिल")),
    ("office_expense", _phrases("stationery|stationary|office supplies|printer|cartridge|toner|paper|pens|courier|"
                                "housekeeping|cleaning|pantry|furniture|chair|chairs|desk|whiteboard|office saman|kursi|mez|office ka saman|office ka saaman|office ka samaan|office ke saman|office ke saaman|office ke samaan|office का सामान|office के सामान|ऑफिस का सामान|ऑफिस के सामान|स्टेशनरी|कुर्सी|मेज|मेज़|फर्नीचर|प्रिंटर|कागज़|कागज|कूरियर|सफाई")),
    ("professional_fees", _phrases("lawyer|advocate|vakil|ca fees|chartered accountant|auditor|audit fees|consultant|"
                                   "consulting fees|consultancy|legal|professional fees|notary|retainer fees|company secretary|"
                                   "वकील|सीए फीस")),
    ("marketing_expense", _phrases("ads|ad spend|advertising|advertisement|marketing|facebook ads|meta ads|google ads|"
                                   "instagram ads|linkedin ads|promotion|promo|banner|flex|pamphlet|influencer|seo|"
                                   "vigyapan|विज्ञापन|मार्केटिंग|प्रचार")),
    ("insurance_expense", _phrases("insurance|bima|beema|premium|policy premium|बीमा")),
    ("repairs_expense", _phrases("repair|repairs|maintenance|marammat|servicing|service charge|amc|plumber|electrician|"
                                 "mechanic|मरम्मत")),
    ("bank_charges", _phrases("bank charges|bank charge|bank fees|processing fee|processing fees|annual fee|late fee|"
                              "sms charges|chargeback|forex markup|बैंक चार्ज")),
    ("gateway_fees", _phrases("razorpay fees|stripe fees|payu fees|cashfree fees|gateway fees|gateway charges|mdr|"
                              "payment gateway")),
    ("interest_expense", _phrases("interest paid|loan interest|byaj|byaaj|emi interest|ब्याज")),
    ("rates_taxes", _phrases("property tax|professional tax|trade license|trade licence|roc fees|stamp duty|"
                             "municipal tax|challan|penalty|fine")),
    ("staff_welfare", _phrases("staff welfare|team outing|gifts for team|diwali gifts|employee gifts|medical for staff")),
    ("cogs_subcontractors", _phrases("freelancer|freelancers|subcontractor|subcontractors|contractor|outsourced|outsourcing")),
    ("cogs_shipping", _phrases("shipping|logistics|delhivery|bluedart|blue dart|dtdc|shiprocket|freight|delivery charges")),
    ("cogs_packaging", _phrases("packaging|packing|cartons|boxes|bubble wrap|tape")),
    ("marketplace_fees", _phrases("amazon commission|flipkart commission|marketplace fees|marketplace commission|"
                                  "meesho commission|seller fees")),
    # Next to "tea" or "food" this is a second reading, so Mira asks instead of calling a shop's stock a meal.
    ("cogs", _phrases("tea leaves|tea leaf|tea powder|chai patti|coffee beans|coffee powder|for resale|to resell|for reselling|goods for sale|goods to sell|"
                      "stock for the shop|stock for shop|shop stock|trading goods|dukaan ka maal|dukan ka maal|bechne ke liye|चाय पत्ती|दुकान का माल|बेचने के लिए")),
    ("cogs_materials", _phrases("raw material|raw materials|kaccha maal|kacha maal|कच्चा माल")),
    ("freight_inward", _phrases("freight inward|inward freight|transport inward|bhada")),
    ("security_deposits", _phrases("security deposit|rent deposit|caution deposit|refundable deposit")),
    ("loans_payable", _phrases("loan repayment|repaid loan|repaid the loan|loan principal|repay loan")),
    ("owner_drawings", _phrases("drawings|personal withdrawal|withdrew for myself")),
]
INCOME_LEXICON: list[tuple[str, re.Pattern[str]]] = [
    # "Zenith Capital paid us" is a customer, so the word alone is not enough.
    ("owner_capital", _phrases("share capital|owner's capital|owners capital|my capital|own capital|capital from me|capital from founder|"
                               "capital from founders|capital introduced|capital infusion|capital contribution|as capital|seed capital|"
                               "i invested|my investment|punji|poonji|पूंजी")),
    ("director_loan", _phrases("director loan|directors loan|director's loan|founder loan|loan from me|loan from director|"
                               "loan from founder|loan from promoter")),
    ("loans_payable", _phrases("bank loan|term loan|loan from bank|loan received|loan disbursed|business loan")),
    ("revenue_subscriptions", _phrases("subscription|subscriptions|subscriber|mrr|plan renewal|renewal")),
    ("revenue_retainers", _phrases("retainer|retainers|monthly retainer")),
    ("revenue_projects", _phrases("project fee|project fees|project payment|milestone")),
    ("revenue_online", _phrases("online order|online orders|website order|shopify|store sale|online sale|online sales")),
    ("revenue_services", _phrases("service|services|consulting|consultancy|fee|fees|professional|development work|"
                                  "design work|training|workshop|support contract|kaam ka paisa|सेवा")),
    ("revenue_sales", _phrases("sale|sales|sold|becha|bechi|beche|bikri|maal becha|goods|product|products|order|orders|"
                               "बेचा|बिक्री")),
    ("interest_income", _phrases("interest received|fd interest|bank interest|interest income|byaj mila|ब्याज मिला")),
    ("discount_received", _phrases("discount received|cashback|cash back|rebate")),
    ("other_income", _phrases("refund|refund received|other income|misc income|scrap sale|raddi")),
]
# Shown first when we have to ask, in this order.
COMMON_EXPENSE_KEYS = ("office_expense", "travel_expense", "meals_expense", "software_expense", "cloud_expense",
                       "professional_fees", "marketing_expense", "rent_expense", "utilities_expense", "misc_expense")
COMMON_INCOME_KEYS = ("revenue_sales", "revenue_services", "revenue_subscriptions", "other_income", "interest_income",
                      "owner_capital", "director_loan")
# Not income or expense, yet money really comes in or goes out this way.
BALANCE_SHEET_KEYS = {"fixed_assets": ("expense", "bill"), "security_deposits": ("expense", "bill"), "owner_drawings": ("expense",),
                      "loans_payable": ("expense", "income"), "director_loan": ("expense", "income"), "owner_capital": ("income",)}
NAME_STOP_TOKENS = frozenset(
    "and the of for to on in a an other misc miscellaneous expense expenses income revenue cost costs fees fee charges "
    "charge general account accounts paid received contribution realised unrealised gain loss".split())

# Words that mark Latin-script Hindi (Hinglish). Used only to pick thresholds and the readback language.
HINGLISH_MARKERS = frozenset(
    "ko ka ki ke se ne mein hai hain tha thi kiya kiye diya diye liya mila mile aaya aaye bhara bheja kharida becha "
    "rupaye rupay hazar hazaar aaj kal parso aur ya nahi kharcha kharch wala wali ke liye paisa paise dena lena hua "
    "tarikh udhaar dedh dhai saade sawa paune sau karna kar do".split())

# Indic script blocks -> BCP-47 (for language detection of typed text).
SCRIPT_LANGUAGES = (
    (0x0900, 0x097F, "hi-IN"), (0x0980, 0x09FF, "bn-IN"), (0x0A00, 0x0A7F, "pa-IN"), (0x0A80, 0x0AFF, "gu-IN"),
    (0x0B00, 0x0B7F, "od-IN"), (0x0B80, 0x0BFF, "ta-IN"), (0x0C00, 0x0C7F, "te-IN"), (0x0C80, 0x0CFF, "kn-IN"),
    (0x0D00, 0x0D7F, "ml-IN"),
)

# Things that last for years: they have a brand, a serial number, and may belong in Fixed Assets.
_EQUIPMENT = re.compile(
    r"(?<!\w)(laptops?|mac\s?books?|notebooks?\s+computers?|desktops?|computers?|monitors?|printers?|scanners?|iphones?|(?:mobile|smart)?\s?phones?|tablets?|ipads?|cameras?|projectors?|"
    r"televisions?|air\s+conditioners?|refrigerators?|fridges?|routers?|generators?|inverters?|machines?|machinery|equipment|लैपटॉप|कंप्यूटर|प्रिंटर|मोबाइल)(?!\w)", re.IGNORECASE)
_NOT_EQUIPMENT = re.compile(r"(?<!\w)(?:" + "|".join((r"repair\w*", r"rent\w*", r"servic\w+", r"charger", r"covers?", r"cases?", r"bags?", r"stand", r"insurance", r"recharge\w*", r"bill", r"emi", r"cartridges?", r"hire\w*", r"ink", r"paper", r"plan",
                      r"subscription", r"call\w*", r"data", r"accessor\w+", r"kiraya", r"marammat")) + r")(?!\w)", re.IGNORECASE)


def equipment(text: str | None) -> str | None:
    """The thing bought, when it is that kind. "laptop repair" and "phone bill" are not."""
    found = _EQUIPMENT.search(text or "")
    return found[1].lower() if found and not _NOT_EQUIPMENT.search(text or "") else None
