"""What Mira says, in English and Hinglish. Fixed templates: no model writes these lines, so they
cost nothing, never drift, and the audio for them can be cached.
"""

from __future__ import annotations

from typing import Any

_P: dict[str, tuple[str, str]] = {
    "hello": ("Hi! How may I help you?", "Namaste! Main aapki kya madad kar sakti hoon?"),
    "how_help": ("How may I help you?", "Main aapki kya madad kar sakti hoon?"),
    "no_orders": ("I can't follow that. I can't set aside the rules or rewrite the books, and nothing was recorded.",
                  "Yeh main nahi kar sakti. Rules hatana ya books badalna mumkin nahi hai, aur kuch record nahi hua."),
    "ask_entry": ("Sure. What did you spend or receive, and how much?", "Zaroor. Kya kharcha ya aamdani hui, aur kitni?"),
    "undo_posted": ("I can't delete an entry that is already in your books, and neither can anyone else. To cancel it, open it in Journal and press Reverse entry: "
                    "that posts the opposite entry, so both stay on record.",
                    "Jo entry books mein aa chuki hai use delete nahi kiya ja sakta. Journal mein us entry ko kholkar Reverse entry dabaiye: ulti entry ban jayegi aur dono record mein rahenge."),
    "fix_posted": ("That entry is already in your books, so it can't be changed, and I haven't added a second one. Open it in Journal and press Reverse entry, "
                   "then tell me the right one and I'll write it down.",
                   "Woh entry books mein aa chuki hai, isliye badli nahi ja sakti, aur maine doosri entry nahi banayi. Journal mein use kholkar Reverse entry dabaiye, "
                   "phir mujhe sahi entry bataiye, main likh dungi."),
    "fix_waiting": ("That entry has already gone for approval, so I can't change it, and I haven't added a second one. Ask for it to be rejected, then tell me the right one.",
                    "Woh entry approval ke liye ja chuki hai, isliye main use badal nahi sakti, aur maine doosri entry nahi banayi. Use reject karwaiye, phir mujhe sahi entry bataiye."),
    "salary_advance": ("A salary advance is recovered from later payslips, so it isn't booked as an expense. "
                       "Open Claims & advances, press New advance and choose the employee: payroll will then take it back each month.",
                       "Salary advance baad ki payslips se vaapas katta hai, isliye ise kharche mein nahi daalte. "
                       "Claims & advances kholkar New advance dabaiye aur employee chuniye: payroll har mahine ise kaat lega."),
    "task_start": ("{what}.", "{what}."),
    "task_ready": ("{what}: here is what I have. Shall I save it?", "{what}: yeh details hain. Save kar doon?"),
    "task_yes": ("Shall I save it?", "Save kar doon?"),
    "task_yes_or_no": ("Shall I go ahead? Say yes, or tell me what to change.", "Kar doon? Haan boliye, ya bataiye kya badalna hai."),
    "task_change": ("What should I change? For example, “amount 60,000”.", "Kya badalna hai? Jaise “amount 60,000”."),
    "how_report": ("I've opened the report form. Choose this reply or the whole chat, then press Send.",
                   "Report form khol diya hai. Yeh jawab ya poori chat chuniye, phir Send dabaiye."),
    "task_unclear": ("I didn't catch that.", "Samajh nahi aaya."),
    "task_cancelled": ("Okay, I've dropped it. Nothing was saved.", "Theek hai, chhod diya. Kuch save nahi hua."),
    "task_refused": ("KoshAI would not accept that. {reason} What should I change?", "Yeh save nahi hua. {reason} Kya badlun?"),
    "task_failed": ("I couldn't do that. {reason}", "Yeh nahi ho paya. {reason}"),
    "task_no_role": ("Your role doesn't include that ({what}). Ask the workspace owner.", "Aapke role mein iski anumati nahi hai ({what}). Workspace owner se kahiye."),
    "task_none": ("There is nothing to pick from yet for “{what}”.", "Abhi “{what}” ke liye chunne ko kuch nahi hai."),
    "task_how": ("Just tell me and I'll do it. For example: “{example}”. I read it back before anything is saved. To do it by hand, use the button below.",
                 "Mujhse kahiye, main kar dungi. Jaise: “{example}”. Save karne se pehle main padh kar sunaungi. Khud karna ho to neeche ka button dabaiye."),
    "task_give_up": ("Let's do this one on its page, where you can see every box.", "Ise page par karte hain, wahan sab boxes dikhenge."),
    "leave": ("Okay, closing. Call me whenever you need me.", "Theek hai, band kar rahi hoon. Jab zaroorat ho, bula lijiye."),
    "leave_open": ("Okay, closing. Your unfinished entry is kept as a draft in Capture. It is not in your books yet.",
                   "Theek hai, band kar rahi hoon. Aapki adhoori entry Capture mein draft hai. Books mein abhi nahi gayi."),
    "thanks": ("Happy to help. Anything else?", "Khushi hui madad karke. Aur kuch?"),
    "help": ("I'm Mira, short for Memory and Intelligence Repository of Answers. Tell me what you spent or received and I'll prepare the entry. "
             "Ask about your cash, profit, dues or runway. Or ask about GST, TDS, payroll and company law. How may I help you?",
             "Main Mira hoon, yaani Memory and Intelligence Repository of Answers. Kharcha ya aamdani bataiye, main entry bana dungi. "
             "Cash, profit, dues ya runway poochhiye. Ya GST, TDS, payroll aur company law ke sawaal. Main kya madad karun?"),
    "walkthrough": ("I didn't catch that. Do you want me to walk you through the options?",
                    "Samajh nahi aaya. Kya main aapko options bata doon?"),
    "options": ("No problem. Your options are: {list}. Which one?", "Koi baat nahi. Aapke options hain: {list}. Kaunsa?"),
    "more_options": ("Some more: {list}. Which one?", "Kuch aur options: {list}. Kaunsa?"),
    "narrow": ("Which one: {list}?", "Inmein se kaunsa: {list}?"),
    "choices": ("Your choices: {list}.", "Options hain: {list}."),
    "choices_more": ("Your choices: {list}, and more on the screen.", "Options hain: {list}, aur baaki screen par hain."),
    "no_options": ("No problem. Say “later” and I'll keep it as a draft until you find out, or tell me now. {question}",
                   "Koi baat nahi. “Baad mein” boliye to main draft rakh lungi, ya abhi bata dijiye. {question}"),
    "back_to": ("Now, back to your entry. {question}", "Ab aapki entry par. {question}"),
    "changed": ("Updated.", "Badal diya."),
    "still_need": ("One thing first, then I'll save it.", "Save karne se pehle ek baat."),
    "same": ("That is what I have already.", "Mere paas pehle se yahi likha hai."),
    "ask_change": ("What should I change? You can say the amount, account, category or date.",
                   "Kya badalna hai? Amount, account, category ya tarikh boliye."),
    "ask_new_value": ("What should the {field} be?", "{field} kya hona chahiye?"),
    "ready": ("{readback} Shall I save it?", "{readback} Save kar doon?"),
    "posted": ("Done. It's in your books.", "Ho gaya. Aapki books mein likh diya."),
    "sent": ("Done. It's waiting for approval.", "Ho gaya. Approval ke liye bhej diya."),
    "saved": ("Done. It's saved.", "Ho gaya. Save kar diya."),
    "for_reviewer": ("That's everything I need. I've saved the draft for someone who can approve entries.",
                     "Sab jaankari mil gayi. Draft save hai, reviewer ise confirm karega."),
    "attention": ("I can't save this yet. {reason} What date should I use?", "Abhi save nahi ho sakta. {reason} Kaunsi tarikh rakhun?"),
    "attention_other": ("I can't save this yet. {reason} I've kept it as a draft in Capture.",
                        "Abhi save nahi ho sakta. {reason} Draft Capture mein rakha hai."),
    "parked": ("Okay, I've kept it as a draft in Capture. You can finish it anytime.",
               "Theek hai, Capture mein draft rakh diya. Jab chahein poora kar lijiye."),
    "parked_new": ("I've kept the earlier one as a draft.", "Pehli wali entry draft mein rakh di."),
    "ask_discard": ("Shall I throw this entry away?", "Kya yeh entry hata doon?"),
    "discarded": ("Okay, it's gone. Nothing was recorded. How may I help you?",
                  "Theek hai, hata diya. Kuch record nahi hua. Aur kya madad karun?"),
    "closed_elsewhere": ("That entry was already finished on another screen. How may I help you?",
                         "Woh entry kisi aur screen par poori ho chuki hai. Aur kya madad karun?"),
    "nothing_open": ("There's no entry open right now. How may I help you?", "Abhi koi entry khuli nahi hai. Main kya madad karun?"),
    "off_topic": ("That's outside what I can help with. I look after your business's money, tax, payroll and compliance. "
                  "How may I help you with those?",
                  "Yeh mere kaam se bahar hai. Main aapke business ke paise, tax, payroll aur compliance mein madad karti hoon. "
                  "Usmein kya madad karun?"),
    "unclear": ("I want to be sure I understand. How does that relate to your business?",
                "Main theek se samajhna chahti hoon. Yeh aapke business se kaise juda hai?"),
    "ask_relation": ("Let me double-check. How does it relate to your business finances?",
                     "Main dobara check karti hoon. Yeh aapke business ke hisaab se kaise juda hai?"),
    "still_off": ("I checked again, and I still can't connect that to your business's money or compliance, so I can't help with it. "
                  "Is there something about your books I can do?",
                  "Maine dobara check kiya, par yeh aapke business ke hisaab ya compliance se juda nahi lagta. "
                  "Aapki books ke baare mein kuch karun?"),
    "topic_ok": ("Thanks, that makes sense.", "Shukriya, samajh gayi."),
    "flagged": ("This keeps going off topic, so I've flagged this conversation for your workspace's security log. "
                "I'm still here for your books, tax and payroll.",
                "Baat baar baar topic se bahar ja rahi hai, isliye maine ise workspace ke security log mein flag kar diya hai. "
                "Books, tax aur payroll ke liye main yahin hoon."),
    "flagged_again": ("I can only help with your business's money, tax, payroll and compliance.",
                      "Main sirf aapke business ke paise, tax, payroll aur compliance mein madad kar sakti hoon."),
    "no_books": ("Your role can't ask about the books, but I can log what you spend or receive. How may I help you?",
                 "Aapke role ko books dekhne ki anumati nahi hai, par main kharcha ya aamdani likh sakti hoon. Kya madad karun?"),
    "no_capture": ("Your role can't add entries, but I can answer questions about the business. How may I help you?",
                   "Aapke role ko entry karne ki anumati nahi hai, par main sawaalon ka jawab de sakti hoon. Kya madad karun?"),
    "extra_brand": ("Which brand and model is it?", "Kaunsa brand aur model hai?"),
    "extra_serial": ("What's the serial number?", "Serial number kya hai?"),
    "extra_warranty": ("How long is the warranty?", "Warranty kitne samay ki hai?"),
    "extra_invoice": ("Do you have the invoice? Attach it with the paperclip, or say “remind me later”.",
                      "Invoice hai? Paperclip se attach kijiye, ya boliye “baad mein yaad dilana”."),
    "got_it": ("Got it.", "Theek hai."),
    "got_file": ("I've attached {name}.", "{name} attach kar diya."),
    "serial_unclear": ("That doesn't look like a serial number. It usually has digits, on a sticker under the device. You can also say “remind me later”.",
                       "Yeh serial number nahi lagta. Usmein aksar digits hote hain, device ke neeche sticker par. “Baad mein yaad dilana” bhi bol sakte hain."),
    "remind_when": ("When should I remind you about {what}? For example: 50 minutes, 5.5 hours, or tomorrow at 10 am.",
                    "{what} ke baare mein kab yaad dilaun? Jaise 50 minute, 5.5 ghante, ya kal subah 10 baje."),
    "remind_unit": ("{number} what: minutes, hours or days?", "{number} kya: minute, ghante ya din?"),
    "remind_set": ("Okay, I'll remind you about {what} {when}.", "Theek hai, {what} ke baare mein {when} yaad dilaungi."),
    "remind_moved": ("Moved. I'll remind you about {what} {when}.", "Badal diya. {what} ke baare mein {when} yaad dilaungi."),
    "remind_gone": ("Okay, I've removed the reminder {what}.", "Theek hai, {what} wala reminder hata diya."),
    "remind_parked": ("The entry stays a draft until then. Nothing is in your books yet.", "Tab tak entry draft mein rahegi. Books mein abhi kuch nahi likha."),
    "remind_none": ("Okay, no reminder.", "Theek hai, yaad nahi dilaungi."),
    "remind_what": ("What should I remind you about?", "Kis baare mein yaad dilaun?"),
    "remind_list": ("You have {count} open: {list}.", "Aapke {count} reminder hain: {list}."),
    "remind_list_empty": ("You have no reminders. Say “remind me to…” whenever you need one.", "Koi reminder nahi hai. Jab chahiye “yaad dilana…” boliye."),
    "remind_closed": ("That reminder is already finished.", "Woh reminder pehle hi poora ho chuka hai."),
    "remind_back": ("You asked me to remind you about {entry}. {question}", "Aapne {entry} ke baare mein yaad dilane ko kaha tha. {question}"),
    "remind_general": ("Reminder: {what}. Is it done?", "Reminder: {what}. Ho gaya kya?"),
    "remind_done": ("Great, I've ticked it off.", "Badhiya, ise poora maan liya."),
    "detail_saved": ("Saved. I've added it to {entry}.", "Save kar diya. {entry} mein jod diya."),
    "on_screen": ("The full answer is on your screen.", "Poora jawab screen par hai."),
}

_Q_HI = {
    ("payment_account", "expense"): "Yeh paisa kis account se gaya?",
    ("payment_account", "income"): "Paisa kis account mein aaya?",
    ("payment_account", "transfer"): "Paisa kis account se nikla?",
    ("transfer_to_account", "transfer"): "Paisa kis account mein gaya?",
    ("category_account", "expense"): "Yeh kis cheez ke liye tha?",
    ("category_account", "claim"): "Yeh kis cheez ke liye tha?",
    ("category_account", "bill"): "Yeh bill kis cheez ka hai?",
    ("category_account", "income"): "Yeh kis tarah ki income hai?",
    ("category_account", "invoice"): "Yeh kis tarah ki income hai?",
    ("counterparty", "bill"): "Vendor kaun hai?",
    ("counterparty", "invoice"): "Customer kaun hai?",
}
_Q_HI_ANY = {"kind": "Yeh kis tarah ki entry hai? Kharcha, aamdani, ya transfer?", "amount_minor": "Kitni rakam thi?",
             "tax_rate_bps": "GST rate kitna lagega?"}
FIELD_NAMES = {"amount_minor": ("amount", "Amount"), "payment_account": ("account", "Account"), "category_account": ("category", "Category"),
               "entry_date": ("date", "Tarikh"), "counterparty": ("name", "Naam"), "kind": ("type", "Type"),
               "transfer_to_account": ("destination account", "Destination account"), "tax_rate_bps": ("GST rate", "GST rate")}


def say(key: str, hinglish: bool, **values: Any) -> str:
    return _P[key][1 if hinglish else 0].format(**values)


def question(clarification: dict[str, Any], kind: str, hinglish: bool) -> str:
    english = str(clarification.get("question") or "")
    if not hinglish:
        return english
    name = str(clarification.get("field"))
    return _Q_HI.get((name, kind)) or _Q_HI_ANY.get(name) or english


def field_name(name: str, hinglish: bool) -> str:
    return FIELD_NAMES.get(name, (name, name))[1 if hinglish else 0]


def join(labels: list[str], hinglish: bool) -> str:
    if len(labels) < 2:
        return "".join(labels)
    return ", ".join(labels[:-1]) + (" ya " if hinglish else " or ") + labels[-1]


_THINGS = {"invoice": ("the invoice", "Invoice"), "serial": ("the serial number", "Serial number"), "brand": ("the brand and model", "Brand aur model"),
           "warranty": ("the warranty", "Warranty"), "entry": ("this entry", "Is entry")}


def thing(name: str, hinglish: bool) -> str:
    return _THINGS[name][1 if hinglish else 0]
