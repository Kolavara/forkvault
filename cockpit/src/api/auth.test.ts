import { describe, expect, it } from "vitest";
import { bootstrapToken, clearToken, readTokenFromLocation, storeToken } from "./auth";

describe("token bootstrap (ARCHITECTURE §16)", () => {
  it("reads the token from the fragment, never the query", () => {
    expect(readTokenFromLocation({ hash: "#token=abc%2F1" } as Location)).toBe("abc/1");
    expect(readTokenFromLocation({ hash: "#token=%20%20" } as Location)).toBeNull();
    expect(readTokenFromLocation({ hash: "", search: "?token=leak" } as Location)).toBeNull();
  });

  it("strips the fragment from the address bar and keeps the token for this tab only", () => {
    window.history.replaceState(null, "", "/?view=2d#token=s3cret");
    expect(bootstrapToken()).toBe("s3cret");
    expect(window.location.hash).toBe("");
    expect(window.location.search).toBe("?view=2d");
    expect(sessionStorage.getItem("forkvault.token")).toBe("s3cret");
    expect(localStorage.getItem("forkvault.token")).toBeNull();
    expect(bootstrapToken()).toBe("s3cret"); // reload: from the session
    clearToken();
    expect(bootstrapToken()).toBeNull();
    storeToken("x");
    expect(bootstrapToken()).toBe("x");
  });
});
