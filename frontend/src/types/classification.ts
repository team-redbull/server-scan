/** Hand-written mirror of `/api/v1/classification-rules`
 * (`backend/app/api/v1/classification_schemas.py` is authoritative). */

import type { InstallationType, Vendor } from "@/types/server";

export type ManagerType =
  | "OPENMANAGE"
  | "UCS_MANAGER"
  | "UCS_CENTRAL"
  | "INTERSIGHT"
  | "ONEVIEW"
  | "REDFISH_STANDALONE"
  | "KUBEVIRT";

/** Every `ManagerType`, as a person names it; vendor-free so a label can sit
 * beside its vendor. */
export const MANAGER_TYPE_LABELS: Record<ManagerType, string> = {
  UCS_CENTRAL: "UCS Central",
  UCS_MANAGER: "UCS Manager",
  INTERSIGHT: "Intersight",
  OPENMANAGE: "OpenManage",
  ONEVIEW: "OneView",
  REDFISH_STANDALONE: "Redfish standalone",
  KUBEVIRT: "KubeVirt",
};

export type RuleSource =
  | "SITE_CUSTOM"
  | "MANAGER_CUSTOM"
  | "VENDOR_CUSTOM"
  | "GLOBAL_CUSTOM"
  | "SYSTEM_DEFAULT";

export interface RuleScope {
  vendor: Vendor | null;
  manager_type: ManagerType | null;
  site_id: string | null;
}

export interface RuleFlags {
  ignore_case: boolean;
  multiline: boolean;
  dotall: boolean;
}

export interface RuleStats {
  last_matched_at: string | null;
  timeout_count: number;
  quarantined: boolean;
}

export interface ClassificationRuleResponse {
  id: string;
  name: string;
  description: string;
  enabled: boolean;
  system: boolean;
  installation_type: InstallationType;
  scope: RuleScope;
  field: string;
  pattern: string;
  flags: RuleFlags;
  source: RuleSource;
  priority: number;
  order: number;
  stats: RuleStats;
  revision: number;
  created_at: string;
  updated_at: string;
  created_by: string | null;
  updated_by: string | null;
}

export interface ClassificationRuleListResponse {
  items: ClassificationRuleResponse[];
}

