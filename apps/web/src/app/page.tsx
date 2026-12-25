import type { Metadata } from "next";
import { cookies } from "next/headers";
import Image from "next/image";
import Link from "next/link";
import { redirect } from "next/navigation";
import homeDark from "@/assets/home-dark.webp";
import homeLight from "@/assets/home-light.webp";
import { MiraMark, Wordmark } from "@/components/brand";
import { AboutNames, AboutTeam } from "@/components/settings/about";
import { ThemeMenu } from "@/components/theme-menu";
import { getBackendUrl } from "@/lib/backend-url";

export const metadata: Metadata = {
  title: { absolute: "KoshAI: your treasury, with a voice" },
  description: "Books, bills, payroll, tax dates, contracts and approvals for Indian businesses, run by voice in English, Hindi, Bengali, Tamil, Telugu or Marathi.",
};

const LINK = "inline-flex items-center justify-center rounded-[10px] font-medium transition-colors";
const PRIMARY = `${LINK} bg-ink text-ink-inverse hover:bg-ink-2`;
const PLAIN = `${LINK} text-ink-2 hover:bg-surface-3 hover:text-ink`;

const HEADING = "display text-[36px] leading-tight text-ink sm:text-[44px]";

const SAY = [
  ["Paid 5,000 for office chairs", "Mira drafts the entry and reads it back. Say yes and it is in the books."],
  ["Who owes me money?", "She answers from your invoices, with the figures checked against your ledger."],
  ["Remind me to upload the bill tomorrow at 10", "She sets the reminder, and adds the bill to the right entry when you have it."],
  ["Ramesh ko 5000 diye", "Hindi and Hinglish work the same way, spoken or typed."],
];

/** One sentence, "Paid Ramesh 5,000 rupees", in every language Mira works in. */
const LANGUAGES = [
  ["English", "en", "Paid Ramesh 5,000 rupees"],
  ["Hindi", "hi", "रमेश को 5,000 रुपये दिए"],
  ["Bengali", "bn", "রমেশকে 5,000 টাকা দিয়েছি"],
  ["Tamil", "ta", "ரமேஷுக்கு 5,000 ரூபாய் கொடுத்தேன்"],
  ["Telugu", "te", "రమేష్‌కి 5,000 రూపాయలు ఇచ్చాను"],
  ["Marathi", "mr", "रमेशला 5,000 रुपये दिले"],
];

const AREAS: { title: string; text: string; items: [string, string][] }[] = [
  { title: "Your books", text: "Proper double-entry accounts that show if anyone has tampered with them.", items: [
    ["Reports", "Balance sheet, profit and loss, cash flow, Schedule III and ratios"],
    ["Planning", "Budgets, cost centres, forecasts and runway"],
    ["Month and year end", "A closing checklist, opening balances and exchange rates"],
    ["Your dashboard, your way", "Rearrange it by asking, with saved versions"],
  ] },
  { title: "Money in and out", text: "From the first bill to the matched payment.", items: [
    ["Bills", "GST and TDS worked out, duplicates caught"],
    ["Invoices", "Credit notes, receipts and who is late to pay"],
    ["Cards", "Any bank's card, matched to bills, with subscriptions spotted"],
    ["Connected accounts", "Mailboxes, payment channels and banks in one transaction list"],
  ] },
  { title: "People and paperwork", text: "Pay your team, and put it in writing.", items: [
    ["Payroll", "PF, ESI, professional tax and salary TDS, with payslips and a bank file"],
    ["Claims and advances", "Receipts, spending limits, and recovery through salary"],
    ["Contracts", "Offer letters and agreements from templates, signed online"],
    ["Reminders", "For missing bills and details, in your own words"],
  ] },
  { title: "Tax and advice", text: "Ready for your Chartered Accountant.", items: [
    ["CA Copilot", "Tax and company-law questions answered with their sources"],
    ["Due dates", "GST, TDS, PF and company filings in one calendar, to confirm with your CA"],
    ["What if", "See what a hire or a fundraise does to your cash and your filings"],
    ["Review brief", "A PDF of red flags and open points for your CA"],
  ] },
  { title: "Control", text: "Checks that run whether or not anyone is looking.", items: [
    ["Approvals", "A second person signs off, with limits, stand-ins and escalation"],
    ["Continuous audit", "Looks for duplicates, odd amounts and altered records"],
    ["Fraud protection", "Changed bank details are frozen until people confirm them"],
    ["Workflows", "Describe a rule in plain words, test it, then switch it on"],
  ] },
];

/** Only a session the API accepts counts: an expired cookie must not hide this page behind the sign-in form. */
async function signedIn(): Promise<boolean> {
  const jar = await cookies();
  const cookie = ["__Host-kosh_sid", "kosh_sid"].flatMap((name) => jar.get(name) ?? [])[0];
  if (!cookie) return false;
  try {
    const res = await fetch(new URL("/api/v1/auth/session", getBackendUrl()), {
      headers: { cookie: `${cookie.name}=${cookie.value}` }, cache: "no-store", signal: AbortSignal.timeout(2000),
    });
    return res.ok;
  } catch {
    return false;
  }
}

/** The public front door. Someone already signed in goes straight to their books. */
export default async function Landing() {
  if (await signedIn()) redirect("/home");

  return (
    <div className="min-h-dvh bg-bg">
      <header className="mx-auto flex max-w-[1120px] items-center justify-between gap-3 px-5 py-5 sm:px-8">
        <Wordmark />
        <nav aria-label="Main" className="flex items-center gap-1">
          <a href="#features" className={`${PLAIN} h-10 px-4 text-sm max-md:hidden`}>Features</a>
          <a href="#team" className={`${PLAIN} h-10 px-4 text-sm max-md:hidden`}>Meet the team</a>
          <ThemeMenu />
          <Link href="/login" className={`${PLAIN} h-10 whitespace-nowrap px-2.5 text-sm sm:px-4`}>Sign in</Link>
          <Link href="/signup" className={`${PRIMARY} h-10 max-[379px]:hidden whitespace-nowrap px-3.5 text-sm sm:px-4`}>Create account</Link>
        </nav>
      </header>

      <main id="main">
        <section className="mx-auto grid max-w-[1120px] items-center gap-12 px-5 pb-20 pt-12 sm:px-8 sm:pt-20 lg:grid-cols-[1.05fr_1fr] lg:gap-16 lg:pb-28">
          <div className="animate-rise">
            <h1 className="display text-[52px] leading-[1.02] text-ink sm:text-[72px]">Your treasury,<br /><em className="text-accent">with a voice.</em></h1>
            <p className="mt-6 max-w-[46ch] text-[17px] leading-relaxed text-ink-2">KoshAI runs the money side of an Indian business: books, bills, payroll, tax dates, contracts and approvals. Just say what happened, in your own language.</p>
            <div className="mt-8 flex flex-wrap gap-3">
              <Link href="/signup" className={`${PRIMARY} h-12 px-6 text-[15px]`}>Create account</Link>
              <Link href="/login" className={`${LINK} h-12 border border-line-strong px-6 text-[15px] text-ink hover:bg-surface-2`}>Sign in</Link>
            </div>
          </div>
          <Specimen />
        </section>

        <section className="mx-auto max-w-[1120px] px-5 pb-20 sm:px-8 lg:pb-28" aria-label="The home screen">
          <figure>
            <div className="overflow-hidden rounded-[16px] border border-line-strong shadow-lg">
              <Image src={homeLight} alt="KoshAI's home screen: cash in the bank, this month's revenue and spending, and what needs attention" sizes="(max-width: 1120px) 100vw, 1056px" className="h-auto w-full dark:hidden" />
              <Image src={homeDark} alt="KoshAI's home screen: cash in the bank, this month's revenue and spending, and what needs attention" sizes="(max-width: 1120px) 100vw, 1056px" className="hidden h-auto w-full dark:block" />
            </div>
            <figcaption className="mt-3 text-[12.5px] text-ink-3">The home screen, with an invented company.</figcaption>
          </figure>
        </section>

        <section className="border-y border-line bg-surface" aria-labelledby="mira">
          <div className="mx-auto grid max-w-[1120px] gap-10 px-5 py-16 sm:px-8 sm:py-20 lg:grid-cols-[0.8fr_1.2fr] lg:gap-16">
            <div>
              <MiraMark size={52} />
              <h2 id="mira" className={`${HEADING} mt-5`}>Talk to Mira</h2>
              <p className="mt-4 max-w-[42ch] text-[15.5px] leading-relaxed text-ink-2">Mira is the assistant inside KoshAI. Hold a key and speak, type, or switch on “Hey Mira”.</p>
            </div>
            <ul>
              {SAY.map(([line, what]) => (
                <li key={line} className="border-t border-line py-5 first:border-t-0 first:pt-0">
                  <p className="text-[19px] leading-snug text-ink">“{line}”</p>
                  <p className="mt-1.5 text-[14.5px] leading-relaxed text-ink-2">{what}</p>
                </li>
              ))}
            </ul>
          </div>
        </section>

        <section className="mx-auto max-w-[1120px] px-5 pt-16 sm:px-8 sm:pt-20" aria-labelledby="languages">
          <h2 id="languages" className={HEADING}>Say it your way</h2>
          <p className="mt-4 max-w-[58ch] text-[15.5px] leading-relaxed text-ink-2">Speak or type, and Mira answers in the same language. She shows the amount in figures, and nothing is saved until you say yes.</p>
          <ul className="mt-9 grid gap-x-10 border-t border-line-strong sm:grid-cols-2 lg:grid-cols-3">
            {LANGUAGES.map(([name, code, line]) => (
              <li key={code} className="border-b border-line py-5">
                <p className="text-[13px] text-ink-3">{name}</p>
                <p lang={code} className="mt-1 text-[18px] leading-snug text-ink">{line}</p>
              </li>
            ))}
          </ul>
        </section>

        <section id="features" className="mx-auto max-w-[1120px] scroll-mt-4 px-5 py-16 sm:px-8 sm:py-20" aria-labelledby="features-title">
          <h2 id="features-title" className={HEADING}>What KoshAI does</h2>
          <div className="mt-10">
            {AREAS.map(({ title, text, items }) => (
              <section key={title} className="grid gap-6 border-t border-line-strong py-9 lg:grid-cols-[0.8fr_2fr] lg:gap-12">
                <div>
                  <h3 className="text-[20px] font-semibold tracking-tight text-ink">{title}</h3>
                  <p className="mt-1.5 max-w-[36ch] text-[14.5px] leading-relaxed text-ink-2">{text}</p>
                </div>
                <dl className="grid gap-x-10 gap-y-6 sm:grid-cols-2">
                  {items.map(([name, what]) => (
                    <div key={name}>
                      <dt className="text-[15px] font-medium text-ink">{name}</dt>
                      <dd className="mt-0.5 text-[14px] leading-relaxed text-ink-2">{what}</dd>
                    </div>
                  ))}
                </dl>
              </section>
            ))}
          </div>
        </section>

        <section id="about" className="border-t border-line" aria-labelledby="about-title">
          <div className="mx-auto max-w-[1120px] px-5 py-16 sm:px-8 sm:py-20">
            <h2 id="about-title" className={`${HEADING} mb-9`}>About KoshAI</h2>
            <AboutNames />
            <div id="team" className="scroll-mt-4 pt-16 sm:pt-20">
              <h2 className={`${HEADING} mb-9`}>Meet the team</h2>
              <AboutTeam heading={false} />
            </div>
          </div>
        </section>

        <section className="border-t border-line bg-surface">
          <div className="mx-auto flex max-w-[1120px] flex-wrap items-center justify-between gap-6 px-5 py-14 sm:px-8">
            <h2 className={HEADING}>Open your books</h2>
            <Link href="/signup" className={`${PRIMARY} h-12 px-6 text-[15px]`}>Create account</Link>
          </div>
        </section>
      </main>

      <footer className="border-t border-line">
        <div className="mx-auto flex max-w-[1120px] flex-wrap items-center justify-between gap-4 px-5 py-7 text-[13px] text-ink-3 sm:px-8">
          <Wordmark size={22} />
          <p>Decision support, not a substitute for your Chartered Accountant.</p>
        </div>
      </footer>
    </div>
  );
}

/** One spoken line becoming one entry: the whole product in a picture. */
function Specimen() {
  return (
    <figure className="animate-rise" style={{ animationDelay: "120ms" }}>
      <div className="ml-auto w-fit max-w-[88%] rounded-[18px] rounded-br-[4px] border border-accent-line bg-accent-soft px-5 py-3.5 text-[16px] text-ink">“Paid AWS dedh lakh from HDFC card”</div>
      <div className="mt-4 flex items-start gap-3">
        <MiraMark size={34} className="mt-1 shrink-0" />
        <div className="min-w-0 flex-1 overflow-x-auto rounded-[18px] rounded-tl-[4px] border border-line bg-surface shadow-md">
          <p className="px-5 pb-3 pt-4 text-[15px] text-ink">Here is the entry. Shall I record it?</p>
          <table className="w-full border-y border-line text-left text-[13.5px]">
            <thead className="text-[12px] text-ink-3"><tr><th scope="col" className="py-2 pl-5 font-medium">Account</th><th scope="col" className="py-2 text-right font-medium">Debit</th><th scope="col" className="py-2 pr-5 text-right font-medium">Credit</th></tr></thead>
            <tbody className="text-ink">
              <tr className="border-t border-line"><td className="py-2.5 pl-5">Cloud and Hosting</td><td className="num py-2.5 text-right">₹1,50,000</td><td /></tr>
              <tr className="border-t border-line"><td className="py-2.5 pl-5">Credit Card Payable</td><td /><td className="num py-2.5 pr-5 text-right">₹1,50,000</td></tr>
            </tbody>
          </table>
          <p className="px-5 py-3 text-[13px] text-ink-3">Nothing is recorded until you say yes.</p>
        </div>
      </div>
      <figcaption className="mt-3 text-right text-[12.5px] text-ink-3">An example</figcaption>
    </figure>
  );
}
