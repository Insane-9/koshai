import type { Metadata } from "next";
import { cookies } from "next/headers";
import Link from "next/link";
import { redirect } from "next/navigation";
import { Wordmark } from "@/components/brand";
import { DashboardDemo } from "@/components/landing/dashboard-demo";
import { SurpriseStory } from "@/components/landing/surprise-story";
import { AboutNames, AboutTeam } from "@/components/settings/about";
import { ThemeMenu } from "@/components/theme-menu";
import { getBackendUrl } from "@/lib/backend-url";

export const metadata: Metadata = {
  title: { absolute: "KoshAI: ₹10 lakh tax due in 10 days. Did you know?" },
  description: "See every tax, bill and salary weeks before it is due, and get late customers to pay in time. Just talk to KoshAI, in your own language.",
};

const LINK = "inline-flex items-center justify-center rounded-[10px] font-medium transition-colors";
const PRIMARY = `${LINK} bg-ink text-ink-inverse hover:bg-ink-2`;
const PLAIN = `${LINK} text-ink-2 hover:bg-surface-3 hover:text-ink`;

const HEADING = "display text-[36px] leading-tight text-ink sm:text-[44px]";

const PROMISES: { title: string; text: string; said: string; answer: string }[] = [
  { title: "Say it. It is written.", text: "No typing and no accounting words. Say what you paid or received, and it goes into proper books after you say yes.",
    said: "Ramesh ko 5,000 diye, cash", answer: "Paid ₹5,000 to Ramesh, from cash. Shall I save it?" },
  { title: "See trouble early.", text: "Your bills, salaries, taxes and customers on one line, day by day. You see the bad day weeks before it comes.",
    said: "Will I have enough for the GST?", answer: "You will be ₹3,60,000 short on the 20th. Meridian Cafés is 18 days late with ₹4,20,000." },
  { title: "Get paid without the awkward call.", text: "Send one link on WhatsApp. Your customer picks the day they will pay, in their own language, and your plan updates.",
    said: "Who is late to pay me?", answer: "Meridian Cafés, ₹4,20,000, 18 days late." },
];

const MOMENTS = [
  ["Talk through your whole day", "Speak for a few minutes on the way home. KoshAI splits it into separate entries for you to check."],
  ["Photograph the bill", "It reads the amount and the GST, and tells you if you have already entered that bill."],
  ["Changed bank details are stopped", "If a supplier’s account number changes, payment to it waits until people confirm it is real."],
];

const COMPARE: [string, string, string][] = [
  ["To begin, you need", "Tally, and someone who runs it", "Nothing. Your books start here, and go to Tally or Zoho Books when your CA asks"],
  ["Your part", "Upload statements, then check the categories", "Say what happened, in any of 11 languages"],
  ["It tells you", "What already happened", "What is due in the next 90 days, and what to do today"],
  ["Late customers", "A list of who is late", "A link that gets you a date"],
];

/** One sentence, "Paid Ramesh 5,000 rupees", in every language Mira works in. */
const LANGUAGES = [
  ["English", "en", "Paid Ramesh 5,000 rupees"],
  ["Hindi", "hi", "रमेश को 5,000 रुपये दिए"],
  ["Bengali", "bn", "রমেশকে 5,000 টাকা দিয়েছি"],
  ["Tamil", "ta", "ரமேஷுக்கு 5,000 ரூபாய் கொடுத்தேன்"],
  ["Telugu", "te", "రమేష్‌కి 5,000 రూపాయలు ఇచ్చాను"],
  ["Marathi", "mr", "रमेशला 5,000 रुपये दिले"],
  ["Gujarati", "gu", "રમેશને 5,000 રૂપિયા આપ્યા"],
  ["Kannada", "kn", "ರಮೇಶ್‌ಗೆ 5,000 ರೂಪಾಯಿ ಕೊಟ್ಟೆ"],
  ["Malayalam", "ml", "രമേശിന് 5,000 രൂപ കൊടുത്തു"],
  ["Punjabi", "pa", "ਰਮੇਸ਼ ਨੂੰ 5,000 ਰੁਪਏ ਦਿੱਤੇ"],
  ["Odia", "or", "ରମେଶଙ୍କୁ 5,000 ଟଙ୍କା ଦେଲି"],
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
    return res.ok && !((await res.json()) as { is_demo?: boolean }).is_demo; // a visitor in the demo may still read this page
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
          <a href="#how" className={`${PLAIN} h-10 px-4 text-sm max-md:hidden`}>How it works</a>
          <Link href="/guide" className={`${PLAIN} h-10 px-2.5 text-sm sm:px-4`}>Guide</Link>
          <a href="#team" className={`${PLAIN} h-10 px-4 text-sm max-md:hidden`}>Meet the team</a>
          <ThemeMenu />
          <Link href="/login" className={`${PLAIN} h-10 whitespace-nowrap px-2.5 text-sm sm:px-4`}>Sign in</Link>
          <Link href="/signup" className={`${PRIMARY} h-10 max-sm:hidden whitespace-nowrap px-4 text-sm`}>Create account</Link>
        </nav>
      </header>

      <main id="main">
        <section className="khata text-[#fff6ec]">
          <div className="mx-auto grid max-w-[1120px] items-center gap-10 px-5 py-12 sm:px-8 sm:py-16 lg:grid-cols-[1fr_1fr] lg:gap-16 lg:py-20">
            <div className="animate-rise">
              <h1 className="display text-balance text-[50px] leading-[0.98] sm:text-[70px] lg:text-[76px]"><span className="sm:whitespace-nowrap"><span className="whitespace-nowrap">₹10 lakh tax</span><br /><span className="whitespace-nowrap">due in 10 days.</span><br />Did you know?</span></h1>
              <p className="mt-6 max-w-[40ch] text-[18px] leading-relaxed text-[#fbdcd2]">KoshAI shows every tax, bill and salary weeks before it is due, and helps you get late customers to pay in time. You just talk to it.</p>
              <div className="mt-8 flex flex-wrap gap-3">
                <Link href="/try" className={`${LINK} h-12 bg-[#fff6ec] px-6 text-[15px] text-[#7c1018] hover:bg-white`}>Try it now</Link>
                <a href="#how" className={`${LINK} h-12 border border-[#d98a84] px-6 text-[15px] text-[#fff6ec] hover:bg-white/10`}>How it works</a>
              </div>
            </div>
            <SurpriseStory />
          </div>
        </section>

        <section id="how" className="mx-auto max-w-[1120px] scroll-mt-4 px-5 py-16 sm:px-8 sm:py-24" aria-label="How it works">
          {PROMISES.map(({ title, text, said, answer }) => (
            <div key={title} className="grid items-center gap-6 border-t border-line-strong py-10 first:border-t-0 first:pt-0 last:pb-0 lg:grid-cols-2 lg:gap-16">
              <div>
                <h2 className={HEADING}>{title}</h2>
                <p className="mt-3 max-w-[46ch] text-[16px] leading-relaxed text-ink-2">{text}</p>
              </div>
              <div className="space-y-3 text-[16px] leading-snug">
                <p className="ml-auto w-fit max-w-[88%] rounded-[16px] rounded-br-[4px] border border-accent-line bg-accent-soft px-4 py-3 text-ink">{said}</p>
                <p className="w-fit max-w-[88%] rounded-[16px] rounded-bl-[4px] border border-line bg-surface px-4 py-3 text-ink">{answer}</p>
              </div>
            </div>
          ))}
        </section>

        <section className="border-y border-line bg-surface-2" aria-labelledby="dashboard-title">
          <div className="mx-auto max-w-[1120px] px-5 py-16 sm:px-8 sm:py-24">
            <h2 id="dashboard-title" className={HEADING}>A dashboard that does what you say</h2>
            <p className="mt-4 max-w-[58ch] text-[16px] leading-relaxed text-ink-2">No settings to hunt for. Tell it what you care about and it rearranges itself. Try it here.</p>
            <DashboardDemo />
          </div>
        </section>

        <section className="mx-auto max-w-[1120px] px-5 pt-16 sm:px-8 sm:pt-24" aria-labelledby="more">
          <h2 id="more" className={HEADING}>One person, a whole finance team</h2>
          <dl className="mt-9 grid gap-x-10 gap-y-8 border-t border-line-strong pt-7 md:grid-cols-3">
            {MOMENTS.map(([name, what]) => (
              <div key={name}>
                <dt className="text-[20px] font-semibold leading-snug tracking-tight text-ink">{name}</dt>
                <dd className="mt-2 text-[15px] leading-relaxed text-ink-2">{what}</dd>
              </div>
            ))}
          </dl>
        </section>

        <section className="mx-auto max-w-[1120px] px-5 pt-16 sm:px-8 sm:pt-24" aria-labelledby="compare">
          <h2 id="compare" className={HEADING}>No accountant yet? Start here.</h2>
          <p className="mt-4 max-w-[58ch] text-[16px] leading-relaxed text-ink-2">Many AI accounting tools help an accountant type less. KoshAI helps the founder know more.</p>
          <div role="table" aria-label="Tools made for accountants compared with KoshAI" className="mt-9 text-[15.5px] leading-snug">
            <div role="row" className="hidden gap-8 border-b border-line-strong pb-3 text-[14px] md:grid md:grid-cols-[180px_1fr_1.25fr]">
              <span role="columnheader" /><span role="columnheader" className="text-ink-3">Made for accountants</span><span role="columnheader" className="font-semibold text-ink">KoshAI, made for founders</span>
            </div>
            {COMPARE.map(([what, them, us]) => (
              <div role="row" key={what} className="grid gap-x-8 gap-y-1.5 border-b border-line py-5 md:grid-cols-[180px_1fr_1.25fr]">
                <span role="rowheader" className="text-ink-2 max-md:text-[14px]">{what}</span>
                <span role="cell" className="text-ink-3"><span className="md:hidden">Others: </span>{them}</span>
                <span role="cell" className="font-medium text-ink"><span className="md:hidden">KoshAI: </span>{us}</span>
              </div>
            ))}
          </div>
        </section>

        <section className="mx-auto max-w-[1120px] px-5 py-16 sm:px-8 sm:py-24" aria-labelledby="languages">
          <h2 id="languages" className={HEADING}>In the language you think in</h2>
          <p className="mt-4 max-w-[58ch] text-[15.5px] leading-relaxed text-ink-2">Speak or type. Mira, the voice of KoshAI, answers in the same language, and nothing is saved until you say yes.</p>
          <ul className="mt-9 grid gap-x-10 border-t border-line-strong sm:grid-cols-2 lg:grid-cols-3">
            {LANGUAGES.map(([name, code, line]) => (
              <li key={code} className="border-b border-line py-5">
                <p className="text-[13px] text-ink-3">{name}</p>
                <p lang={code} className="mt-1 text-[18px] leading-snug text-ink">{line}</p>
              </li>
            ))}
          </ul>
        </section>

        <section id="features" className="scroll-mt-4 border-y border-line bg-surface" aria-labelledby="features-title">
          <div className="mx-auto max-w-[1120px] px-5 py-16 sm:px-8 sm:py-24">
            <h2 id="features-title" className={HEADING}>The rest is handled too</h2>
            <p className="mt-4 max-w-[58ch] text-[16px] leading-relaxed text-ink-2">When you need more than one answer, a full finance office is behind it. Open what you care about.</p>
            <div className="mt-8 border-b border-line-strong">
              {AREAS.map(({ title, text, items }) => (
                <details key={title} className="group border-t border-line-strong">
                  <summary className="flex cursor-pointer list-none items-center justify-between gap-4 py-5 [&::-webkit-details-marker]:hidden">
                    <span><span className="block text-[20px] font-semibold tracking-tight text-ink">{title}</span><span className="mt-0.5 block text-[14.5px] text-ink-2">{text}</span></span>
                    <span aria-hidden="true" className="text-[26px] font-light leading-none text-ink-3 transition-transform group-open:rotate-45">+</span>
                  </summary>
                  <dl className="grid gap-x-10 gap-y-5 pb-7 sm:grid-cols-2">
                    {items.map(([name, what]) => (
                      <div key={name}>
                        <dt className="text-[15px] font-medium text-ink">{name}</dt>
                        <dd className="mt-0.5 text-[14px] leading-relaxed text-ink-2">{what}</dd>
                      </div>
                    ))}
                  </dl>
                </details>
              ))}
            </div>
          </div>
        </section>

        <section id="about" aria-labelledby="about-title">
          <div className="mx-auto max-w-[1120px] px-5 py-16 sm:px-8 sm:py-20">
            <h2 id="about-title" className={`${HEADING} mb-9`}>About KoshAI</h2>
            <AboutNames />
            <div id="team" className="scroll-mt-4 pt-16 sm:pt-20">
              <h2 className={`${HEADING} mb-9`}>Meet the team</h2>
              <AboutTeam heading={false} />
            </div>
          </div>
        </section>

        <section className="khata text-[#fff6ec]">
          <div className="mx-auto flex max-w-[1120px] flex-wrap items-center justify-between gap-6 px-5 py-14 sm:px-8 sm:py-16">
            <h2 className="display text-[36px] leading-tight sm:text-[52px]">No more surprises.</h2>
            <Link href="/try" className={`${LINK} h-12 bg-[#fff6ec] px-6 text-[15px] text-[#7c1018] hover:bg-white`}>Try it now</Link>
          </div>
        </section>
      </main>

      <footer>
        <div className="mx-auto flex max-w-[1120px] flex-wrap items-center justify-between gap-4 px-5 py-7 text-[13px] text-ink-3 sm:px-8">
          <Wordmark size={22} />
          <Link href="/guide" className="py-2 font-medium text-ink-2 hover:text-ink">How to use KoshAI</Link>
          <p>Decision support, not a substitute for your Chartered Accountant.</p>
        </div>
      </footer>
    </div>
  );
}
