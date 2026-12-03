import { useEffect, useState } from "react";
import { Mail, Send, CheckCircle2, XCircle, ShieldAlert, Lock, RefreshCw } from "lucide-react";
import { api, type AlertConfig, type AlertLogItem } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Switch } from "@/components/ui/switch";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

interface AlertsPageProps {
  config: AlertConfig | null;
  logs: AlertLogItem[];
  onRefresh: () => Promise<void>;
}

const SMTP_PRESETS = [
  { label: "QQ 邮箱", host: "smtp.qq.com", port: 465, use_ssl: true, use_tls: false },
  { label: "163 邮箱", host: "smtp.163.com", port: 465, use_ssl: true, use_tls: false },
  { label: "企业微信邮箱", host: "smtp.exmail.qq.com", port: 465, use_ssl: true, use_tls: false },
  { label: "Gmail", host: "smtp.gmail.com", port: 587, use_ssl: false, use_tls: true },
  { label: "Outlook / O365", host: "smtp.office365.com", port: 587, use_ssl: false, use_tls: true },
];

export function AlertsPage({ config, logs, onRefresh }: AlertsPageProps) {
  const { locale, formatRelativeTime } = useI18n();
  const zh = locale === "zh";

  const [enabled, setEnabled] = useState(false);
  const [smtpHost, setSmtpHost] = useState("");
  const [smtpPort, setSmtpPort] = useState(587);
  const [smtpUser, setSmtpUser] = useState("");
  const [smtpPass, setSmtpPass] = useState("");
  const [useTls, setUseTls] = useState(true);
  const [useSsl, setUseSsl] = useState(false);
  const [fromEmail, setFromEmail] = useState("");
  const [toEmailsText, setToEmailsText] = useState("");
  const [cooldownMinutes, setCooldownMinutes] = useState(15);
  const [alertFailover, setAlertFailover] = useState(true);
  const [alertAllFailed, setAlertAllFailed] = useState(true);
  const [alertLowBalance, setAlertLowBalance] = useState(true);

  const [saving, setSaving] = useState(false);
  const [savedNotice, setSavedNotice] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; error?: string } | null>(null);

  useEffect(() => {
    if (!config) return;
    setEnabled(config.enabled);
    setSmtpHost(config.smtp_host);
    setSmtpPort(config.smtp_port);
    setSmtpUser(config.smtp_username);
    setSmtpPass(""); // Never prefill password — replace-only!
    setUseTls(config.use_tls);
    setUseSsl(config.use_ssl);
    setFromEmail(config.from_email);
    setToEmailsText((config.to_emails || []).join(", "));
    setCooldownMinutes(config.cooldown_minutes);
    setAlertFailover(config.alert_on_failover);
    setAlertAllFailed(config.alert_on_all_failed);
    setAlertLowBalance(config.alert_on_low_balance);
  }, [config]);

  function applyPreset(p: (typeof SMTP_PRESETS)[number]) {
    setSmtpHost(p.host);
    setSmtpPort(p.port);
    setUseSsl(p.use_ssl);
    setUseTls(p.use_tls);
  }

  async function handleSave() {
    setSaving(true);
    setSavedNotice(false);
    try {
      const toEmails = toEmailsText
        .split(/[,;\n]/)
        .map((e) => e.trim())
        .filter(Boolean);
      await api.updateAlertConfig({
        enabled,
        smtp_host: smtpHost,
        smtp_port: Number(smtpPort) || 587,
        smtp_username: smtpUser,
        smtp_password: smtpPass.trim() ? smtpPass.trim() : undefined,
        use_tls: useTls,
        use_ssl: useSsl,
        from_email: fromEmail,
        to_emails: toEmails,
        cooldown_minutes: Number(cooldownMinutes) || 15,
        alert_on_failover: alertFailover,
        alert_on_all_failed: alertAllFailed,
        alert_on_low_balance: alertLowBalance,
      });
      setSmtpPass("");
      setSavedNotice(true);
      setTimeout(() => setSavedNotice(false), 2000);
      await onRefresh();
    } finally {
      setSaving(false);
    }
  }

  async function handleSendTest() {
    setTesting(true);
    setTestResult(null);
    try {
      await handleSave();
      const res = await api.sendTestAlert();
      setTestResult({ ok: res.ok, error: res.error });
      await onRefresh();
    } catch (err) {
      setTestResult({ ok: false, error: err instanceof Error ? err.message : "Test failed" });
    } finally {
      setTesting(false);
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-4">
        <div>
          <h1 className="text-[19px] font-semibold tracking-tight">
            {zh ? "邮件告警（SMTP）" : "Email Alerts (SMTP)"}
          </h1>
          <p className="text-[13px] text-muted-foreground mt-0.5">
            {zh
              ? "配置纯 SMTP 发信通道。上游故障自动切换、路由组全挂或余额低于阈值时异步发送预警邮件，不阻塞网关请求。"
              : "Configure SMTP alerting. Automatically notifies on failover, route exhaustion, or low key balance without blocking requests."}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" onClick={handleSendTest} disabled={testing || !smtpHost}>
            <Send className="h-3.5 w-3.5" />
            {testing ? (zh ? "发送中…" : "Sending…") : zh ? "发送测试邮件" : "Send test email"}
          </Button>
          <Button onClick={handleSave} disabled={saving}>
            {saving ? (zh ? "保存中…" : "Saving…") : savedNotice ? (zh ? "已保存 ✓" : "Saved ✓") : zh ? "保存配置" : "Save"}
          </Button>
        </div>
      </div>

      {testResult && (
        <div
          className={`flex items-center gap-2 rounded-xl px-3.5 py-2.5 text-[12.5px] ${
            testResult.ok
              ? "bg-[var(--status-green-soft)] text-[var(--status-green)]"
              : "bg-[var(--status-red-soft)] text-[var(--status-red)]"
          }`}
        >
          {testResult.ok ? <CheckCircle2 className="h-4 w-4 shrink-0" /> : <XCircle className="h-4 w-4 shrink-0" />}
          <span>
            {testResult.ok
              ? zh
                ? "测试邮件已通过 SMTP 发送成功！"
                : "Test email sent successfully via SMTP!"
              : `${zh ? "发送失败：" : "Failed: "}${testResult.error || "Unknown error"}`}
          </span>
        </div>
      )}

      {/* Master Switch & Trigger Rules */}
      <Card className="p-4 space-y-4">
        <div className="flex items-center justify-between gap-4">
          <div className="flex items-center gap-2.5">
            <Mail className="h-4 w-4 text-[var(--status-green)]" />
            <div>
              <div className="text-[14px] font-semibold">
                {zh ? "启用 SMTP 邮件预警" : "Enable SMTP Email Alerts"}
              </div>
              <div className="text-[12px] text-muted-foreground">
                {zh
                  ? "开启后按下方勾选的事件类型自动发送预警，并按静默期防邮件风暴。"
                  : "Automatically sends alerts for selected events with cooldown deduplication."}
              </div>
            </div>
          </div>
          <Switch checked={enabled} onCheckedChange={setEnabled} />
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-2.5 pt-1 border-t border-border">
          <label className="flex items-center justify-between gap-2 rounded-lg border border-border bg-secondary/35 px-3 py-2 cursor-pointer">
            <div>
              <div className="text-[12.5px] font-medium">{zh ? "触发自动切换时预警" : "On Failover Switch"}</div>
              <div className="text-[11px] text-muted-foreground">{zh ? "429/5xx 切到备选模型/Key" : "429/5xx fallback triggered"}</div>
            </div>
            <Switch checked={alertFailover} onCheckedChange={setAlertFailover} />
          </label>

          <label className="flex items-center justify-between gap-2 rounded-lg border border-border bg-secondary/35 px-3 py-2 cursor-pointer">
            <div>
              <div className="text-[12.5px] font-medium">{zh ? "路由组全部失败（严重）" : "All Candidates Failed"}</div>
              <div className="text-[11px] text-muted-foreground">{zh ? "所有上游不可用时立即告警" : "Critical outage alert"}</div>
            </div>
            <Switch checked={alertAllFailed} onCheckedChange={setAlertAllFailed} />
          </label>

          <label className="flex items-center justify-between gap-2 rounded-lg border border-border bg-secondary/35 px-3 py-2 cursor-pointer">
            <div>
              <div className="text-[12.5px] font-medium">{zh ? "低余额阈值预警" : "Low Balance Alert"}</div>
              <div className="text-[11px] text-muted-foreground">{zh ? "余额低于供应商设定阈值" : "Key balance below threshold"}</div>
            </div>
            <Switch checked={alertLowBalance} onCheckedChange={setAlertLowBalance} />
          </label>
        </div>
      </Card>

      {/* SMTP Server Settings */}
      <Card className="p-4 space-y-3.5">
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <span className="text-[13.5px] font-semibold">
            {zh ? "SMTP 服务器配置" : "SMTP Server Settings"}
          </span>
          <div className="flex items-center gap-1.5 flex-wrap">
            {SMTP_PRESETS.map((p) => (
              <button
                key={p.label}
                type="button"
                onClick={() => applyPreset(p)}
                className="rounded-md border border-border bg-secondary/60 px-2 py-0.5 text-[11.5px] font-medium hover:bg-secondary transition-colors"
              >
                {p.label}
              </button>
            ))}
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          <div className="sm:col-span-2 space-y-1.5">
            <Label>SMTP Host</Label>
            <Input
              value={smtpHost}
              onChange={(e) => setSmtpHost(e.target.value)}
              placeholder="smtp.qq.com / smtp.gmail.com"
              className="font-mono"
            />
          </div>
          <div className="space-y-1.5">
            <Label>{zh ? "端口（Port）" : "Port"}</Label>
            <Input
              type="number"
              value={smtpPort}
              onChange={(e) => setSmtpPort(Number(e.target.value))}
              className="font-mono tabular-nums"
            />
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div className="space-y-1.5">
            <Label>{zh ? "SMTP 账号（Username）" : "SMTP Username"}</Label>
            <Input
              value={smtpUser}
              onChange={(e) => setSmtpUser(e.target.value)}
              placeholder="alerts@example.com"
              className="font-mono"
            />
          </div>
          <div className="space-y-1.5">
            <Label className="inline-flex items-center gap-1.5">
              <Lock className="h-3 w-3 text-muted-foreground" />
              {zh
                ? config?.has_smtp_password
                  ? `授权码 / 密码（已加密 ${config.smtp_password_masked}，仅支持替换）`
                  : "授权码 / 密码"
                : config?.has_smtp_password
                ? `Password / App Token (saved ${config.smtp_password_masked}, replace-only)`
                : "Password / App Token"}
            </Label>
            <Input
              type="password"
              value={smtpPass}
              onChange={(e) => setSmtpPass(e.target.value)}
              placeholder={
                config?.has_smtp_password
                  ? zh
                    ? `留空保持现有 (${config.smtp_password_masked})，输入则替换`
                    : `Leave blank to keep (${config.smtp_password_masked})`
                  : "SMTP password or authorization code"
              }
              className="font-mono"
            />
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          <div className="space-y-1.5">
            <Label>{zh ? "发件人邮箱（From）" : "From Email"}</Label>
            <Input
              value={fromEmail}
              onChange={(e) => setFromEmail(e.target.value)}
              placeholder="alerts@example.com"
              className="font-mono"
            />
          </div>
          <div className="space-y-1.5">
            <Label>{zh ? "收件人邮箱（多个用逗号分隔）" : "Recipient Emails (comma-separated)"}</Label>
            <Input
              value={toEmailsText}
              onChange={(e) => setToEmailsText(e.target.value)}
              placeholder="ops@company.com, admin@company.com"
              className="font-mono"
            />
          </div>
          <div className="space-y-1.5">
            <Label>{zh ? "防风暴静默窗口（分钟）" : "Dedup Cooldown (minutes)"}</Label>
            <Input
              type="number"
              min={1}
              max={1440}
              value={cooldownMinutes}
              onChange={(e) => setCooldownMinutes(Number(e.target.value))}
              className="font-mono tabular-nums"
            />
          </div>
        </div>

        <div className="flex items-center gap-6 pt-1 text-[12.5px]">
          <label className="inline-flex items-center gap-2 cursor-pointer">
            <Switch
              checked={useTls}
              onCheckedChange={(v) => {
                setUseTls(v);
                if (v) setUseSsl(false);
              }}
            />
            <span>STARTTLS (587)</span>
          </label>
          <label className="inline-flex items-center gap-2 cursor-pointer">
            <Switch
              checked={useSsl}
              onCheckedChange={(v) => {
                setUseSsl(v);
                if (v) setUseTls(false);
              }}
            />
            <span>SSL / TLS (465)</span>
          </label>
        </div>
      </Card>

      {/* Alert Logs */}
      <Card className="overflow-hidden">
        <div className="flex items-center justify-between px-4 py-3 border-b border-border">
          <div className="flex items-center gap-2 text-[13px] font-semibold">
            <ShieldAlert className="h-4 w-4 text-muted-foreground" />
            {zh ? `告警发送记录 (${logs.length})` : `Alert Delivery History (${logs.length})`}
          </div>
          <Button variant="ghost" size="sm" onClick={onRefresh}>
            <RefreshCw className="h-3.5 w-3.5" />
          </Button>
        </div>

        <div className="divide-y divide-border text-[12.5px]">
          {logs.length === 0 ? (
            <div className="py-8 text-center text-muted-foreground">
              {zh ? "暂无告警邮件发送记录。" : "No alert emails sent yet."}
            </div>
          ) : (
            logs.map((log) => (
              <div key={log.id} className="px-4 py-2.5 flex items-start justify-between gap-4">
                <div className="min-w-0 space-y-1">
                  <div className="flex items-center gap-2 flex-wrap">
                    <Badge
                      variant={
                        log.severity === "critical" ? "danger" : log.severity === "warning" ? "warning" : "secondary"
                      }
                    >
                      {log.event_type}
                    </Badge>
                    <span className="font-medium truncate">{log.subject}</span>
                  </div>
                  <div className="text-[11.5px] text-muted-foreground font-mono">
                    To: {(log.recipients || []).join(", ") || "—"}
                  </div>
                  {log.error_message && (
                    <div className="text-[11.5px] text-[var(--status-red)]">{log.error_message}</div>
                  )}
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <Badge variant={log.status === "sent" ? "success" : "danger"}>{log.status}</Badge>
                  <span className="text-[11.5px] text-muted-foreground whitespace-nowrap">
                    {formatRelativeTime(log.created_at)}
                  </span>
                </div>
              </div>
            ))
          )}
        </div>
      </Card>
    </div>
  );
}
