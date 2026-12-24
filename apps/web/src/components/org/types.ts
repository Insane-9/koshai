/**
 * Shapes returned by the organisation API (`apps/api/koshai/modules/org`), query keys, and the
 * small pure helpers the Organisation screens share. Amounts are integer paise.
 */

import { ApiError, errorMessage } from "@/lib/api";
import { ENTITY_TYPES, STATES } from "@/lib/india";

/* --------------------------------- workspace -------------------------------- */

export type WorkspaceMode = "solo" | "team";

export interface Workspace {
  id: string;
  name: string;
  industry: string | null;
  fy_start_month: number;
  base_currency: string;
  country: string;
  status: string;
  frozen_reason: string | null;
  mode: WorkspaceMode;
  controlling_members: number;
  step_up: { threshold_minor: number; is_default: boolean; default_threshold_minor: number; max_threshold_minor: number };
  escalation_proxy: { user_id: string; name: string } | null;
  counts: { members: number; suspended_members: number; entities: number; nodes: number; positions: number; vacant_positions: number };
  created_at: string;
  updated_at: string;
}

export const INDUSTRIES: { value: string; label: string }[] = [
  { value: "saas", label: "SaaS / software" },
  { value: "agency", label: "Agency / services" },
  { value: "manufacturing", label: "Manufacturing" },
  { value: "d2c", label: "D2C / retail" },
  { value: "other", label: "Other" },
];

export const industryLabel = (value: string | null | undefined) =>
  INDUSTRIES.find((i) => i.value === value)?.label ?? "Not set";

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
export const monthName = (month: number) => MONTHS[month - 1] ?? "—";

/* ---------------------------------- people ---------------------------------- */

export type MemberStatus = "active" | "suspended" | "invited" | "removed";

export interface MemberPosition {
  id: string;
  title: string;
  node_id: string | null;
  approval_limit_minor: number | null;
}

export interface Member {
  membership_id: string;
  user_id: string;
  name: string;
  email: string;
  role_id: string;
  role_key: string;
  role_name: string;
  role_is_system: boolean;
  status: MemberStatus;
  entity_scope: string[] | null;
  approval_limit_minor: number | null;
  expires_at: string | null;
  expired: boolean;
  mfa_enrolled: boolean;
  invited_by: string | null;
  invited_by_name: string | null;
  joined_at: string;
  updated_at: string;
  can_approve: boolean;
  is_escalation_proxy: boolean | null;
  positions: MemberPosition[];
  is_me: boolean;
}

export type InvitationStatus = "pending" | "accepted" | "revoked" | "expired";

export interface Invitation {
  id: string;
  email: string;
  role_id: string;
  role_key: string;
  role_name: string;
  entity_scope: string[] | null;
  membership_expires_at: string | null;
  approval_limit_minor: number | null;
  invited_by: string;
  invited_by_name: string | null;
  created_at: string;
  expires_at: string;
  accepted_at: string | null;
  revoked_at: string | null;
  status: InvitationStatus;
}

export interface InvitationPreview {
  workspace: string;
  role: string;
  invited_by: string | null;
  email: string;
  expires_at: string;
  membership_expires_at: string | null;
}

export interface InvitationAccepted {
  workspace: { id: string; name: string };
  role: string;
  membership_expires_at: string | null;
  mode_changed_to: WorkspaceMode | null;
}

/* ----------------------------------- roles ---------------------------------- */

export interface Role {
  id: string;
  key: string;
  name: string;
  description: string | null;
  is_system: boolean;
  created_at: string;
  permissions: string[];
  member_count: number;
  grants_approval: boolean;
  /** The caller may edit or delete it (custom, and holds nothing the caller lacks). */
  editable: boolean;
  /** The caller may hand it to someone (invite, role change). */
  assignable: boolean;
}

export interface CataloguePermission {
  key: string;
  description: string;
  /** The caller holds it, and may therefore put it into a custom role. */
  held: boolean;
}

export interface CatalogueModule {
  module: string;
  label: string;
  permissions: CataloguePermission[];
}

export interface PermissionCatalogue {
  modules: CatalogueModule[];
  total: number;
}

export const OWNER_ROLE = "owner";
export const AUDITOR_ROLE = "auditor";
export const AUDITOR_MAX_DAYS = 90;

/** Permissions whose grant the API treats as sensitive: inviting into such a role asks for the authenticator. */
const ADMIN_PERMISSIONS = new Set(["*", "org.*", "trust.*", "org.members.manage", "org.roles.manage", "org.policies.manage", "trust.manage"]);

export function invitationNeedsStepUp(role: Pick<Role, "key" | "permissions"> | null | undefined): boolean {
  if (!role) return false;
  return role.key === AUDITOR_ROLE || role.permissions.some((p) => ADMIN_PERMISSIONS.has(p));
}

export function roleHolds(role: Pick<Role, "permissions">, permission: string): boolean {
  const held = role.permissions;
  return held.includes("*") || held.includes(permission) || held.includes(`${permission.split(".")[0]}.*`);
}

/** Why the caller cannot hand out a role, in the API's own terms. */
export function unassignableReason(role: Role, callerRole: string | null | undefined): string | null {
  if (role.assignable) return null;
  if (role.key === OWNER_ROLE && callerRole !== OWNER_ROLE) return "Only an owner can make someone an owner.";
  return "This role holds permissions you do not have yourself, so you cannot grant it.";
}

/* --------------------------------- entities --------------------------------- */

export interface Entity {
  id: string;
  name: string;
  legal_name: string | null;
  entity_type: string;
  state_code: string | null;
  gstin: string | null;
  cin: string | null;
  incorporated_on: string | null;
  parent_entity_id: string | null;
  converted_from_entity_id: string | null;
  books_start_date: string | null;
  is_default: boolean;
  status: "active" | "archived";
  created_at: string;
  updated_at: string;
  successor_entity_id: string | null;
  has_postings: boolean;
  has_pan: boolean;
  pan_masked: string | null;
  gstin_state_code: string | null;
}

export interface ConversionResult {
  predecessor: Entity;
  successor: Entity;
  org_nodes_moved: number;
  members_rescoped: number;
  policies_to_review: { id: string; name: string }[];
}

export const entityTypeLabel = (value: string | null | undefined) =>
  ENTITY_TYPES.find((t) => t.value === value)?.label ?? (value ? value.replace(/_/g, " ") : "—");

/** GST registrations use newer state codes for a few states; the reference list keeps the ISO ones. */
const STATE_ALIASES: Record<string, string> = { UK: "UT", OD: "OR", CG: "CT", TS: "TG", DD: "DH", DN: "DH" };

export function canonicalState(code: string | null | undefined): string {
  if (!code) return "";
  const upper = code.toUpperCase();
  return STATE_ALIASES[upper] ?? upper;
}

export function stateLabel(code: string | null | undefined): string {
  if (!code) return "—";
  const canonical = canonicalState(code);
  return STATES.find((s) => s.code === canonical)?.name ?? code;
}

/** Identifiers are stored upper-case without spaces; tidy them as they are typed. */
export const tidyIdentifier = (value: string) => value.replace(/\s+/g, "").toUpperCase();

/* --------------------------------- structure -------------------------------- */

export type NodeKind = "business_unit" | "department" | "cost_center" | "team";
export type NodeStatus = "active" | "locked" | "archived";

export interface TreeRollup {
  children: number;
  descendants: number;
  positions: number;
  vacant_positions: number;
}

export interface TreeNode {
  id: string;
  entity_id: string;
  parent_id: string | null;
  kind: NodeKind;
  code: string;
  name: string;
  status: NodeStatus;
  owner: { user_id: string; name: string } | null;
  children: TreeNode[];
  rollup: TreeRollup;
}

export interface TreeEntity {
  id: string;
  name: string;
  entity_type: string;
  is_default: boolean;
  status: string;
  nodes: TreeNode[];
  rollup: TreeRollup;
}

export interface OrgTree {
  entities: TreeEntity[];
  total_nodes: number;
  unattached_positions: { positions: number; vacant_positions: number };
}

export const NODE_KINDS: { value: NodeKind; label: string; rank: number; hint: string }[] = [
  { value: "business_unit", label: "Business unit", rank: 0, hint: "A line of business or division" },
  { value: "department", label: "Department", rank: 1, hint: "A function such as Engineering or Sales" },
  { value: "cost_center", label: "Cost centre", rank: 2, hint: "Where spend is tagged and budgeted" },
  { value: "team", label: "Team", rank: 3, hint: "A group of people inside a larger unit" },
];

export const kindLabel = (kind: string) => NODE_KINDS.find((k) => k.value === kind)?.label ?? kind.replace(/_/g, " ");
export const kindRank = (kind: string) => NODE_KINDS.find((k) => k.value === kind)?.rank ?? 0;

/** A unit may sit under a unit of the same or a broader kind, never under a narrower one. */
export const mayNest = (childKind: string, parentKind: string | null | undefined) =>
  !parentKind || kindRank(childKind) >= kindRank(parentKind);

export interface FlatNode {
  node: TreeNode;
  depth: number;
}

/** Depth-first flattening, in display order. */
export function flattenNodes(nodes: TreeNode[], depth = 0, out: FlatNode[] = []): FlatNode[] {
  for (const node of nodes) {
    out.push({ node, depth });
    flattenNodes(node.children, depth + 1, out);
  }
  return out;
}

export function descendantIds(node: TreeNode, out: Set<string> = new Set()): Set<string> {
  for (const child of node.children) {
    out.add(child.id);
    descendantIds(child, out);
  }
  return out;
}

/** Suggest a short code from a name: "Platform Engineering" -> "PLATFORM-ENG". The user can overwrite it. */
export function suggestCode(name: string): string {
  const words = name.toUpperCase().replace(/[^A-Z0-9 ]+/g, " ").trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return "";
  const parts = words.length === 1 ? [words[0]!.slice(0, 12)] : words.slice(0, 3).map((w, i) => (i === 0 ? w.slice(0, 8) : w.slice(0, 3)));
  return parts.join("-").slice(0, 32);
}

export const NODE_CODE_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$/;

/* --------------------------------- positions -------------------------------- */

export interface SeatHolder {
  user_id: string;
  name: string;
  email: string;
  membership_status: string | null;
  /** False when the holder is suspended, removed or expired: the seat cannot approve anything. */
  active: boolean;
}

export interface Position {
  id: string;
  title: string;
  status: "active" | "archived";
  node: { id: string; code: string; name: string; kind: NodeKind; entity_id: string } | null;
  reports_to_id: string | null;
  reports_to_title: string | null;
  holder: SeatHolder | null;
  vacant: boolean;
  approval_limit_minor: number | null;
  created_at: string;
  updated_at: string;
}

export interface Seat extends Position {
  reports: Seat[];
  direct_reports: number;
  total_reports: number;
}

export interface OrgChart {
  roots: Seat[];
  summary: { positions: number; filled: number; vacant: number; inactive_holders: number };
  members_without_position: { user_id: string; name: string; email: string; role_key: string }[];
}

export interface FlatSeat {
  seat: Seat;
  depth: number;
}

export function flattenSeats(seats: Seat[], depth = 0, out: FlatSeat[] = []): FlatSeat[] {
  for (const seat of seats) {
    out.push({ seat, depth });
    flattenSeats(seat.reports, depth + 1, out);
  }
  return out;
}

export function seatDescendantIds(seat: Seat, out: Set<string> = new Set()): Set<string> {
  for (const report of seat.reports) {
    out.add(report.id);
    seatDescendantIds(report, out);
  }
  return out;
}

/* -------------------------------- query keys -------------------------------- */

export const orgKeys = {
  all: ["org"] as const,
  workspace: ["org", "workspace"] as const,
  members: (filter: Record<string, string | number>) => ["org", "members", filter] as const,
  directory: ["org", "members", "directory"] as const,
  member: (userId: string | null) => ["org", "member", userId] as const,
  invitations: (status: string) => ["org", "invitations", status] as const,
  roles: ["org", "roles"] as const,
  permissions: ["org", "permissions"] as const,
  entities: (includeArchived: boolean) => ["org", "entities", includeArchived] as const,
  tree: (includeArchived: boolean) => ["org", "tree", includeArchived] as const,
  chart: ["org", "chart"] as const,
};

/* ----------------------------------- errors --------------------------------- */

/**
 * Field-level messages from a failed call. The API reports schema problems as a list
 * (`details.fields`) and business-rule problems against a single field (`details.field`).
 */
export function fieldErrors(error: unknown): Record<string, string> {
  if (!(error instanceof ApiError)) return {};
  const out: Record<string, string> = { ...error.fields };
  const field = (error.details as { field?: unknown } | null | undefined)?.field;
  if (typeof field === "string" && !out[field]) out[field] = error.message;
  return out;
}

/**
 * Split a failure for a form: messages for the fields the form actually shows, and a general
 * message for everything else (so nothing the server said is ever dropped).
 */
export function formErrors(error: unknown, known: readonly string[]): { fields: Record<string, string>; general: string | null } {
  if (!error) return { fields: {}, general: null };
  const fields: Record<string, string> = {};
  const stray: string[] = [];
  if (error instanceof ApiError) {
    // Schema problems: one message per field path.
    for (const [field, message] of Object.entries(error.fields)) {
      if (known.includes(field)) fields[field] = message;
      else stray.push(`${field.replace(/[._]/g, " ")}: ${message}`);
    }
    // A business rule pinned to one field: the error's own message belongs under that field.
    const field = (error.details as { field?: unknown } | null | undefined)?.field;
    if (typeof field === "string" && known.includes(field) && !fields[field]) fields[field] = error.message;
  }
  if (stray.length > 0) return { fields, general: stray.join(" · ") };
  return { fields, general: Object.keys(fields).length > 0 ? null : errorMessage(error) };
}

export const errorCode = (error: unknown): string | null => (error instanceof ApiError ? error.code : null);

/* ----------------------------------- dates ---------------------------------- */

/** A calendar day picked in the UI, as the last second of that day in India (an aware ISO timestamp). */
export const endOfDayIST = (date: string) => `${date}T23:59:59+05:30`;

const IST_DAY = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit" });

/** The India calendar day (YYYY-MM-DD) an ISO timestamp falls on — for date inputs. */
export function istDay(iso: string | null | undefined): string {
  if (!iso) return "";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "" : IST_DAY.format(date);
}

/** Whole days from `nowMs` until `iso` (negative once past). */
export function daysUntil(iso: string, nowMs: number): number {
  return Math.ceil((new Date(iso).getTime() - nowMs) / 86_400_000);
}

export const plural = (count: number, one: string, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;
