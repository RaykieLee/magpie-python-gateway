import { useCallback, useEffect, useState } from "react";
import {
  KeyRound,
  Layers,
  Server,
  BarChart3,
  Shield,
  Mail,
  Sun,
  Moon,
  RefreshCw,
  Languages,
} from "lucide-react";
import {
  api,
  type AlertConfig,
  type AlertLogItem,
  type ApiKeyItem,
  type GatewayRequestLog,
  type OverviewStats,
  type Provider,
  type RedactionConfig,
  type RedactionRule,
  type RouteGroup,
} from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { ProvidersPage } from "@/pages/ProvidersPage";
import { RoutingGroupsPage } from "@/pages/RoutingGroupsPage";
import { GatewayPage } from "@/pages/GatewayPage";
import { UsagePage } from "@/pages/UsagePage";
import { MaskingPage } from "@/pages/MaskingPage";
import { AlertsPage } from "@/pages/AlertsPage";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";

type ViewId = "providers" | "groups" | "gateway" | "usage" | "masking" | "alerts";

interface NavItem {
  id: ViewId;
  label: string;
  icon: typeof KeyRound;
  section: "Models" | "Insights";
  count?: number;
}

export default function App() {
  const { locale, setLocale, t } = useI18n();
  const [view, setView] = useState<ViewId>("providers");
  const [dark, setDark] = useState(() => {
    if (typeof window === "undefined") return false;
    return localStorage.getItem("magpie-theme") === "dark";
  });

  const [stats, setStats] = useState<OverviewStats | null>(null);
  const [providers, setProviders] = useState<Provider[]>([]);
  const [groups, setGroups] = useState<RouteGroup[]>([]);
  const [apiKeys, setApiKeys] = useState<ApiKeyItem[]>([]);
  const [maskingConfig, setMaskingConfig] = useState<RedactionConfig | null>(null);
  const [maskingRules, setMaskingRules] = useState<RedactionRule[]>([]);
  const [requests, setRequests] = useState<GatewayRequestLog[]>([]);
  const [alertConfig, setAlertConfig] = useState<AlertConfig | null>(null);
  const [alertLogs, setAlertLogs] = useState<AlertLogItem[]>([]);
  const [backendOnline, setBackendOnline] = useState(true);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const root = document.documentElement;
    if (dark) {
      root.classList.add("dark");
      localStorage.setItem("magpie-theme", "dark");
    } else {
      root.classList.remove("dark");
      localStorage.setItem("magpie-theme", "light");
    }
  }, [dark]);

  const refreshAll = useCallback(async () => {
    try {
      const [ov, provs, grps, keys, mcfg, mrules, reqs, acfg, alogs] = await Promise.all([
        api.getOverview(),
        api.listProviders(),
        api.listGroups(),
        api.listKeys(),
        api.getMaskingConfig(),
        api.listMaskingRules(),
        api.listRequests(50),
        api.getAlertConfig(),
        api.listAlertLogs(30),
      ]);
      setStats(ov);
      setProviders(provs);
      setGroups(grps);
      setApiKeys(keys);
      setMaskingConfig(mcfg);
      setMaskingRules(mrules);
      setRequests(reqs);
      setAlertConfig(acfg);
      setAlertLogs(alogs);
      setBackendOnline(true);
    } catch {
      setBackendOnline(false);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refreshAll();
  }, [refreshAll]);

  const navItems: NavItem[] = [
    { id: "providers", label: t("navProviders"), icon: KeyRound, section: "Models", count: providers.length },
    { id: "groups", label: t("navGroups"), icon: Layers, section: "Models", count: groups.length },
    { id: "gateway", label: t("navGateway"), icon: Server, section: "Models", count: apiKeys.length },
    { id: "usage", label: t("navUsage"), icon: BarChart3, section: "Insights", count: stats?.requests_total },
    { id: "masking", label: t("navMasking"), icon: Shield, section: "Insights" },
    { id: "alerts", label: locale === "zh" ? "邮件告警" : "Alerts", icon: Mail, section: "Insights" },
  ];

  const sections: Array<{ key: "Models" | "Insights"; label: string }> = [
    { key: "Models", label: t("sectionModels") },
    { key: "Insights", label: t("sectionInsights") },
  ];

  return (
    <div className="min-h-screen flex bg-background text-foreground">
      {/* Magpie-inspired quiet left sidebar */}
      <aside className="w-[228px] shrink-0 border-r border-border bg-card/70 backdrop-blur-sm flex flex-col justify-between select-none">
        <div className="p-3 space-y-5">
          {/* Brand Header */}
          <div className="flex items-center justify-between px-2 pt-1">
            <div className="flex items-center gap-2.5">
              <div className="h-7 w-7 rounded-lg bg-primary text-primary-foreground flex items-center justify-center shadow-sm">
                <svg viewBox="0 0 20 20" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M4 13.5c2.2-1 4.2-3 5.5-5.8 1.2-2.5 3.1-3.7 5.5-3.7-1.1 2.4-1.5 4.7-3.4 6.8-1.9 2.1-4.5 3.2-7.6 2.7Z" />
                  <path d="M9.5 11.5 15 15.5" />
                </svg>
              </div>
              <div>
                <div className="text-[14px] font-semibold tracking-tight leading-none">magpie</div>
                <div className="text-[11px] text-muted-foreground mt-0.5">{t("appSubtitle")}</div>
              </div>
            </div>
            <span
              className="h-2 w-2 rounded-full"
              style={{ backgroundColor: backendOnline ? "var(--status-green)" : "var(--status-red)" }}
              title={backendOnline ? t("gatewayOnline") : t("gatewayOffline")}
            />
          </div>

          {/* Grouped Navigation matching Magpie's sidebar */}
          <nav className="space-y-4">
            {sections.map((section) => (
              <div key={section.key} className="space-y-0.5">
                <div className="px-2.5 pb-1 text-[11px] font-medium uppercase tracking-wider text-muted-foreground/80">
                  {section.label}
                </div>
                {navItems
                  .filter((item) => item.section === section.key)
                  .map((item) => {
                    const Icon = item.icon;
                    const active = view === item.id;
                    return (
                      <button
                        key={item.id}
                        type="button"
                        onClick={() => setView(item.id)}
                        className={cn(
                          "w-full flex items-center justify-between rounded-lg px-2.5 py-1.5 text-[13px] font-medium transition-colors",
                          active
                            ? "bg-secondary text-foreground shadow-[0_1px_1px_rgba(0,0,0,0.03)]"
                            : "text-muted-foreground hover:bg-secondary/60 hover:text-foreground"
                        )}
                      >
                        <span className="flex items-center gap-2.5">
                          <Icon className={cn("h-4 w-4", active ? "text-foreground" : "text-muted-foreground")} />
                          {item.label}
                        </span>
                        {item.id === "masking" ? (
                          <span
                            className="h-1.5 w-1.5 rounded-full"
                            style={{
                              backgroundColor: maskingConfig?.enabled
                                ? "var(--status-green)"
                                : "var(--muted-foreground)",
                            }}
                          />
                        ) : item.id === "alerts" ? (
                          <span
                            className="h-1.5 w-1.5 rounded-full"
                            style={{
                              backgroundColor: alertConfig?.enabled
                                ? "var(--status-green)"
                                : "var(--muted-foreground)",
                            }}
                          />
                        ) : item.count !== undefined ? (
                          <span className="text-[11px] text-muted-foreground tabular-nums">{item.count}</span>
                        ) : null}
                      </button>
                    );
                  })}
              </div>
            ))}
          </nav>
        </div>

        {/* Bottom utility bar with language + theme switchers */}
        <div className="border-t border-border p-3 flex items-center justify-between gap-1">
          <div className="text-[11px] text-muted-foreground truncate">
            {backendOnline ? t("statusOnline") : t("statusOffline")}
          </div>
          <div className="flex items-center gap-0.5 shrink-0">
            <Button
              variant="ghost"
              size="sm"
              className="h-7 px-1.5 text-[11.5px] font-medium gap-1"
              onClick={() => setLocale(locale === "zh" ? "en" : "zh")}
              title={t("switchLanguage")}
            >
              <Languages className="h-3.5 w-3.5" />
              {locale === "zh" ? "EN" : "中"}
            </Button>
            <Button variant="ghost" size="icon" className="h-7 w-7" onClick={refreshAll} title={t("refreshState")}>
              <RefreshCw className="h-3.5 w-3.5" />
            </Button>
            <Button
              variant="ghost"
              size="icon"
              className="h-7 w-7"
              onClick={() => setDark((d) => !d)}
              title={dark ? t("switchToLight") : t("switchToDark")}
            >
              {dark ? <Sun className="h-3.5 w-3.5" /> : <Moon className="h-3.5 w-3.5" />}
            </Button>
          </div>
        </div>
      </aside>

      {/* Main Content Surface */}
      <main className="flex-1 min-w-0 overflow-y-auto">
        <div className="max-w-5xl mx-auto px-6 py-6">
          {!backendOnline && !loading && (
            <div className="mb-4 rounded-xl border border-[var(--status-red)]/30 bg-[var(--status-red-soft)] px-4 py-3 text-[13px] text-[var(--status-red)]">
              {t("backendErrorPrefix")} <code className="font-mono">/api/admin/*</code>. {t("backendErrorSuffix")}
            </div>
          )}

          {view === "providers" && <ProvidersPage providers={providers} onRefresh={refreshAll} />}
          {view === "groups" && <RoutingGroupsPage groups={groups} providers={providers} onRefresh={refreshAll} />}
          {view === "gateway" && <GatewayPage apiKeys={apiKeys} groups={groups} onRefresh={refreshAll} />}
          {view === "usage" && <UsagePage stats={stats} requests={requests} onRefresh={refreshAll} />}
          {view === "masking" && <MaskingPage config={maskingConfig} rules={maskingRules} onRefresh={refreshAll} />}
          {view === "alerts" && <AlertsPage config={alertConfig} logs={alertLogs} onRefresh={refreshAll} />}
        </div>
      </main>
    </div>
  );
}
