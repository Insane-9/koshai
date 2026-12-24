"use client";

import { forwardRef, type SelectHTMLAttributes } from "react";
import { Select } from "@/components/ui/input";
import { groupAccounts, useAccounts, type Account } from "@/lib/accounts";

interface Props extends Omit<SelectHTMLAttributes<HTMLSelectElement>, "children"> {
  filter?: (account: Account) => boolean;
  placeholder?: string;
}

/** Postable accounts grouped by type. Native <select>: fast, keyboard- and screen-reader-friendly. */
export const AccountSelect = forwardRef<HTMLSelectElement, Props>(function AccountSelect({ filter, placeholder = "Choose an account", ...props }, ref) {
  const { data, isPending } = useAccounts();
  const accounts = (data?.items ?? []).filter((a) => a.is_postable && a.is_active && (filter ? filter(a) : true));
  return (
    <Select ref={ref} {...props} disabled={props.disabled || isPending}>
      <option value="">{isPending ? "Loading…" : placeholder}</option>
      {groupAccounts(accounts).map((group) => (
        <optgroup key={group.type} label={group.label}>
          {group.accounts.map((a) => <option key={a.id} value={a.id}>{a.code} · {a.name}</option>)}
        </optgroup>
      ))}
    </Select>
  );
});
