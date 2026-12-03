import { useState } from "react";
import { Plus, Trash2, Shield, ShieldAlert, FlaskConical } from "lucide-react";
import { api, type RedactionConfig, type RedactionRule, type RedactionTestResult } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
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
  const { t } = useI18n();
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
    "Deploy user alice.chen@company.com (phone 13912345678) with token sk-prod-abcdef123456789012 on 192.168.10.42."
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
    if (!confirm(t("deleteRuleConfirm", { name: rule.name }))) return;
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
          <h1 className="text-[19px] font-semibold tracking-tight">{t("maskingTitle")}</h1>
          <p className="text-[13px] text-muted-foreground mt-0.5">{t("maskingDesc")}</p>
        </div>
        <Button onClick={() => setDialogOpen(true)}>
          <Plus className="h-3.5 w-3.5" />
          {t("addRule")}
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
                  {t("privacyMasking")}
                </div>
                <p className="text-[12px] text-muted-foreground">{t("privacyMaskingDesc")}</p>
              </div>
              <Switch checked={config.enabled} onCheckedChange={(v) => toggleConfig({ enabled: v })} />
            </div>

            <div className="flex items-center justify-between gap-3 md:border-r md:border-border md:pr-4">
              <div className="space-y-0.5">
                <div className="flex items-center gap-1.5 text-[13.5px] font-semibold">
                  <ShieldAlert className="h-4 w-4 text-[var(--status-amber)]" />
                  {t("failClosedMode")}
                </div>
                <p className="text-[12px] text-muted-foreground">{t("failClosedDesc")}</p>
              </div>
              <Switch checked={config.fail_closed} onCheckedChange={(v) => toggleConfig({ fail_closed: v })} />
            </div>

            <div className="flex items-center justify-between gap-3">
              <div className="space-y-0.5">
                <div className="text-[13.5px] font-semibold tabular-nums">
                  {t("activeVaultEntries", { n: config.active_mappings })}
                </div>
                <p className="text-[12px] text-muted-foreground tabular-nums">
                  {t("vaultSubtitle", { ttl: config.ttl_seconds })}
                </p>
              </div>
              <Badge variant={config.enabled ? "success" : "secondary"}>
                {config.enabled ? t("protecting") : t("paused")}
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
            <span className="text-[13.5px] font-semibold">{t("sandboxTitle")}</span>
          </div>
          <Button size="sm" onClick={runSandboxTest} disabled={testing}>
            {testing ? t("testingBtn") : t("testMasking")}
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
                <span className="font-medium text-muted-foreground">{t("sentUpstreamTitle")}</span>
                <Badge variant="success">{t("replacedCount", { n: testResult.redaction_count })}</Badge>
              </div>
              <div className="rounded-lg border border-border bg-secondary/45 p-2.5 font-mono text-[12px] break-all">
                {testResult.redacted}
              </div>
            </div>
            <div className="space-y-1">
              <div className="flex items-center justify-between text-[12px]">
                <span className="font-medium text-muted-foreground">{t("returnedClientTitle")}</span>
                <Badge variant="outline">{t("exactMatch")}</Badge>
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
          {t("detectionRules", { n: rules.length })}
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
                  {r.is_builtin && <Badge variant="secondary">{t("builtinBadge")}</Badge>}
                </div>
                {r.description && <p className="text-[12px] text-muted-foreground">{r.description}</p>}
                <code className="block truncate rounded bg-secondary/50 px-2 py-1 font-mono text-[11.5px] text-foreground/80">
                  {r.pattern}
                </code>
              </div>

              <div className="flex items-center gap-2 shrink-0">
                {!r.is_builtin && (
                  <Button variant="ghost" size="icon" onClick={() => handleDeleteRule(r)}>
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
            <DialogTitle>{t("addRuleTitle")}</DialogTitle>
            <DialogDescription>{t("addRuleDesc")}</DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1.5">
                <Label>{t("ruleNameLabel")}</Label>
                <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Internal Order ID" />
              </div>
              <div className="space-y-1.5">
                <Label>{t("categoryLabel")}</Label>
                <Select value={category} onValueChange={(v) => setCategory(v as typeof category)}>
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="custom">{t("catCustom")}</SelectItem>
                    <SelectItem value="secret">{t("catSecret")}</SelectItem>
                    <SelectItem value="email">{t("catEmail")}</SelectItem>
                    <SelectItem value="phone">{t("catPhone")}</SelectItem>
                    <SelectItem value="ip">{t("catIp")}</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
            <div className="grid grid-cols-3 gap-3">
              <div className="col-span-2 space-y-1.5">
                <Label>{t("regexPatternLabel")}</Label>
                <Input
                  value={pattern}
                  onChange={(e) => setPattern(e.target.value)}
                  placeholder="ORD-[0-9]{6,10}"
                  className="font-mono"
                />
              </div>
              <div className="space-y-1.5">
                <Label>{t("placeholderPrefixLabel")}</Label>
                <Input value={prefix} onChange={(e) => setPrefix(e.target.value)} placeholder="ORDER_ID" className="font-mono" />
              </div>
            </div>
            <div className="space-y-1.5">
              <Label>{t("description")}</Label>
              <Input value={description} onChange={(e) => setDescription(e.target.value)} placeholder={t("optionalDesc")} />
            </div>
            {formError && <p className="text-[12.5px] text-destructive">{formError}</p>}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDialogOpen(false)}>
              {t("cancel")}
            </Button>
            <Button onClick={handleCreateRule} disabled={saving || !name || !pattern}>
              {saving ? t("saving") : t("addRule")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
