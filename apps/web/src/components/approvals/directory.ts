"use client";

import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { SYSTEM_ROLES } from "@/lib/permission-catalogue";
import { useSession } from "@/lib/session";
import { approvalKeys } from "./types";

export interface DirectoryMember {
  user_id: string;
  name: string;
  email: string;
  role_key: string;
  role_name: string;
  status: string;
  can_approve?: boolean;
  is_me?: boolean;
}

export interface DirectoryRole {
  key: string;
  name: string;
  description?: string | null;
  is_system: boolean;
  member_count?: number;
}

/** Roles offered when the workspace's role list cannot be loaded: the system roles that prepare or approve. */
const FALLBACK_ROLE_KEYS = ["owner", "admin", "finance_manager", "accountant", "approver"];
const FALLBACK_ROLES: DirectoryRole[] = SYSTEM_ROLES
  .filter((role) => FALLBACK_ROLE_KEYS.includes(role.key))
  .map((role) => ({ key: role.key, name: role.name, description: role.description, is_system: true }));

/**
 * People and roles for approver and delegate pickers.
 *
 * Both lists come from the organisation module. If either cannot be loaded (no access, or the
 * service is unavailable) the pickers still work: roles fall back to the system roles, and the
 * "specific member" option is simply not offered.
 */
export function useDirectory(enabled = true) {
  const { can } = useSession();
  const allowed = enabled && can("org.read");

  const members = useQuery({
    queryKey: approvalKeys.members,
    queryFn: () => api.get<{ items: DirectoryMember[] }>("/org/members", { status: "active", limit: 500 }),
    enabled: allowed,
    staleTime: 60_000,
    retry: false,
  });
  const roles = useQuery({
    queryKey: approvalKeys.roles,
    queryFn: () => api.get<{ items: DirectoryRole[] }>("/org/roles"),
    enabled: allowed,
    staleTime: 60_000,
    retry: false,
  });

  const memberList = Array.isArray(members.data?.items) ? members.data.items.filter((m) => m.user_id && m.name) : null;
  const roleList = Array.isArray(roles.data?.items) && roles.data.items.length > 0 ? roles.data.items : null;

  return {
    /** `null` when the member list is unavailable — hide member pickers. */
    members: memberList,
    membersLoading: allowed && members.isPending,
    membersError: members.error,
    retryMembers: () => void members.refetch(),
    roles: roleList ?? FALLBACK_ROLES,
    rolesAreFallback: roleList === null && !(allowed && roles.isPending),
    rolesLoading: allowed && roles.isPending,
  };
}

export type Directory = ReturnType<typeof useDirectory>;

interface WorkspaceProfile {
  mode?: string;
  controlling_members?: number;
  step_up?: { threshold_minor?: number };
  escalation_proxy?: { user_id: string; name: string } | null;
}

/** Workspace facts the approval screens explain: step-up threshold and who catches escalations. */
export function useWorkspaceProfile() {
  const { can } = useSession();
  const query = useQuery({
    queryKey: approvalKeys.workspace,
    queryFn: () => api.get<WorkspaceProfile>("/org"),
    enabled: can("org.read"),
    staleTime: 5 * 60_000,
    retry: false,
  });
  return {
    stepUpThresholdMinor: typeof query.data?.step_up?.threshold_minor === "number" ? query.data.step_up.threshold_minor : null,
    escalationProxyName: query.data?.escalation_proxy?.name ?? null,
  };
}
