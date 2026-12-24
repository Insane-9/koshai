/**
 * What a customised dashboard is: an ordering of widgets that already exist, plus a few choices from
 * fixed lists. It is data, never code: no HTML, CSS, URLs or queries. `cleanSpec` is applied to
 * everything the layout agent proposes and everything read back from storage, so nothing outside these
 * lists can reach the screen.
 */

export const SIZES = ["quarter", "third", "half", "wide", "full"] as const;
export type WidgetSize = (typeof SIZES)[number];
export const TONES = ["plain", "accent", "pos", "info", "warn"] as const;
export type WidgetTone = (typeof TONES)[number];
export type Density = "comfortable" | "compact";

/** The part of a widget the agent needs to know. Screens add how to draw it. */
export interface WidgetInfo {
  id: string;
  title: string;
  /** Everyday names people use for it, lower case. */
  aliases: string[];
  size: WidgetSize;
  /** Smallest size that still reads well. */
  minSize?: WidgetSize;
  views?: string[];
  count?: { min: number; max: number; initial: number };
}

export interface WidgetSpec { id: string; visible: boolean; size: WidgetSize; tone: WidgetTone; title?: string; view?: string; count?: number }
export interface DashboardSpec { v: 1; density: Density; widgets: WidgetSpec[] }

export const MAX_TITLE = 40;

/** Plain words only: no markup, control characters or invisible text. */
export function cleanTitle(raw: unknown): string | undefined {
  if (typeof raw !== "string") return undefined;
  const text = raw.normalize("NFC").replace(/[<>{}`\\]/g, "").replace(/[\p{Cc}\p{Cf}]/gu, "").replace(/\s+/g, " ").trim().slice(0, MAX_TITLE).trim();
  return text || undefined;
}

export function fitSize(size: WidgetSize, info: WidgetInfo): WidgetSize {
  return SIZES[Math.max(SIZES.indexOf(size), SIZES.indexOf(info.minSize ?? "quarter"))] ?? info.size;
}

function initialWidget(info: WidgetInfo): WidgetSpec {
  return {
    id: info.id, visible: true, size: info.size, tone: "plain",
    ...(info.views?.[0] ? { view: info.views[0] } : {}), ...(info.count ? { count: info.count.initial } : {}),
  };
}

export function originalSpec(infos: WidgetInfo[]): DashboardSpec {
  return { v: 1, density: "comfortable", widgets: infos.map(initialWidget) };
}

const isRecord = (x: unknown): x is Record<string, unknown> => typeof x === "object" && x !== null && !Array.isArray(x);
const oneOf = <T extends string>(list: readonly T[], x: unknown): T | undefined => list.find((item) => item === x);

/** Rebuild a layout from untrusted input, field by field. Unknown widgets and values are dropped; missing widgets are added. */
export function cleanSpec(raw: unknown, infos: WidgetInfo[]): DashboardSpec {
  const byId = new Map(infos.map((i) => [i.id, i]));
  const seen = new Set<string>();
  const widgets: WidgetSpec[] = [];
  for (const item of isRecord(raw) && Array.isArray(raw.widgets) ? raw.widgets : []) {
    if (!isRecord(item) || typeof item.id !== "string") continue;
    const info = byId.get(item.id);
    if (!info || seen.has(info.id)) continue;
    seen.add(info.id);
    const base = initialWidget(info);
    const title = cleanTitle(item.title);
    const view = info.views && oneOf(info.views, item.view);
    const count = info.count && typeof item.count === "number" && Number.isInteger(item.count) ? Math.min(info.count.max, Math.max(info.count.min, item.count)) : undefined;
    widgets.push({
      ...base, visible: item.visible !== false, size: fitSize(oneOf(SIZES, item.size) ?? info.size, info), tone: oneOf(TONES, item.tone) ?? "plain",
      ...(title && title !== info.title ? { title } : {}), ...(view ? { view } : {}), ...(count !== undefined ? { count } : {}),
    });
  }
  for (const info of infos) if (!seen.has(info.id)) widgets.push(initialWidget(info));
  return { v: 1, density: isRecord(raw) && raw.density === "compact" ? "compact" : "comfortable", widgets };
}

export const sameSpec = (a: DashboardSpec, b: DashboardSpec): boolean => JSON.stringify(a) === JSON.stringify(b);
