"use client";

import { Check, RotateCcw } from "lucide-react";
import { useEffect, useRef, useState } from "react";

const inr = (n: number) => `₹${n.toLocaleString("en-IN")}`;
const TAX = 1_000_000, BANK = 640_000, LATE = 420_000;

/** The page of an open khata. One tap asks the late customer, and the month works out. Everything here is made up and stays in the browser. */
export function SurpriseStory() {
  const [step, setStep] = useState<"short" | "asked" | "covered">("short");
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const ask = () => { setStep("asked"); timer.current = window.setTimeout(() => setStep("covered"), 1900); };
  const covered = step === "covered";
  const bank = covered ? BANK + LATE : BANK;

  return (
    <figure>
      <div className="khata-page relative rounded-[6px] bg-surface py-6 pl-10 pr-5 text-ink shadow-lg sm:py-8 sm:pl-14 sm:pr-8">
        <div aria-live="polite">
          <p className="text-[15px] text-ink-2">GST due on the 20th, in 10 days</p>
          <p className={`display mt-1 text-[42px] leading-none sm:text-[56px] ${covered ? "text-pos" : "text-neg"}`}>{covered ? "Covered" : `Short by ${inr(TAX - BANK)}`}</p>
        </div>
        <dl className="mt-6 text-[15.5px]">
          <div className="flex justify-between gap-4 border-t border-line py-2.5"><dt className="text-ink-2">Tax to pay</dt><dd className="num font-medium">{inr(TAX)}</dd></div>
          <div className="flex justify-between gap-4 border-t border-line py-2.5"><dt className="text-ink-2">In the bank by then</dt><dd className="num font-medium">{inr(bank)}</dd></div>
          <div className="flex justify-between gap-4 border-y border-line-strong py-2.5"><dt className="text-ink-2">{covered ? "Left over" : "Missing"}</dt><dd className={`num font-semibold ${covered ? "text-pos" : "text-neg"}`}>{inr(Math.abs(bank - TAX))}</dd></div>
        </dl>
        <div className="mt-6 min-h-[128px]">
          {step === "short" && (
            <div className="animate-fade">
              <p className="text-[16px] leading-snug"><span className="font-semibold">Meridian Cafés</span> owes you {inr(LATE)}. It is 18 days late.</p>
              <button type="button" onClick={ask} className="mt-4 h-12 rounded-[10px] bg-ink px-6 text-[15px] font-medium text-ink-inverse transition-colors hover:bg-ink-2">Ask them when they will pay</button>
            </div>
          )}
          {step !== "short" && (
            <div className="space-y-3">
              <p lang="hi" className="ml-auto w-fit max-w-[92%] animate-rise rounded-[14px] rounded-br-[4px] bg-surface-2 px-4 py-2.5 text-[15px] leading-snug">{inr(LATE)} बाकी है। आप किस दिन भुगतान करेंगे?</p>
              {covered ? (
                <div className="flex animate-rise flex-wrap items-center justify-between gap-2">
                  <p className="flex items-center gap-2 text-[15px] font-medium"><Check className="h-4 w-4 text-pos" aria-hidden="true" />Meridian will pay on the 17th</p>
                  <button type="button" onClick={() => setStep("short")} className="flex h-11 items-center gap-1.5 px-1 text-[14px] text-ink-2 hover:text-ink"><RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />Again</button>
                </div>
              ) : <p className="text-[14px] text-ink-3">Waiting for their answer</p>}
            </div>
          )}
        </div>
      </div>
      <figcaption className="mt-3 text-[13px] text-[#f3cfc6]">An example, with an invented company.</figcaption>
    </figure>
  );
}
