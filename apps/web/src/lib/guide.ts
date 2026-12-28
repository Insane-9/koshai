/** The guide at /guide. Every name in “quotes” is the real button or menu name in the app. */
export interface Topic {
  id: string;
  title: string;
  /** One line: what this gets you. */
  gain: string;
  steps?: string[];
  /** Sentences that work as typed or spoken to Mira. */
  say?: string[];
  tip?: string;
  open?: { href: string; label: string };
}
export interface Chapter { title: string; topics: Topic[] }

export const GUIDE: Chapter[] = [
  { title: "Start here", topics: [
    { id: "try", title: "Look around without an account", gain: "A sample business, open in one press.",
      steps: ["On the front page press “Try it now”, then “Continue without an account”.", "You get a coffee business of your own, with invented names and amounts. Nobody else sees what you change.", "On “Home”, press one of the sentences under “Start here”. Mira writes the entry, you check it and say yes, and it is in the ledger.", "To keep your own books, press “Create a free account” at the top. The sample closes after a day, and nothing moves over from it."],
      tip: "Connecting real accounts, inviting people and making keys need an account.",
      open: { href: "/try", label: "Try it now" } },
    { id: "first-day", title: "Your first ten minutes", gain: "From nothing to knowing whether your money will last.",
      steps: [
        "Create an account. Scan the QR code with an authenticator app such as Google Authenticator, and keep the recovery codes somewhere safe.",
        "Name your business and press “Open my books”.",
        "Tell Mira what is in the bank, or bring in opening balances under “Month end”.",
        "Add the invoices your customers have not paid, and the bills you have not paid.",
        "Open “Cash plan”. It now shows the day your money runs short, if there is one.",
      ],
      open: { href: "/signup", label: "Create an account" } },
    { id: "mira", title: "Talk to Mira", gain: "Say what happened. Mira writes it in your books after you say yes.",
      steps: [
        "Your browser asks for the microphone when the app opens. Allow it, then say “Hey Mira”, “Hi Mira” or “Hello Mira” any time KoshAI is on your screen.",
        "Or press the orange button, or hold Space on a computer.",
        "Say it your way, in any of eleven languages. If something is missing, Mira asks one question at a time and tells you the choices.",
        "She remembers the chat. After “Ramesh ko 5000 diye” you can just say “usko 2000 aur diye”.",
        "She reads the entry back. Say yes, or tell her what to change.",
      ],
      say: ["Paid 5,000 for office chairs", "Ramesh ko 5000 diye", "Who owes me money?", "Remind me to upload the invoice tomorrow at 10 am"],
      tip: "To change Mira’s voice or switch off “Hey Mira”, open Mira and press “Voice settings”. While it is on, short clips of talk near your device go to Sarvam to check for her name, and are then dropped. Once you talk she keeps listening: talk over her to stop her, and say “I’m done” to finish. The diamond in the corner is Mira: press it to talk, type or switch “Hey Mira” off, and drag it anywhere. If a reply is wrong, press “Report” under it." },
    { id: "whole-day", title: "Tell your whole day", gain: "Speak for up to five minutes and get a list of entries.",
      steps: ["Open “Tell Mira” and press “Tell your whole day”.", "Press “Start talking” and say every payment, one after another.", "Press “I am done”. Check the list, correct what is wrong, and add it."],
      open: { href: "/capture", label: "Open Tell Mira" } },
    { id: "dashboard", title: "Make the dashboard yours", gain: "Ask for the screen you want. No settings to hunt for.",
      steps: ["On “Home”, press “Customise”.", "Type or say what you want. You see a preview, and nothing changes until you keep it.", "Keep as many versions as you like, up to the limit shown, and switch between them."],
      say: ["Put the cash plan on top", "Show the chart as lines", "Hide net burn", "Rename spend to Kharcha"],
      tip: "Reports, Audit, Team and Trust have their own “Customise” button too. Your layouts are kept on that device.",
      open: { href: "/home", label: "Open Home" } },
  ] },
  { title: "Money", topics: [
    { id: "cash-plan", title: "See trouble early", gain: "Your bills, salaries, taxes and customers, day by day, for up to 90 days.",
      steps: ["Open “Cash plan”. The top line says whether your money lasts, and until when.", "Read “what to do”: who to ask for money first, and which bill can wait.", "Press the action beside a late customer to ask when they will pay."],
      tip: "KoshAI also puts a warning in the bell a month before a tax in your books is due, again ten days before, and when money is about to run short. Late money that nobody has promised is never counted as coming in.",
      open: { href: "/cash-plan", label: "Open Cash plan" } },
    { id: "get-paid", title: "Get late customers to pay", gain: "Send one link. The customer picks the day they will pay.",
      steps: ["Open the unpaid invoice under “Get paid” and press “Ask when they will pay”.", "Pick the customer’s language and add a note if you like. KoshAI translates the note.", "Press “Make the link”, then “Open WhatsApp” or “Copy message”.", "To be heard as well, press “Record” under “Add your own voice” and speak for up to half a minute. KoshAI says it in the customer’s language, in your voice. Listen, then press “Put it on the link”.", "The answer appears beside the invoice and in your cash plan."],
      tip: "The customer needs no account. They can also say it is already paid, ask a question, or ask not to be contacted again.",
      open: { href: "/receivables", label: "Open Get paid" } },
    { id: "invoices", title: "Raise an invoice", gain: "GST is worked out for you.",
      steps: ["Add the customer once, with their state and GSTIN.", "Press “New invoice” and fill in the lines. CGST and SGST, or IGST, follow from the state.", "Press “Submit”. The invoice gets its number.", "When money arrives, press “Record receipt”."],
      say: ["Create an invoice"], open: { href: "/receivables", label: "Open Get paid" } },
    { id: "bills", title: "Pay your bills", gain: "Photograph a bill, and never pay it twice.",
      steps: ["Give Mira a photo or PDF, or press “New bill” under “Bills to pay”.", "Check the amount, GST and TDS that KoshAI worked out.", "Submit it. If the same bill is already there, KoshAI says so.", "After paying, press “Record payment”."],
      tip: "If a supplier’s bank details change, payments to them wait until people confirm the change. Call the supplier on a number you already had.",
      open: { href: "/payables", label: "Open Bills to pay" } },
    { id: "cards", title: "Match your cards", gain: "Every card charge tied to a bill or a receipt.",
      steps: ["Add the card with its last four digits only.", "Upload its statement as CSV or PDF. Importing it twice adds nothing.", "Confirm the matches KoshAI suggests. Repeating charges show up as subscriptions."],
      open: { href: "/cards", label: "Open Cards" } },
  ] },
  { title: "People", topics: [
    { id: "salaries", title: "Pay salaries", gain: "PF, ESI, professional tax and TDS worked out, with payslips.",
      steps: ["Under “Salaries”, add each employee, with a salary structure and bank details.", "Press “New run” and pick the month. Enter leave without pay and overtime, then compute.", "Check every payslip, then submit the run for approval.", "Download the “Bank file” for your bank, and record the payout once it is paid."],
      tip: "KoshAI prepares the file. It never moves money itself.", open: { href: "/payroll", label: "Open Salaries" } },
    { id: "claims", title: "Claims and advances", gain: "Pay people back, and recover advances through salary.",
      steps: ["Press “New claim”, add the expenses and their receipts, and submit it.", "Press “New advance” for a salary advance, and choose how many months to recover it over."],
      open: { href: "/people", label: "Open Claims & advances" } },
    { id: "contracts", title: "Contracts", gain: "Offer letters and agreements from templates.",
      steps: ["Press “New contract” and choose a template.", "Fill in the details. KoshAI checks the wording before it can be sent.", "Press “Send for signature”. The other person signs with a code sent to their email."],
      tip: "Have a lawyer look at the wording before you rely on it. Signing codes go by email, which the free public site does not send yet.", open: { href: "/contracts", label: "Open Contracts" } },
    { id: "team", title: "Work with others", gain: "Invite a colleague or your CA, and decide what they can do.",
      steps: ["Under “Team”, invite them by email and pick a role.", "Once a second person can approve, entries wait for that person’s yes under “Approvals”.", "Set limits, so that small amounts need fewer people.", "Someone is slow? Open the request under “Approvals” and press “Remind”."],
      tip: "Invitations go by email, which the free public site does not send yet.",
      open: { href: "/org", label: "Open Team" } },
    { id: "look", title: "Let an agent look into it", gain: "One question, and it checks your invoices, bills, cash, approvals and month end for you.",
      steps: ["On Home, find “Look into it” and press a ready question, or type your own in any language.", "Wait a few seconds. It shows what it has checked.", "Open the page next to each point to act on it."],
      say: ["What needs me today?", "Will my money last this month?", "Who is holding up approvals?"],
      tip: "It only reads what you may read, and cannot approve, post or pay. Type these in “Look into it”, not to Mira.", open: { href: "/home", label: "Open Home" } },
    { id: "assistant", title: "Ask from Sarvam Cowork", gain: "Your own agent tells you what needs you today, alone or in a team.",
      steps: ["Open “Settings”, then “Assistant”, and press “Connect my assistant”.", "In Cowork, open “Connectors”, press “Add Custom MCP”, and use the address, key and instructions shown.", "In a team, the owner first ticks “Let teammates connect their own assistant”. Each person then makes their own connector with their own key, keeps it private, and sees only what their role sees."],
      say: ["What needs me today?", "Who is holding the rent approval?", "What is left before we can close November?"],
      tip: "It can read, remind someone once a day and write drafts. It cannot approve, post or pay. Ask these in Cowork, not to Mira.",
      open: { href: "/settings?tab=assistant", label: "Open Assistant" } },
  ] },
  { title: "Tax and books", topics: [
    { id: "due-dates", title: "Know every due date", gain: "GST, TDS, PF and company filings in one calendar.",
      steps: ["Open “Due dates” and check the facts about your business at the top. Every date follows from them.", "Press “Mark filed” when a filing is done.", "Use “What if” to see what a new hire or raising money would change."],
      tip: "Confirm the dates with your CA. Rates and dates are marked unverified until a CA confirms them.", open: { href: "/compliance", label: "Open Due dates" } },
    { id: "copilot", title: "Ask a tax question", gain: "Answers with their sources, and your own figures.",
      steps: ["Open “CA Copilot” and ask in plain words.", "Open the sources under the answer to read the rule itself."],
      say: ["Do you know the TDS rule for rent?", "What is my cash balance?"], open: { href: "/copilot", label: "Open CA Copilot" } },
    { id: "reports", title: "Reports", gain: "Balance sheet, profit and loss, cash flow and more.",
      steps: ["Open “Reports” and pick one. Change the dates at the top.", "Press “Export CSV” to take it into a spreadsheet."], open: { href: "/reports", label: "Open Reports" } },
    { id: "ca", title: "Hand over to your CA", gain: "Your CA can keep using Tally or Zoho Books.",
      steps: ["Open “Connect accounts” and press “Export books”.", "Choose Tally or Zoho Books, and the dates.", "Send the file to your CA, or invite them to look for themselves."], open: { href: "/integrations", label: "Open Connect accounts" } },
    { id: "month-end", title: "Close the month", gain: "Lock a finished month, so nothing in it changes by accident.",
      steps: ["Open “Month end” and go through the checklist.", "Close the month. To correct something later, post a reversal: the original always stays visible."], open: { href: "/ledger/close", label: "Open Month end" } },
  ] },
  { title: "Staying safe", topics: [
    { id: "sign-in", title: "Signing in", gain: "A password and a code, every time.",
      steps: ["Sign in with your email and password, then the six digits in your authenticator app.", "Not set it up yet? KoshAI reminds you every two days. You can also do it under “Settings”, then “Security”.", "Lost your phone? Use a recovery code.", "Under “Settings” you can see every device that is signed in, and sign it out."], open: { href: "/settings", label: "Open Settings" } },
    { id: "tampering", title: "Spot tampering and fraud", gain: "Every entry is sealed to the one before it.",
      steps: ["Open “Audit” and press “Run scan” to look for duplicates, odd amounts and altered records.", "Look at each finding and say what it turned out to be."], open: { href: "/audit", label: "Open Audit" } },
    { id: "rules", title: "Automatic rules", gain: "Say what should happen, and test it before it runs.",
      steps: ["Open “Automatic rules” and press “New workflow”.", "Describe it in plain words, test it, then switch it on.", "Rules can tell, tag, remind and suggest. They never move money or post an entry by themselves."],
      say: ["When a bill over ₹50,000 is posted, tell the finance manager"], open: { href: "/workflows", label: "Open Automatic rules" } },
    { id: "credits", title: "Your AI credits", gain: "See what is left, and ask for more.",
      steps: ["The number at the top of the screen is what you have left. One credit is about one rupee of AI cost.", "Press it to see what used your credits. Opening pages is free: only speech, answers and reading bills use them.", "When they run out, press “Ask for more credits”. You get an email when the admin adds them.", "Without credits you can still type simple entries, and your books and reports work as before."],
      tip: "While “Hey Mira” is on, talk near your device is checked for her name and uses a little." },
    { id: "your-data", title: "What happens to your data", gain: "You decide what is saved, and you can take it all with you.",
      steps: ["Speech, photos of bills and questions go to Sarvam’s models in India to be read. The sums are done by KoshAI itself, not by AI.", "Nothing Mira prepares reaches your books until you say yes.", "A workspace owner can download a complete archive, or delete the workspace for good."] },
  ] },
];

const plain = (text: string) => text.toLowerCase().normalize("NFKD");

/** Topics that contain every word typed. */
export function findTopics(query: string): Chapter[] {
  const words = plain(query).split(/\s+/).filter(Boolean);
  if (!words.length) return GUIDE;
  return GUIDE.map((c) => ({ ...c, topics: c.topics.filter((t) => {
    const all = plain([c.title, t.title, t.gain, ...(t.steps ?? []), ...(t.say ?? []), t.tip ?? ""].join(" "));
    return words.every((w) => all.includes(w));
  }) })).filter((c) => c.topics.length > 0);
}
