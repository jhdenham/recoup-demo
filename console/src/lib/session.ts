import "server-only";
import { cookies } from "next/headers";
import { isPersona, PERSONA_COOKIE, type PersonaKey } from "./personas";

export async function getPersona(): Promise<PersonaKey> {
  const value = (await cookies()).get(PERSONA_COOKIE)?.value;
  return isPersona(value) ? value : "owner";
}
