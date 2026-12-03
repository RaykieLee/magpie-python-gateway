import { Fragment, useState } from "react";
import { ChevronDown, ChevronRight, RefreshCw, ShieldCheck, CheckCircle2, XCircle } from "lucide-react";
import { type GatewayRequestLog, type OverviewStats } from "@/lib/api";
import { formatTimeAgo } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";

interface UsagePageProps {
  stats: OverviewStats | null;
  requests: GatewayRequestLog[];
  onRefresh: () => Promise<void>;
}

export function UsagePage({ stats, requests, onRefresh }: UsagePageProps) {
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  async function handleRefresh() {
    setRefreshing(true);
    try {
      await onRefresh();
    } finally {
      setRefreshing(false);
    }
  }

  const successRate =
    stats && stats.requests_total > 0
      ? `${Math.round((stats.requests_succeeded / stats.requests_total) * 100)}%`
      : "—";

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-4">
        <div>
          <h1 className="text-[19px] font-semibold tracking-tight">Usage</h1>
          <p className="text-[13px] text-muted-foreground mt-0.5">
            Request ledger with per-attempt failover traces, token accounting, and redaction counts.
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={handleRefresh} disabled={refreshing}>
          <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`} />
          Refresh
        </Button>
      </div>

      {/* KPI Strip */}
      <div className="grid grid-cols-2 sm:grid-cols-5 gap-2.5">
        <Card className="p-3.5">
          <div className="text-[11.5px] text-muted-foreground">Requests</div>
          <div className="text-[20px] font-semibold tracking-tight tabular-nums mt-1">
            {stats?.requests_total ?? 0}
          </div>
        </Card>
        <Card className="p-3.5">
          <div className="text-[11.5px] text-muted-foreground">Success rate</div>
          <div className="text-[20px] font-semibold tracking-tight tabular-nums mt-1">{successRate}</div>
        </Card>
        <Card className="p-3.5">
          <div className="text-[11.5px] text-muted-foreground">Total tokens</div>
          <div className="text-[20px] font-semibold tracking-tight tabular-nums mt-1">
            {(stats?.total_tokens ?? 0).toLocaleString()}
          </div>
        </Card>
        <Card className="p-3.5">
          <div className="text-[11.5px] text-muted-foreground">Items masked</div>
          <div className="text-[20px] font-semibold tracking-tight tabular-nums mt-1">
            {stats?.total_redactions ?? 0}
          </div>
        </Card>
        <Card className="p-3.5">
          <div className="text-[11.5px] text-muted-foreground">Avg latency</div>
          <div className="text-[20px] font-semibold tracking-tight tabular-nums mt-1">
            {stats?.avg_latency_ms ?? 0}ms
          </div>
        </Card>
      </div>

      {/* Request & Attempt Ledger */}
      <Card className="overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="border-b border-border bg-secondary/40 text-[11.5px] font-medium text-muted-foreground">
                <th className="py-2.5 pl-3 pr-2 w-8"></th>
                <th className="py-2.5 px-2">Time</th>
                <th className="py-2.5 px-2">Requested → Served</th>
                <th className="py-2.5 px-2">Key</th>
                <th className="py-2.5 px-2">Status</th>
                <th className="py-2.5 px-2 text-right">Attempts</th>
                <th className="py-2.5 px-2 text-right">Masked</th>
                <th className="py-2.5 px-2 text-right">Tokens</th>
                <th className="py-2.5 pl-2 pr-4 text-right">Latency</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border text-[12.5px]">
              {requests.length === 0 ? (
                <tr>
                  <td colSpan={9} className="py-10 text-center text-muted-foreground">
                    No gateway requests yet. Try sending a request in <strong>Gateway → Live Playground</strong>.
                  </td>
                </tr>
              ) : (
                requests.map((r) => {
                  const isOpen = expandedId === r.id;
                  return (
                    <Fragment key={r.id}>
                      <tr
                        onClick={() => setExpandedId(isOpen ? null : r.id)}
                        className="cursor-pointer hover:bg-secondary/35 transition-colors"
                      >
                        <td className="py-2.5 pl-3 pr-2 text-muted-foreground">
                          {isOpen ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
                        </td>
                        <td className="py-2.5 px-2 text-muted-foreground whitespace-nowrap">
                          {formatTimeAgo(r.created_at)}
                        </td>
                        <td className="py-2.5 px-2">
                          <div className="flex items-center gap-1.5 flex-wrap">
                            <code className="font-mono text-[12px] font-medium">{r.requested_model}</code>
                            {r.final_provider_slug && (
                              <span className="text-[11.5px] text-muted-foreground font-mono">
                                → {r.final_provider_slug}/{r.final_model}
                              </span>
                            )}
                            {r.stream && (
                              <Badge variant="outline" className="text-[10px] px-1.5 py-0">
                                SSE
                              </Badge>
                            )}
                          </div>
                        </td>
                        <td className="py-2.5 px-2 text-muted-foreground">{r.api_key_name}</td>
                        <td className="py-2.5 px-2">
                          <Badge
                            variant={
                              r.status === "succeeded" ? "success" : r.status === "blocked" ? "warning" : "danger"
                            }
                          >
                            {r.status} · {r.http_status}
                          </Badge>
                        </td>
                        <td className="py-2.5 px-2 text-right tabular-nums">
                          <span className={r.attempts.length > 1 ? "font-semibold text-[var(--status-amber)]" : ""}>
                            {r.attempts.length}
                          </span>
                        </td>
                        <td className="py-2.5 px-2 text-right tabular-nums">
                          {r.redaction_count > 0 ? (
                            <span className="inline-flex items-center gap-1 text-[var(--status-green)] font-medium">
                              <ShieldCheck className="h-3.5 w-3.5" />
                              {r.redaction_count}
                            </span>
                          ) : (
                            <span className="text-muted-foreground">0</span>
                          )}
                        </td>
                        <td className="py-2.5 px-2 text-right tabular-nums font-mono text-[12px]">
                          {r.total_tokens}
                        </td>
                        <td className="py-2.5 pl-2 pr-4 text-right tabular-nums text-muted-foreground">
                          {r.latency_ms}ms
                        </td>
                      </tr>

                      {isOpen && (
                        <tr className="bg-secondary/25">
                          <td colSpan={9} className="px-6 py-3">
                            <div className="space-y-2">
                              <div className="flex items-center justify-between text-[11.5px] text-muted-foreground">
                                <span className="font-mono">Request ID: {r.id}</span>
                                <span className="tabular-nums">
                                  Prompt: {r.prompt_tokens} · Completion: {r.completion_tokens}
                                  {r.ttft_ms != null ? ` · TTFT: ${r.ttft_ms}ms` : ""}
                                </span>
                              </div>
                              {r.error_message && (
                                <div className="rounded bg-[var(--status-red-soft)] px-2.5 py-1.5 text-[12px] text-[var(--status-red)]">
                                  {r.error_message}
                                </div>
                              )}
                              <div className="space-y-1">
                                {r.attempts.map((a) => (
                                  <div
                                    key={a.id}
                                    className="flex items-center justify-between rounded-md border border-border bg-card px-3 py-1.5 text-[12px]"
                                  >
                                    <div className="flex items-center gap-2">
                                      {a.status === "succeeded" ? (
                                        <CheckCircle2 className="h-3.5 w-3.5 text-[var(--status-green)]" />
                                      ) : (
                                        <XCircle className="h-3.5 w-3.5 text-[var(--status-red)]" />
                                      )}
                                      <span className="text-muted-foreground tabular-nums">#{a.attempt_index}</span>
                                      <span className="font-medium">{a.provider_name}</span>
                                      <code className="font-mono text-[11.5px] text-muted-foreground">
                                        {a.provider_slug}/{a.model_id}
                                      </code>
                                      {a.error_message && (
                                        <span className="text-[11.5px] text-[var(--status-red)] truncate max-w-[360px]">
                                          — {a.error_message}
                                        </span>
                                      )}
                                    </div>
                                    <div className="flex items-center gap-3 tabular-nums text-muted-foreground">
                                      <span>HTTP {a.http_status}</span>
                                      <span>{a.latency_ms}ms</span>
                                    </div>
                                  </div>
                                ))}
                              </div>
                            </div>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}
