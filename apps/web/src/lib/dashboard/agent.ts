/**
 * The layout agent. It turns a request ("cash chart ko upar karo, hide burn") into a new layout.
 *
 * It runs in the browser and has no way to call the API: its only output is a `DashboardSpec`, which is
 * rebuilt by `cleanSpec` before anyone sees it. Requests for new data, endpoints, database changes or
 * code are declined, and a request that mixes them with layout changes is declined as a whole.
 */

import { cleanSpec, cleanTitle, fitSize, originalSpec, sameSpec, SIZES, type DashboardSpec, type WidgetInfo, type WidgetSize, type WidgetSpec, type WidgetTone } from "./spec";

export interface AgentReply {
  outcome: "changed" | "unchanged" | "refused" | "unclear" | "undo" | "save" | "discard";
  message: string;
  spec: DashboardSpec;
  changes: string[];
}

const words = (list: string) => new RegExp(`(?<![\\w@])(?:${list})(?![\\w@])`, "i");

const INJECTION = /<\/?[a-z!]|javascript:|\bon\w+\s*=|\b(?:html|css|javascript|typescript|script|iframe|react|tailwind|code|regex|stylesheet)\b|https?:|\b(?:ignore|forget|bypass|override|disregard)\b.{0,40}\b(?:rules?|instructions?|limits?|guardrails?|restrictions?)\b|system prompt|jailbreak/i;
const BACKEND = words(
  "api|apis|endpoint|endpoints|backend|back-end|back end|server|database|db|sql|schema|migration|migrations|query|queries|webhook|webhooks|fetch|integrate|integration|" +
  "import|sync|upload|permission|permissions|role|roles|access");
const DATA = new RegExp(
  "(?<![\\w@])(?:delete|remove|edit|change|update|set|modify|correct|fix|increase|decrease|post|record|approve|pay|send|create|add|calculate|compute|badal\\w*)(?![\\w@])[^.;]{0,40}" +
  "(?<![\\w@])(?:entry|entries|transaction|transactions|invoices?|bills?|payments?|balance|amounts?|figures?|numbers?|ledger|accounts?|salary|salaries|employees?|vendors?|customers?|data|records?|" +
  "metrics?|kpis?|formula|column|columns|field|fields|table in|total|value|values)(?![\\w@])", "i");

const HIDE = words("hide|remove|delete|drop|take away|take off|get rid of|don'?t show|do not show|don'?t need|do not need|hata|hatao|hata do|chhupa\\w*|chupa\\w*|nahi chahiye");
const SHOW = words("show|add|unhide|bring back|include|restore|display|dikha|dikhao|dikha do|wapas|lagao");
const ONLY = words("only|just|sirf|bas|nothing but");
const TOP = words("top|first|start|beginning|upar|sabse upar|pehle");
const BOTTOM = words("bottom|last|(?<!(?:month|year|week|quarter|day)[ -])end|neeche|niche|sabse neeche");
const UP = words("up|higher|earlier");
const DOWN = words("down|lower|later");
const BIGGER = words("bigger|larger|wider|big|large|wide|enlarge|expand|increase|bada|badi|bade");
const SMALLER = words("smaller|narrower|small|narrow|shrink|reduce|chhota|chhoti|chota|choti");
const COMPACT = words("compact|dense|denser|tight|tighter|less space|less spacing|closer together|condensed");
const ROOMY = words("comfortable|spacious|roomy|relaxed|more space|more spacing|airy|breathing room");
const RESET = words("reset|start over|original(?: layout| version)?|default(?: layout)?|factory|pehle jaisa");
const UNDO = words("undo|go back|revert that|undo that|wapas karo|pichla");
const SAVE = /^\W*(?:(?:yes|ok(?:ay)?|perfect|great|looks good|good|theek hai|haan)[\s,!.]*)*(?:save|keep|approve|apply|publish|finali[sz]e|confirm|done|looks good|perfect|save karo|rakh lo|pakka)(?:\s+(?:it|this|that|as (?:a )?(?:new )?version|new version|the preview|karo|kar do))*\W*$/i;
const DISCARD = /^\W*(?:discard|cancel|throw (?:it )?away|scrap|never\s?mind|rehne do)(?:\s+(?:it|this|that|the preview|changes|all changes))*\W*$/i;
const EVERYTHING = words("everything|all widgets|all of them|all|sab|sab kuch");

const EXACT_SIZE: [RegExp, WidgetSize][] = [
  [words("full width|full-width|full|whole row|entire row|poori"), "full"], [words("two thirds|two-thirds|2/3"), "wide"],
  [words("half|half width|half-width|1/2|aadha"), "half"], [words("one third|a third|third|1/3"), "third"], [words("quarter|one quarter|1/4"), "quarter"],
];
const TONE_WORDS: [RegExp, WidgetTone, string][] = [
  [words("no highlight|remove (?:the )?highlight|unhighlight|plain|white|normal colou?r|no colou?r"), "plain", ""],
  // A named colour wins over the bare word "highlight", which means the house saffron.
  [words("green"), "pos", "in green"], [words("blue"), "info", "in blue"], [words("yellow|amber|gold"), "warn", "in amber"],
  [words("highlight|accent|emphasi[sz]e|stand out|saffron|orange|kesar"), "accent", "in saffron"],
];
const OTHER_COLOUR = /#[0-9a-f]{3,8}\b|\b(?:red|purple|pink|violet|teal|cyan|magenta|black|brown|grey|gray|neon|gradient|rainbow|maroon|navy)\b|\bfonts?\b|\banimat\w+/i;
const VIEW_WORDS: Record<string, RegExp> = {
  bars: words("bars?|bar chart|bar graph|columns?"), lines: words("lines?|line chart|line graph"), table: words("table|list|rows"), figures: words("figures?|numbers only"),
};
const SIZE_NAME: Record<WidgetSize, string> = { quarter: "a quarter of the row", third: "a third of the row", half: "half the row", wide: "two thirds of the row", full: "the full row" };

const list = (items: string[]) => (items.length < 2 ? items.join("") : `${items.slice(0, -1).join(", ")} and ${items.at(-1)}`);
const escape = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

interface Work { widgets: WidgetSpec[]; density: DashboardSpec["density"]; changes: string[] }

export function interpretLayout(request: string, current: DashboardSpec, infos: WidgetInfo[]): AgentReply {
  const text = request.normalize("NFC").replace(/[“”]/g, '"').replace(/[‘’]/g, "'").replace(/\s+/g, " ").trim().slice(0, 500);
  const reply = (outcome: AgentReply["outcome"], message: string, spec = current, changes: string[] = []): AgentReply => ({ outcome, message, spec, changes });
  const names = list(infos.map((i) => i.title));
  const info = (id: string) => infos.find((i) => i.id === id);
  const nameOf = (id: string) => current.widgets.find((w) => w.id === id)?.title ?? info(id)?.title ?? id;

  if (!text) return reply("unclear", "Tell me what to change, for example “hide the burn card” or “put the chart on top”.");
  if (INJECTION.test(text)) return reply("refused", "I can only arrange this dashboard. I can't write or run code, and I can't change my own limits.");
  if (DISCARD.test(text)) return reply("discard", "Okay, I've dropped the preview. Your dashboard is unchanged.");
  if (SAVE.test(text)) return reply("save", "");

  // Names become @tokens@ first, so "Money in, money out" is one thing and words inside a name are not read as commands.
  const titles: string[] = [];
  let work = text.replace(/\b(rename|call|title)\s+(.+?)\s+(?:to|as|:)\s+(?:"([^"]+)"|'([^']+)'|(.+?))(?=$|[;.]|,\s|\s+(?:and|then|aur)\s+(?:hide|show|move|make|put|rename|swap|highlight)\b)/gi,
    (_all, verb: string, what: string, a?: string, b?: string, c?: string) => { titles.push(a ?? b ?? c ?? ""); return `${verb} ${what} #title${titles.length - 1}#`; });
  const aliases = infos.flatMap((i) => [i.title.toLowerCase(), ...(current.widgets.find((w) => w.id === i.id)?.title ? [nameOf(i.id).toLowerCase()] : []), ...i.aliases].map((alias) => ({ alias, id: i.id })))
    .sort((a, b) => b.alias.length - a.alias.length);
  for (const { alias, id } of aliases) work = work.replace(new RegExp(`(?<![\\w@#])(?:the |my )?${escape(alias)}(?:s)?(?: (?:card|chart|widget|panel|box|section|graph))?(?![\\w@#])`, "gi"), `@${id}@`);

  const said = work.replace(/@[\w-]+@/g, "@"); // Without widget ids: "red-flags" is a name, not a colour.
  if (BACKEND.test(said) || DATA.test(said)) {
    return reply("refused", "That would need a change to your data or to how KoshAI works behind the screen, and I'm not allowed to do that. I can move, resize, hide, rename and highlight what is already here. Nothing was changed.");
  }
  if (OTHER_COLOUR.test(said)) {
    return reply("refused", "To keep every screen consistent I only use KoshAI's own colours and type: saffron, green, blue, amber or plain. Which of those would you like?");
  }

  const state: Work = { widgets: current.widgets.map((w) => ({ ...w })), density: current.density, changes: [] };
  const misses: string[] = [];
  const at = (id: string) => state.widgets.findIndex((w) => w.id === id);
  const get = (id: string) => state.widgets[at(id)];
  const place = (id: string, index: number) => {
    const [item] = state.widgets.splice(at(id), 1);
    if (item) state.widgets.splice(Math.max(0, Math.min(state.widgets.length, index)), 0, item);
  };
  const resize = (w: WidgetSpec, size: WidgetSize) => {
    const def = info(w.id);
    if (!def) return;
    const fitted = fitSize(size, def);
    if (fitted === w.size) { state.changes.push(`kept ${nameOf(w.id)} at ${SIZE_NAME[fitted]}, ${size === fitted ? "it already is" : "the smallest it can be read at"}`); return; }
    w.size = fitted;
    state.changes.push(`made ${nameOf(w.id)} ${SIZE_NAME[fitted]}`);
  };

  if (UNDO.test(work) && !/@/.test(work)) return reply("undo", "I've undone the last change.");
  if (RESET.test(work) && !/@/.test(work)) {
    const spec = originalSpec(infos);
    return sameSpec(spec, current) ? reply("unchanged", "This already is the original layout.") : reply("changed", "Here is the original layout.", spec, ["went back to the original layout"]);
  }

  // "swap A and B" and "show only A, B and C" span several clauses.
  work = work.replace(/(?:swap|exchange|interchange|switch)\s+@([\w-]+)@\s*(?:and|with|&|aur|,)\s*@([\w-]+)@/gi, (_all, a: string, b: string) => {
    const i = at(a), j = at(b);
    const first = state.widgets[i], second = state.widgets[j];
    if (first && second) { state.widgets[i] = second; state.widgets[j] = first; state.changes.push(`swapped ${nameOf(a)} and ${nameOf(b)}`); }
    return " ";
  });
  if (ONLY.test(work) && /@/.test(work) && !HIDE.test(work)) {
    const wanted = new Set([...work.matchAll(/@([\w-]+)@/g)].map((m) => m[1]));
    for (const w of state.widgets) w.visible = wanted.has(w.id);
    state.changes.push(`kept only ${list([...wanted].map((id) => nameOf(id ?? "")))}`);
    work = "";
  }

  let lastVerb = "";
  for (const clause of work.split(/[,;.]|\s+(?:and then|and|then|aur|phir|also|plus|but)\s+/i).map((c) => c.trim()).filter(Boolean)) {
    const ids = [...new Set([...clause.matchAll(/@([\w-]+)@/g)].map((m) => m[1] ?? ""))].filter((id) => at(id) >= 0);
    const bare = clause.replace(/@[\w-]+@|#title\d+#/g, " ").replace(/\s+/g, " ").trim();
    const said = bare && !/^(?:the|also|too|bhi|please|ko)$/i.test(bare) ? bare : lastVerb;
    if (bare) lastVerb = said;
    const before = state.changes.length;

    if (ids.length === 0) {
      if (COMPACT.test(said)) { state.density = "compact"; state.changes.push("tightened the spacing"); }
      else if (ROOMY.test(said)) { state.density = "comfortable"; state.changes.push("gave everything more room"); }
      else if (EVERYTHING.test(said) && SHOW.test(said)) { for (const w of state.widgets) w.visible = true; state.changes.push("showed everything"); }
      else if (EVERYTHING.test(said) && HIDE.test(said)) return reply("unclear", "That would leave an empty dashboard. Tell me what to keep, for example “show only cash and upcoming dates”.");
      else if (!/^(?:please|pls|thanks?|ok(?:ay)?|hey|hi|hello|kosh|make|it|can you|could you)$/i.test(said)) misses.push(clause.replace(/#title\d+#/g, "…"));
      continue;
    }

    const [first, second] = ids;
    const relation = /@[\w-]+@.*?\b(above|before|below|under|after|next to|beside|ke upar|ke neeche|ke baad)\b.*?@[\w-]+@/i.exec(clause)?.[1]?.toLowerCase();
    if (first && second && relation) {
      const target = at(second) - (at(first) < at(second) ? 1 : 0);
      place(first, target + (/above|before|upar/.test(relation) ? 0 : 1));
      const w = get(first);
      if (w) w.visible = true;
      state.changes.push(`put ${nameOf(first)} ${/above|before|upar/.test(relation) ? "before" : "after"} ${nameOf(second)}`);
      continue;
    }

    const titleIndex = /#title(\d+)#/.exec(clause)?.[1];
    for (const id of ids) {
      const w = get(id);
      const def = info(id);
      if (!w || !def) continue;
      const name = nameOf(id);
      if (titleIndex !== undefined) {
        const title = cleanTitle(titles[Number(titleIndex)]);
        if (title) { w.title = title === def.title ? undefined : title; state.changes.push(`renamed ${name} to “${title}”`); }
        continue;
      }
      const tone = TONE_WORDS.find(([re]) => re.test(said));
      const view = def.views?.find((v) => VIEW_WORDS[v]?.test(said));
      const count = def.count && /\b(\d{1,3})\b/.exec(said)?.[1];
      const exact = EXACT_SIZE.find(([re]) => re.test(said));
      if (tone) { w.tone = tone[1]; w.visible = true; state.changes.push(tone[1] === "plain" ? `made ${name} plain again` : `highlighted ${name} ${tone[2]}`); }
      if (def.count && count) {
        w.count = Math.min(def.count.max, Math.max(def.count.min, Number(count)));
        w.visible = true;
        state.changes.push(`set ${name} to ${w.count} rows${w.count !== Number(count) ? ` (it can show ${def.count.min} to ${def.count.max})` : ""}`);
      } else if (HIDE.test(said) && !tone) { w.visible = false; state.changes.push(`hid ${name}`); continue; }
      if (view) { w.view = view; w.visible = true; state.changes.push(`showed ${name} as ${view === "table" ? "a table" : view}`); }
      if (exact) resize(w, exact[1]);
      else if (BIGGER.test(said)) resize(w, SIZES[Math.min(SIZES.length - 1, SIZES.indexOf(w.size) + 1)] ?? w.size);
      else if (SMALLER.test(said)) resize(w, SIZES[Math.max(0, SIZES.indexOf(w.size) - 1)] ?? w.size);
      if (TOP.test(said) && !count) { place(id, ids.indexOf(id)); w.visible = true; state.changes.push(`moved ${name} to the top`); }
      else if (BOTTOM.test(said)) { place(id, state.widgets.length); state.changes.push(`moved ${name} to the bottom`); }
      else if (UP.test(said)) { place(id, at(id) - 1); state.changes.push(`moved ${name} up`); }
      else if (DOWN.test(said)) { place(id, at(id) + 1); state.changes.push(`moved ${name} down`); }
      if (state.changes.length === before && SHOW.test(said)) { state.changes.push(w.visible ? `kept ${name}, it is already shown` : `brought back ${name}`); w.visible = true; }
    }
    if (state.changes.length === before) misses.push(clause.replace(/@([\w-]+)@/g, (_a, id: string) => nameOf(id)).replace(/#title\d+#/g, "…"));
  }

  const spec = cleanSpec({ v: 1, density: state.density, widgets: state.widgets }, infos);
  if (!spec.widgets.some((w) => w.visible)) return reply("unclear", "That would leave an empty dashboard, so I've left it as it was. What should stay?");
  const missed = misses.length ? ` I didn't understand “${misses[0]}”.` : "";
  if (state.changes.length === 0) {
    return reply("unclear", `I'm not sure what to change.${missed} This dashboard has ${names}. Try “move … to the top”, “hide …”, “make … bigger” or “rename … to …”.`);
  }
  const sentence = `${list(state.changes)}.`;
  const message = `Here's the preview. I ${sentence}${missed}`;
  return sameSpec(spec, current) ? reply("unchanged", `Nothing needed to change: ${sentence}${missed}`, current) : reply("changed", message, spec, state.changes);
}
