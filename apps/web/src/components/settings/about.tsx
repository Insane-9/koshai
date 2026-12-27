import { ArrowUpRight, CircleCheck, Landmark, ShieldCheck, type LucideIcon } from "lucide-react";
import Image from "next/image";
import type { ReactNode } from "react";
import developer from "@/assets/developer.webp";
import { Mark, MiraMark } from "@/components/brand";

const CARD = "rounded-[20px] border border-line bg-surface";
const EYEBROW = "text-[11px] font-semibold uppercase tracking-[0.12em] text-ink-3";
const DISPLAY = "font-[family-name:var(--font-display)] tracking-tight text-ink";

const PROMISES: { icon: LucideIcon; title: string; text: string }[] = [
  { icon: CircleCheck, title: "You say yes first", text: "Mira prepares an entry and reads it back. Nothing is recorded until you agree." },
  { icon: Landmark, title: "Figures come from your books", text: "AI listens, reads and suggests. The sums and the ledger are never left to it." },
  { icon: ShieldCheck, title: "Locked twice", text: "Your password, and a code from your authenticator app at every sign-in once you set it up." },
];

const BACKGROUND = [
  { label: "Current role", value: "Full Stack Engineer, Purviv Labs, Bengaluru (since April 2026)" },
  { label: "Education", value: "B.Tech, Electronics and Communication, IIIT Naya Raipur (2024)" },
  { label: "Research", value: "5 patents and 10 publications in AI, blockchain and cryptography" },
  { label: "Earlier", value: "Research Assistant, NIT Durgapur. Finalist, ETHOnline 2023" },
];
const SKILLS = [
  { label: "Full stack", value: "React, Next.js, TypeScript, Node.js, PostgreSQL, MongoDB" },
  { label: "AI and automation", value: "LLM integrations, RAG pipelines, AI agents, LangChain, n8n" },
  { label: "Cloud", value: "AWS, Docker, Vercel" },
  { label: "Web3", value: "Solana, Rust, Anchor, zero-knowledge proofs" },
];
const LINKS = [
  { label: "Website", href: "https://sohambanerg.vercel.app/" },
  { label: "LinkedIn", href: "https://www.linkedin.com/in/insane9" },
  { label: "GitHub", href: "https://github.com/Insane-9" },
];

function Name({ mark, name, meaning, children }: { mark: ReactNode; name: ReactNode; meaning: ReactNode; children: ReactNode }) {
  return (
    <section className={`${CARD} p-6 sm:p-7`}>
      {mark}
      <h3 className="mt-5 text-[19px] font-semibold tracking-tight text-ink">{name}</h3>
      <p className="mt-1 text-[13px] text-ink-3">{meaning}</p>
      <p className="mt-4 text-[14px] leading-relaxed text-ink-2">{children}</p>
    </section>
  );
}

function Facts({ items }: { items: { label: string; value: string }[] }) {
  return (
    <dl className="mt-3 grid gap-x-8 gap-y-4 border-t border-line pt-4 sm:grid-cols-2">
      {items.map(({ label, value }) => (
        <div key={label}>
          <dt className="text-[12px] text-ink-3">{label}</dt>
          <dd className="mt-0.5 text-[13px] leading-snug text-ink">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

const Initial = ({ children }: { children: string }) => <strong className="font-semibold text-accent">{children}</strong>;

/** What the names mean and what KoshAI promises. The one place that spells Mira out. */
export function AboutNames() {
  return (
    <div className="space-y-4">
      <div className="grid gap-4 md:grid-cols-2">
        <Name mark={<Mark size={52} />} name={<>Kosh<span className="text-accent">AI</span></>} meaning={<><span lang="hi">कोष</span>, a treasury or storehouse</>}>
          Keeps your books, bills, payroll, contracts and approvals together, in a ledger that shows if anyone has tampered with it.
        </Name>
        <Name mark={<MiraMark size={52} />} name="Mira" meaning={<><Initial>M</Initial>emory and <Initial>I</Initial>ntelligence <Initial>R</Initial>epository of <Initial>A</Initial>nswers</>}>
          The assistant you talk to. Tell Mira what you spent or earned, or ask about your cash, dues and profit.
        </Name>
      </div>

      <section className={`${CARD} grid divide-y divide-line md:grid-cols-3 md:divide-x md:divide-y-0`} aria-label="How KoshAI works for you">
        {PROMISES.map(({ icon: Icon, title, text }) => (
          <div key={title} className="p-6">
            <Icon className="h-5 w-5 text-accent" aria-hidden="true" />
            <h3 className="mt-3 text-[14px] font-semibold text-ink">{title}</h3>
            <p className="mt-1.5 text-[13px] leading-relaxed text-ink-2">{text}</p>
          </div>
        ))}
      </section>
    </div>
  );
}

/** Who builds KoshAI. `heading` is off where the page already says "Meet the team". */
export function AboutTeam({ heading = true }: { heading?: boolean }) {
  return (
      <section className={`${CARD} flex flex-col gap-6 p-6 sm:flex-row sm:items-start sm:gap-9 sm:p-8`}>
        <Image src={developer} alt="Soham Banerjee, developer of KoshAI" unoptimized className="aspect-square w-full max-w-[220px] shrink-0 rounded-[18px] border border-line object-cover" />
        <div className="min-w-0">
          {heading && <p className={`${EYEBROW} mb-3`}>Meet the team</p>}
          <h3 className={`${DISPLAY} text-[32px] leading-tight`}>Soham Banerjee</h3>
          <p className="text-[14px] font-medium text-accent">Developer, KoshAI</p>
          <p className="mt-4 max-w-[52ch] text-[14px] leading-relaxed text-ink-2">
            Soham is a full-stack engineer who works across web apps, AI and cloud systems. KoshAI comes from one idea: keeping your books should be as easy as saying what happened, and you should always have the final word.
          </p>
          <Facts items={BACKGROUND} />
          <h4 className="mt-6 text-[14px] font-semibold text-ink">Expertise</h4>
          <Facts items={SKILLS} />
          <ul className="mt-6 flex flex-wrap gap-2">
            {LINKS.map(({ label, href }) => (
              <li key={label}>
                <a href={href} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 rounded-full border border-line px-3 py-1.5 text-[13px] font-medium text-ink-2 transition-colors hover:border-line-strong hover:text-ink">
                  {label} <ArrowUpRight className="h-3.5 w-3.5" aria-hidden="true" /><span className="sr-only">(opens in a new tab)</span>
                </a>
              </li>
            ))}
          </ul>
        </div>
      </section>
  );
}

/** Settings → About. The public landing page at `/` shows the same two parts. */
export function AboutTab() {
  return (
    <div className="space-y-4">
      <section className={`${CARD} grain relative overflow-hidden px-6 py-10 sm:px-10 sm:py-14`}>
        <p className={EYEBROW}>About KoshAI</p>
        <h2 className={`${DISPLAY} mt-4 text-[36px] leading-[1.08] sm:text-[52px]`}>Know if your money will last.</h2>
        <p className="mt-5 max-w-[54ch] text-[15px] leading-relaxed text-ink-2">
          KoshAI is a financial home for Indian businesses. Say what happened in English or any of ten Indian languages, and your books keep up.
        </p>
      </section>
      <AboutNames />
      <AboutTeam />
    </div>
  );
}
