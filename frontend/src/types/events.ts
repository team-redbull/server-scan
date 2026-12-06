/** Hand-written mirror of `/api/v1/events` (`events_schemas.py` is
 * authoritative). */

export type ActorType = "SYSTEM" | "USER" | "TOKEN";

export interface Actor {
  type: ActorType;
  id: string;
  display: string | null;
}

export interface AuditEventResponse {
  id: string;
  event_type: string;
  server_id: string | null;
  /** The server's current name; null for an event with no server or a pruned one. */
  server_name: string | null;
  /** Serial and BMC host snapshotted at write time; null on legacy events or when unknown. */
  server_serial: string | null;
  server_bmc: string | null;
  actor: Actor;
  request_id: string | null;
  created_at: string;
  data: Record<string, unknown>;
}

export interface EventPageInfo {
  next_cursor: string | null;
  has_more: boolean;
  page_size: number;
  /** Matching events in all; set on the first page (no cursor) only. */
  total?: number | null;
}

export interface AuditEventListResponse {
  items: AuditEventResponse[];
  page: EventPageInfo;
}

/** One row of `GET /api/v1/events/actors`, the User filter's options. */
export interface EventActor extends Actor {
  event_count: number;
}
