import { Cpu } from "lucide-react";
import { getVendorPreset, inferVendorId } from "@/lib/vendors";
import { cn } from "@/lib/utils";

interface VendorIconProps {
  vendor?: string;
  slug?: string;
  modelId?: string;
  size?: number;
  className?: string;
}

export function VendorIcon({ vendor, slug, modelId, size = 18, className }: VendorIconProps) {
  const vid = inferVendorId(vendor, slug, modelId);
  const preset = getVendorPreset(vid);

  if (!preset || !preset.icon) {
    return (
      <span
        className={cn(
          "inline-flex items-center justify-center rounded-md bg-secondary text-muted-foreground shrink-0",
          className
        )}
        style={{ width: size, height: size }}
      >
        <Cpu style={{ width: size * 0.68, height: size * 0.68 }} />
      </span>
    );
  }

  return (
    <img
      src={preset.icon}
      alt={preset.label}
      width={size}
      height={size}
      className={cn(
        "shrink-0 object-contain select-none",
        preset.monochrome && "dark:invert",
        className
      )}
      style={{ width: size, height: size }}
      loading="lazy"
    />
  );
}
