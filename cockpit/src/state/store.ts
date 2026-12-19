import { create } from "zustand";
import type { ApiError } from "../api/client";
import type { LinkState } from "../api/telemetry";
import type { BranchSummary, DagView, FvEvent, PendingApproval, StatusResponse } from "../api/types";

export type View = "2d" | "3d";
export type Selection = { kind: "node"; id: string } | { kind: "attempt"; id: string } | null;
export interface CompareState {
  armed: boolean;
  a: string | null;
  b: string | null;
}
export type Dialog =
  | { kind: "commit"; branch: string }
  | { kind: "fork"; from: string }
  | { kind: "rollback"; branch: string; target: string }
  | null;
export interface Toast {
  id: number;
  tone: "ok" | "error" | "info";
  title: string;
  detail?: string;
  code?: string;
}

export const EVENT_BUFFER = 2000;
/** Stable empty value for selectors: zustand v5 loops if a selector returns a fresh [] each call. */
export const NO_BRANCHES: readonly BranchSummary[] = [];
export const RECENT_MS = 4000;

export interface CockpitState {
  token: string | null;
  gate: "missing" | "rejected" | "forbidden" | null;
  status: StatusResponse | null;
  dag: DagView | null;
  approvals: PendingApproval[];
  events: FvEvent[];
  link: LinkState;
  lastEventAt: number | null;
  recent: Record<string, number>; // node id -> time it first appeared (drives edge motion)
  loadError: ApiError | null;
  selection: Selection;
  compare: CompareState;
  targetBranch: string | null;
  view: View;
  consoleOpen: boolean;
  paletteOpen: boolean;
  approvalsOpen: boolean;
  dialog: Dialog;
  toasts: Toast[];
}

export const initialState: CockpitState = {
  token: null,
  gate: null,
  status: null,
  dag: null,
  approvals: [],
  events: [],
  link: "connecting",
  lastEventAt: null,
  recent: {},
  loadError: null,
  selection: null,
  compare: { armed: false, a: null, b: null },
  targetBranch: null,
  view: "2d",
  consoleOpen: false,
  paletteOpen: false,
  approvalsOpen: true,
  dialog: null,
  toasts: [],
};

export const useCockpit = create<CockpitState>()(() => ({ ...initialState }));

const set = useCockpit.setState;
const get = useCockpit.getState;

// ------------------------------------------------------------------ pure UI actions
export function select(selection: Selection): void {
  set({ selection });
}

export function pickForCompare(id: string): void {
  const { compare } = get();
  if (!compare.a || (compare.a && compare.b)) set({ compare: { armed: true, a: id, b: null } });
  else if (id !== compare.a) set({ compare: { armed: false, a: compare.a, b: id } });
}

export function armCompare(): void {
  const { compare } = get();
  set({ compare: compare.armed ? { armed: false, a: null, b: null } : { armed: true, a: null, b: null } });
}

export function clearCompare(): void {
  set({ compare: { armed: false, a: null, b: null } });
}

/** Node click: compare-pick when armed or Shift is held, else select. */
export function activateNode(id: string, shift: boolean): void {
  if (shift || get().compare.armed) pickForCompare(id);
  else set({ selection: { kind: "node", id } });
}

export function setView(view: View): void {
  set({ view });
}

export function toggleConsole(): void {
  set((s) => ({ consoleOpen: !s.consoleOpen }));
}

export function setPalette(open: boolean): void {
  set({ paletteOpen: open });
}

export function openDialog(dialog: Dialog): void {
  set({ dialog, paletteOpen: false });
}

export function closeDialog(): void {
  set({ dialog: null });
}

export function setTargetBranch(name: string): void {
  set({ targetBranch: name });
}

let toastSeq = 0;
export function toast(t: Omit<Toast, "id">, ttlMs = 6000): void {
  const id = ++toastSeq;
  set((s) => ({ toasts: [...s.toasts.slice(-3), { ...t, id }] }));
  setTimeout(() => dismissToast(id), ttlMs);
}

export function dismissToast(id: number): void {
  set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) }));
}

/** Escape: overlays first, then compare, then selection. */
export function escape(): void {
  const s = get();
  if (s.paletteOpen) return set({ paletteOpen: false });
  if (s.dialog) return set({ dialog: null });
  if (s.compare.armed || s.compare.a) return clearCompare();
  set({ selection: null });
}
