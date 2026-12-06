const API_BASE_URL = `${window.location.protocol}//${window.location.hostname}:5000`;

let sessionId = `session_${Date.now()}_${Math.random().toString(36).slice(2)}`;
let csrfToken: string | null = null;

async function ensureCsrfToken(): Promise<string> {
  if (csrfToken) return csrfToken;
  const response = await fetch(`${API_BASE_URL}/api/auth/csrf-token`, {
    credentials: "include",
  });
  if (response.ok) {
    const data: { csrf_token?: string } = await response.json();
    if (data.csrf_token) {
      csrfToken = data.csrf_token;
      return csrfToken;
    }
  }
  return "";
}

export interface AuthenticatedUser {
  id: number;
  username: string;
  role: string;
  email: string | null;
}

export class ApiError extends Error {
  constructor(
    message: string,
    public readonly status: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

async function getErrorMessage(response: Response): Promise<string> {
  try {
    const body: { message?: string; error?: string } = await response.json();
    return body.message || body.error || `Server error: ${response.status}`;
  } catch {
    return `Server error: ${response.status}`;
  }
}

export function resetSession() {
  sessionId = `session_${Date.now()}_${Math.random().toString(36).slice(2)}`;
}

export async function getCurrentUser(): Promise<AuthenticatedUser | null> {
  const response = await fetch(`${API_BASE_URL}/api/auth/me`, {
    credentials: "include",
  });

  if (!response.ok) {
    throw new ApiError(await getErrorMessage(response), response.status);
  }

  const body: { authenticated: boolean; user: AuthenticatedUser | null; csrf_token?: string } = await response.json();
  if (body.csrf_token) csrfToken = body.csrf_token;
  return body.authenticated ? body.user : null;
}

export async function login(username: string, password: string): Promise<AuthenticatedUser> {
  const response = await fetch(`${API_BASE_URL}/api/auth/login`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  });

  if (!response.ok) {
    throw new ApiError(await getErrorMessage(response), response.status);
  }

  const body: { user: AuthenticatedUser; csrf_token?: string } = await response.json();
  if (body.csrf_token) csrfToken = body.csrf_token;
  return body.user;
}

export async function adminLogin(username: string, password: string): Promise<AuthenticatedUser> {
  const response = await fetch(`${API_BASE_URL}/api/auth/admin-login`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  });

  if (!response.ok) {
    throw new ApiError(await getErrorMessage(response), response.status);
  }

  const body: { user: AuthenticatedUser; csrf_token?: string } = await response.json();
  if (body.csrf_token) csrfToken = body.csrf_token;
  return body.user;
}

export async function register(
  username: string,
  password: string,
  email?: string,
): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/api/auth/register`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password, email, role: "student" }),
  });

  if (!response.ok) {
    throw new ApiError(await getErrorMessage(response), response.status);
  }
}

export async function logout(): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/api/auth/logout`, {
    method: "POST",
    credentials: "include",
  });

  if (!response.ok) {
    throw new ApiError(await getErrorMessage(response), response.status);
  }
}

export interface NavigationStep {
  step: number;
  node_id?: string;
  location: string;
  instruction: string;
  image?: string | null;
  image_url?: string | null;
  floor: string | number;
}

export interface NavigationData {
  steps: NavigationStep[];
  total_steps: number;
  via_quad: boolean;
  floors_involved: number[];
}

export interface ChatLocation {
  id: string;
  name: string;
  department?: string;
  description?: string;
  latitude?: number;
  longitude?: number;
}

export interface CampusMapAction {
  location_id?: string;
  start_id?: string;
  end_id?: string;
  query?: string;
}

export interface ExternalLink {
  label: string;
  url: string;
}

export interface FacultyRecord {
  name: string;
  department: string;
  designation: string;
  email: string;
}

export interface PlacementRecord {
  year: number | null;
  company: string;
  branch: string;
  package_lpa: number | null;
  students_placed: number | null;
}

export interface ChatResponse {
  reply: string;
  source_file?: string;
  // PDF serve fields — present when backend returns a document directly
  serve_pdf?: string;
  serve_pdf_path?: string;
  // Navigation payload — present when backend returns route steps
  navigation?: NavigationData;
  location?: ChatLocation;
  map_action?: CampusMapAction;
  external_link?: ExternalLink;
  faculty?: FacultyRecord[];
  placements?: PlacementRecord[];
  route?: {
    start: string;
    end: string;
    distance_m: number;
    route: string[];
    path_coordinates?: [number, number][];
    estimated_walking_minutes?: number;
    steps?: Array<{
      from: string;
      to: string;
      instruction: string;
      distance_m: number;
    }>;
  };
}

export async function sendMessage(message: string): Promise<ChatResponse> {
  const response = await fetch(`${API_BASE_URL}/api/chat`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message, session_id: sessionId }),
  });

  if (!response.ok) {
    throw new ApiError(await getErrorMessage(response), response.status);
  }

  return response.json();
}

export async function checkHealth(): Promise<boolean> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/health`);
    return response.ok;
  } catch {
    return false;
  }
}

// ── Super Admin & Invitation APIs ───────────────────────────────────────────

export interface AdminAccount {
  id: number;
  username: string;
  full_name: string | null;
  email: string | null;
  role: string;
  is_active: boolean;
  created_by: string | null;
  created_at: string | null;
  last_login_at: string | null;
}

export interface AdminInvitation {
  id: number;
  full_name: string;
  email: string;
  invited_by: string | null;
  status: string;
  expires_at: string | null;
  accepted_at: string | null;
  created_at: string | null;
}

export interface SyncSource {
  id: number;
  name: string;
  category: string;
  source_url: string;
  is_enabled: boolean;
  check_interval_minutes: number;
  last_checked_at: string | null;
  last_status: string | null;
  error_count: number;
}

export interface SyncHistoryItem {
  id: number;
  source_id: number | null;
  source_name: string;
  source_url: string;
  docs_found: number;
  docs_downloaded: number;
  docs_updated: number;
  status: string;
  error_message: string | null;
  started_at: string | null;
  completed_at: string | null;
}

export interface AuditLogItem {
  id: number;
  actor_username: string | null;
  actor_role: string | null;
  action: string;
  target_type: string | null;
  target_id: string | null;
  details: Record<string, unknown> | null;
  ip_address: string | null;
  created_at: string | null;
}

export interface SyncReviewItem {
  id: number;
  target_table: string;
  source_url: string | null;
  change_type: string;
  status: string;
  summary: string;
  reviewed_by: string | null;
  reviewed_at: string | null;
  created_at: string | null;
}

async function superAdminFetch(path: string, options: RequestInit = {}): Promise<Response> {
  const method = (options.method || "GET").toUpperCase();
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...((options.headers as Record<string, string>) || {}),
  };
  if (method !== "GET" && method !== "HEAD") {
    headers["X-CSRF-Token"] = await ensureCsrfToken();
  }
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    credentials: "include",
    headers,
  });
  if (!response.ok) {
    throw new ApiError(await getErrorMessage(response), response.status);
  }
  return response;
}

export async function listSuperAdminAdmins(search = ""): Promise<AdminAccount[]> {
  const q = search ? `?search=${encodeURIComponent(search)}` : "";
  const res = await superAdminFetch(`/api/super-admin/admins${q}`);
  const data: { admins: AdminAccount[] } = await res.json();
  return data.admins;
}

export async function updateAdminStatus(adminId: number, isActive: boolean): Promise<void> {
  await superAdminFetch(`/api/super-admin/admins/${adminId}/status`, {
    method: "PATCH",
    body: JSON.stringify({ is_active: isActive }),
  });
}

export async function listAdminInvitations(): Promise<AdminInvitation[]> {
  const res = await superAdminFetch("/api/super-admin/admin-invitations");
  const data: { invitations: AdminInvitation[] } = await res.json();
  return data.invitations;
}

export async function createAdminInvitation(
  fullName: string,
  email: string,
): Promise<{ email_delivered: boolean; delivery_message: string; dev_invitation_url?: string }> {
  const res = await superAdminFetch("/api/super-admin/admin-invitations", {
    method: "POST",
    body: JSON.stringify({ full_name: fullName, email }),
  });
  const data: {
    invitation: { email_delivered: boolean; delivery_message: string };
    dev_invitation_url?: string;
  } = await res.json();
  return {
    email_delivered: data.invitation.email_delivered,
    delivery_message: data.invitation.delivery_message,
    dev_invitation_url: data.dev_invitation_url,
  };
}

export async function acceptAdminInvitation(
  token: string,
  username: string,
  password: string,
): Promise<{ message: string }> {
  const res = await fetch(`${API_BASE_URL}/api/auth/accept-admin-invitation`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token, username, password }),
  });
  if (!res.ok) {
    throw new ApiError(await getErrorMessage(res), res.status);
  }
  return res.json();
}

export async function getSuperAdminAuditLogs(limit = 50): Promise<AuditLogItem[]> {
  const res = await superAdminFetch(`/api/super-admin/audit-logs?limit=${limit}`);
  const data: { logs: AuditLogItem[] } = await res.json();
  return data.logs;
}

export async function getSystemMonitoring(): Promise<Record<string, unknown>> {
  const res = await superAdminFetch("/api/super-admin/system-monitoring");
  return res.json();
}

export async function getSyncSources(): Promise<SyncSource[]> {
  const res = await superAdminFetch("/api/admin/sync/sources");
  const data: { sources: SyncSource[] } = await res.json();
  return data.sources;
}

export async function getSyncHistory(limit = 20): Promise<SyncHistoryItem[]> {
  const res = await superAdminFetch(`/api/admin/sync/history?limit=${limit}`);
  const data: { history: SyncHistoryItem[] } = await res.json();
  return data.history;
}

export async function runAllSync(): Promise<Record<string, unknown>> {
  const res = await superAdminFetch("/api/admin/sync/run", { method: "POST" });
  return res.json();
}

export async function runTablesSync(): Promise<Record<string, unknown>> {
  const res = await superAdminFetch("/api/admin/sync/tables", { method: "POST" });
  return res.json();
}

export async function runSourceSync(sourceId: number): Promise<Record<string, unknown>> {
  const res = await superAdminFetch(`/api/super-admin/sync/sources/${sourceId}/run`, { method: "POST" });
  return res.json();
}

export async function toggleSyncSource(sourceId: number, isEnabled: boolean): Promise<void> {
  await superAdminFetch(`/api/super-admin/sync/sources/${sourceId}`, {
    method: "PATCH",
    body: JSON.stringify({ is_enabled: isEnabled }),
  });
}

export async function getSyncReviews(): Promise<SyncReviewItem[]> {
  const res = await superAdminFetch("/api/super-admin/sync/reviews");
  const data: { reviews: SyncReviewItem[] } = await res.json();
  return data.reviews;
}

export async function approveSyncReview(reviewId: number): Promise<void> {
  await superAdminFetch(`/api/super-admin/sync/reviews/${reviewId}/approve`, { method: "POST" });
}

export async function rejectSyncReview(reviewId: number): Promise<void> {
  await superAdminFetch(`/api/super-admin/sync/reviews/${reviewId}/reject`, { method: "POST" });
}

export async function revertSyncReview(reviewId: number): Promise<void> {
  await superAdminFetch(`/api/super-admin/sync/reviews/${reviewId}/revert`, { method: "POST" });
}