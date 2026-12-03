import { useState } from "react";
import { Plus, Trash2, Zap, KeyRound, Globe, AlertTriangle, CheckCircle2, XCircle, Pencil } from "lucide-react";
import { api, type Provider } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { VENDOR_CATALOG, type VendorCategory, type VendorPreset } from "@/lib/vendors";
import { VendorIcon } from "@/components/VendorIcon";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Switch } from "@/components/ui/switch";
import { Input } from "@/components/ui/input";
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

interface ProvidersPageProps {
  providers: Provider[];
  onRefresh: () => Promise<void>;
}

export function ProvidersPage({ providers, onRefresh }: ProvidersPageProps) {
  const { locale, t } = useI18n();
  const [dialogOpen, setDialogOpen] = useState(false);
  const [editing, setEditing] = useState<Provider | null>(null);
  const [vendorTab, setVendorTab] = useState<VendorCategory>("international");
  const [vendor, setVendor] = useState("openai");
  const [name, setName] = useState("");
  const [slug, setSlug] = useState("");
  const [protocol, setProtocol] = useState<Provider["protocol"]>("openai_compatible");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [modelsText, setModelsText] = useState("");
  const [simulateError, setSimulateError] = useState<string>("none");
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [testResults, setTestResults] = useState<
    Record<number, { loading: boolean; ok?: boolean; latency_ms?: number; preview?: string; error?: string }>
  >({});

  function openCreate() {
    setEditing(null);
    setVendorTab("international");
    setVendor("openai");
    setName("OpenAI");
    setSlug("openai");
    setProtocol("openai_compatible");
    setBaseUrl("https://api.openai.com/v1");
    setApiKey("");
    setModelsText("gpt-4o, gpt-4o-mini, o3-mini");
    setSimulateError("none");
    setFormError(null);
    setDialogOpen(true);
  }

  function openEdit(p: Provider) {
    setEditing(p);
    setVendor(p.vendor || "");
    setName(p.name);
    setSlug(p.slug);
    setProtocol(p.protocol);
    setBaseUrl(p.base_url);
    setApiKey("");
    setModelsText(p.models.join(", "));
    setSimulateError(p.extra_config?.simulate_error ? String(p.extra_config.simulate_error) : "none");
    setFormError(null);
    setDialogOpen(true);
  }

  function applyPreset(preset: VendorPreset) {
    setVendor(preset.id);
    setName(locale === "zh" ? preset.labelZh : preset.label);
    setSlug(preset.id);
    setProtocol(preset.protocol);
    setBaseUrl(preset.base_url);
    setModelsText(preset.models.join(", "));
  }

  async function handleSave() {
    setSaving(true);
    setFormError(null);
    try {
      const models = modelsText
        .split(/[,\n]/)
        .map((m) => m.trim())
        .filter(Boolean);
      const extra_config: Record<string, unknown> = editing ? { ...editing.extra_config } : {};
      if (protocol === "mock") {
        if (simulateError !== "none") {
          extra_config.simulate_error = Number(simulateError);
        } else {
          delete extra_config.simulate_error;
        }
      }

      if (editing) {
        await api.updateProvider(editing.id, {
          name,
          vendor,
          protocol,
          base_url: baseUrl,
          api_key: apiKey || undefined,
          models,
          extra_config,
        });
      } else {
        await api.createProvider({
          name,
          slug: slug.toLowerCase().replace(/[^a-z0-9_-]/g, "-"),
          vendor,
          protocol,
          base_url: baseUrl,
          api_key: apiKey,
          models,
          enabled: true,
          extra_config,
        });
      }
      setDialogOpen(false);
      await onRefresh();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : "Failed to save provider");
    } finally {
      setSaving(false);
    }
  }

  async function handleToggle(p: Provider, checked: boolean) {
    await api.updateProvider(p.id, { enabled: checked });
    await onRefresh();
  }

  async function handleDelete(p: Provider) {
    if (!confirm(t("deleteProviderConfirm", { name: p.name }))) return;
    await api.deleteProvider(p.id);
    await onRefresh();
  }

  async function handleTest(p: Provider) {
    setTestResults((prev) => ({ ...prev, [p.id]: { loading: true } }));
    try {
      const res = await api.testProvider(p.id);
      setTestResults((prev) => ({ ...prev, [p.id]: { loading: false, ...res } }));
    } catch (err) {
      setTestResults((prev) => ({
        ...prev,
        [p.id]: { loading: false, ok: false, error: err instanceof Error ? err.message : "Test failed" },
      }));
    }
  }

  const protocolLabel = (proto: string) => {
    if (proto === "openai_compatible") return t("protocolOpenAI");
    if (proto === "anthropic") return t("protocolAnthropic");
    if (proto === "gemini") return "Gemini Native";
    if (proto === "litellm_native") return "LiteLLM Native";
    return t("protocolMock");
  };

  const tabVendors = VENDOR_CATALOG.filter((v) => v.category === vendorTab);

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-4">
        <div>
          <h1 className="text-[19px] font-semibold tracking-tight">{t("providersTitle")}</h1>
          <p className="text-[13px] text-muted-foreground mt-0.5">{t("providersDesc")}</p>
        </div>
        <Button onClick={openCreate}>
          <Plus className="h-3.5 w-3.5" />
          {t("addProvider")}
        </Button>
      </div>

      <div className="space-y-2.5">
        {providers.map((p) => {
          const tr = testResults[p.id];
          const isSimulatingError = Boolean(p.extra_config?.simulate_error);
          return (
            <Card key={p.id} className="p-4 transition-colors hover:border-border/80">
              <div className="flex items-start justify-between gap-4">
                <div className="flex items-start gap-3 min-w-0 flex-1">
                  {/* Official LobeHub Vendor Icon */}
                  <div className="h-9 w-9 rounded-lg border border-border bg-secondary/45 flex items-center justify-center shrink-0 mt-0.5">
                    <VendorIcon vendor={p.vendor} slug={p.slug} modelId={p.models[0]} size={20} />
                  </div>

                  <div className="min-w-0 flex-1 space-y-2">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span
                        className="h-2 w-2 rounded-full shrink-0"
                        style={{
                          backgroundColor: !p.enabled
                            ? "var(--muted-foreground)"
                            : p.in_cooldown || isSimulatingError
                            ? "var(--status-amber)"
                            : "var(--status-green)",
                        }}
                        title={p.enabled ? (p.in_cooldown ? t("inCooldown") : t("healthy")) : t("disabled")}
                      />
                      <span className="text-[14px] font-semibold">{p.name}</span>
                      <code className="rounded bg-secondary px-1.5 py-0.5 font-mono text-[11.5px] text-muted-foreground">
                        {p.slug}
                      </code>
                      <Badge variant="outline" className="text-[11px]">
                        {protocolLabel(p.protocol)}
                      </Badge>
                      {p.in_cooldown && (
                        <Badge variant="warning">
                          <AlertTriangle className="h-3 w-3" /> {t("inCooldown")}
                        </Badge>
                      )}
                      {isSimulatingError && (
                        <Badge variant="warning">
                          {t("simulatingHttp", { code: String(p.extra_config.simulate_error) })}
                        </Badge>
                      )}
                    </div>

                    <div className="flex items-center gap-4 flex-wrap text-[12px] text-muted-foreground">
                      <span className="inline-flex items-center gap-1.5 font-mono truncate max-w-[340px]">
                        <Globe className="h-3.5 w-3.5 shrink-0 opacity-70" />
                        {p.base_url || t("defaultEndpoint")}
                      </span>
                      <span className="inline-flex items-center gap-1.5 font-mono">
                        <KeyRound className="h-3.5 w-3.5 shrink-0 opacity-70" />
                        {p.api_key_masked || t("noKey")}
                      </span>
                    </div>

                    <div className="flex items-center gap-1.5 flex-wrap pt-0.5">
                      {p.models.map((m) => (
                        <span
                          key={m}
                          className="rounded-md bg-secondary/80 px-2 py-0.5 font-mono text-[11.5px] text-foreground/85"
                        >
                          {m}
                        </span>
                      ))}
                    </div>

                    {tr && !tr.loading && (
                      <div
                        className={`mt-2 flex items-center gap-2 rounded-lg px-2.5 py-1.5 text-[12px] ${
                          tr.ok
                            ? "bg-[var(--status-green-soft)] text-[var(--status-green)]"
                            : "bg-[var(--status-red-soft)] text-[var(--status-red)]"
                        }`}
                      >
                        {tr.ok ? <CheckCircle2 className="h-3.5 w-3.5 shrink-0" /> : <XCircle className="h-3.5 w-3.5 shrink-0" />}
                        <span className="truncate">
                          {tr.ok
                            ? t("connectedMsg", { ms: tr.latency_ms ?? 0, preview: tr.preview || "OK" })
                            : t("failedMsg", { ms: tr.latency_ms ?? 0, error: tr.error || "" })}
                        </span>
                      </div>
                    )}
                  </div>
                </div>

                <div className="flex items-center gap-2 shrink-0">
                  <Button variant="outline" size="sm" onClick={() => handleTest(p)} disabled={tr?.loading}>
                    <Zap className="h-3.5 w-3.5" />
                    {tr?.loading ? t("testingBtn") : t("testBtn")}
                  </Button>
                  <Button variant="ghost" size="icon" onClick={() => openEdit(p)}>
                    <Pencil className="h-3.5 w-3.5" />
                  </Button>
                  <Button variant="ghost" size="icon" onClick={() => handleDelete(p)}>
                    <Trash2 className="h-3.5 w-3.5 text-muted-foreground hover:text-destructive" />
                  </Button>
                  <Switch checked={p.enabled} onCheckedChange={(v) => handleToggle(p, v)} />
                </div>
              </div>
            </Card>
          );
        })}
      </div>

      {/* Add / Edit Provider Dialog with Full LiteLLM Vendor Picker */}
      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent className="max-w-2xl max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>{editing ? t("editProvider", { name: editing.name }) : t("addProvider")}</DialogTitle>
            <DialogDescription>{t("providerDialogDesc")}</DialogDescription>
          </DialogHeader>

          {!editing && (
            <div className="space-y-2.5">
              <div className="flex items-center gap-1.5">
                {(
                  [
                    { id: "international", en: "International", zh: "国际主流" },
                    { id: "china", en: "China Domestic", zh: "国内主流" },
                    { id: "cloud_local", en: "Cloud / Local", zh: "云托管 / 本地" },
                  ] as const
                ).map((tab) => (
                  <button
                    key={tab.id}
                    type="button"
                    onClick={() => setVendorTab(tab.id)}
                    className={`rounded-md px-2.5 py-1 text-[12px] font-medium transition-colors ${
                      vendorTab === tab.id
                        ? "bg-primary text-primary-foreground"
                        : "bg-secondary/70 text-muted-foreground hover:text-foreground"
                    }`}
                  >
                    {locale === "zh" ? tab.zh : tab.en}
                  </button>
                ))}
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-3 gap-1.5 max-h-[188px] overflow-y-auto pr-1">
                {tabVendors.map((preset) => {
                  const selected = vendor === preset.id;
                  return (
                    <button
                      key={preset.id}
                      type="button"
                      onClick={() => applyPreset(preset)}
                      className={`flex items-center gap-2 rounded-lg border px-2.5 py-2 text-left transition-colors ${
                        selected
                          ? "border-primary bg-secondary shadow-sm"
                          : "border-border bg-card hover:bg-secondary/50"
                      }`}
                    >
                      <VendorIcon vendor={preset.id} size={18} />
                      <div className="min-w-0">
                        <div className="text-[12px] font-medium truncate">
                          {locale === "zh" ? preset.labelZh : preset.label}
                        </div>
                        <div className="text-[10.5px] text-muted-foreground truncate">
                          {preset.models[0]}
                        </div>
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <Label>{t("displayName")}</Label>
              <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="OpenAI Production" />
            </div>
            <div className="space-y-1.5">
              <Label>{t("slugId")}</Label>
              <Input
                value={slug}
                onChange={(e) => setSlug(e.target.value)}
                disabled={Boolean(editing)}
                placeholder="openai-prod"
                className="font-mono"
              />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <Label>{t("protocol")}</Label>
              <Select value={protocol} onValueChange={(v) => setProtocol(v as Provider["protocol"])}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="openai_compatible">{t("protocolOpenAI")}</SelectItem>
                  <SelectItem value="anthropic">{t("protocolAnthropicMessages")}</SelectItem>
                  <SelectItem value="gemini">Google Gemini (LiteLLM)</SelectItem>
                  <SelectItem value="litellm_native">LiteLLM Native (100+ Vendors)</SelectItem>
                  <SelectItem value="mock">{t("protocolMockDesc")}</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1.5">
              <Label>{t("baseUrl")}</Label>
              <Input
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.target.value)}
                placeholder="https://api.openai.com/v1"
                className="font-mono"
              />
            </div>
          </div>

          <div className="space-y-1.5">
            <Label>{editing ? t("replaceApiKeyLabel") : t("apiKeyLabel")}</Label>
            <Input
              type="password"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder={editing ? editing.api_key_masked || "sk-..." : "sk-..."}
              className="font-mono"
            />
          </div>

          <div className="space-y-1.5">
            <Label>{t("modelsLabel")}</Label>
            <Input
              value={modelsText}
              onChange={(e) => setModelsText(e.target.value)}
              placeholder="gpt-4o, gpt-4o-mini"
              className="font-mono"
            />
          </div>

          {protocol === "mock" && (
            <div className="space-y-1.5">
              <Label>{t("mockSimLabel")}</Label>
              <Select value={simulateError} onValueChange={setSimulateError}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">{t("mockHealthy")}</SelectItem>
                  <SelectItem value="429">{t("mockSim429")}</SelectItem>
                  <SelectItem value="503">{t("mockSim503")}</SelectItem>
                </SelectContent>
              </Select>
            </div>
          )}

          {formError && <p className="text-[12.5px] text-destructive">{formError}</p>}

          <DialogFooter>
            <Button variant="outline" onClick={() => setDialogOpen(false)}>
              {t("cancel")}
            </Button>
            <Button onClick={handleSave} disabled={saving || !name || !slug}>
              {saving ? t("saving") : editing ? t("saveChanges") : t("addProvider")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
