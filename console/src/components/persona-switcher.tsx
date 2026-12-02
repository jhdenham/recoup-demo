"use client";

import { useRef } from "react";
import { switchPersona } from "@/app/session-actions";
import { PERSONAS, type PersonaKey } from "@/lib/personas";
import { label } from "./ui";

export function PersonaSwitcher({ current }: { current: PersonaKey }) {
  const form = useRef<HTMLFormElement>(null);
  return (
    <form ref={form} action={switchPersona}>
      <label className={label} htmlFor="persona">
        Signed in as (prototype)
      </label>
      <select
        id="persona"
        name="persona"
        defaultValue={current}
        onChange={() => form.current?.requestSubmit()}
        className="w-full rounded-md border border-slate-300 bg-white px-2 py-1.5 text-sm"
      >
        {Object.entries(PERSONAS).map(([key, p]) => (
          <option key={key} value={key}>
            {p.label} ({key})
          </option>
        ))}
      </select>
    </form>
  );
}
