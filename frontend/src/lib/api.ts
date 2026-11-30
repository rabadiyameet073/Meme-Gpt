/**
 * MemeGPT — Frontend API Client Module
 * Matches specifications from 04_Frontend/API_Integration.md
 */

import type { Meme, MemeMatch, MemeRecord, MemeSearchResult } from "@/types";
export type { Meme, MemeMatch, MemeRecord, MemeSearchResult };
export type MemeResult = MemeMatch;

const RAW_API_BASE =
  (typeof import.meta !== "undefined" && import.meta.env?.VITE_API_URL) ||
  (typeof globalThis !== "undefined" && (globalThis as any).process?.env?.NEXT_PUBLIC_API_URL) ||
  "http://localhost:8000";

export const API_BASE = RAW_API_BASE.replace(/\/+$/, "").replace(/\/api(?:\/v1)?$/i, "");

export class ApiError extends Error {
  status: number;
  data: any;
  retry_after?: number;
  code?: string;

  constructor(status: number, data: any) {
    const message =
      data?.error?.message ||
      data?.message ||
      data?.detail ||
      `API Error ${status}`;
    super(message);
    this.status = status;
    this.data = data;
    this.retry_after = data?.retry_after;
    this.code = data?.error?.code || data?.code;
  }
}

export class ValidationError extends Error {
  errors: Array<{ field: string; message: string }>;
  status: number;

  constructor(errors: Array<{ field: string; message: string }>) {
    const summary = errors.map((e) => `${e.field}: ${e.message}`).join(", ") || "Validation Error";
    super(summary);
    this.name = "ValidationError";
    this.status = 422;
    this.errors = errors;
  }
}

export async function apiRequest<T>(
  path: string,
  options: RequestInit = {}
): Promise<T> {
  const url = path.startsWith("http") ? path : `${API_BASE}${path}`;
  const storedToken = typeof localStorage !== "undefined" ? localStorage.getItem("memegpt_access_token") : null;

  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(storedToken ? { Authorization: `Bearer ${storedToken}` } : {}),
    ...(options.headers as Record<string, string>),
  };

  const response = await fetch(url, {
    credentials: "include",
    ...options,
    headers,
  });

  const data = await response.json().catch(() => ({}));

  if (response.status === 422) {
    const details = Array.isArray(data?.detail)
      ? data.detail.map((d: any) => ({
          field: Array.isArray(d.loc) ? d.loc[d.loc.length - 1] : d.field || "query",
          message: d.msg || d.message || "Invalid value",
        }))
      : Array.isArray(data?.details)
      ? data.details
      : [{ field: "query", message: data?.message || "Validation failed" }];
    throw new ValidationError(details);
  }

  if (!response.ok) {
    throw new ApiError(response.status, data);
  }

  return data as T;
}

export interface SearchResponse {
  primary: any;
  topFive: any[];
  alternatives: any[];
  results?: any[];
  query_id?: string;
  queryId?: string;
  detectedCategories: string[];
  detectedTags: string[];
  cached?: boolean;
  latencyMs: number;
}

export interface MemeDetail extends MemeRecord {}

export interface TrendingResponse {
  items?: MemeRecord[];
  trending?: MemeRecord[];
  category?: string;
  total?: number;
  data?: {
    category?: string;
    period?: string;
    results?: MemeRecord[];
    meta?: any;
  };
  results?: MemeRecord[];
}

export interface FeedbackParams {
  queryId?: string;
  memeId: string;
  action: "copy" | "download" | "upvote" | "downvote" | "share" | string;
  format?: string;
}

export interface ChatRefineOptions {
  format?: string;
  limit?: number;
}

/**
 * A conversational turn. The payload is a superset of `MemeSearchResult` so the
 * chat view can reuse the same rendering path as a one-shot search.
 */
export interface ChatRefineResponse extends MemeSearchResult {
  success: boolean;
  session_id: string;
  query: string;
  enriched_query?: string;
  turn: number;
  intent_parsed?: Record<string, any>;
  is_reference_selection?: boolean;
  results?: MemeMatch[];
  total?: number;
  cached?: boolean;
}

export interface CollectionSummary {
  name: string;
  collection_name?: string;
  createdAt?: string;
  icon?: string;
  memeCount?: number;
  item_count?: number;
  isDefault?: boolean;
}

export interface SavedCollectionItem {
  id?: string;
  memeId?: string;
  name?: string;
  thumbnailUrl?: string;
  savedAt?: string;
  collection?: string;
}

export interface CollectionDetail {
  collection_name: string;
  item_count: number;
  items: SavedCollectionItem[];
}

// Exported API client object
export const api = {
  // ── v1 API Specification Endpoints ──────────────────────────────────────────
  search: (
    query: string,
    formatOrOptions: string | { format?: string; limit?: number; nsfw?: boolean; filters?: { categories?: string[]; exclude_ids?: string[] } } = "gif",
    limitParam: number = 5
  ) => {
    let format = "gif";
    let limit = limitParam;
    let nsfw = false;
    let filters: { categories?: string[]; exclude_ids?: string[] } | undefined = undefined;

    if (typeof formatOrOptions === "object" && formatOrOptions !== null) {
      format = formatOrOptions.format || "gif";
      limit = formatOrOptions.limit ?? limitParam;
      nsfw = formatOrOptions.nsfw ?? false;
      filters = formatOrOptions.filters;
    } else if (typeof formatOrOptions === "string") {
      format = formatOrOptions || "gif";
    }

    const payload: Record<string, any> = {
      query,
      format_preference: format,
      limit,
      nsfw,
      session_id: getSessionId(),
    };
    if (filters) {
      payload.filters = filters;
    }

    return apiRequest<SearchResponse>("/api/v1/search", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  getMeme: (slug: string) => apiRequest<MemeDetail>(`/api/v1/memes/${encodeURIComponent(slug)}`),

  getTrending: async (
    categoryOrOptions?: string | { category?: string; limit?: number; period?: string; offset?: number },
    limitParam: number = 20,
    periodParam: string = "24h"
  ) => {
    let category = "all";
    let limit = 20;
    let period = "24h";
    let offset = 0;

    if (typeof categoryOrOptions === "object" && categoryOrOptions !== null) {
      category = categoryOrOptions.category || "all";
      limit = categoryOrOptions.limit ?? 20;
      period = categoryOrOptions.period || "24h";
      offset = categoryOrOptions.offset ?? 0;
    } else if (typeof categoryOrOptions === "string") {
      category = categoryOrOptions || "all";
      limit = limitParam;
      period = periodParam;
    }

    const query = new URLSearchParams({
      category,
      limit: limit.toString(),
      period,
      offset: offset.toString(),
    });

    return apiRequest<TrendingResponse | MemeRecord[]>(`/api/v1/trending?${query.toString()}`);
  },

  trending: async (
    categoryOrOptions?: string | { category?: string; limit?: number; period?: string; offset?: number },
    limitParam: number = 20,
    periodParam: string = "24h"
  ) => {
    return api.getTrending(categoryOrOptions, limitParam, periodParam);
  },

  sendFeedback: (
    arg1: string | FeedbackParams,
    arg2?: string,
    arg3?: string,
    arg4?: string
  ) => {
    let query_id: string | undefined;
    let meme_id: string;
    let action: string;
    let format = "image";

    if (typeof arg1 === "object" && arg1 !== null) {
      query_id = arg1.queryId;
      meme_id = arg1.memeId;
      action = arg1.action;
      format = arg1.format || "image";
    } else if (arg4 !== undefined) {
      query_id = arg1;
      meme_id = arg2!;
      action = arg3!;
      format = arg4;
    } else if (arg3 !== undefined) {
      meme_id = arg1;
      action = arg2!;
      format = arg3;
    } else if (arg2 !== undefined) {
      meme_id = arg1;
      action = arg2;
    } else {
      meme_id = arg1;
      action = "click";
    }

    return apiRequest<{ recorded?: boolean; status?: string; message?: string }>("/api/v1/feedback", {
      method: "POST",
      body: JSON.stringify({
        query_id,
        meme_id,
        action,
        signal: action,
        format,
        session_id: getSessionId(),
      }),
    });
  },

  // ── Compatibility and Utility Endpoints ─────────────────────────────────────
  analyze: (query: string) =>
    apiRequest<MemeSearchResult>("/api/v1/analyze", {
      method: "POST",
      body: JSON.stringify({ query }),
    }),

  searchMemes: async (
    q = "",
    category = "",
    page = 1,
    limit = 50
  ): Promise<any> => {
    const p = new URLSearchParams({
      limit: limit.toString(),
      page: page.toString(),
    });
    if (q) p.set("q", q);
    if (category) p.set("category", category);
    return apiRequest(`/api/v1/memes?${p}`);
  },

  categories: () => apiRequest<string[]>("/api/v1/categories"),

  stats: () => apiRequest<any>("/api/v1/stats"),

  favorites: (sessionId: string) =>
    apiRequest<MemeRecord[]>(
      `/api/v1/favorites?sessionId=${encodeURIComponent(sessionId)}`
    ),

  toggleFavorite: (memeId: string, sessionId: string) =>
    apiRequest<{ isFavorite: boolean }>("/api/v1/favorites/toggle", {
      method: "POST",
      body: JSON.stringify({ memeId, sessionId }),
    }),

  // ── Conversational Refinement (`/api/v1/chat/*`) ───────────────────────────
  refineChat: (
    query: string,
    sessionId: string = getSessionId(),
    options: ChatRefineOptions = {}
  ) =>
    apiRequest<ChatRefineResponse>("/api/v1/chat/refine", {
      method: "POST",
      body: JSON.stringify({
        query,
        session_id: sessionId,
        format_preference: options.format,
        limit: options.limit ?? 5,
      }),
    }),

  chatHistory: (sessionId: string = getSessionId()) =>
    apiRequest<{ session_id: string; turns_count: number; history: any[] }>(
      `/api/v1/chat/sessions/${encodeURIComponent(sessionId)}`
    ),

  resetChat: (sessionId: string = getSessionId()) =>
    apiRequest<{ cleared: boolean; session_id: string }>(
      `/api/v1/chat/sessions/${encodeURIComponent(sessionId)}`,
      { method: "DELETE" }
    ),

  // ── Collections (`/api/v1/collections/*`) ──────────────────────────────────
  listCollections: (sessionId: string = getSessionId()) =>
    apiRequest<CollectionSummary[]>(
      `/api/v1/collections?session_id=${encodeURIComponent(sessionId)}`
    ),

  createCollection: (
    name: string,
    sessionId: string = getSessionId(),
    icon: string = "folder"
  ) =>
    apiRequest<CollectionSummary>(
      `/api/v1/collections?session_id=${encodeURIComponent(sessionId)}`,
      { method: "POST", body: JSON.stringify({ name, icon, meme_ids: [] }) }
    ),

  deleteCollection: (name: string, sessionId: string = getSessionId()) =>
    apiRequest<{ status: string; deleted_collection: string }>(
      `/api/v1/collections/${encodeURIComponent(name)}?session_id=${encodeURIComponent(sessionId)}`,
      { method: "DELETE" }
    ),

  collectionItems: (name: string, sessionId: string = getSessionId()) =>
    apiRequest<CollectionDetail>(
      `/api/v1/collections/${encodeURIComponent(name)}?session_id=${encodeURIComponent(sessionId)}`
    ),

  saveToCollection: (
    meme: { id: string; name: string; thumbnailUrl?: string },
    collection: string = "Favorites",
    sessionId: string = getSessionId()
  ) =>
    apiRequest<{ status: string; meme: SavedCollectionItem }>(
      `/api/v1/collections/memes?session_id=${encodeURIComponent(sessionId)}`,
      {
        method: "POST",
        body: JSON.stringify({
          meme_id: meme.id,
          name: meme.name,
          thumbnail_url: meme.thumbnailUrl || "",
          collection,
        }),
      }
    ),

  removeFromCollection: (
    memeId: string,
    collection: string = "Favorites",
    sessionId: string = getSessionId()
  ) =>
    apiRequest<boolean>(
      `/api/v1/collections/memes/${encodeURIComponent(
        memeId
      )}?session_id=${encodeURIComponent(sessionId)}&collection=${encodeURIComponent(collection)}`,
      { method: "DELETE" }
    ),

  createMeme: (data: any) =>
    apiRequest<MemeRecord>("/api/v1/admin/memes", {
      method: "POST",
      body: JSON.stringify(data),
    }),

  deleteMeme: (id: string) =>
    apiRequest<{ success: boolean }>(`/api/v1/admin/memes/${id}`, {
      method: "DELETE",
    }),

  vote: (memeId: string, vote: 1 | -1, sessionId: string) =>
    apiRequest<{ success: boolean }>("/api/v1/vote", {
      method: "POST",
      body: JSON.stringify({ memeId, vote, sessionId }),
    }),

  export: (query: string, format: string, result: MemeSearchResult) =>
    apiRequest<{ content: string; filename: string }>("/api/v1/export", {
      method: "POST",
      body: JSON.stringify({ query, format, result }),
    }),

  health: () =>
    apiRequest<{
      status: string;
      service: string;
      version: string;
      uptime_seconds?: number;
      modelsLoaded?: boolean;
    }>("/api/v1/health"),

  flagMeme: (memeId: string, reason: string, details?: string) =>
    apiRequest<{ flagged: boolean; total_flags: number; moderation_status?: string }>(
      "/api/v1/moderation/flag",
      {
        method: "POST",
        body: JSON.stringify({ meme_id: memeId, reason, details }),
      }
    ),

  getModerationQueue: () =>
    apiRequest<{ queue: any[] }>("/api/v1/moderation/queue"),

  reviewMeme: (memeId: string, action: "approve" | "remove") =>
    apiRequest<{ meme_id: string; status: string }>("/api/v1/moderation/review", {
      method: "POST",
      body: JSON.stringify({ meme_id: memeId, action }),
    }),

  classifyImage: (imageUrl: string) =>
    apiRequest<{ is_nsfw: boolean; confidence: number; category: string }>(
      "/api/v1/moderation/classify",
      {
        method: "POST",
        body: JSON.stringify({ image_url: imageUrl }),
      }
    ),

  getSuggestionChips: (limit = 8) =>
    apiRequest<{ success: boolean; chips: { label: string; query: string; emotion?: string }[] }>(
      `/api/v1/chips/suggestions?limit=${limit}`
    ),
};

export function getSessionId(): string {
  const key = "memegpt-session";
  if (typeof window === "undefined" || !window.localStorage) {
    return "anonymous-session";
  }
  let id = localStorage.getItem(key);
  if (!id) {
    id = crypto.randomUUID ? crypto.randomUUID() : `sess-${Date.now()}`;
    localStorage.setItem(key, id);
  }
  return id;
}

export function download(content: string, filename: string): void {
  if (typeof window === "undefined") return;
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([content], { type: "text/plain" }));
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
