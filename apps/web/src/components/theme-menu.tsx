"use client";

import { Check, Monitor, Moon, Sun } from "lucide-react";
import { useTheme } from "@/components/theme";
import { Menu, MenuContent, MenuItem, MenuTrigger } from "@/components/ui/overlay";
import { cn } from "@/lib/cn";

const CHOICES = [["light", "Light", Sun], ["dark", "Dark", Moon], ["system", "Match my device", Monitor]] as const;

/** Light, dark or the device's own setting. On every page, signed in or not. */
export function ThemeMenu({ className }: { className?: string }) {
  const { theme, setTheme } = useTheme();
  return (
    <Menu>
      <MenuTrigger aria-label="Theme" className={cn("flex h-9 w-9 shrink-0 items-center justify-center rounded-[9px] text-ink-2 hover:bg-surface-2 hover:text-ink", className)}>
        {/* Chosen by CSS, so the icon is right on first paint, before the stored choice is known here. */}
        <Sun className="h-[18px] w-[18px] dark:hidden" strokeWidth={1.9} aria-hidden="true" />
        <Moon className="hidden h-[18px] w-[18px] dark:block" strokeWidth={1.9} aria-hidden="true" />
      </MenuTrigger>
      <MenuContent>
        {CHOICES.map(([value, label, Icon]) => (
          <MenuItem key={value} role="menuitemradio" aria-checked={theme === value} onSelect={() => setTheme(value)}>
            <Icon className="h-4 w-4" aria-hidden="true" /> {label} {theme === value && <Check className="ml-auto h-4 w-4 text-accent" aria-hidden="true" />}
          </MenuItem>
        ))}
      </MenuContent>
    </Menu>
  );
}
