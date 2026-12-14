import type {
  BriefingData,
  ChartConfig,
  DashboardDataPayload,
  ExpertReview,
  Dataset,
  DatasetDetail,
  InsightReport,
  SessionSummary,
  SessionResultsSnapshot,
  ThreadView,
  UploadResponse,
} from "@/types";

import { getAccessToken } from "@/lib/supabase";

export interface LatestAnalysis {
  session_id: string;
  updated_at: string;
  raw_query: string | null;
  charts: ChartConfig[];
  insight: InsightReport | null;
  briefing: BriefingData | null;
  expert_review: ExpertReview | null;
}

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

/**
 * The single place an access token is read. Async because Supabase refreshes
 * expired tokens on demand — never cache the result across requests.
 */
export async function getAuthHeaders(
  headers: Record<string, string> = {},
): Promise<Record<string, string>> {
  const token = await getAccessToken();
  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
  }
  return headers;
}

export async function fetchHealth() {
  const res = await fetch(`${API_URL}/health`);
  return res.json();
}

export async function getDashboard(userId = "default"): Promise<ChartConfig[]> {
  const res = await fetch(`${API_URL}/dashboard?user_id=${userId}`, {
    headers: await getAuthHeaders(),
  });
  const data = await res.json();
  return (data.charts ?? data) as ChartConfig[];
}

export async function pinChart(sessionId: string, chart: object, userId = "default") {
  const res = await fetch(`${API_URL}/dashboard/pin`, {
    method: "POST",
    headers: await getAuthHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ session_id: sessionId, user_id: userId, chart }),
  });
  if (!res.ok) throw new Error(`Pin failed: ${res.status}`);
}

/** The user switched a chart's type: persist it on the stored chart and log the override.
 *  Returns the updated chart (with any lint note), or null when the server didn't keep it. */
export async function sendChartFeedback(
  sessionId: string,
  chartId: string,
  chartType: ChartConfig["chart_type"],
): Promise<ChartConfig | null> {
  const res = await fetch(`${API_URL}/dashboard/chart-feedback`, {
    method: "POST",
    headers: await getAuthHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ session_id: sessionId, chart_id: chartId, chart_type: chartType }),
  });
  if (!res.ok) return null;
  return ((await res.json()) as { chart: ChartConfig }).chart;
}

export async function unpinChart(chartId: string, userId = "default") {
  await fetch(`${API_URL}/dashboard/${chartId}?user_id=${userId}`, {
    method: "DELETE",
    headers: await getAuthHeaders(),
  });
}

export async function getLatestAnalysis(): Promise<LatestAnalysis | null> {
  const res = await fetch(`${API_URL}/dashboard/latest`, {
    headers: await getAuthHeaders(),
  });
  if (!res.ok) return null;
  const data = await res.json();
  return (data?.latest ?? null) as LatestAnalysis | null;
}

/**
 * Phase 5: fetch the .pptx as a blob (auth-aware), then trigger a browser download.
 * We can't use a plain anchor link because that wouldn't carry the Authorization header.
 */
export async function downloadLatestReportPptx(): Promise<void> {
  const res = await fetch(`${API_URL}/dashboard/latest/report.pptx`, {
    headers: await getAuthHeaders(),
  });
  if (!res.ok) {
    throw new Error(`Report download failed: ${res.status} ${res.statusText}`);
  }
  // Read filename from Content-Disposition if present, fall back to a sane default
  const disposition = res.headers.get("Content-Disposition") ?? "";
  const match = disposition.match(/filename="?([^";]+)"?/i);
  const filename = match?.[1] ?? "analystai_report.pptx";

  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
}

/** Throws on any failure: an empty list must mean "no analyses", never "the server was down". */
export async function listSessions(): Promise<SessionSummary[]> {
  const res = await fetch(`${API_URL}/api/sessions`, { headers: await getAuthHeaders() });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return (await res.json()) as SessionSummary[];
}

/** null only for a 404 (deleted, or not this user's); any other failure throws. */
async function getOrGone<T>(path: string): Promise<T | null> {
  const res = await fetch(`${API_URL}${path}`, { headers: await getAuthHeaders() });
  if (res.status === 404) return null;
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return (await res.json()) as T;
}

export async function getSessionResults(
  sessionId: string
): Promise<SessionResultsSnapshot | null> {
  const res = await fetch(`${API_URL}/api/sessions/${sessionId}/results`, {
    headers: await getAuthHeaders(),
  });
  if (!res.ok) return null;
  return (await res.json()) as SessionResultsSnapshot;
}

export async function deleteSession(sessionId: string): Promise<boolean> {
  const res = await fetch(`${API_URL}/api/sessions/${sessionId}`, {
    method: "DELETE",
    headers: await getAuthHeaders(),
  });
  return res.ok || res.status === 404;   // deleted in another tab: gone either way
}

// ── Phase 5.6b workspace ───────────────────────────────────────────────────────

export type ThreadPatch = Partial<Pick<SessionSummary, "title" | "pinned" | "archived">>;

export async function patchSession(sessionId: string, patch: ThreadPatch): Promise<SessionSummary | null> {
  const res = await fetch(`${API_URL}/api/sessions/${sessionId}`, {
    method: "PATCH",
    headers: await getAuthHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(patch),
  });
  return res.ok ? ((await res.json()) as SessionSummary) : null;
}

/** Every question in a thread with the report it delivered, exactly as delivered. */
export async function getThread(sessionId: string): Promise<ThreadView | null> {
  return getOrGone<ThreadView>(`/api/sessions/${sessionId}/thread`);
}

async function download(path: string, fallback: string): Promise<void> {
  const res = await fetch(`${API_URL}${path}`, { headers: await getAuthHeaders() });
  if (!res.ok) throw new Error(`Download failed: ${res.status}`);
  const name = (res.headers.get("Content-Disposition") ?? "").match(/filename="?([^";]+)"?/i)?.[1] ?? fallback;
  const url = URL.createObjectURL(await res.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
}

/** One report as a PowerPoint, built from what it delivered. */
export const downloadReportPptx = (runId: string) => download(`/runs/${runId}/report.pptx`, "analystai_report.pptx");
export const downloadThreadMarkdown = (sessionId: string) =>
  download(`/api/sessions/${sessionId}/export.md`, "analysis.md");

export async function listDatasets(): Promise<Dataset[]> {
  const res = await fetch(`${API_URL}/api/datasets`, { headers: await getAuthHeaders() });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return (await res.json()) as Dataset[];
}

export async function getDataset(id: string): Promise<DatasetDetail | null> {
  return getOrGone<DatasetDetail>(`/api/datasets/${id}`);
}

export async function renameDataset(id: string, name: string): Promise<Dataset | null> {
  const res = await fetch(`${API_URL}/api/datasets/${id}`, {
    method: "PATCH",
    headers: await getAuthHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ name }),
  });
  return res.ok ? ((await res.json()) as Dataset) : null;
}

export async function deleteDataset(id: string): Promise<boolean> {
  const res = await fetch(`${API_URL}/api/datasets/${id}`, { method: "DELETE", headers: await getAuthHeaders() });
  return res.ok || res.status === 404;
}

/** "Keep as a separate dataset": undo an automatic new version. */
export async function splitVersion(versionId: string): Promise<Dataset | null> {
  const res = await fetch(`${API_URL}/api/datasets/versions/${versionId}/split`, {
    method: "POST",
    headers: await getAuthHeaders(),
  });
  return res.ok ? ((await res.json()) as Dataset) : null;
}

/** Upload a file; with `datasetId` it becomes a new version of that dataset. */
export async function uploadFile(file: File, datasetId?: string): Promise<UploadResponse> {
  const form = new FormData();
  form.append("file", file);
  if (datasetId) form.append("dataset_id", datasetId);
  const res = await fetch(`${API_URL}/connectors/upload`, { method: "POST", headers: await getAuthHeaders(), body: form });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data as { detail?: string }).detail || "Upload failed");
  return data as UploadResponse;
}

/** A public share link (Google Sheets/Drive, OneDrive/SharePoint, Dropbox, any https CSV/xlsx),
 * downloaded once by the server and filed exactly as an upload of the same file (Phase 5.8b). */
export async function importLink(url: string): Promise<UploadResponse> {
  const res = await fetch(`${API_URL}/connectors/link`, {
    method: "POST",
    headers: await getAuthHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ url }),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data as { detail?: string }).detail || "The link couldn't be imported");
  return data as UploadResponse;
}

/** A SaaS import (Phase 5.8c): a vendor account's tables, each a dataset, got again on demand. */
export interface ImportTable {
  name: string;
  label: string;
  dataset_id: string;
  rows?: number;
  as_of?: string;          // the last good copy's time
  cut_from?: string | null; // the first day a cut table still holds
  cut_by?: "row_limit" | "vendor_window" | null; // why: the import's row limit, or the vendor's own window
  filed?: "new_version" | "unchanged" | "empty";
  error?: { code: string; what: string } | null;
  said?: string | null;    // the error in words
  failed_at?: string;
}

export interface ImportView {
  id: string;
  vendor: "stripe" | "shopify";
  label: string;
  account: string;
  test_mode: boolean;
  window_from: string | null;
  window_days?: number | null; // the vendor's own window (Shopify: 60 days): no 12-month choice
  state: "idle" | "refreshing" | "failed";
  interrupted: boolean;
  said?: string;
  started_at: string | null;
  last_success_at: string | null;
  // queued: the refresh waits for the server's turn (the server says when, never the browser)
  progress: { table: number; of: number; name: string } | { queued: true } | null;
  tables: ImportTable[];
}

async function importCall<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(`${API_URL}/api/imports${path}`, {
    ...init,
    headers: await getAuthHeaders(init.body ? { "Content-Type": "application/json" } : {}),
  });
  // a 5xx from a proxy isn't JSON: said, never "Unexpected token"
  const data = await res.json().catch(() => ({ detail: `The server answered ${res.status}.` }));
  if (!res.ok) throw new Error((data as { detail?: string }).detail || "The import failed");
  return data as T;
}

export const listImports = () => importCall<ImportView[]>("");
export const getImport = (id: string) => importCall<ImportView>(`/${id}`);
export const createImport = (body: { vendor: string; key: string; shop?: string; client_id?: string }) =>
  importCall<ImportView>("", { method: "POST", body: JSON.stringify(body) });
export const refreshImport = (id: string) => importCall<ImportView>(`/${id}/refresh`, { method: "POST" });
export const replaceImportKey = (id: string, body: { vendor: string; key: string; shop?: string; client_id?: string }) =>
  importCall<ImportView>(`/${id}/key`, { method: "PUT", body: JSON.stringify(body) });
export const setImportWindow = (id: string, last12Months: boolean) =>
  importCall<ImportView>(`/${id}/window`, { method: "PUT", body: JSON.stringify({ last_12_months: last12Months }) });
export const deleteImport = (id: string, tables: boolean) =>
  importCall<{ deleted: string }>(`/${id}?tables=${tables}`, { method: "DELETE" });

export type DashboardDataResult =
  | { status: "ok"; payload: DashboardDataPayload }
  | { status: "empty" }
  | { status: "too_large"; detail: string }
  | { status: "error"; detail: string };

export async function getLatestDashboardData(): Promise<DashboardDataResult> {
  const res = await fetch(`${API_URL}/dashboard/latest/data`, {
    headers: await getAuthHeaders(),
  });
  if (res.status === 404) return { status: "empty" };
  if (res.status === 422) {
    const body = await res.json().catch(() => ({}));
    return { status: "too_large", detail: body.detail ?? "Dataset too large." };
  }
  if (!res.ok) return { status: "error", detail: `${res.status} ${res.statusText}` };
  return { status: "ok", payload: (await res.json()) as DashboardDataPayload };
}

/** The latest dashboard under filters, recomputed on the server (a domain's tiles and KPI charts
 * need its rules): new data per chart id it could rebuild, tiles by label, the filtered row count. */
export interface FilteredDashboard {
  charts: Record<string, Record<string, unknown>[]>;
  tiles: Record<string, string>;
  /** Each filtered tile's own context and each rebuilt chart's own title (a date range: "as of
   * 30 Jun 2026", never the report's date): the server's words, as its numbers are. */
  contexts?: Record<string, string>;
  titles?: Record<string, string>;
  /** The rows each rebuilt chart read (its footer), never the whole data's count. */
  counts?: Record<string, number>;
  rows: number | null;   // null: a small cell on patient data (its count is not shown either)
  /** Patient data filtered below 11 records: no number is shown (a small cell). */
  suppressed?: boolean;
}

export async function getFilteredDashboard(filters: Record<string, unknown>): Promise<FilteredDashboard> {
  const res = await fetch(`${API_URL}/dashboard/latest/filtered`, {
    method: "POST",
    headers: await getAuthHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ filters }),
  });
  if (!res.ok) throw new Error(`filtered dashboard: ${res.status}`);
  return (await res.json()) as FilteredDashboard;
}

export { API_URL };
