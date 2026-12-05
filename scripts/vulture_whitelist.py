"""Names vulture cannot see used: `[tool.vulture]` in pyproject.toml scans this file too.

Never run or imported. vulture matches by name, so a name here counts as used everywhere:
add a field to its group, and drop it when its last definition goes.
"""

from types import SimpleNamespace

_ = SimpleNamespace()

# API response fields (`app.api.v1.*schemas`, and the `job_runner` dataclasses read through
# `from_attributes`): FastAPI serializes them for the UI, the skill and the MCP server.
_.bmc_vendor
_.count_capped
_.generated_at
_.health_reasons
_.last_schedule_time
_.last_successful_time
_.login_required
_.openshift_reported_name
_.server_type
_.succeeded
_.suspend
_.warranty_expires_on
_.warranty_found

# Stored-document fields (`app.domain.models`): pydantic writes them to MongoDB and the API
# returns them (`AciNic`, `Classification`, `Conf*`, hardware, `PolicyStats`, `ManagerRun`).
_.adapter_count
_.cache_kb
_.capacity_tb
_.capacity_watts
_.cdp
_.correctable_error_count
_.cores_per_cpu
_.ecc_mode_enabled
_.fire_count
_.gbic
_.gpu_count
_.last_fired_at
_.lldp
_.matched_rule_id
_.pci_address
_.servers_created
_.servers_updated
_.size_bytes
_.speed_mhz
_.switch_port_label
_.total_cores_ht
_.total_gib
_.volume_type

# `EventType` members: an append-only registry, so old stored events stay readable even
# for a mutation the API no longer makes.
_.CLASSIFICATION_RULE_CREATED
_.CLASSIFICATION_RULE_DELETED
_.CLASSIFICATION_RULE_UPDATED
_.HEALTH_POLICY_CREATED
_.HEALTH_POLICY_DELETED
_.HEALTH_POLICY_DISABLED
_.HEALTH_POLICY_UPDATED
_.MANAGER_CREATED
_.MANAGER_UPDATED
_.SITE_CREATED
_.SITE_UPDATED

# Settings read with `getattr` by field name: the credential and endpoint tables in
# `credentials/env.py`, `factory.NAME_PATTERN_FIELD`, `auth_service.read_list`.
_.admin_groups_file
_.admin_users_file
_.auditor_groups_file
_.auditor_users_file
_.blocked_users_file
_.intersight_api_key_id
_.intersight_api_key_pem
_.intersight_ip
_.intersight_name_pattern
_.kubevirt_name_pattern
_.kubevirt_password
_.kubevirt_url
_.kubevirt_username
_.ome_ip
_.ome_name_pattern
_.ome_password
_.ome_username
_.oneview_ip
_.oneview_name_pattern
_.oneview_password
_.oneview_username
_.redfish_name_pattern
_.redfish_password
_.redfish_username
_.ucs_central_ip
_.ucs_central_name_pattern
_.ucs_central_password
_.ucs_central_username
_.ucs_manager_password
_.ucs_manager_username
_.view_groups_file
_.viewer_users_file

# Read by the standard library or a library's caller: the root logger's `handlers`, and
# `FakeRedis.pipeline(transaction=)`, called by keyword as redis-py's is.
_.handlers
_.transaction

# Unconfirmed: the owner decides. Engine results set but never read (`pipeline.py` keeps
# the rest), and two errors nothing raises, kept for `ErrorCode`'s append-only contract.
_.active_count
_.engine_version
_.evaluated_count
_.matched_value_preview
_.rule_source
_.InvalidManagerHierarchyError
_.ManagerHasChildrenError
