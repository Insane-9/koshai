/** Saved versions of one dashboard. Pure functions; the browser's storage is only touched by the hook that uses them. */

import { cleanSpec, originalSpec, type DashboardSpec, type WidgetInfo } from "./spec";

export interface DashboardVersion { id: string; number: number; summary: string; created_at: string; spec: DashboardSpec }
export interface VersionStore { v: 1; active: string; versions: DashboardVersion[] }

export const MAX_VERSIONS = 30;
export const LAYOUT_PREFIX = "koshai.layout.";
export class VersionError extends Error {}

export const layoutKey = (org: string, user: string, dashboard: string): string => `${LAYOUT_PREFIX}${org}.${user}.${dashboard}`;

export function newStore(infos: WidgetInfo[]): VersionStore {
  return { v: 1, active: "original", versions: [{ id: "original", number: 1, summary: "Original layout", created_at: "", spec: originalSpec(infos) }] };
}

export function activeVersion(store: VersionStore): DashboardVersion {
  const found = store.versions.find((v) => v.id === store.active) ?? store.versions[0];
  if (!found) throw new VersionError("This dashboard has no versions.");
  return found;
}

/** Keep an approved preview as the next version and switch to it. Older versions are never overwritten. */
export function addVersion(store: VersionStore, spec: DashboardSpec, summary: string, id: string, now: string): VersionStore {
  if (store.versions.length >= MAX_VERSIONS) throw new VersionError(`You can keep ${MAX_VERSIONS} versions. Delete one you no longer need first.`);
  const version: DashboardVersion = { id, number: store.versions.length + 1, summary: summary.slice(0, 200), created_at: now, spec };
  return { ...store, active: id, versions: [...store.versions, version] };
}

export function switchVersion(store: VersionStore, id: string): VersionStore {
  if (!store.versions.some((v) => v.id === id)) throw new VersionError("That version no longer exists.");
  return { ...store, active: id };
}

/** Delete a version and close the gap: 1, 2, 3, 4 without 2 becomes 1, 2, 3. The version in use cannot be deleted. */
export function deleteVersion(store: VersionStore, id: string): VersionStore {
  if (id === store.active) throw new VersionError("This version is in use. Switch to another version first, then delete it.");
  if (!store.versions.some((v) => v.id === id)) throw new VersionError("That version no longer exists.");
  return { ...store, versions: store.versions.filter((v) => v.id !== id).map((v, index) => ({ ...v, number: index + 1 })) };
}

/** Read what was stored. Anything damaged or tampered with is cleaned or dropped, never trusted. */
export function readStore(raw: string, infos: WidgetInfo[]): VersionStore {
  try {
    const data = JSON.parse(raw) as Partial<VersionStore> | null;
    const seen = new Set<string>();
    const versions = (Array.isArray(data?.versions) ? data.versions : [])
      .filter((v) => v && typeof v.id === "string" && !seen.has(v.id) && Boolean(seen.add(v.id)))
      .slice(0, MAX_VERSIONS)
      .map((v, index) => ({ id: v.id, number: index + 1, summary: String(v.summary ?? "").slice(0, 200), created_at: typeof v.created_at === "string" ? v.created_at : "", spec: cleanSpec(v.spec, infos) }));
    const first = versions[0];
    if (!first) return newStore(infos);
    return { v: 1, active: versions.some((v) => v.id === data?.active) ? String(data?.active) : first.id, versions };
  } catch {
    return newStore(infos);
  }
}

/**
 * Signing out tells the browser to wipe this site's storage. Layouts hold no figures, so they are
 * carried across; everything else still goes.
 */
export async function keepLayouts<T>(work: () => Promise<T>): Promise<T> {
  const kept: [string, string][] = [];
  try {
    for (const key of Object.keys(window.localStorage)) if (key.startsWith(LAYOUT_PREFIX)) kept.push([key, window.localStorage.getItem(key) ?? ""]);
  } catch { /* storage unavailable */ }
  try {
    return await work();
  } finally {
    try { for (const [key, value] of kept) window.localStorage.setItem(key, value); } catch { /* storage unavailable */ }
  }
}
