// SQLite value codec labels (ARCHITECTURE §6.2): INTEGER/TEXT/NULL as-is, REAL {"$f"},
// BLOB {"$blob": hash}, non-NFC TEXT {"$s": base64}.
import type { DbValue } from "../api/types";
import { shortHash } from "./format";

export interface ValueLabel {
  text: string;
  kind: "null" | "int" | "text" | "real" | "blob";
}

function decodeB64(b64: string): string {
  try {
    const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
    return new TextDecoder().decode(bytes);
  } catch {
    return b64;
  }
}

export function labelValue(value: DbValue | undefined): ValueLabel {
  if (value === null || value === undefined) return { text: "NULL", kind: "null" };
  if (typeof value === "number") return { text: String(value), kind: "int" };
  if (typeof value === "string") return { text: value, kind: "text" };
  if (typeof value.$f === "string") return { text: value.$f, kind: "real" };
  if (typeof value.$blob === "string") return { text: `blob ${shortHash(value.$blob, 10)}`, kind: "blob" };
  if (typeof value.$s === "string") return { text: decodeB64(value.$s), kind: "text" };
  return { text: JSON.stringify(value), kind: "text" };
}

export function pkLabel(pk: Record<string, DbValue>): string {
  return Object.entries(pk)
    .map(([k, v]) => `${k}=${labelValue(v).text}`)
    .join(", ");
}
