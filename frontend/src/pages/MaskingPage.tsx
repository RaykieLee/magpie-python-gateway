import { useState } from "react";
import { Plus, Trash2, Shield, ShieldAlert, FlaskConical } from "lucide-react";
import { api, type RedactionConfig, type RedactionRule, type RedactionTestResult } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Switch } from "@/components/ui/switch";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Label } from "@/components/ui/label";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

interface MaskingPageProps {
  config: RedactionConfig | null;
  rules: RedactionRule[];
  onRefresh: () => Promise<void>;
}

export function MaskingPage({ config, rules, onRefresh }: MaskingPageProps) {
  const [dialogOpen, setDialogOpen] = useState(false);
  const [name, setName] = useState("");
  const [category, setCategory] = useState<"secret" | "email" | "phone" | "ip" | "custom">("custom");
  const [pattern, setPattern] = useState("");
  const [prefix, setPrefix] = useState("CUSTOM");
  const [description, setDescription] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  // Live sandbox
  const [sampleText, setSampleText] = useState(
    'Deploy user alice.chen@company.com (phone 13912345678) with token sk-prod-abcdef123456789012 on 192.168.10.42.'
  );
  const [testResult, setTestResult] = useState<RedactionTestResult | null>(null);
  const [testing, setTesting] = useState(false);

  async function toggleConfig(patch: Partial<RedactionConfig>) {
    await api.updateMaskingConfig(patch);
    await onRefresh();
  }

  async function handleToggleRule(rule: RedactionRule, enabled: boolean) {
    await api.updateMaskingRule(rule.id, { enabled });
    await onRefresh();
  }

  async function handleDeleteRule(rule: RedactionRule) {
    if (!confirm(`Delete custom rule "${rule.name}"?`)) return;
    await api.deleteMaskingRule(rule.id);
    await onRefresh();
  }

  async function handleCreateRule() {
    setSaving(true);
    setFormError(null);
    try {
      await api.createMaskingRule({
        name,
        category,
        pattern,
        placeholder_prefix: prefix,
        description,
      });
      setDialogOpen(false);
      setName("");
      setPattern("");
      setPrefix("CUSTOM");
      setDescription("");
      await onRefresh();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : "Invalid rule");
    } finally {
      setSaving(false);
    }
  }

  async function runSandboxTest() {
    setTesting(true);
    try {
      const res = await api.testMasking(sampleText);
      setTestResult(res);
      await onRefresh();
    } finally {
      setTesting(false);
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-4">
        <div>
          <h1 className="text-[19px] font-semibold tracking-tight">Masking</h1>
          <p className="text-[13px] text-muted-foreground mt-0.5">
            Reversible privacy redaction with session-scoped HMAC placeholders, encrypted TTL vault, and SSE stream restoration.
          </p>
        </div>
        <Button onClick={() => setDialogOpen(true)}>
          <Plus className="h-3.5 w-3.5" />
          Add rule
        </Button>
      </div>

      {/* Master controls */}
      {config && (
        <Card className="p-4">
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4 items-center">
            <div className="flex items-center justify-between gap-3 md:border-r md:border-border md:pr-4">
              <div className="space-y-0.5">
                <div className="flex items-center gap-1.5 text-[13.5px] font-semibold">
                  <Shield className="h-4 w-4 text-[var(--status-green)]" />
                  Privacy Masking
                </div>
                <p className="text-[12px] text-muted-foreground">Mask sensitive text before upstream dispatch</p>
              </div>
              <Switch checked={config.enabled} onCheckedChange={(v) => toggleConfig({ enabled: v })} />
            </div>

            <div className="flex items-center justify-between gap-3 md:border-r md:border-border md:pr-4">
              <div className="space-y-0.5">
                <div className="flex items-center gap-1.5 text-[13.5px] font-semibold">
                  <ShieldAlert className="h-4 w-4 text-[var(--status-amber)]" />
                  Fail-Closed Mode
                </div>
                <p className="text-[12px] text-muted-foreground">Block upstream call if detector errors</p>
              </div>
              <Switch checked={config.fail_closed} onCheckedChange={(v) => toggleConfig({ fail_closed: v })} />
            </div>

            <div className="flex items-center justify-between gap-3">
              <div className="space-y-0.5">
                <div className="text-[13.5px] font-semibold tabular-nums">
                  {config.active_mappings} active vault entries
                </div>
                <p className="text-[12px] text-muted-foreground tabular-nums">
                  Encrypted in memory · TTL {config.ttl_seconds}s
                </p>
              </div>
              <Badge variant={config.enabled ? "success" : "secondary"}>
                {config.enabled ? "Protecting" : "Paused"}
              </Badge>
            </div>
          </div>
        </Card>
      )}

      {/* Live Sandbox */}
      <Card className="p-4 space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <FlaskConical className="h-4 w-4 text-muted-foreground" />
            <span className="text-[13.5px] font-semibold">Redaction Round-Trip Sandbox</span>
          </div>
          <Button size="sm" onClick={runSandboxTest} disabled={testing}>
            {testing ? "Testing…" : "Test masking"}
          </Button>
        </div>

        <Textarea
          value={sampleText}
          onChange={(e) => setSampleText(e.target.value)}
          rows={2}
          className="font-mono text-[12.5px]"
        />

        {testResult && (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3 pt-1">
            <div className="space-y-1">
              <div className="flex items-center justify-between text-[12px]">
                <span className="font-medium text-muted-foreground">Sent Upstream (Masked)</span>
                <Badge variant="success">{testResult.redaction_count} replaced</Badge>
              </div>
              <div className="rounded-lg border border-border bg-secondary/45 p-2.5 font-mono text-[12px] break-all">
                {testResult.redacted}
              </div>
            </div>
            <div className="space-y-1">
              <div className="flex items-center justify-between text-[12px]">
                <span className="font-medium text-muted-foreground">Returned to Client (Restored)</span>
                <Badge variant="outline">Exact match</Badge>
              </div>
              <div className="rounded-lg border border-border bg-secondary/45 p-2.5 font-mono text-[12px] break-all">
                {testResult.restored}
              </div>
            </div>
          </div>
        )}
      </Card>

      {/* Rules list */}
      <div className="space-y-2">
        <h2 className="text-[13px] font-semibold text-muted-foreground px-0.5">
          Detection Rules ({rules.length})
        </h2>
        {rules.map((r) => (
          <Card key={r.id} className="p-3.5">
            <div className="flex items-start justify-between gap-4">
              <div className="min-w-0 flex-1 space-y-1.5">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="text-[13.5px] font-semibold">{r.name}</span>
                  <Badge variant="outline">{r.category}</Badge>
                  <code className="rounded bg-secondary px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">
                    __MP_{r.placeholder_prefix}_&lt;hmac&gt;__
                  </code>
                  {r.is_builtin && <Badge variant="secondary">Built-in</Badge>}
                </div>
                {r.description && <p className="text-[12px] text-muted-foreground">{r.description}</p>}
                <code className="block truncate rounded bg-secondary/50 px-2 py-1 font-mono text-[11.5px] text-foreground/80">
                  {r.pattern}
                </code>
              </div>

              <div className="flex items-center gap-2 shrink-0">
                {!r.is_builtin && (
                  <Button variant="ghost" size="icon" onClick={() => handleDeleteRule(r)} title="Delete rule">
                    <Trash2 className="h-3.5 w-3.5 text-muted-foreground hover:text-destructive" />
                  </Button>
                )}
                <Switch checked={r.enabled} onCheckedChange={(v) => handleToggleRule(r, v)} />
              </div>
            </div>
          </Card>
        ))}
      </div>

      {/* Add custom rule dialog */}
      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Add custom redaction rule</DialogTitle>
            <DialogDescription>
              Define a regex pattern to mask company-specific IDs, project codenames, or internal tokens.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1.5">
                <Label>Rule name</Label>
                <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Internal Order ID" />
              </div>
              <div className="space-y-1.5">
                <Label>Category</Label>
                <Select value={category} onValueChange={(v) => setCategory(v as typeof category)}>
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="custom">Custom</SelectItem>
                    <SelectItem value="secret">Secret</SelectItem>
                    <SelectItem value="email">Email</SelectItem>
                    <SelectItem value="phone">Phone</SelectItem>
                    <SelectItem value="ip">IP Address</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
            <div className="grid grid-cols-3 gap-3">
              <div className="col-span-2 space-y-1.5">
                <Label>Regex pattern</Label>
                <Input
                  value={pattern}
                  onChange={(e) => setPattern(e.target.value)}
                  placeholder="ORD-[0-9]{6,10}"
                  className="font-mono"
                />
              </div>
              <div className="space-y-1.5">
                <Label>Placeholder prefix</Label>
                <Input value={prefix} onChange={(e) => setPrefix(e.target.value)} placeholder="ORDER_ID" className="font-mono" />
              </div>
            </div>
            <div className="space-y-1.5">
              <Label>Description</Label>
              <Input value={description} onChange={(e) => setDescription(e.target.value)} placeholder="Optional description" />
            </div>
            {formError && <p className="text-[12.5px] text-destructive">{formError}</p>}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDialogOpen(false)}>
              Cancel
            </Button>
            <Button onClick={handleCreateRule} disabled={saving || !name || !pattern}>
              {saving ? "Saving…" : "Add rule"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
