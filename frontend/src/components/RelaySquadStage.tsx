import { ArrowRight, Repeat, Scale } from "lucide-react";
import { type Provider, type RouteGroupMember } from "@/lib/api";
import { resolveChibiAvatar } from "@/lib/vendors";
import { useI18n } from "@/lib/i18n";
import { VendorIcon } from "@/components/VendorIcon";
import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";

interface RelaySquadStageProps {
  strategy: "priority" | "weighted" | "round_robin";
  members: RouteGroupMember[];
  providers: Provider[];
}

export function RelaySquadStage({ strategy, members, providers }: RelaySquadStageProps) {
  const { locale, t } = useI18n();

  if (members.length === 0) {
    return null;
  }

  const totalWeight = members.reduce((acc, m) => acc + (m.enabled ? Math.max(1, m.weight) : 0), 0);

  return (
    <div className="rounded-xl border border-border bg-secondary/35 p-3.5 space-y-2.5">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="text-[12.5px] font-semibold">
            {locale === "zh" ? "路由接力小队预览" : "Relay Squad Preview"}
          </span>
          <Badge variant="outline" className="text-[10.5px]">
            {strategy === "priority"
              ? t("strategyPriority")
              : strategy === "weighted"
              ? t("strategyWeighted")
              : t("strategyRoundRobin")}
          </Badge>
        </div>
        <span className="text-[11px] text-muted-foreground">
          {locale === "zh"
            ? "调整下方顺序实时切换主力/备选站位 · 形象提示词见 avatars/PROMPTS.md"
            : "Reorder below to update squad roles · Avatar prompts in avatars/PROMPTS.md"}
        </span>
      </div>

      <div className="flex items-stretch gap-2 overflow-x-auto pb-1">
        {members.map((m, idx) => {
          const prov = providers.find((p) => p.id === m.provider_id);
          const isSimError = Boolean(prov?.extra_config?.simulate_error);
          const isCooldown = Boolean(prov?.in_cooldown) || isSimError;
          const isDisabled = !m.enabled || (prov ? !prov.enabled : false);
          const isResting = isDisabled || isCooldown;
          const isPrimary = idx === 0 && !isResting && strategy === "priority";

          const { primarySrc, fallbackSrc } = resolveChibiAvatar(
            m.model_id,
            prov?.vendor,
            prov?.slug,
            isResting
          );

          const roleLabel = isDisabled
            ? locale === "zh"
              ? "已停用"
              : "Disabled"
            : isCooldown
            ? locale === "zh"
              ? "冷却回血中"
              : "Cooldown"
            : strategy === "weighted"
            ? `${totalWeight > 0 ? Math.round((m.weight / totalWeight) * 100) : 0}%`
            : strategy === "round_robin"
            ? `#${idx + 1} ${locale === "zh" ? "轮询" : "Turn"}`
            : idx === 0
            ? locale === "zh"
              ? "#1 主力冲刺"
              : "#1 Primary"
            : idx === 1
            ? locale === "zh"
              ? "#2 接力备选"
              : "#2 Backup"
            : `#${idx + 1} ${locale === "zh" ? "兜底" : "Fallback"}`;

          const roleVariant = isDisabled
            ? "secondary"
            : isCooldown
            ? "warning"
            : isPrimary
            ? "success"
            : "outline";

          return (
            <div key={`${m.provider_id}-${m.model_id}-${idx}`} className="flex items-center gap-2 shrink-0">
              <div
                className={cn(
                  "relative w-[138px] rounded-xl border bg-card p-2.5 flex flex-col items-center text-center transition-all",
                  isPrimary && "border-[var(--status-green)]/45 shadow-sm",
                  isCooldown && "border-[var(--status-amber)]/45",
                  isDisabled && "opacity-55 grayscale"
                )}
              >
                {/* Role Pill */}
                <Badge variant={roleVariant} className="text-[10px] px-1.5 py-0 mb-1.5">
                  {roleLabel}
                </Badge>

                {/* Chibi Illustration Frame */}
                <div className="relative h-[86px] w-[86px] rounded-lg overflow-hidden bg-[#f8f8fa] border border-border/50 flex items-center justify-center">
                  <img
                    src={primarySrc}
                    onError={(e) => {
                      const img = e.currentTarget;
                      if (!img.dataset.fallbackUsed) {
                        img.dataset.fallbackUsed = "1";
                        img.src = fallbackSrc;
                      }
                    }}
                    alt={m.model_id}
                    className={cn(
                      "h-full w-full object-contain transition-transform duration-300",
                      isPrimary && "scale-105"
                    )}
                  />
                  {/* Official LobeHub Vendor Badge */}
                  <div className="absolute bottom-1 right-1 h-5 w-5 rounded-md bg-card/95 border border-border shadow-sm flex items-center justify-center">
                    <VendorIcon vendor={prov?.vendor} slug={prov?.slug} modelId={m.model_id} size={13} />
                  </div>
                </div>

                {/* Model & Provider Caption */}
                <div className="mt-2 w-full min-w-0">
                  <div className="font-mono text-[11px] font-semibold truncate" title={m.model_id}>
                    {m.model_id}
                  </div>
                  <div className="text-[10.5px] text-muted-foreground truncate">
                    {prov?.name || m.provider_slug}
                  </div>
                </div>
              </div>

              {/* Relay Arrow between members */}
              {idx < members.length - 1 && (
                <div className="flex flex-col items-center justify-center text-muted-foreground/75 px-0.5">
                  {strategy === "round_robin" ? (
                    <Repeat className="h-3.5 w-3.5" />
                  ) : strategy === "weighted" ? (
                    <Scale className="h-3.5 w-3.5" />
                  ) : (
                    <ArrowRight className="h-4 w-4" />
                  )}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
