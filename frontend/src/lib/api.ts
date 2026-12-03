export interface Provider {
  id: number;
  name: string;
  slug: string;
  vendor: string;
  protocol: "openai_compatible" | "anthropic" | "gemini" | "litellm_native" | "mock";
  base_url: string;
  api_key_masked: string;
  has_api_key: boolean;
  models: string[];
  enabled: boolean;
  timeout_seconds: number;
  extra_config: Record<string, unknown>;
  in_cooldown: boolean;
  created_at: string;
  updated_at: string;
}

export interface RouteGroupMember {
  id?: number;
  provider_id: number;
  provider_slug?: string;
  provider_name?: string;
  model_id: string;
  weight: number;
  position: number;
  enabled: boolean;
}

export interface RouteGroup {
  id: number;
  name: string;
  slug: string;
  description: string;
  strategy: "priority" | "weighted" | "round_robin";
  enabled: boolean;
  semantic_pii_enabled: boolean;
  members: RouteGroupMember[];
  created_at: string;
  updated_at: string;
}

export interface ApiKeyItem {
  id: number;
  name: string;
  key_prefix: string;
  enabled: boolean;
  allowed_groups: string[];
  rate_limit_rpm: number;
  semantic_pii_enabled: boolean;
  total_requests: number;
  total_tokens: number;
  last_used_at: string | null;
  created_at: string;
}

export interface ApiKeyCreated extends ApiKeyItem {
  raw_key: string;
}

export interface RedactionConfig {
  enabled: boolean;
  fail_closed: boolean;
  ttl_seconds: number;
  semantic_pii_url: string;
  active_mappings: number;
  cache_hits: number;
  cache_misses: number;
  cache_entries: number;
  rules_version: string;
}

export interface RedactionRule {
  id: number;
  name: string;
  category: "secret" | "personal" | "network" | "crypto" | "email" | "phone" | "ip" | "custom";
  pattern: string;
  placeholder_prefix: string;
  validator: string;
  enabled: boolean;
  is_builtin: boolean;
  description: string;
}

export interface RedactionMatch {
  rule_name: string;
  category: string;
  placeholder: string;
  original_preview: string;
  layer?: string;
}

export interface RedactionTestResult {
  original: string;
  redacted: string;
  restored: string;
  redaction_count: number;
  cache_hit: boolean;
  semantic_used: boolean;
  matches: RedactionMatch[];
}

export interface RequestAttempt {
  id: number;
  attempt_index: number;
  provider_slug: string;
  provider_name: string;
  model_id: string;
  status: string;
  http_status: number;
  latency_ms: number;
  error_type: string | null;
  error_message: string | null;
  created_at: string;
}

export interface GatewayRequestLog {
  id: string;
  api_key_name: string;
  requested_model: string;
  resolved_group: string | null;
  final_provider_slug: string | null;
  final_model: string | null;
  stream: boolean;
  status: string;
  http_status: number;
  redaction_count: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  latency_ms: number;
  ttft_ms: number | null;
  error_message: string | null;
  created_at: string;
  attempts: RequestAttempt[];
}

export interface OverviewStats {
  providers_total: number;
  providers_enabled: number;
  groups_total: number;
  keys_total: number;
  keys_enabled: number;
  requests_total: number;
  requests_succeeded: number;
  requests_failed: number;
  total_tokens: number;
  total_redactions: number;
  avg_latency_ms: number;
  masking_enabled: boolean;
}

export interface PlaygroundResult {
  request_id: string;
  provider_slug: string;
  model_id: string;
  resolved_group: string | null;
  redaction_count: number;
  redaction_cache_hits?: number;
  redaction_cache_misses?: number;
  semantic_pii_used?: boolean;
  redacted_messages: Array<{ role: string; content: string }>;
  redaction_matches: RedactionMatch[];
  attempts: Array<{
    attempt_index: number;
    provider_slug: string;
    provider_name: string;
    model_id: string;
    status: string;
    http_status: number;
    latency_ms: number;
    error_message: string | null;
  }>;
  response: {
    choices: Array<{ message: { role: string; content: string | null } }>;
    usage?: { prompt_tokens: number; completion_tokens: number; total_tokens: number };
  };
  latency_ms: number;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
  });
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      msg = body.detail || body.error?.message || msg;
    } catch {
      // ignore
    }
    throw new Error(msg);
  }
  return res.json() as Promise<T>;
}

export const api = {
  getOverview: () => request<OverviewStats>("/api/admin/overview"),

  // Providers
  listProviders: () => request<Provider[]>("/api/admin/providers"),
  createProvider: (data: {
    name: string;
    slug: string;
    vendor?: string;
    protocol: string;
    base_url: string;
    api_key: string;
    models: string[];
    enabled: boolean;
    timeout_seconds?: number;
    extra_config?: Record<string, unknown>;
  }) => request<Provider>("/api/admin/providers", { method: "POST", body: JSON.stringify(data) }),
  updateProvider: (id: number, data: Record<string, unknown>) =>
    request<Provider>(`/api/admin/providers/${id}`, { method: "PUT", body: JSON.stringify(data) }),
  deleteProvider: (id: number) =>
    request<{ deleted: boolean }>(`/api/admin/providers/${id}`, { method: "DELETE" }),
  testProvider: (id: number) =>
    request<{ ok: boolean; latency_ms: number; model: string; preview?: string; error?: string }>(
      `/api/admin/providers/${id}/test`,
      { method: "POST" }
    ),

  // Groups
  listGroups: () => request<RouteGroup[]>("/api/admin/groups"),
  createGroup: (data: {
    name: string;
    slug: string;
    description: string;
    strategy: string;
    enabled: boolean;
    semantic_pii_enabled?: boolean;
    members: RouteGroupMember[];
  }) => request<RouteGroup>("/api/admin/groups", { method: "POST", body: JSON.stringify(data) }),
  updateGroup: (id: number, data: Record<string, unknown>) =>
    request<RouteGroup>(`/api/admin/groups/${id}`, { method: "PUT", body: JSON.stringify(data) }),
  deleteGroup: (id: number) =>
    request<{ deleted: boolean }>(`/api/admin/groups/${id}`, { method: "DELETE" }),

  // API Keys
  listKeys: () => request<ApiKeyItem[]>("/api/admin/keys"),
  createKey: (data: {
    name: string;
    allowed_groups: string[];
    rate_limit_rpm: number;
    semantic_pii_enabled?: boolean;
  }) => request<ApiKeyCreated>("/api/admin/keys", { method: "POST", body: JSON.stringify(data) }),
  updateKey: (id: number, data: Record<string, unknown>) =>
    request<ApiKeyItem>(`/api/admin/keys/${id}`, { method: "PUT", body: JSON.stringify(data) }),
  deleteKey: (id: number) =>
    request<{ deleted: boolean }>(`/api/admin/keys/${id}`, { method: "DELETE" }),

  // Masking
  getMaskingConfig: () => request<RedactionConfig>("/api/admin/masking/config"),
  updateMaskingConfig: (data: Partial<RedactionConfig>) =>
    request<RedactionConfig>("/api/admin/masking/config", { method: "PUT", body: JSON.stringify(data) }),
  clearMaskingCache: () => request<{ cleared: boolean }>("/api/admin/masking/cache/clear", { method: "POST" }),
  listMaskingRules: () => request<RedactionRule[]>("/api/admin/masking/rules"),
  createMaskingRule: (data: {
    name: string;
    category: string;
    pattern: string;
    placeholder_prefix: string;
    description: string;
  }) => request<RedactionRule>("/api/admin/masking/rules", { method: "POST", body: JSON.stringify(data) }),
  updateMaskingRule: (id: number, data: Record<string, unknown>) =>
    request<RedactionRule>(`/api/admin/masking/rules/${id}`, { method: "PUT", body: JSON.stringify(data) }),
  deleteMaskingRule: (id: number) =>
    request<{ deleted: boolean }>(`/api/admin/masking/rules/${id}`, { method: "DELETE" }),
  testMasking: (text: string, use_semantic_pii = false, session_id = "sandbox-session") =>
    request<RedactionTestResult>("/api/admin/masking/test", {
      method: "POST",
      body: JSON.stringify({ text, session_id, use_semantic_pii }),
    }),

  // Usage
  listRequests: (limit = 50) => request<GatewayRequestLog[]>(`/api/admin/usage/requests?limit=${limit}`),

  // Playground
  playgroundChat: (data: {
    model: string;
    message: string;
    system_prompt?: string;
    session_id?: string;
    api_key?: string;
  }) => request<PlaygroundResult>("/api/admin/playground/chat", { method: "POST", body: JSON.stringify(data) }),
};
