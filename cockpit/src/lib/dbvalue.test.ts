import { describe, expect, it } from "vitest";
import type { DbValue } from "../api/types";
import { labelValue, pkLabel } from "./dbvalue";

describe("labelValue (SQLite value codec, ARCHITECTURE §6.2)", () => {
  it.each([
    [null, "NULL", "null"],
    [42, "42", "int"],
    ["pro", "pro", "text"],
    [{ $f: "0.1" }, "0.1", "real"],
    [{ $blob: "sha256:abcdef0123456789" }, "blob abcdef0123", "blob"],
    [{ $s: "Y2FmZcyB" }, "cafe\u0301", "text"],
  ] as [DbValue, string, string][])("labels %j", (value, text, kind) => {
    expect(labelValue(value)).toEqual({ text, kind });
  });

  it("joins composite primary keys", () => {
    expect(pkLabel({ tenant: "acme", id: 7 })).toBe("tenant=acme, id=7");
  });
});
