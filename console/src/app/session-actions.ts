"use server";

import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { isPersona, PERSONA_COOKIE } from "@/lib/personas";

export async function switchPersona(formData: FormData) {
  const persona = formData.get("persona");
  if (!isPersona(persona)) return;
  (await cookies()).set(PERSONA_COOKIE, persona, { path: "/", sameSite: "lax", httpOnly: true });
  redirect("/cases");
}
