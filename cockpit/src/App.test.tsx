import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { disconnect } from "./state/controller";
import { clearResources } from "./state/resource";
import { initialState, select, useCockpit } from "./state/store";
import { FakeSocket, createBackend, type Backend } from "./test/backend";
import { events, json, nodes } from "./test/fixtures";

let backend: Backend;

beforeEach(() => {
  backend = createBackend();
  FakeSocket.instances = [];
  vi.stubGlobal("fetch", backend.fetch);
  vi.stubGlobal("WebSocket", FakeSocket);
  useCockpit.setState({ ...initialState }, true);
  clearResources();
  localStorage.clear();
  window.history.replaceState(null, "", "/");
});

afterEach(() => {
  disconnect();
  vi.unstubAllGlobals();
});

async function openWorkbench() {
  window.history.replaceState(null, "", "/#token=tok");
  const user = userEvent.setup();
  render(<App />);
  await screen.findByRole("complementary", { name: "Inspector" });
  await screen.findByText("python src/ops/check.py", { selector: "div" });
  return user;
}

describe("token gate", () => {
  it("asks for a token, shows API health, and connects with it as a bearer", async () => {
    const user = userEvent.setup();
    render(<App />);
    expect(await screen.findByText("reachable · v0.4.0")).toBeInTheDocument();
    const connectButton = screen.getByRole("button", { name: "Connect" });
    expect(connectButton).toBeDisabled();
    await user.type(screen.getByLabelText("Bearer token"), "  tok  ");
    await user.click(connectButton);
    await screen.findByRole("complementary", { name: "Inspector" });
    const authed = backend.sent.filter((s) => s.path !== "/api/health");
    expect(authed.length).toBeGreaterThan(0);
    expect(authed.every((s) => s.auth === "Bearer tok")).toBe(true);
    expect(FakeSocket.latest().url).toContain("/ws/telemetry?token=tok");
  });

  it("strips the fragment token from the address bar on launch", async () => {
    await openWorkbench();
    expect(window.location.hash).toBe("");
  });

  it("returns to the gate when the server rejects the token", async () => {
    backend.override((_m, p) => (p === "/api/status" ? json({ error: { code: "FV-AUTH", message: "bad token" } }, 401) : undefined));
    window.history.replaceState(null, "", "/#token=stale");
    render(<App />);
    expect(await screen.findByRole("alert")).toHaveTextContent("rejected this token");
    expect(sessionStorage.getItem("forkvault.token")).toBeNull();
  });

  it.each([
    [4401, "rejected this token"],
    [4403, "refused this page's origin"],
  ])("returns to the gate when the socket closes with %i", async (code, text) => {
    await openWorkbench();
    act(() => FakeSocket.latest().serverClose(code));
    expect(await screen.findByRole("alert")).toHaveTextContent(text);
  });
});

describe("workbench", () => {
  it("streams telemetry into the console footer", async () => {
    await openWorkbench();
    const socket = FakeSocket.latest();
    act(() => socket.open());
    act(() => {
      for (const e of events) socket.emit(e);
    });
    expect(await screen.findByText(`${events.length} events`)).toBeInTheDocument();
    expect(screen.getByText("Live")).toBeInTheDocument();
  });

  it("approves a waiting step from the approval bar", async () => {
    const user = await openWorkbench();
    const bar = await screen.findByRole("region", { name: "Pending approvals" });
    expect(within(bar).getByText("python scripts/deploy.py")).toBeInTheDocument();
    let decided = false;
    backend.override((m, p) => {
      if (m === "POST" && p.startsWith("/api/approvals/")) decided = true;
      return decided && p === "/api/approvals" ? json({ approvals: [] }) : undefined;
    });
    await user.click(within(bar).getByRole("button", { name: "Approve" }));
    const post = backend.sent.find((s) => s.method === "POST");
    expect(post?.path).toMatch(/^\/api\/approvals\//);
    expect(post?.body).toMatchObject({ approved: true });
    await waitFor(() => expect(screen.queryByRole("region", { name: "Pending approvals" })).not.toBeInTheDocument());
  });

  it("inspects files, rows, and staged HTTP for a checkpoint", async () => {
    const user = await openWorkbench();
    act(() => select({ kind: "node", id: nodes.fs.summary.node_id }));
    expect(await screen.findByText("src/billing/tax.py", { selector: "span,div,button" })).toBeInTheDocument();

    act(() => select({ kind: "node", id: nodes.db.summary.node_id }));
    await user.click(await screen.findByRole("tab", { name: /Database/ }));
    expect(await screen.findAllByText(/prices/)).not.toHaveLength(0);

    act(() => select({ kind: "node", id: nodes.http.summary.node_id }));
    await user.click(await screen.findByRole("tab", { name: /HTTP/ }));
    expect(await screen.findAllByText("DELETE")).not.toHaveLength(0);
  });

  it("shows the commit flight check, and warns when the last commit was partial", async () => {
    const user = await openWorkbench();
    await user.click(screen.getByRole("button", { name: "Commit" }));
    const dialog = await screen.findByRole("dialog", { name: "Commit main: flight check" });
    expect(await within(dialog).findByText("src/billing/tax.py")).toBeInTheDocument();
    expect(within(dialog).queryByRole("alert")).not.toBeInTheDocument();

    const partial = { ...events[0]!, event_id: "partial-1", seq: 10_000, branch: "main", step_seq: null, node_id: null, type: "commit.partial", severity: "critical", data: { commit_id: "c1", flushed: ["i1"], pending: ["i2"] } };
    act(() => useCockpit.setState((s) => ({ events: [...s.events, partial as never] })));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("COMMIT_PARTIAL");
  });

  it("runs actions from the command palette and falls back to 2D without WebGL", async () => {
    const user = await openWorkbench();
    await user.keyboard("{Control>}k{/Control}");
    const input = await screen.findByPlaceholderText(/Search checkpoints/);
    await user.type(input, "3D vault");
    await user.keyboard("{Enter}");
    expect(useCockpit.getState().view).toBe("3d");
    expect(await screen.findByText("3D vault needs WebGL")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Open 2D graph" }));
    expect(useCockpit.getState().view).toBe("2d");
  });

  it("shows the safety posture and time-travels along the target branch", async () => {
    const user = await openWorkbench();
    const hud = await screen.findByRole("region", { name: "Safety posture" });
    expect(within(hud).getByText("Needs a human")).toBeInTheDocument(); // the deploy approval waits
    expect(within(hud).getByText("Blocked")).toBeInTheDocument();

    const scrubber = await screen.findByRole("group", { name: "Time travel on main" });
    const ticks = within(scrubber).getAllByRole("button", { name: /^Step \d+/ });
    expect(ticks.length).toBeGreaterThan(1);
    await user.click(ticks[0]!);
    const root = useCockpit.getState().selection;
    expect(root?.kind).toBe("node");
    await user.click(within(scrubber).getByRole("button", { name: "Next checkpoint" }));
    expect(useCockpit.getState().selection?.id).not.toBe(root?.id);
    expect(within(scrubber).getByText(/2\/\d+/)).toBeInTheDocument();

    await user.click(within(hud).getByRole("button", { name: "Collapse safety HUD" }));
    expect(within(hud).queryByText("Blocked")).not.toBeInTheDocument();
  });
});
