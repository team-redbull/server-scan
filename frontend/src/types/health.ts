/**
 * Hand-written mirror of `/api/v1/health-policies`.
 *
 * `Condition` is one flat interface, not a discriminated union: the backend
 * dumps every field on every node with the unused ones `null` (confirmed
 * against a live response), so the guards below test nullness, not presence.
 */

import type { ManagerType, RuleSource } from "@/types/classification";
import type { HealthSeverity } from "@/types/server";

export type Operator =
  | "EQ"
  | "NE"
  | "GT"
  | "GTE"
  | "LT"
  | "LTE"
  | "IN"
  | "NOT_IN"
  | "EXISTS"
  | "NOT_EXISTS"
  | "ANY"
  | "ALL"
  | "COUNT_EQ"
  | "COUNT_GT"
  | "COUNT_GTE"
  | "COUNT_LT"
  | "COUNT_LTE";

/** A condition tree node; see the module docstring. */
export interface Condition {
  all_of?: Condition[] | null;
  any_of?: Condition[] | null;
  not?: Condition | null;
  metric?: string | null;
  operator?: Operator | null;
  value?: unknown;
  equals?: unknown;
}

export function isLeaf(c: Condition): boolean {
  return c.metric != null;
}
export function isAllOf(c: Condition): c is Condition & { all_of: Condition[] } {
  return c.all_of != null;
}
export function isAnyOf(c: Condition): c is Condition & { any_of: Condition[] } {
  return c.any_of != null;
}
export function isNot(c: Condition): c is Condition & { not: Condition } {
  return c.not != null;
}

export interface EvidenceField {
  key: string;
  metric: string;
}

export interface PolicyScope {
  site_id: string | null;
  vendor: string | null;
  manager_types: ManagerType[];
}

export interface PolicyStats {
  fire_count: number;
  last_fired_at: string | null;
  error_count: number;
  quarantined: boolean;
}

export interface HealthPolicyResponse {
  id: string;
  name: string;
  description: string;
  enabled: boolean;
  system: boolean;
  policy_key: string;
  mode: string;
  category: string;
  severity: HealthSeverity;
  condition: Condition;
  evidence: EvidenceField[];
  message_template: string;
  scope: PolicyScope;
  source: RuleSource;
  priority: number;
  order: number;
  stats: PolicyStats;
  revision: number;
  created_at: string;
  updated_at: string;
  created_by: string | null;
  updated_by: string | null;
}

export interface HealthPolicyListResponse {
  items: HealthPolicyResponse[];
}

